#!/bin/bash
# Upgrade LiteLLM to a new image tag without losing our customizations (CUSTOMIZATIONS.md).
#
#   ./upgrade_litellm.sh v1.113.0 --check-only   pull + static parity check in the candidate image, change nothing
#   ./upgrade_litellm.sh v1.113.0                 ... then backup, switch, live smoke test, roll back on failure
#   ./upgrade_litellm.sh v1.113.0 --paid          same, smoke test also generates one image ($0.04)
#
# Steps: 1 pull  2 parity_check.py + unit tests inside the candidate image (internals we rely on still exist)
#        3 backup (Postgres dump + .env)  4 switch the tag in docker-compose.yml, restart, wait healthy
#        5 upgrade/smoke_test.py (every customization, live)  6 apply_access.py --check  7 git commit + push
# On failure after the switch: the old tag is restored and restarted. LiteLLM migrates the DB schema on
# start; if the old version won't start on the migrated schema, restore the dump printed in step 3:
#   docker compose exec -T db pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists < backups/<dump>
set -uo pipefail
cd /home/exedev/litellm
NEW=${1:?usage: $0 <new-tag> [--check-only] [--paid]}; shift
CHECK_ONLY=0; PAID=""
for a in "$@"; do case $a in --check-only) CHECK_ONLY=1;; --paid) PAID=--paid;; *) echo "unknown arg $a"; exit 2;; esac; done
REPO=ghcr.io/berriai/litellm
OLD=$(grep -oE "$REPO:[^ ]+" docker-compose.yml | head -1 | cut -d: -f2)
log() { echo "[upgrade] $*"; }
wait_healthy() { for i in $(seq 1 100); do curl -sf localhost:4000/health/readiness >/dev/null && return 0; sleep 3; done; return 1; }

log "current $OLD -> candidate $NEW"
[ "$OLD" = "$NEW" ] && { log "already on $NEW"; exit 0; }

log "1/7 pulling $REPO:$NEW"
docker pull -q "$REPO:$NEW" || { log "pull failed"; exit 1; }

log "2/7 static parity check inside $REPO:$NEW"
if ! docker run --rm --entrypoint /app/.venv/bin/python3 \
     -v "$PWD/custom:/app/custom:ro" -v "$PWD/tests:/app/tests:ro" -v "$PWD/upgrade:/app/upgrade:ro" \
     "$REPO:$NEW" /app/upgrade/parity_check.py; then
  log "parity check FAILED: port the failing customizations first (CUSTOMIZATIONS.md says what each one needs)"
  exit 1
fi
[ "$CHECK_ONLY" = 1 ] && { log "check-only: $NEW passes static parity; nothing changed"; exit 0; }

log "3/7 backup"
./backup.sh || { log "backup failed; not upgrading"; exit 1; }

log "4/7 switching to $NEW"
sed -i "s|$REPO:$OLD|$REPO:$NEW|" docker-compose.yml
docker compose up -d litellm >/dev/null 2>&1
rollback() {
  log "ROLLING BACK to $OLD: $1"
  sed -i "s|$REPO:$NEW|$REPO:$OLD|" docker-compose.yml
  docker compose up -d litellm >/dev/null 2>&1
  if wait_healthy; then log "rolled back; $OLD healthy"; else log "$OLD not healthy either: restore the backup dump (see header)"; fi
  exit 1
}
wait_healthy || rollback "$NEW did not become healthy"

log "5/7 live smoke test"
./upgrade/smoke_test.py $PAID || rollback "smoke test failed"

log "6/7 access grants"
./apply_access.py --check || log "WARNING: access grants differ from access.json (run ./apply_access.py)"

log "7/7 commit"
git add docker-compose.yml && git commit -qm "Upgrade LiteLLM $OLD -> $NEW (parity + smoke tests passed)" && log "done: $NEW live and committed" && { git push -q origin HEAD:main 2>/dev/null && log "pushed to litellm-customizations" || log "WARNING: push failed (commit kept locally)"; }
