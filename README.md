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
