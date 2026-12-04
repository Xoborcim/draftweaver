#!/usr/bin/env bash
# Stop and remove the STAGING stack only. Touches nothing named outside "draftweaver-staging".
#   ./cleanup.sh            stop containers, keep volumes (data survives)
#   ./cleanup.sh --purge    also delete staging volumes, networks and the staging image (asks for confirmation)
set -euo pipefail
cd "$(dirname "$0")"
COMPOSE=(docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env --env-file staging.ids.env)
if [ "${1:-}" = "--purge" ]; then
  read -r -p "Delete ALL staging data (volumes draftweaver-staging-pgdata/workerdata) and the staging image? Type 'delete staging': " answer
  [ "$answer" = "delete staging" ] || { echo "Cancelled."; exit 1; }
  "${COMPOSE[@]}" --profile tools down --volumes --remove-orphans
  docker image rm "draftweaver-staging-server:$(sed -n "s/^STAGING_IMAGE_TAG=//p" staging.env)" 2>/dev/null || true
  echo "Staging removed. Secrets and reports in $(pwd) were left in place; delete the folder to remove them."
else
  "${COMPOSE[@]}" --profile tools down --remove-orphans
  echo "Staging stopped. Volumes kept; './cleanup.sh --purge' removes them."
fi
