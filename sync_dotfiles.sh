#!/bin/bash
# Keep the LiteLLM provider in the chezmoi dotfiles repo in sync with the gateway.
# Every run: fetch latest origin/main -> regenerate .chezmoidata/litellm.json from
# models_opencode.yaml + opencode_capabilities.json -> copy the litellm-media MCP server -> make sure the
# template includes the generated blocks -> validate -> commit (only if changed) -> push directly to
# main -> chezmoi apply the managed files locally (+ run_onchange scripts: MCP registration).
# On a push race (someone pushed in between), start over from the fresh copy (3 tries).
set -euo pipefail
CZ=/home/exedev/.local/bin/chezmoi
SRC=$($CZ source-path)
TMPL=dot_config/opencode/opencode.jsonc.tmpl
DATA=.chezmoidata/litellm.json
MCP_SRC=/home/exedev/litellm/clients/litellm-media-mcp
MCP_DST=dot_local/bin/executable_litellm-media-mcp
# files this script applies locally (a full apply would also touch unrelated files, e.g. the AGENTS.md symlink)
APPLY=(~/.config/opencode/opencode.jsonc ~/.local/bin/litellm-media-mcp ~/.config/litellm-media
       ~/.config/systemd)   # parent dirs as targets: chezmoi will not create a missing parent for a file target
log() { echo "[dotfiles-sync] $*"; }
cd "$SRC"

for attempt in 1 2 3; do
  git fetch -q origin main
  git checkout -q -B main origin/main      # always start from the freshest copy
  git clean -qfd -- .chezmoidata            # drop any leftovers from a failed run

  python3 /home/exedev/litellm/gen_opencode_client.py --chezmoi-data "$SRC/$DATA" >/dev/null
  mkdir -p "$(dirname "$MCP_DST")" && cp "$MCP_SRC" "$MCP_DST" && chmod 755 "$MCP_DST"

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
# Image/video providers (new "providers" format) and generate_image/generate_video defaults.
if ".litellm.providers" not in s:
    anchor = '"litellm": {{ .litellm.provider | toPrettyJson }}\n  },\n'
    if anchor not in s: sys.exit("template has no litellm provider block to anchor on; not editing it")
    s = s.replace(anchor, anchor + '''  // Image/video models for the generate_image / generate_video tools (same generator, same key).
  "providers": {{ .litellm.providers | toPrettyJson }},
  "experimental": {{ .litellm.experimental | toPrettyJson }},
''', 1)
    p.write_text(s); print("[dotfiles-sync] added litellm media providers include to template")
PY

  # Validate: the template must render to valid JSON(C) on both macOS and Linux.
  for os in darwin linux; do
    $CZ execute-template --override-data "{\"chezmoi\":{\"os\":\"$os\"}}" < "$TMPL" | python3 -c '
import json, re, sys
d = json.loads(re.sub(r"^\s*//.*$", "", sys.stdin.read(), flags=re.M))
assert d["provider"]["litellm"]["models"], "no models"
assert d["providers"]["litellm-media"]["models"], "no image models"
assert d["experimental"]["image_generate"]["model"], "no image default"' || { log "rendered config invalid for $os; not pushing"; exit 1; }
  done

  $CZ execute-template < dot_config/litellm-media/models.json.tmpl | python3 -c 'import json,sys; assert json.load(sys.stdin)["image"]' \
    || { log "rendered litellm-media models.json invalid; not pushing"; exit 1; }

  git add "$DATA" "$TMPL" "$MCP_DST" dot_config/litellm-media dot_config/systemd/user/litellm-media-mcp.service \
    run_onchange_after_register-litellm-media-mcp.sh.tmpl .chezmoiignore
  if git diff --cached --quiet; then log "dotfiles already up to date"; break; fi
  n=$(python3 -c "import json;print(len(json.load(open('$DATA'))['litellm']['provider']['models']))")
  git commit -qm "opencode: sync LiteLLM provider ($n models)"
  if git push -q origin HEAD:main; then log "pushed $(git rev-parse --short HEAD) to main ($n models)"; break; fi
  log "push rejected (attempt $attempt); retrying from fresh origin/main"
  [ "$attempt" = 3 ] && { log "giving up"; exit 1; }
done

$CZ apply --force "${APPLY[@]}" && log "applied opencode.jsonc + litellm-media MCP files locally"
$CZ apply --force --include=scripts && log "ran chezmoi scripts (litellm-media MCP registration runs when changed)"
