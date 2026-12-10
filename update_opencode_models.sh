#!/bin/bash
# Daily: regenerate the OpenCode model list; if anything changed (new/removed models
# or prices), restart LiteLLM, verify health, roll back on failure, commit to git.
set -uo pipefail
cd /home/exedev/litellm
NEW=$(mktemp) ; NEW_CAPS=$(mktemp) ; trap 'rm -f "$NEW" "$NEW_CAPS"' EXIT
log() { echo "[opencode-sync] $*"; }

if ! python3 sync_opencode_models.py "$NEW" "$NEW_CAPS"; then log "catalog fetch/generate failed; keeping current list"; exit 1; fi

models() { grep -o '"model_name": "[^"]*"' "$1" | cut -d'"' -f4 | sort; }
old_n=$(models models_opencode.yaml | wc -l); new_n=$(models "$NEW" | wc -l)
if (( new_n < old_n / 2 )); then log "new list has $new_n models vs $old_n; looks wrong, not applying"; exit 1; fi

# Non-chat catalog (opencode_capabilities.json): no restart needed, only regenerate the client configs.
if ! cmp -s "$NEW_CAPS" opencode_capabilities.json; then
  cp "$NEW_CAPS" opencode_capabilities.json && chmod 644 opencode_capabilities.json
  log "capabilities catalog changed: $(python3 -c 'import json;d=json.load(open("opencode_capabilities.json"));print(", ".join(f"{len(v)} {k}" for k,v in d.items()))')"
  if cmp -s <(tail -n +2 "$NEW") <(tail -n +2 models_opencode.yaml); then
    python3 gen_opencode_client.py >/dev/null || log "client config regen failed"
    git add opencode_capabilities.json clients/ && git commit -qm "opencode capabilities catalog update" && log "committed media catalog" && { git push -q origin HEAD:main 2>/dev/null && log "pushed to litellm-customizations" || log "WARNING: push failed (commit kept locally)"; }
    exit 0
  fi
fi

if cmp -s <(tail -n +2 "$NEW") <(tail -n +2 models_opencode.yaml); then log "no changes ($old_n models)"; exit 0; fi

added=$(comm -13 <(models models_opencode.yaml) <(models "$NEW") | paste -sd, -)
removed=$(comm -23 <(models models_opencode.yaml) <(models "$NEW") | paste -sd, -)
log "changes: added=[${added}] removed=[${removed}] (other diffs = price/limit updates)"

cp models_opencode.yaml models_opencode.yaml.prev
cp "$NEW" models_opencode.yaml
docker compose restart litellm >/dev/null 2>&1
for i in $(seq 1 60); do curl -sf localhost:4000/health/readiness >/dev/null && break; sleep 3; done
if ! curl -sf localhost:4000/health/readiness >/dev/null; then
  log "LiteLLM unhealthy after update; rolling back"
  mv models_opencode.yaml.prev models_opencode.yaml
  docker compose restart litellm >/dev/null 2>&1
  exit 1
fi
rm -f models_opencode.yaml.prev
python3 gen_opencode_client.py >/dev/null || log "client config regen failed"
git add models_opencode.yaml opencode_capabilities.json clients/ && git commit -qm "opencode models: +[${added}] -[${removed}]" && log "applied and committed ($new_n models)" && { git push -q origin HEAD:main 2>/dev/null && log "pushed to litellm-customizations" || log "WARNING: push failed (commit kept locally)"; }
