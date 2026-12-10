# Agent guide: LiteLLM gateway

This directory runs the user's central model gateway: stock LiteLLM (pinned image tag) + Postgres + `opencode-shim`
in Docker Compose, reached at https://llm.tail0288b2.ts.net (from this host: http://127.0.0.1:4000). Every client
uses a LiteLLM virtual key; the upstream is OpenCode Console. Repo: `samchristensen/litellm-customizations`.

Read first: `README.md` (layout, endpoints, ops) and **`CUSTOMIZATIONS.md`** (every deviation from stock LiteLLM, ids C1-C8).

## Rules
- **Never patch or fork LiteLLM.** Customize only via config, files mounted into the container, the shim, DB state
  declared in a file (`access.json`), or client config. Any new customization gets: a `CUSTOMIZATIONS.md` row,
  a `[CUSTOM]` marker, a check in `upgrade/parity_check.py` for the LiteLLM internals it relies on, and a live check in
  `upgrade/smoke_test.py`. Removing one: move its row to "Removed" and drop its checks.
- **New provider/capability**: follow "Adding a provider or capability" in `CUSTOMIZATIONS.md` (native `model_list`
  first; hook second; pass-through route + shim + `access.json` group last).
- **Generated files, don't hand-edit**: `models_opencode.yaml`, `opencode_capabilities.json`, `clients/opencode.json`.
  Change the generators (`sync_opencode_models.py`, `gen_opencode_client.py`) instead.
- **Upgrading LiteLLM**: only with the user's explicit yes, and only via `./upgrade_litellm.sh <tag>` (backup,
  parity, smoke test, rollback, commit, push). `--check-only` is always safe. The daily `litellm-upgrade-watch.timer`
  opens a Shelley chat (tag `litellm-upgrade`) asking about new releases; follow the instructions in that message.
- **Secrets**: `.env` holds the master key, the **salt key** (losing it makes stored credentials unreadable),
  Postgres and OpenCode keys. Never print, commit or send them. Load with `set -a; . ./.env; set +a`.
- **Keys and grants**: don't create, delete or change user keys without asking. Pass-through access is declared in
  `access.json`; apply with `./apply_access.py` (check with `--check`).
- Files mounted into containers must be world-readable (`chmod 644`, dirs `755`).
- After config changes: `docker compose restart litellm`, then `upgrade/smoke_test.py` (~$0.001; `--paid` adds one
  $0.04 image). Unit tests: `python3 -m unittest discover -s opencode_shim`;
  `docker compose exec -T litellm python3 -m unittest discover -s /app/tests`.
- Client changes (OpenCode providers, `clients/litellm-media-mcp`) reach the user's machines via `./sync_dotfiles.sh`
  (chezmoi repo `samchristensen/dotfiles`); keep the generator, sync script and chezmoi templates in step.
- Commit with clear messages; the automated scripts commit and push themselves.
