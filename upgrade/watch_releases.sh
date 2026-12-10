#!/bin/bash
# Daily (litellm-upgrade-watch.timer): look for a newer stable LiteLLM release; if there is one, run the static
# parity check against it, collect release notes + a diff of the LiteLLM source our customizations rely on,
# and open a Shelley conversation where the agent assesses the risk and asks the user before upgrading.
# Never upgrades by itself. Each tag is proposed once (upgrade/state/proposed). Force a re-run: --force.
set -uo pipefail
cd /home/exedev/litellm
REPO=ghcr.io/berriai/litellm
STATE=upgrade/state; mkdir -p "$STATE"
log() { echo "[upgrade-watch] $*"; }
FORCE=0; DRY=0
for a in "$@"; do case $a in --force) FORCE=1;; --dry-run) DRY=1; FORCE=1;; esac; done
# --dry-run: everything except opening the Shelley chat (prints the prompt). WATCH_PRETEND_CURRENT=vX.Y.Z to test.

CUR=${WATCH_PRETEND_CURRENT:-$(grep -oE "$REPO:[^ ]+" docker-compose.yml | head -1 | cut -d: -f2)}
# Newest non-prerelease semver tag vX.Y.Z (skips rc/nightly/dev and older patch lines).
NEW=$(curl -sf "https://api.github.com/repos/BerriAI/litellm/releases?per_page=40" | python3 -c '
import json, re, sys
tags = [r["tag_name"] for r in json.load(sys.stdin) if not r["prerelease"] and not r["draft"]]
v = [t for t in tags if re.fullmatch(r"v\d+\.\d+\.\d+", t)]
print(max(v, key=lambda t: tuple(map(int, t[1:].split(".")))) if v else "")') || { log "GitHub API failed"; exit 1; }
[ -n "$NEW" ] || { log "no stable release found"; exit 1; }
newer=$(python3 -c "import sys; a,b=(tuple(map(int,x[1:].split('.'))) for x in sys.argv[1:]); print(int(b>a))" "$CUR" "$NEW")
[ "$newer" = 1 ] || { log "up to date ($CUR; latest stable $NEW)"; exit 0; }
if [ "$FORCE" = 0 ] && grep -qx "$NEW" "$STATE/proposed" 2>/dev/null; then log "$NEW already proposed"; exit 0; fi

R="$STATE/$NEW"; mkdir -p "$R"
log "$CUR -> $NEW: running static parity check"
docker pull -q "$REPO:$CUR" >/dev/null 2>&1
docker pull -q "$REPO:$NEW" >/dev/null 2>&1
docker run --rm --entrypoint /app/.venv/bin/python3 -v "$PWD/custom:/app/custom:ro" -v "$PWD/tests:/app/tests:ro" \
  -v "$PWD/upgrade:/app/upgrade:ro" "$REPO:$NEW" /app/upgrade/parity_check.py 2>&1 | grep -v -i warning > "$R/parity.txt"
PARITY=${PIPESTATUS[0]}

# Release notes for every stable tag between CUR and NEW.
curl -sf "https://api.github.com/repos/BerriAI/litellm/releases?per_page=60" | python3 -c '
import json, re, sys
cur, new = (tuple(map(int, t[1:].split("."))) for t in sys.argv[1:3])
for r in json.load(sys.stdin):
    t = r["tag_name"]
    if r["prerelease"] or not re.fullmatch(r"v\d+\.\d+\.\d+", t): continue
    if cur < tuple(map(int, t[1:].split("."))) <= new:
        print("## %s (%s)\n%s\n" % (t, r["published_at"][:10], r["body"] or ""))' "$CUR" "$NEW" > "$R/release_notes.md"

# Diff of the LiteLLM modules CUSTOMIZATIONS.md "Relies on" (both images are local after the parity check).
FILES="litellm/integrations/custom_logger.py litellm/proxy/image_endpoints/endpoints.py
litellm/proxy/pass_through_endpoints/pass_through_endpoints.py litellm/proxy/pass_through_endpoints/upstream_usage_headers.py
litellm/proxy/auth/route_checks.py litellm/proxy/types_utils/utils.py"
extract() { mkdir -p "$2"; docker run --rm --entrypoint /bin/sh "$REPO:$1" -c '
  d=$(/app/.venv/bin/python3 -c "import litellm,os;print(os.path.dirname(os.path.dirname(litellm.__file__)))")
  cd "$d" && tar cf - '"$(echo $FILES)"' 2>/dev/null' | tar xf - -C "$2" 2>/dev/null; }
rm -rf "$R/src"; extract "$CUR" "$R/src/old"; extract "$NEW" "$R/src/new"
(cd "$R/src" && diff -ru old new) > "$R/relied_on.diff"; rm -rf "$R/src"
log "parity exit $PARITY; notes $(wc -l < "$R/release_notes.md") lines; relied-on diff $(wc -l < "$R/relied_on.diff") lines"

ABS=$PWD/$R
PROMPT="Automated LiteLLM upgrade check (from upgrade/watch_releases.sh, a daily timer on this host).

The gateway in /home/exedev/litellm runs LiteLLM $CUR; the newest stable release is $NEW.
Static parity check (upgrade/parity_check.py run inside the $NEW image): $([ $PARITY = 0 ] && echo PASSED || echo FAILED).

Your job:
1. Judge whether upgrading $CUR -> $NEW is likely to break anything we depend on. Read:
   - /home/exedev/litellm/CUSTOMIZATIONS.md (every deviation from stock LiteLLM, and what LiteLLM behaviour each relies on)
   - $ABS/parity.txt (parity check output)
   - $ABS/relied_on.diff (diff of exactly the LiteLLM source files our customizations rely on)
   - $ABS/release_notes.md (release notes; skim for breaking changes, DB migrations, pass-through, callbacks, image, audio, auth, security fixes)
   Do NOT change anything yet.
2. Reply to the user with a short assessment: recommendation (upgrade / wait / needs porting first), risk level,
   the specific reasons (cite customization ids like C2), and anything notable (security fixes, migrations).
   End by asking plainly: Upgrade the LiteLLM gateway from $CUR to $NEW now?
3. Only if the user says yes: run  cd /home/exedev/litellm && ./upgrade_litellm.sh $NEW
   It backs up the DB, switches, runs the live smoke test, rolls back on failure, commits and pushes. Report the result.
   If the parity check failed or you think a customization needs porting, propose the change instead and do not upgrade
   until the user approves it."

if [ "$DRY" = 1 ]; then log "dry run, would send:"; echo "$PROMPT"; exit 0; fi
log "opening Shelley conversation"
shelley client chat -from litellm-upgrade-watch -cwd /home/exedev/litellm -tag litellm-upgrade -p "$PROMPT" \
  > "$R/shelley.json" && echo "$NEW" >> "$STATE/proposed" && log "proposed $NEW in Shelley: $(head -c 300 "$R/shelley.json")"
