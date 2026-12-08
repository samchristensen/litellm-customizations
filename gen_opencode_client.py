#!/usr/bin/env python3
"""Generate clients/opencode.json (OpenCode CLI provider config) from models_opencode.yaml."""
import json, pathlib, sys
BASE_URL = "https://llm.tail0288b2.ts.net/v1"
root = pathlib.Path(__file__).parent
models = {}
for line in (root / "models_opencode.yaml").read_text().splitlines():
    line = line.strip()
    if not line.startswith("- {"): continue
    m = json.loads(line[2:]); i = m["model_info"]
    if i.get("mode") != "chat" or m["litellm_params"]["model"].startswith("opencode_decision/"): continue
    e = {"name": i.get("display_name") or m["model_name"],
         "tool_call": bool(i.get("supports_function_calling")),
         "reasoning": bool(i.get("supports_reasoning")),
         "attachment": bool(i.get("supports_vision") or i.get("supports_pdf_input")),
         "temperature": True}
    if i.get("max_input_tokens"):
        e["limit"] = {"context": i["max_input_tokens"], "output": i.get("max_output_tokens") or 32000}
    c = {k: round(i[f] * 1e6, 6) for k, f in [("input", "input_cost_per_token"), ("output", "output_cost_per_token"),
         ("cache_read", "cache_read_input_token_cost"), ("cache_write", "cache_creation_input_token_cost")] if i.get(f) is not None}
    if c: e["cost"] = c
    models[m["model_name"]] = e
cfg = {"$schema": "https://opencode.ai/config.json",
       "provider": {"litellm": {"npm": "@ai-sdk/openai-compatible", "name": "My LiteLLM",
                                "options": {"baseURL": BASE_URL, "apiKey": "{env:LITELLM_API_KEY}"},
                                "models": dict(sorted(models.items()))}},
       "model": "litellm/claude-sonnet-5-5", "small_model": "litellm/gpt-6-luna",
       "experimental": {"image_generate": {"model": "litellm/gpt-image-2.5-sunburst"}}}
# chezmoi data file: `--chezmoi-data PATH` writes {"litellm": {"provider": <litellm provider>}}
# (consumed by dot_config/opencode/opencode.jsonc.tmpl via {{ .litellm.provider | toPrettyJson }})
if "--chezmoi-data" in sys.argv:
    out = pathlib.Path(sys.argv[sys.argv.index("--chezmoi-data") + 1]); out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"litellm": {"provider": cfg["provider"]["litellm"]}}, indent=2) + "\n")
    print(f"wrote {out}")
for k in ("model", "small_model"):
    assert cfg[k].split("/", 1)[1] in models, f"{cfg[k]} not in gateway"
(root / "clients/opencode.json").write_text(json.dumps(cfg, indent=2) + "\n")
print(f"wrote clients/opencode.json with {len(models)} chat models")
