# LiteLLM gateway (OpenCode Console upstream)

LiteLLM v1.112 + Postgres 19 in Docker Compose. Upstream models come from OpenCode Console
(one `OPENCODE_API_KEY`); clients use LiteLLM virtual keys with per-key/team budgets.

| Path | What |
|---|---|
| `docker-compose.yml` | `db` (internal network only) + `litellm` (port 4000) |
| `config.yaml` | LiteLLM settings; includes `models_opencode.yaml` |
| `models_opencode.yaml` | GENERATED model list w/ OpenCode pricing - don't edit |
| `sync_opencode_models.py` | regenerates it from `https://opencode.ai/inference/openai/v1/models` |
| `update_opencode_models.sh` | daily job: sync, restart on change, health check, rollback, git commit |
| `custom/opencode_decision.py` | custom provider: decision models (System One API) as chat models |
| `tests/` | offline unit tests: `docker compose exec -T litellm python3 -m unittest discover -s /app/tests -v` |
| `backup.sh` | nightly pg_dump + .env to `backups/` (14 days) |
| `litellm.service` | copy of the systemd unit that starts the stack at boot |
| `clients/opencode.json` | OpenCode CLI config pointing at this gateway |
| `.env` | secrets (not in git): master key, **salt key**, Postgres + OpenCode keys |

systemd: `litellm.service`, `litellm-backup.timer` (03:30 UTC), `litellm-opencode-sync.timer` (04:15 UTC).

## Decision models
`jev-1.14`, `jev-1.13`, `gpt-6-luna-decision`, `gemini-decision-1` - call via `/v1/chat/completions`:

```python
r = client.chat.completions.create(
    model="jev-1.14",
    messages=[{"role": "user", "content": "My payments failed for 3 days!"}],   # = state (text or image parts)
    extra_body={"questions": {"urgent": {"type": "noul", "instructions": "Is this urgent?"}}},
)
answers = json.loads(r.choices[0].message.content)   # {"urgent": {"type": "noul", "noul": 0.93}}
```
Question types: `noul` (yes/no probability), `choice` (`criteria` = {label: description}),
`score` (`criteria` = ordered list). Alternatively send `{"state": ..., "questions": ...}` as the message JSON.

## Gotchas
- Grok image: no `size`; use `aspect_ratio`/`resolution` (size is auto-dropped).
- Free OpenCode models are excluded (OpenCode serves them only to its own client).
- Upgrade LiteLLM: bump the tag in `docker-compose.yml`, `sudo systemctl start litellm-backup`, then `docker compose pull && docker compose up -d`.

## Tailnet access
- URL: **https://llm.tail0288b2.ts.net** (UI at `/ui`, API at `/v1`) via `tailscale serve` (HTTPS 443 -> 127.0.0.1:4000).
- Node: hostname `llm`, tag `tag:llm`, joined with `--accept-dns=false --accept-routes=false --ssh=false`.
- Policy: `autogroup:member` and `tag:exe` -> `tag:llm` tcp:443 only; no grants with `tag:llm` as src.
- Defense in depth: `llm-egress.nft` (systemd `llm-egress.service`) drops new connections out of `tailscale0` from host and containers.
- Backup admin path: https://trout-ocarina.exe.xyz:4000/ui (exe.dev login).
- Check egress is blocked: `timeout 3 bash -c '</dev/tcp/<device-ip>/22' || echo blocked`

## Dotfiles (chezmoi) sync
`sync_dotfiles.sh` runs right after the daily model sync (second `ExecStart` of `litellm-opencode-sync.service`):
fetch + reset to `origin/main` of `samchristensen/dotfiles` (chezmoi source `~/.local/share/chezmoi`),
regenerate `.chezmoidata/litellm.json`, ensure `dot_config/opencode/opencode.jsonc.tmpl` includes
`"litellm": {{ .litellm.provider | toPrettyJson }}`, validate the render for darwin + linux, commit only if changed,
push to `main` (retries from fresh origin on a push race), then `chezmoi apply` just `~/.config/opencode/opencode.jsonc`
here (the local `AGENTS.md` symlink to Shelley's guidance is left alone). Run manually: `./sync_dotfiles.sh`.
