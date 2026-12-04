#!/usr/bin/env bash
# Quick status of the staging stack. Read-only.
set -uo pipefail
cd "$(dirname "$0")"
COMPOSE=(docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env --env-file staging.ids.env)
PORT=$(grep -E '^STAGING_PORT=' staging.env | cut -d= -f2)
"${COMPOSE[@]}" ps --format 'table {{.Name}}\t{{.State}}\t{{.Status}}'
echo
printf 'health: '; curl -s "http://127.0.0.1:${PORT:-8773}/v1/health"; echo
printf 'ready:  '; curl -s "http://127.0.0.1:${PORT:-8773}/v1/ready"; echo
printf 'worker: '; "${COMPOSE[@]}" exec -T worker riftlab-server worker-check && echo "heartbeat fresh" || echo "heartbeat STALE"
printf 'admission: '; "${COMPOSE[@]}" exec -T worker riftlab-server resources
docker stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}' \
  draftweaver-staging-postgres draftweaver-staging-api draftweaver-staging-worker
