#!/usr/bin/env python3
"""Generate models_opencode.yaml (LiteLLM model_list) from OpenCode Console's live catalog.

Uses OpenCode's own prices so LiteLLM budgets/spend match what OpenCode bills
(base prices; long-context overrides, batch/priority multipliers are ignored).
Free models are skipped: OpenCode only serves them to the OpenCode client.

model_list (LiteLLM-native): chat, embedding, image, transcription.
Not in model_list (LiteLLM can't speak these formats): video, decision and live-voice (realtime) models; they're
reached via the pass-through routes in config.yaml + opencode_shim/ (CUSTOMIZATIONS.md). OpenCode serves live
voice only as WebRTC via POST /live/sessions, which LiteLLM's /v1/realtime proxy can't call (upstream 404).

Also writes opencode_capabilities.json (2nd arg): the non-chat models clients can use through the gateway
(image, video, transcription, decision, realtime) with prices and routes, for gen_opencode_client.py
(OpenCode config) and the litellm-media MCP server.

Usage: python3 sync_opencode_models.py [models.yaml] [capabilities.json] && docker compose restart litellm
"""
import json, sys, urllib.request

CATALOG = "https://opencode.ai/inference/openai/v1/models"
BASE = "https://opencode.ai/inference"
KEY = "os.environ/OPENCODE_API_KEY"
OUT = sys.argv[1] if len(sys.argv) > 1 else "models_opencode.yaml"
OUT_CAPS = sys.argv[2] if len(sys.argv) > 2 else "opencode_capabilities.json"
DECISION_ROUTE = {"gateway_path": "/opencode/systemone/v1", "package": "@opencode/ai/providers/opencode/decisions"}
LIVE_ROUTE = {"gateway_path": "/opencode/openai/v1", "transport": "webrtc"}
# OpenCode video API base -> gateway route (config.yaml pass_through_endpoints) and OpenCode client package
VIDEO_ROUTES = {
    "/xai/v1": {"route": "xai", "gateway_path": "/opencode/xai/v1", "package": "@opencode/ai/providers/xai/videos"},
    "/openrouter/api/v1": {"route": "openrouter", "gateway_path": "/opencode/openrouter/api/v1",
                           "package": "@opencode/ai/providers/openrouter/videos"},
}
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
    else:
        return None  # video, decision, realtime: pass-through routes (opencode_shim), not model_list
    info = {k: v for k, v in info.items() if v is not None}
    return {"model_name": mid, "litellm_params": lp, "model_info": info}

def money(x):
    return f"${x:g}"

def price_note(cost, kind):
    """Human summary of an OpenCode price entry, e.g. '$0.10/s (1080p $0.12/s, 4K $0.3/s)'."""
    out = (cost or {}).get(kind, {}).get("output", {})
    p, unit = out.get("price"), out.get("unit")
    if not isinstance(p, (int, float)):
        return ""
    per = {"second": "/s", "image": "/image", "minute": "/min"}.get(unit, "/M output tokens")
    extra = []
    for o in out.get("overrides", []):
        w = o.get("when", {})
        if len(w) == 1 and isinstance(next(iter(w.values())), dict) and "equals" in next(iter(w.values())):
            key, val = next(iter(w.items()))
            label = key.replace("_", " ") if isinstance(val["equals"], bool) else val["equals"]
            extra.append(f"{label} {money(o['price'])}{per}")
    return money(p) + per + (f" ({', '.join(extra)})" if extra else "")

def per_minute(cost, kind="audio"):
    p = price(cost or {}, kind, "input", "price")
    return f"${p:g}/min of audio" if p is not None else ""

def capability_entry(m, served):
    """Non-chat models a client can use through the gateway -> (kind, entry); None otherwise."""
    t, api = m["type"], m.get("api", {})
    info = {"id": m["id"], "description": (m.get("description") or "")[:300],
            "input": m.get("modalities", {}).get("input", []), "output": m.get("modalities", {}).get("output", [])}
    if t == "image" and m["id"] in served:
        return "image", {**info, "price": price_note(m.get("cost"), "image")}
    if t == "transcription" and m["id"] in served:
        return "transcription", {**info, "price": per_minute(m.get("cost"))}
    if t == "realtime" and "live" in api:
        return "realtime", {**info, **LIVE_ROUTE, "price": per_minute(m.get("cost")) + " input"}
    if t == "decision":
        p = price(m.get("cost", {}), "text", "input", "price")
        return "decision", {**info, **DECISION_ROUTE, "context": m.get("limit", {}).get("context"),
                            "price": f"${p:g}/M input tokens" if p is not None else ""}
    if t == "video":
        base = (api.get("videos") or {}).get("base_url", "")
        for suffix, r in VIDEO_ROUTES.items():
            if base.endswith(suffix):
                return "video", {**info, **r, "price": price_note(m.get("cost"), "video")}
    return None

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
    served = {e["model_name"] for e in out}
    caps = {"image": [], "video": [], "transcription": [], "decision": [], "realtime": []}
    for m in sorted(data, key=lambda m: m["id"]):
        r = None if is_free(m) else capability_entry(m, served)
        if r: caps[r[0]].append(r[1])
    with open(OUT_CAPS, "w") as f:
        json.dump(caps, f, indent=1); f.write("\n")
    print("wrote " + ", ".join(f"{len(v)} {k}" for k, v in caps.items()) + f" models to {OUT_CAPS}", file=sys.stderr)

if __name__ == "__main__":
    main()
