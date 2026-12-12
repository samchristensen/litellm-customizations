#!/usr/bin/env python3
"""Generate client configs from models_opencode.yaml + opencode_capabilities.json.

clients/opencode.json  - full OpenCode CLI config pointing at this gateway:
  provider.litellm         chat models (legacy "provider" format, OpenAI-compatible /v1)
  providers.litellm-media  image models -> generate_image tool (gateway /v1/images, OpenAI format)
                           transcription models -> voice input (gateway /v1/audio/transcriptions)
  providers.litellm-decisions  decision models -> classify tool (System One via /opencode/systemone/v1)
  providers.litellm-xai, providers.litellm-openrouter
                           video models -> generate_video tool, via the gateway's video pass-through
                           routes (/opencode/<route>/..., see config.yaml + opencode_shim/)
  experimental.image_generate / video_generate   default models for those tools
  Non-chat models need the newer "providers" format: only it has "type" (image, video, transcription, ...).

--chezmoi-data PATH writes {"litellm": {...}} for the chezmoi dotfiles repo:
  provider, providers, experimental  -> dot_config/opencode/opencode.jsonc.tmpl
  media                              -> dot_config/litellm-media/models.json.tmpl (litellm-media MCP server)
  Every non-chat model reached through a pass-through route needs that route granted to the key
  (metadata.allowed_passthrough_routes; see CUSTOMIZATIONS.md).
"""
import json, pathlib, sys

GATEWAY = "https://llm.tail0288b2.ts.net"
BASE_URL = f"{GATEWAY}/v1"
KEY_ENV = "LITELLM_API_KEY"
# Media/decision/video providers also read the key from a file: GUI- or service-launched
# OpenCode often lacks shell env vars (same file the litellm-media MCP server uses).
KEY_FILE = "{file:~/.config/litellm-media/api_key}"
# Preferred defaults for the tools, first one available wins (an agent may still pick another model).
DEFAULT_IMAGE = ["gemini-nano-banana-3", "gemini-nano-banana-2.1", "gpt-image-2.5-sunburst", "grok-imagine-image-2.0"]
DEFAULT_VIDEO = ["veo-3.1-fast", "grok-imagine-video-1.5", "seedance-2.5-flash"]
DEFAULT_TRANSCRIPTION = ["gpt-transcribe", "grok-voice-transcribe-2.0"]
DEFAULT_DECISION = ["jev-1.14", "gpt-6-luna-decision"]
VIDEO_PROVIDERS = {  # media route -> OpenCode provider id, display name and provider package
    "xai": ("litellm-xai", "LiteLLM video (xAI)", "@opencode/ai/providers/xai"),
    "openrouter": ("litellm-openrouter", "LiteLLM video (OpenRouter)", "@opencode/ai/providers/openrouter"),
}
root = pathlib.Path(__file__).parent


def chat_models():
    models = {}
    for line in (root / "models_opencode.yaml").read_text().splitlines():
        line = line.strip()
        if not line.startswith("- {"): continue
        m = json.loads(line[2:]); i = m["model_info"]
        if i.get("mode") != "chat": continue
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
    return dict(sorted(models.items()))


def media_catalog():
    p = root / "opencode_capabilities.json"
    caps = json.loads(p.read_text()) if p.exists() else {}
    return {k: caps.get(k, []) for k in ("image", "video", "transcription", "decision", "realtime")}


def first(preferred, available):
    return next((m for m in preferred if m in available), available[0] if available else None)


def media_providers(media):
    providers = {}
    if media["image"] or media["transcription"]:
        models = {m["id"]: {"name": m["id"], "type": "image", "package": "@opencode/ai/providers/openai-compatible/images"}
                  for m in media["image"]}
        models |= {m["id"]: {"name": m["id"], "type": "transcription", "package": "@opencode/ai/protocols/openai-transcription"}
                   for m in media["transcription"]}
        providers["litellm-media"] = {
            "name": "LiteLLM images + transcription", "env": [KEY_ENV], "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": BASE_URL, "apiKey": KEY_FILE}, "models": models}
    if media["decision"]:
        providers["litellm-decisions"] = {
            "name": "LiteLLM decisions", "env": [KEY_ENV], "package": "@opencode/ai/providers/opencode",
            "settings": {"baseURL": GATEWAY + media["decision"][0]["gateway_path"], "apiKey": KEY_FILE},
            "models": {m["id"]: {"name": m["id"], "type": "decision", "package": m["package"]} for m in media["decision"]}}
    # Live voice (media["realtime"]) is deliberately not added: OpenCode's experimental voice mode (v2.4.6) only
    # offers live models of its built-in providers with their own credentials, not custom providers. The gateway
    # route /opencode/openai/v1/live/sessions is there for other clients (WebRTC).
    for route, (pid, name, package) in VIDEO_PROVIDERS.items():
        vids = [m for m in media["video"] if m["route"] == route]
        if vids:
            providers[pid] = {
                "name": name, "env": [KEY_ENV], "package": package,
                "settings": {"baseURL": GATEWAY + vids[0]["gateway_path"], "apiKey": KEY_FILE},
                "models": {m["id"]: {"name": m["id"], "type": "video", "package": m["package"]} for m in vids}}
    return providers


def model_ref(media, kind, preferred):
    ids = [m["id"] for m in media[kind]]
    mid = first(preferred, ids)
    if mid is None: return None
    if kind == "image": return f"litellm-media/{mid}"
    route = next(m["route"] for m in media["video"] if m["id"] == mid)
    return f"{VIDEO_PROVIDERS[route][0]}/{mid}"


def main():
    chat, media = chat_models(), media_catalog()
    providers = media_providers(media)
    experimental = {}
    if (ref := model_ref(media, "image", DEFAULT_IMAGE)): experimental["image_generate"] = {"model": ref}
    if (ref := model_ref(media, "video", DEFAULT_VIDEO)): experimental["video_generate"] = {"model": ref}
    provider = {"npm": "@ai-sdk/openai-compatible", "name": "My LiteLLM",
                "options": {"baseURL": BASE_URL, "apiKey": "{env:LITELLM_API_KEY}"}, "models": chat}
    cfg = {"$schema": "https://opencode.ai/config.json",
           "provider": {"litellm": provider}, "providers": providers,
           "model": "litellm/claude-sonnet-5-5", "small_model": "litellm/gpt-6-luna",
           "experimental": experimental}
    for k in ("model", "small_model"):
        assert cfg[k].split("/", 1)[1] in chat, f"{cfg[k]} not in gateway"

    # for the litellm-media MCP server (non-OpenCode agents)
    mcp_media = {"gateway": GATEWAY, "key_env": KEY_ENV,
                 "default_image": first(DEFAULT_IMAGE, [m["id"] for m in media["image"]]),
                 "default_video": first(DEFAULT_VIDEO, [m["id"] for m in media["video"]]),
                 "default_transcription": first(DEFAULT_TRANSCRIPTION, [m["id"] for m in media["transcription"]]),
                 "default_decision": first(DEFAULT_DECISION, [m["id"] for m in media["decision"]]),
                 "image": media["image"], "video": media["video"],
                 "transcription": media["transcription"], "decision": media["decision"]}

    if "--chezmoi-data" in sys.argv:
        out = pathlib.Path(sys.argv[sys.argv.index("--chezmoi-data") + 1]); out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"litellm": {"provider": provider, "providers": providers,
                                               "experimental": experimental, "media": mcp_media}}, indent=2) + "\n")
        print(f"wrote {out}")
    (root / "clients/opencode.json").write_text(json.dumps(cfg, indent=2) + "\n")
    print(f"wrote clients/opencode.json with {len(chat)} chat + " + ", ".join(f"{len(v)} {k}" for k, v in media.items()) + " models")


if __name__ == "__main__":
    main()
