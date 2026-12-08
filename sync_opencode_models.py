#!/usr/bin/env python3
"""Generate models_opencode.yaml (LiteLLM model_list) from OpenCode Console's live catalog.

Uses OpenCode's own prices so LiteLLM budgets/spend match what OpenCode bills
(base prices; long-context overrides, batch/priority multipliers are ignored).
Free models are skipped: OpenCode only serves them to the OpenCode client.
Decision models (System One API) are served by the custom provider in custom/opencode_decision.py.

Usage: python3 sync_opencode_models.py && docker compose restart litellm
"""
import json, sys, urllib.request

CATALOG = "https://opencode.ai/inference/openai/v1/models"
BASE = "https://opencode.ai/inference"
KEY = "os.environ/OPENCODE_API_KEY"
OUT = sys.argv[1] if len(sys.argv) > 1 else "models_opencode.yaml"
M = 1_000_000

def price(node, *path):
    for p in path:
        if not isinstance(node, dict): return None
        node = node.get(p)
    if isinstance(node, dict):            # e.g. cache write {"30m": x, "12h": y}
        node = node.get("30m", next(iter(node.values()), None))
    return node if isinstance(node, (int, float)) else None

def is_free(m):
    return m["id"].endswith("-free") or m["id"] == "big-pickle" or (
        price(m.get("cost", {}), "text", "input", "price") == 0
        and price(m.get("cost", {}), "text", "output", "price") == 0)

def entry(m):
    t, mid, cost = m["type"], m["id"], m.get("cost", {})
    lp = {"api_key": KEY}
    info = {"id": f"opencode-{mid}", "description": m.get("description", "")[:200]}
    if t == "chat":
        lp |= {"model": f"openai/{mid}", "api_base": f"{BASE}/openai/v1"}
        caps, lim = m.get("capabilities", {}), m.get("limit", {})
        info |= {"mode": "chat",
                 "max_input_tokens": lim.get("input") or lim.get("context"),
                 "max_output_tokens": lim.get("output"),
                 "supports_function_calling": bool(caps.get("tools", {}).get("supported")),
                 "supports_reasoning": bool(caps.get("reasoning", {}).get("supported")),
                 "supports_vision": any(x.startswith("image/") for x in m.get("modalities", {}).get("input", [])),
                 "supports_pdf_input": "application/pdf" in m.get("modalities", {}).get("input", [])}
        for k, path in {"input_cost_per_token": ("text", "input", "price"),
                        "output_cost_per_token": ("text", "output", "price"),
                        "cache_read_input_token_cost": ("text", "input", "cache", "read"),
                        "cache_creation_input_token_cost": ("text", "input", "cache", "write")}.items():
            v = price(cost, *path)
            if v is not None: info[k] = v / M
    elif t == "embedding":
        lp |= {"model": f"openai/{mid}", "api_base": f"{BASE}/openai/v1"}
        info |= {"mode": "embedding", "input_cost_per_token": (price(cost, "text", "input", "price") or 0) / M,
                 "output_cost_per_token": 0}
    elif t == "image":
        api = m.get("api", {})
        if "openai/v1" in json.dumps(api):
            lp |= {"model": f"openai/{mid}", "api_base": f"{BASE}/openai/v1"}
        elif "xai/v1" in json.dumps(api):
            # xAI rejects OpenAI-style "size" (use aspect_ratio/resolution instead)
            lp |= {"model": f"xai/{mid}", "api_base": f"{BASE}/xai/v1", "additional_drop_params": ["size"]}
        elif "google/v1beta" in json.dumps(api):
            lp |= {"model": f"gemini/{mid}", "api_base": f"{BASE}/google/v1beta"}
        else:
            return None
        info["mode"] = "image_generation"
        per_img = price(cost, "image", "output", "price")
        if cost.get("image", {}).get("output", {}).get("unit") == "image" and per_img is not None:
            info["output_cost_per_image"] = per_img
        else:  # token-priced image output
            for k, path in {"input_cost_per_token": ("text", "input", "price"),
                            "output_cost_per_token": ("image", "output", "price")}.items():
                v = price(cost, *path)
                if v is not None: info[k] = v / M
    elif t == "transcription":
        lp |= {"model": f"openai/{mid}", "api_base": f"{BASE}/openai/v1"}
        if mid.startswith("grok"):  # xAI only accepts response_format=json (still returns duration)
            lp["response_format"] = "json"
        info |= {"mode": "audio_transcription",
                 "input_cost_per_second": (price(cost, "audio", "input", "price") or 0) / 60}
    elif t == "decision":
        # custom provider (custom/opencode_decision.py) translating chat <-> System One
        lp |= {"model": f"opencode_decision/{mid}", "api_base": f"{BASE}/systemone/v1/systemone"}
        info |= {"mode": "chat", "supports_vision": any(
            x.startswith("image/") for x in m.get("modalities", {}).get("input", []))}
        for k, path in {"input_cost_per_token": ("text", "input", "price"),
                        "output_cost_per_token": ("text", "output", "price"),
                        "cache_read_input_token_cost": ("text", "input", "cache", "read")}.items():
            v = price(cost, *path)
            if v is not None: info[k] = v / M
    else:
        return None  # realtime, video: not routed via model_list
    info = {k: v for k, v in info.items() if v is not None}
    return {"model_name": mid, "litellm_params": lp, "model_info": info}

def main():
    req = urllib.request.Request(CATALOG, headers={"User-Agent": "litellm-sync"})
    data = json.load(urllib.request.urlopen(req, timeout=30))["data"]
    out, skipped = [], []
    for m in sorted(data, key=lambda m: (m["type"], m["id"])):
        e = None if is_free(m) else entry(m)
        (out.append(e) if e else skipped.append(f'{m["id"]} ({m["type"]})'))
    with open(OUT, "w") as f:
        f.write("# GENERATED by sync_opencode_models.py from " + CATALOG + " -- do not edit by hand\n")
        f.write("model_list:\n")
        for e in out:  # JSON is valid YAML; one model per line keeps diffs readable
            f.write("  - " + json.dumps(e) + "\n")
    print(f"wrote {len(out)} models to {OUT}; skipped {len(skipped)}: {', '.join(skipped)}", file=sys.stderr)

if __name__ == "__main__":
    main()
