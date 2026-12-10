# LiteLLM gateway (OpenCode Console upstream)

LiteLLM (pinned tag) + Postgres 19 in Docker Compose. Upstream models come from OpenCode Console
(one `OPENCODE_API_KEY`); clients use LiteLLM virtual keys with per-key/team budgets.

**Everything we change relative to stock LiteLLM is listed in [CUSTOMIZATIONS.md](CUSTOMIZATIONS.md)** (ids C1-C8,
marked `[CUSTOM]` in code/config). Upgrade with `./upgrade_litellm.sh <tag> [--check-only]` (parity + smoke tests, rollback).

| Path | What |
|---|---|
| `docker-compose.yml` | `db` (internal network only) + `litellm` (port 4000) + `opencode-shim` |
| `config.yaml` | LiteLLM settings; includes `models_opencode.yaml`; pass-through routes; callbacks |
| `models_opencode.yaml` | GENERATED model list w/ OpenCode pricing (chat, embedding, image, transcription) - don't edit |
| `opencode_capabilities.json` | GENERATED catalog of non-chat models (image, video, transcription, decision, realtime) for clients |
| `sync_opencode_models.py` | regenerates both from `https://opencode.ai/inference/openai/v1/models` |
| `update_opencode_models.sh` | daily job: sync, restart on change, health check, rollback, git commit |
| `custom/strip_image_nulls.py` | proxy hook: drops `null` fields from image responses (OpenCode's `generate_image` rejects them) |
| `opencode_shim/` | upstream of the `/opencode/...` pass-through routes: adds the OpenCode key, reports cost (`x-litellm-response-cost`) |
| `access.json`, `apply_access.py` | which keys/teams may use which pass-through routes (`./apply_access.py [--check]`) |
| `upgrade_litellm.sh`, `upgrade/` | upgrade with static parity check (in the new image) + live smoke test + rollback |
| `gen_opencode_client.py` | generates `clients/opencode.json` and the chezmoi data for all machines |
| `clients/litellm-media-mcp` | MCP server (stdio + HTTP): image, video, transcription, classify, for non-OpenCode agents |
| `tests/` | hook unit tests: `docker compose exec -T litellm python3 -m unittest discover -s /app/tests -v` |
| `backup.sh` | nightly pg_dump + .env to `backups/` (14 days) |
| `litellm.service` | copy of the systemd unit that starts the stack at boot |
| `.env` | secrets (not in git): master key, **salt key**, Postgres + OpenCode keys |

Repo: `samchristensen/litellm-customizations` (github.int.exe.xyz). The daily model sync and `upgrade_litellm.sh`
commit and push automatically; `.env` and `backups/` are git-ignored.

systemd: `litellm.service`, `litellm-backup.timer` (03:30 UTC), `litellm-opencode-sync.timer` (04:15 UTC),
`litellm-upgrade-watch.timer` (15:00 UTC daily: new stable LiteLLM? → parity check, release notes, source diff →
Shelley conversation tagged `litellm-upgrade` that assesses it and asks before running `upgrade_litellm.sh`;
each tag is proposed once; test with `WATCH_PRETEND_CURRENT=v1.112.3 upgrade/watch_releases.sh --dry-run`).

## What a virtual key can reach
| Capability | Endpoint | Models | Access |
|---|---|---|---|
| Chat | `/v1/chat/completions`, `/v1/responses` | ~70 | key `models` |
| Embeddings | `/v1/embeddings` | text-embedding-* | key `models` |
| Images | `/v1/images/generations`, `/v1/images/edits` | grok-imagine-image-*, gemini-nano-banana-*, gpt-image-* | key `models` |
| Transcription | `/v1/audio/transcriptions` | gpt-transcribe, grok-voice-transcribe-* (billed per second) | key `models` |
| Video | `/opencode/xai/v1/videos/...`, `/opencode/openrouter/api/v1/videos/...` | grok-imagine-video-*, veo-*, seedance-* | grant `video` |
| Decisions | `POST /opencode/systemone/v1/systemone` | jev-1.14, jev-1.13, gpt-6-luna-decision, gemini-decision-1 | grant `decisions` |
| Live voice | `POST /opencode/openai/v1/live/sessions` (WebRTC SDP offer/answer) | gpt-live-1 | grant `live_voice` (audio not metered here) |

Grants are `access.json` route groups → key metadata `allowed_passthrough_routes`. Key `models` restrictions don't
apply to pass-through routes; the grant is the switch.

### Decisions (System One API)
```bash
curl $GW/opencode/systemone/v1/systemone -H "Authorization: Bearer $KEY" -d '{"model": "jev-1.14",
  "state": "My payments failed for 3 days!",
  "questions": {"urgent": {"type": "noul", "instructions": "Is this urgent?"}}}'
# {"answers": {"urgent": {"type": "noul", "noul": 0.93}}, "usage": {...}}
```
Question types: `noul` (yes/no probability), `choice` (`criteria` = {label: description}),
`score` (`criteria` = ordered list). Decision models are no longer served as chat models.

### Video
OpenCode serves video only in native formats: `POST .../xai/v1/videos/generations` → `GET .../videos/{id}`, and
`POST .../openrouter/api/v1/videos` → `GET .../videos/{id}[/content]`. The shim bills each finished job once.
`gemini-omni-1.2-flash` (Google interactions API) isn't routed.

## Clients
- **OpenCode**: `generate_image`/`generate_video`/`classify` need models in the newer `providers` format;
  `gen_opencode_client.py` emits `litellm-media` (image + transcription), `litellm-decisions`, `litellm-xai`,
  `litellm-openrouter` plus `experimental.image_generate`/`video_generate` defaults. OpenCode's voice mode only
  offers its built-in providers' live models, so live voice isn't wired into OpenCode.
- **Other agents**: `litellm-media-mcp` (in chezmoi as `~/.local/bin/litellm-media-mcp`), tools `generate_image`,
  `generate_video`, `get_video_job`, `transcribe_audio`, `classify`, `list_media_models`. A chezmoi `run_onchange`
  script registers it with Claude Code (user scope), Codex (`tool_timeout_sec = 600`), pi and, on Linux, Shelley
  (HTTP on 127.0.0.1:8765 via the `litellm-media-mcp` user service). Key: `$LITELLM_API_KEY` or
  `~/.config/litellm-media/api_key`; per-machine gateway override: `~/.config/litellm-media/base_url`
  (this host uses `http://127.0.0.1:4000`, it can't resolve its own tailnet name). `litellm-media-mcp --check` tests it.
  Other clients (Cursor, Claude Desktop): `{"mcpServers": {"litellm-media": {"command": "/Users/<you>/.local/bin/litellm-media-mcp"}}}`.
- Tests: `python3 -m unittest discover -s opencode_shim -v` (shim, offline); `upgrade/smoke_test.py` (live, ~$0.001).

## Gotchas
- Grok image: no `size`; use `aspect_ratio`/`resolution` (size is auto-dropped).
- Files mounted into containers must be world-readable (`chmod 644`, dirs `755`): the containers don't run as `exedev`.
- Free OpenCode models are excluded (OpenCode serves them only to its own client).
- New pass-through route: add it to an `access.json` group (`apply_access.py --check` fails otherwise), then `./apply_access.py`.

## Tailnet access
- URL: **https://llm.tail0288b2.ts.net** (UI at `/ui`, API at `/v1`) via `tailscale serve` (HTTPS 443 -> 127.0.0.1:4000).
- Node: hostname `llm`, tag `tag:llm`, joined with `--accept-dns=false --accept-routes=false --ssh=false`.
- Policy: `autogroup:member` and `tag:exe` -> `tag:llm` tcp:443 only; no grants with `tag:llm` as src.
- Defense in depth: `llm-egress.nft` (systemd `llm-egress.service`) drops new connections out of `tailscale0` from host and containers.
- Backup admin path: https://trout-ocarina.exe.xyz:4000/ui (exe.dev login).
- Check egress is blocked: `timeout 3 bash -c '</dev/tcp/<device-ip>/22' || echo blocked`

## Dotfiles (chezmoi) sync
Also syncs `clients/litellm-media-mcp` into the repo and applies the MCP files + `run_onchange` registration script locally.
`sync_dotfiles.sh` runs right after the daily model sync (second `ExecStart` of `litellm-opencode-sync.service`):
fetch + reset to `origin/main` of `samchristensen/dotfiles` (chezmoi source `~/.local/share/chezmoi`),
regenerate `.chezmoidata/litellm.json`, ensure `dot_config/opencode/opencode.jsonc.tmpl` includes
`"litellm": {{ .litellm.provider | toPrettyJson }}`, validate the render for darwin + linux, commit only if changed,
push to `main` (retries from fresh origin on a push race), then `chezmoi apply` just `~/.config/opencode/opencode.jsonc`
here (the local `AGENTS.md` symlink to Shelley's guidance is left alone). Run manually: `./sync_dotfiles.sh`.
