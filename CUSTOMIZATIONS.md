# How this gateway differs from stock LiteLLM

We run the **unmodified upstream image** (`ghcr.io/berriai/litellm:<tag>`, pinned in `docker-compose.yml`).
Nothing in LiteLLM is patched or forked. Every customization is one of:
config, files mounted into the container, a sidecar container, rows in the LiteLLM database, or client config.
This file lists all of them, what LiteLLM behaviour each depends on, and how it is verified, so an upgrade
can be checked for parity (`./upgrade_litellm.sh <tag>`).

In code and config, customizations are marked `[CUSTOM]`.

```
                         ┌───────────────────────── LiteLLM (stock image) ─────────────────────────┐
 clients ── virtual key ─┤ /v1/chat, /v1/embeddings, /v1/images/*, /v1/audio/transcriptions        │── OpenCode Console
 (OpenCode, MCP server,  │   model_list = models_opencode.yaml (generated)             [C3, C4]     │   (opencode.ai/inference)
  apps)                  │   callbacks: custom/strip_image_nulls.py (image responses)  [C1]         │
                         │ /opencode/... pass-through (auth: true, per-key grants)     [C2, C6]     │
                         └──────────────────────────────────┬──────────────────────────────────────┘
                                                            └── opencode-shim (adds key, reports cost) [C5] ──┘
```

## Inventory

| id | Customization | Files | Relies on (LiteLLM) | Verified by |
|---|---|---|---|---|
| C1 | **Null-stripping image hook.** LiteLLM returns image responses full of `null`s; OpenCode's `generate_image` rejects them ("OpenAI Images returned an invalid response"). The hook returns a cleaned dict that keeps `_hidden_params` (cost headers). | `custom/strip_image_nulls.py`, `tests/test_strip_image_nulls.py`, `config.yaml` `litellm_settings.callbacks` | `CustomLogger.async_post_call_success_hook(data, user_api_key_dict, response)`; a non-None return replaces the response; image endpoints read `_hidden_params` | parity C1 (static), unit tests, smoke `--paid` |
| C2 | **Pass-through routes** for OpenCode APIs LiteLLM can't translate: video jobs (`/opencode/xai/v1/videos*`, `/opencode/openrouter/api/v1/videos*`), decisions (`/opencode/systemone/v1/systemone`), live-voice WebRTC signalling (`/opencode/openai/v1/live/sessions`). Only these paths; GET/POST only. | `config.yaml` `general_settings.pass_through_endpoints` | `auth: true` free in OSS (key auth + budgets); `include_subpath`; `methods`; per-key `metadata.allowed_passthrough_routes`; cost from upstream `x-litellm-response-cost` + `x-litellm-upstream-model` headers | parity C2, smoke (401/403, routes reach shim) |
| C3 | **Config shape**: `include: models_opencode.yaml`; DB-stored models (`store_model_in_db`); `disable_env_credential_login`; spend-log retention 90 d; `drop_params`. | `config.yaml`, `docker-compose.yml` | `include`, these settings keep their names/meaning | parity C3, smoke C0 |
| C4 | **Generated model list** from OpenCode's live catalog, with OpenCode's prices: chat, embedding, image, transcription. Quirks encoded: xAI image drops `size`; xAI transcription forces `response_format=json`; free models skipped; video/decision/realtime kept out (pass-through instead). Daily timer, restart + health check + rollback + git commit. | `sync_opencode_models.py` → `models_opencode.yaml` + `opencode_capabilities.json`; `update_opencode_models.sh`; `litellm-opencode-sync.{service,timer}` | providers `openai/`, `xai/`, `gemini/`; `model_info` keys `mode`, `input_cost_per_token`, `output_cost_per_image`, `input_cost_per_second`, … | parity C4, smoke (model list, chat, embedding, transcription cost) |
| C5 | **opencode-shim** sidecar: target of the C2 routes. Adds `OPENCODE_API_KEY`, reports cost: video once per finished job (SQLite in `shimdata` volume), decisions per response, live voice $0 (see limits). Rewrites OpenRouter video URLs to the gateway. | `opencode_shim/shim.py` (+ `test_shim.py`), `docker-compose.yml` service `opencode-shim` | only the C2 header contract | `python3 -m unittest discover -s opencode_shim`, smoke |
| C6 | **Access grants** (DB state!): which keys/teams may use which C2 routes. Declared in a file so they survive and can be re-applied. | `access.json`, `apply_access.py` | `metadata.allowed_passthrough_routes` on keys/teams | `./apply_access.py --check` (also checks every `auth: true` route belongs to a group) |
| C7 | **Clients**: OpenCode provider config (chat + image/transcription `litellm-media`, `litellm-decisions`, `litellm-xai`, `litellm-openrouter` video, tool defaults); `litellm-media-mcp` server (image, video, transcription, classify) for other agents; synced to all machines via chezmoi. | `gen_opencode_client.py`, `clients/`, `sync_dotfiles.sh` (+ chezmoi repo: `opencode.jsonc.tmpl`, `litellm-media/models.json.tmpl`, `run_onchange_after_register-litellm-media-mcp.sh.tmpl`, systemd user unit) | gateway URLs/paths above | manual: `litellm-media-mcp --check`; OpenCode e2e (see README) |
| C8 | **Ops around it**: nightly `backup.sh` (pg_dump + `.env`, 14 d), Tailscale serve, `llm-egress.nft` egress guard, systemd units. | `backup.sh`, `litellm*.service`, `llm-egress.*` | `/health/readiness` | smoke C0 |

## Removed customizations (kept here so they aren't re-added by accident)
- **Decision models as chat models** (custom provider `custom/opencode_decision.py`, `custom_provider_map`), removed 2026-12-10.
  Decisions now use their native System One API through C2/C5 (`POST /opencode/systemone/v1/systemone`).

## Upgrading LiteLLM
```
./upgrade_litellm.sh v1.113.1 --check-only   # pull + static parity in the candidate image; changes nothing
./upgrade_litellm.sh v1.113.1                 # + backup, switch, live smoke test, rollback on failure, commit
```
`litellm-upgrade-watch.timer` runs `upgrade/watch_releases.sh` daily: on a new stable tag it runs the parity check,
collects release notes and a diff of the source files in the "Relies on" column, and opens a Shelley conversation
that assesses the risk and asks before upgrading. Nothing upgrades without a yes.

1. `upgrade/parity_check.py` runs **inside the candidate image** and checks the internals in the "Relies on" column
   (plus `tests/`). A failure names the customization id; fix or port it before upgrading.
2. `upgrade/smoke_test.py` checks every customization live with two temporary keys (~$0.001; `--paid` adds one image).
3. LiteLLM migrates its DB schema on start. Rollback restarts the old tag; if it won't run on the new schema,
   restore the dump from step 3 (command in the script header).

When upstream LiteLLM gains something that makes a customization unnecessary (e.g. clean image responses, native
video for these providers, native decision models), delete the customization, move its row to "Removed", and
drop its parity/smoke checks.

## Adding a provider or capability
Prefer the first option that works; each step down adds something to maintain on upgrades.
1. **LiteLLM supports it natively** → add `model_list` entries (in `config.yaml`, or a new generated
   `include:` file like `models_opencode.yaml` with its provider key in `.env`). Access via key/team `models`.
   No customization row needed beyond noting the include file.
2. **Native, but a client can't digest the response** → a hook in `custom/` (like C1) + unit test + a parity check
   for the LiteLLM internals it touches + a smoke check. Add a row here.
3. **LiteLLM doesn't speak the API** → a C2 route (`auth: true`, narrowest path, explicit methods) + a shim route
   with a billing mode (`opencode_shim/shim.py` ROUTES, or a new shim for a non-OpenCode upstream) + an
   `access.json` route group + smoke checks. Add a row here.
Then regenerate clients (`gen_opencode_client.py`, MCP) if agents should see it, and run `upgrade/smoke_test.py`.

## Known limits
- **Live voice spend is not tracked**: the gateway only relays WebRTC signalling; audio minutes are billed by OpenCode
  ($0.05/min input) and logged here at $0. It is granted per key (`live_voice` group) for that reason.
  OpenCode's own voice mode can't use it (v2.4.6 only offers built-in providers' live models).
- **Key `models` restrictions don't apply to pass-through routes**: the route grant (C6) is the only switch.
- `gemini-omni-1.2-flash` (video via Google's interactions API) isn't routed.
- OpenCode uses transcription models only for in-app voice input; the config is in place but that path is untested
  headless. Agents get transcription via the MCP server's `transcribe_audio`.
