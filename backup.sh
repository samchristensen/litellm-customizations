#!/bin/bash
# Nightly Postgres dump + .env (salt key!) backup. Keeps 14 days.
set -euo pipefail
cd /home/exedev/litellm
source .env
ts=$(date +%F_%H%M)
docker compose exec -T db pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc > "backups/litellm_$ts.dump"
cp .env "backups/env_$ts"
chmod 600 backups/*
find backups -type f -mtime +14 -delete
echo "backup ok: litellm_$ts.dump ($(du -h backups/litellm_$ts.dump | cut -f1))"
