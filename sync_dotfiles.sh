#!/bin/bash
# Keep the LiteLLM provider in the chezmoi dotfiles repo in sync with the gateway.
# Every run: fetch latest origin/main -> regenerate .chezmoidata/litellm.json from
# models_opencode.yaml -> make sure the template includes it -> validate -> commit
# (only if changed) -> push directly to main -> chezmoi apply opencode.jsonc locally.
# On a push race (someone pushed in between), start over from the fresh copy (3 tries).
set -euo pipefail
CZ=/home/exedev/.local/bin/chezmoi
SRC=$($CZ source-path)
TMPL=dot_config/opencode/opencode.jsonc.tmpl
DATA=.chezmoidata/litellm.json
log() { echo "[dotfiles-sync] $*"; }
cd "$SRC"

for attempt in 1 2 3; do
  git fetch -q origin main
  git checkout -q -B main origin/main      # always start from the freshest copy
  git clean -qfd -- .chezmoidata            # drop any leftovers from a failed run

  python3 /home/exedev/litellm/gen_opencode_client.py --chezmoi-data "$SRC/$DATA" >/dev/null

  # Make sure the template pulls in the generated provider (adds it if someone removed it).
  python3 - "$TMPL" <<'PY'
import sys, pathlib
p = pathlib.Path(sys.argv[1]); s = p.read_text()
if ".litellm.provider" not in s:
    marker = '"$schema": "https://opencode.ai/config.json",\n'
    if marker not in s: sys.exit("template has no $schema line to anchor on; not editing it")
    s = s.replace(marker, marker + '''  "provider": {
    // Generated daily from the LiteLLM gateway (trout-ocarina: ~/litellm/gen_opencode_client.py)
    // into .chezmoidata/litellm.json - edit that script, not the data file. Needs LITELLM_API_KEY.
    "litellm": {{ .litellm.provider | toPrettyJson }}
  },
''', 1)
    p.write_text(s); print("[dotfiles-sync] added litellm provider include to template")
PY

  # Validate: the template must render to valid JSON(C) on both macOS and Linux.
  for os in darwin linux; do
    $CZ execute-template --override-data "{\"chezmoi\":{\"os\":\"$os\"}}" < "$TMPL" | python3 -c '
import json, re, sys
d = json.loads(re.sub(r"^\s*//.*$", "", sys.stdin.read(), flags=re.M))
assert d["provider"]["litellm"]["models"], "no models"' || { log "rendered config invalid for $os; not pushing"; exit 1; }
  done

  git add "$DATA" "$TMPL"
  if git diff --cached --quiet; then log "dotfiles already up to date"; break; fi
  n=$(python3 -c "import json;print(len(json.load(open('$DATA'))['litellm']['provider']['models']))")
  git commit -qm "opencode: sync LiteLLM provider ($n models)"
  if git push -q origin HEAD:main; then log "pushed $(git rev-parse --short HEAD) to main ($n models)"; break; fi
  log "push rejected (attempt $attempt); retrying from fresh origin/main"
  [ "$attempt" = 3 ] && { log "giving up"; exit 1; }
done

$CZ apply --force ~/.config/opencode/opencode.jsonc && log "applied ~/.config/opencode/opencode.jsonc locally"
