#!/usr/bin/env bash
# Draftweaver/RiftLab staging acceptance test. Synthetic data and fake credentials only; never contacts Riot.
# Usage (from this directory):  ./smoke-test.sh            full run (builds, starts, tests, measures; leaves stack up)
#                               ./smoke-test.sh --no-build skip the image build
# Exit code 0 only if every check passes. A Markdown report is written to reports/.
set -uo pipefail
cd "$(dirname "$0")"

PROJECT=draftweaver-staging
COMPOSE=(docker compose -p "$PROJECT" -f compose.staging.yml --env-file staging.env --env-file staging.ids.env)
IMAGE="draftweaver-staging-server:$(sed -n 's/^STAGING_IMAGE_TAG=//p' staging.env)"
RUN_UID=$(sed -n 's/^RIFTLAB_UID=//p' staging.ids.env 2>/dev/null); RUN_GID=$(sed -n 's/^RIFTLAB_GID=//p' staging.ids.env 2>/dev/null)
PORT=$(grep -E '^STAGING_PORT=' staging.env | cut -d= -f2); PORT=${PORT:-8773}
BACKUP_HOST=$(sed -n 's/^STAGING_BACKUP_DIR=//p' staging.env); BACKUP_HOST=${BACKUP_HOST:-./staging-backups}
BASE="http://127.0.0.1:${PORT}"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
REPORT="reports/smoke-${STAMP}.md"
PASSED=0; FAILED=0; FAILURES=()
./ensure-staging-dirs.sh || { echo "cannot create reports/; run as the deployment user" >&2; exit 1; }

log()  { printf '%s\n' "$*" | tee -a "$REPORT"; }
pass() { PASSED=$((PASSED + 1)); log "PASS  $1"; }
fail() { FAILED=$((FAILED + 1)); FAILURES+=("$1"); log "FAIL  $1${2:+ — $2}"; }
check() { local name=$1; shift; if "$@" >/dev/null 2>&1; then pass "$name"; else fail "$name"; fi; }
cli()  { "${COMPOSE[@]}" exec -T worker riftlab-server "$@"; }
sql()  { "${COMPOSE[@]}" exec -T postgres psql -U riftlab_staging -d riftlab_staging -tAc "$1"; }
json() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)"; }
wait_ready() {
  local deadline=$((SECONDS + ${1:-180}))
  while (( SECONDS < deadline )); do
    [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/v1/ready")" = 200 ] && return 0
    sleep 2
  done
  return 1
}
job_state() { cli jobs show "$1" | json 'd["state"]'; }

: > "$REPORT"
log "# Staging smoke test ${STAMP}"
log ""
log '```'
log "host:     $(uname -srm)"
log "os:       $(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME")"
log "cpu:      $(grep -m1 'model name' /proc/cpuinfo | cut -d: -f2 | xargs) ($(nproc) threads)"
log "memory:   $(free -m | awk '/Mem:/ {print $2" MiB total, "$7" MiB available"}')"
log "disk:     $(df -h . | awk 'NR==2 {print $4" free on "$6}')"
log "docker:   $(docker version --format '{{.Server.Version}} ({{.Server.Os}}/{{.Server.Arch}})')"
log "compose:  $(docker compose version --short)"
log "load:     $(cut -d' ' -f1-3 /proc/loadavg)"
log '```'
log ""

for required in curl python3; do
  command -v "$required" >/dev/null || { echo "Missing required command: $required"; exit 2; }
done
[ -f staging-secrets/riot_api_key ] && [ -f staging.ids.env ] || { echo "Run ./init-staging-secrets.sh first."; exit 2; }
grep -q '^STAGING-FAKE-' staging-secrets/riot_api_key || { echo "Refusing: staging riot_api_key is not the fake staging key (run as the deployment user ${RUN_UID})."; exit 2; }

log "## Preflight (host)"
if ./preflight.sh --host-only >>"reports/preflight-${STAMP}.log" 2>&1; then
  pass "host preflight: identity ${RUN_UID}:${RUN_GID}, secret ownership and modes, directories"
else
  fail "host preflight" "see reports/preflight-${STAMP}.log"; cat "reports/preflight-${STAMP}.log"; log "Aborting before build."; exit 1
fi

log ""; log "## Build and startup"
if [ "${1:-}" != "--no-build" ]; then
  start=$SECONDS
  if "${COMPOSE[@]}" build --pull migrate >>"reports/build-${STAMP}.log" 2>&1; then  # one service: all share the image (parallel builds race)
    pass "clean image build ($((SECONDS - start)) s)"
  else
    fail "clean image build" "see reports/build-${STAMP}.log"; log "Aborting: no image."; exit 1
  fi
fi
log "image:    $(docker image inspect "$IMAGE" --format '{{.Architecture}} {{.Os}} {{.Size}} {{.Config.User}}' | awk '{printf "%s/%s %.0f MB, user %s", $2, $1, $3/1048576, $4}')"
if ./preflight.sh >>"reports/preflight-${STAMP}.log" 2>&1; then
  pass "container preflight: image user, volume ownership, migrate/api/worker/tools secret access under their real identity"
else
  fail "container preflight" "see reports/preflight-${STAMP}.log"; tail -20 "reports/preflight-${STAMP}.log"; log "Aborting before startup."; exit 1
fi
start=$SECONDS
"${COMPOSE[@]}" up -d >>"reports/up-${STAMP}.log" 2>&1 || fail "compose up" "see reports/up-${STAMP}.log"
if wait_ready 240; then pass "stack ready after $((SECONDS - start)) s (cold start)"; else fail "stack ready" "API /v1/ready never returned 200"; fi

log ""; log "## Database and API"
check "postgres accepts connections" "${COMPOSE[@]}" exec -T postgres pg_isready -U riftlab_staging -d riftlab_staging
[ "$(docker inspect -f '{{.State.ExitCode}}' draftweaver-staging-migrate 2>/dev/null)" = 0 ] && pass "migrate container exited 0" || fail "migrate container exited 0"
[ "$(sql 'SELECT version_num FROM server_alembic_version' | tr -d '[:space:]')" = s0004_sync ] && pass "schema at s0004_sync" || fail "schema at s0004_sync"
[ "$(curl -s "$BASE/v1/health" | json 'd["status"]')" = ok ] && pass "GET /v1/health" || fail "GET /v1/health"
ready=$(curl -s "$BASE/v1/ready")
[ "$(echo "$ready" | json 'd["checks"]')" = "{'database': 'ok', 'migrations': 'ok', 'worker': 'ok'}" ] && pass "GET /v1/ready (database, migrations, worker)" || fail "GET /v1/ready" "$ready"
check "worker heartbeat fresh" cli worker-check

log ""; log "## Runtime identity"
ids_ok=1
for service in api worker; do
  actual="$("${COMPOSE[@]}" exec -T "$service" id -u):$("${COMPOSE[@]}" exec -T "$service" id -g)"
  [ "$actual" = "${RUN_UID}:${RUN_GID}" ] || { ids_ok=0; log "      $service runs as $actual"; }
done
[ "$(docker inspect -f '{{.Config.User}}' draftweaver-staging-migrate)" = "${RUN_UID}:${RUN_GID}" ] || ids_ok=0
[ "$ids_ok" = 1 ] && pass "migrate, api and worker run as non-root ${RUN_UID}:${RUN_GID}" || fail "app containers run as ${RUN_UID}:${RUN_GID}"
pg_uids=$(docker top draftweaver-staging-postgres -o pid,uid 2>/dev/null | awk 'NR > 1 {print $2}' | sort -u | xargs)
[ -n "$pg_uids" ] && [[ " $pg_uids " != *" 0 "* ]] && pass "PostgreSQL processes run as non-root (UID ${pg_uids})" || fail "PostgreSQL runs as non-root" "UIDs: ${pg_uids}"
"${COMPOSE[@]}" exec -T worker sh -c 'touch /data/.probe && rm /data/.probe' && pass "worker data volume writable by ${RUN_UID}" || fail "worker data volume writable"
"${COMPOSE[@]}" exec -T worker sh -c 'touch /backups/.probe && rm /backups/.probe' && pass "worker /backups bind mount writable by ${RUN_UID}" || fail "worker /backups writable" "chown ${RUN_UID}:${RUN_GID} staging-backups"
work=$("${COMPOSE[@]}" run --rm --no-deps -T tools "stat -c '%u:%g %a' /work && touch /work/.probe && rm /work/.probe && echo writable" 2>/dev/null | xargs)
[ "$work" = "${RUN_UID}:${RUN_GID} 750 writable" ] && pass "tools /work tmpfs owned by ${RUN_UID}:${RUN_GID}, mode 750, writable" || fail "tools /work tmpfs ownership" "found: ${work:-no output}"
secrets_mode=$(stat -c '%a' staging-secrets/postgres_password staging-secrets/token_pepper staging-secrets/riot_api_key | sort -u | xargs)
[ "$secrets_mode" = 600 ] && pass "secret files still mode 600 on the host" || fail "secret files mode 600" "modes: $secrets_mode"

log ""; log "## Jobs"
ping=$(cli ping-worker --timeout 30)
[ "$(echo "$ping" | json 'd["round_trip_ok"]')" = True ] && pass "job scheduling and claiming (ping round trip)" || fail "job scheduling and claiming" "$ping"
urgent=$(cli jobs enqueue ping --priority 1 | json 'd["id"]')
cli jobs wait "$urgent" --state done --timeout 30 >/dev/null && pass "priority job completed" || fail "priority job completed"
flaky=$(cli jobs enqueue fail_test --payload '{"succeed_on_attempt": 3}' | json 'd["id"]')
if cli jobs wait "$flaky" --state done --timeout 60 >/dev/null && [ "$(cli jobs show "$flaky" | json 'd["attempts"]')" = 3 ]; then
  pass "retry with backoff (succeeded on attempt 3)"; else fail "retry with backoff" "$(cli jobs show "$flaky")"; fi
slow=$(cli jobs enqueue slow_test --priority 2 --payload '{"steps": 120}' | json 'd["id"]')
cli jobs wait "$slow" --state running --timeout 30 >/dev/null
queued=$(cli jobs enqueue slow_test --priority 2 --payload '{"steps": 5}' | json 'd["id"]')
sleep 2
cli jobs cancel "$queued" >/dev/null
[ "$(job_state "$queued")" = cancelled ] && pass "cancel a queued job" || fail "cancel a queued job" "$(job_state "$queued")"
cli jobs cancel "$slow" >/dev/null
cli jobs wait "$slow" --state cancelled --timeout 20 >/dev/null && pass "cancel a running job" || fail "cancel a running job" "$(job_state "$slow")"

log ""; log "## Security"
logjob=$(cli jobs enqueue log_test --priority 1 | json 'd["id"]')
cli jobs wait "$logjob" --state done --timeout 30 >/dev/null
sleep 1
logs=$("${COMPOSE[@]}" logs --no-color worker api migrate 2>&1)
fake_key=$(cat staging-secrets/riot_api_key); db_pw=$(cat staging-secrets/postgres_password)
if echo "$logs" | grep -q 'log_test' && ! echo "$logs" | grep -qE 'RGAPI-11111111|stagingtokenvalue123|should-not-appear|QQQQQQQQQQQQQQQQQQQQ' \
   && ! echo "$logs" | grep -qF "$fake_key" && ! echo "$logs" | grep -qF "$db_pw"; then
  pass "logs sanitized (synthetic secrets, key and DB password absent)"; else fail "logs sanitized"; fi
"${COMPOSE[@]}" exec -T api test ! -e /run/secrets/riot_api_key && pass "API container has no Riot key" || fail "API container has no Riot key"
"${COMPOSE[@]}" exec -T worker test -s /run/secrets/riot_api_key && pass "worker has its (fake) key file" || fail "worker has its key file"
envs=$(for c in draftweaver-staging-api draftweaver-staging-worker draftweaver-staging-postgres; do docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$c"; done)
if ! echo "$envs" | grep -qF "$fake_key" && ! echo "$envs" | grep -qF "$db_pw"; then pass "no secret values in container environments"; else fail "no secret values in container environments"; fi
[ -z "$(docker port draftweaver-staging-postgres 2>/dev/null)" ] && pass "PostgreSQL has no published port" || fail "PostgreSQL has no published port"
[ -z "$(docker port draftweaver-staging-worker 2>/dev/null)" ] && pass "worker has no published port" || fail "worker has no published port"
[ "$(docker port draftweaver-staging-api 8443/tcp)" = "127.0.0.1:${PORT}" ] && pass "API published on 127.0.0.1:${PORT} only" || fail "API published on loopback only" "$(docker port draftweaver-staging-api)"
[ "$(docker network inspect draftweaver-staging-backend -f '{{.Internal}}')" = true ] && pass "backend network is internal" || fail "backend network is internal"
egress=$(cli egress-check)
[ "$(echo "$egress" | json 'd["egress_blocked"]')" = True ] && pass "worker cannot reach the internet or Riot" || fail "worker egress blocked" "$egress"
for path in /v1/matches /v1/players /v1/riot/lol/match/v5/matches/NA1_1 /lol/match/v5/matches/NA1_1 /docs /openapi.json /v1/admin; do  # M3 routes need a session (401); these do not exist
  code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE$path")
  [ "$code" = 404 ] || { fail "no private or proxy endpoint at $path" "HTTP $code"; continue; }
done
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'content-type: application/json' -d '{"url":"https://americas.api.riotgames.com/"}' "$BASE/v1/proxy")
[ "$code" = 404 ] && pass "no unauthenticated private-data or generic Riot proxy endpoints" || fail "no proxy endpoint" "HTTP $code"

log ""; log "## Recovery and persistence"
before=$(sql 'SELECT count(*) FROM job_queue' | tr -d '[:space:]')
"${COMPOSE[@]}" restart worker >/dev/null 2>&1
sleep 8
cli worker-check >/dev/null && pass "worker recovers after container restart" || fail "worker recovers after restart"
"${COMPOSE[@]}" restart postgres >/dev/null 2>&1
if wait_ready 120; then pass "stack recovers after PostgreSQL restart"; else fail "stack recovers after PostgreSQL restart"; fi
start=$SECONDS
"${COMPOSE[@]}" stop -t 30 worker >/dev/null 2>&1
stopped=$((SECONDS - start))
code=$(docker inspect -f '{{.State.ExitCode}}' draftweaver-staging-worker)
state=$(sql "SELECT state FROM worker_heartbeat ORDER BY beat_at DESC LIMIT 1" | tr -d '[:space:]')
[ "$code" = 0 ] && [ "$state" = stopped ] && pass "graceful worker shutdown (${stopped} s, exit 0, heartbeat 'stopped')" || fail "graceful worker shutdown" "exit $code, state $state"
"${COMPOSE[@]}" down >/dev/null 2>&1
start=$SECONDS
"${COMPOSE[@]}" up -d >/dev/null 2>&1
if wait_ready 180; then pass "warm restart of the whole stack ($((SECONDS - start)) s)"; else fail "warm restart"; fi
after=$(sql 'SELECT count(*) FROM job_queue' | tr -d '[:space:]')
[ "$before" = "$after" ] && [ "$before" -gt 0 ] && pass "database persisted across restarts ($after jobs)" || fail "database persisted" "$before before, $after after"

log ""; log "## Synthetic archive import (dry run)"
start=$SECONDS
import=$("${COMPOSE[@]}" run --rm -T tools "riftlab-server fixture /work/synthetic.sqlite3 --matches 300 >/dev/null 2>&1 && riftlab-server import-dry-run /work/synthetic.sqlite3 --workdir /work/import --riot-id 'Staging Owner#TEST' --fixture --report /work/report.json >/dev/null 2>&1; cat /work/report.json" 2>/dev/null)
status=$(echo "$import" | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['status'], d['stages']['verify']['counts']['matches']['target'], d['stages']['verify']['raw_checksum_failures'])" 2>/dev/null)
[ "${status%% *}" = verified ] && pass "300-match synthetic import verified ($((SECONDS - start)) s; matches, raw-checksum failures: ${status#* })" || fail "synthetic import" "$status"

log ""; log "## M2: central archive, analytics, privacy and backups (synthetic)"
OWNER='Staging Owner#TEST'
# The worker import uses the same deterministic 300-match fixture as the dry run above, so it merges idempotently
# into the staging database. Social data (Duo Lab, Team Lab) is covered by m2-acceptance in a temporary database.
fixture="smoke-${STAMP}.sqlite3"
"${COMPOSE[@]}" run --rm -T -v "$PWD/staging-imports:/imports-rw" tools \
  "riftlab-server fixture /imports-rw/${fixture} --matches 300" >/dev/null 2>&1 \
  || fail "synthetic archive for the worker import generated"
start=$SECONDS
job=$(cli jobs enqueue archive_import --priority 6 --payload "{\"source\": \"${fixture}\", \"riot_id\": \"${OWNER}\"}" | json 'd["id"]')
if cli jobs wait "$job" --state done --state failed --timeout 900 >/dev/null && [ "$(cli jobs show "$job" | json 'd["result"]["status"]')" = verified ]; then
  pass "worker archive_import job verified ($((SECONDS - start)) s)"; else fail "worker archive_import job" "$(cli jobs show "$job" | head -c 600)"; fi
escape=$(cli jobs enqueue archive_import --priority 1 --payload '{"source": "../staging-secrets/postgres_password"}' | json 'd["id"]')
cli jobs wait "$escape" --state failed --timeout 30 >/dev/null && pass "import job refuses paths outside /imports" || fail "import job refuses paths outside /imports"
start=$SECONDS
job=$(cli jobs enqueue derive_analytics --priority 6 --payload "{\"riot_id\": \"${OWNER}\"}" | json 'd["id"]')
cli jobs wait "$job" --state done --timeout 900 >/dev/null && [ "$(cli jobs show "$job" | json 'd["result"]["pending"]')" = 0 ] \
  && pass "worker derive_analytics job ($((SECONDS - start)) s, $(cli jobs show "$job" | json 'd["result"]["built"]') matches derived)" || fail "worker derive_analytics job" "$(cli jobs show "$job" | head -c 400)"
start=$SECONDS
job=$(cli jobs enqueue analytics_warm --priority 7 --payload "{\"riot_id\": \"${OWNER}\"}" | json 'd["id"]')
cli jobs wait "$job" --state done --timeout 900 >/dev/null && pass "worker analytics_warm job ($((SECONDS - start)) s)" || fail "worker analytics_warm job" "$(cli jobs show "$job" | head -c 400)"
rm -f "staging-imports/${fixture}" 2>/dev/null || "${COMPOSE[@]}" run --rm -T -v "$PWD/staging-imports:/imports-rw" tools "rm -f /imports-rw/${fixture}" >/dev/null 2>&1

# Worker backup job. The homelab only ever holds the operator's staging PUBLIC key (staging-config/
# backup-public-key.asc, made and kept off-server with its private half); no key pair is generated here. Without it,
# the job must be rejected at once (no retries) and leave nothing in the backup directory.
if [ -s staging-config/backup-public-key.asc ]; then
  start=$SECONDS
  job=$(cli jobs enqueue backup --priority 8 | json 'd["id"]')
  if cli jobs wait "$job" --state done --timeout 900 >/dev/null; then
    point=$(cli jobs show "$job" | json 'd["result"]["recovery_point"]')
    verified=$(cli backup verify "$point" | json 'd["ok"]')
    [ "$verified" = True ] && [ -f "${BACKUP_HOST}/${point}/COMPLETE" ]       && pass "worker backup job: encrypted recovery point ${point} ($((SECONDS - start)) s, ciphertext verified)"       || fail "worker backup job" "verify: $verified"
  else fail "worker backup job" "$(cli jobs show "$job" | head -c 600)"; fi
else
  fail "worker backup job" "staging-config/backup-public-key.asc missing: install the operator's staging public key"
fi
partials=$(find "$BACKUP_HOST" -maxdepth 1 -name '.partial-*' 2>/dev/null | head -3)
[ -z "$partials" ] && pass "no partial recovery points left in backup storage" || fail "partial recovery points" "$partials"
plain=$(find "$BACKUP_HOST" -type f ! -name '*.gpg' ! -name manifest.json ! -name SHA256SUMS ! -name COMPLETE ! -name PROTECTED 2>/dev/null | head -5)
[ -z "$plain" ] && pass "backup storage holds only ciphertext, manifests, checksums and markers (COMPLETE, PROTECTED)" || fail "backup storage contents" "$plain"
if ! grep -rqsF "$db_pw" "$BACKUP_HOST" && ! grep -rqsF "$fake_key" "$BACKUP_HOST"; then
  pass "no credentials in backup storage"; else fail "no credentials in backup storage"; fi

start=$SECONDS
"${COMPOSE[@]}" run --rm -T tools "riftlab-server m2-acceptance --workdir /work/m2 --matches ${M2_ACCEPTANCE_MATCHES:-120} --report /work/m2.json >/dev/null 2>&1; cat /work/m2.json" \
  > "reports/m2-acceptance-${STAMP}.json" 2>/dev/null
m2_total=$(python3 -c "import json,sys; print(len(json.load(open(sys.argv[1]))['checks']))" "reports/m2-acceptance-${STAMP}.json" 2>/dev/null)
if [ -n "$m2_total" ]; then
  while IFS=$'\t' read -r ok name detail; do
    [ "$ok" = True ] && pass "m2: ${name}${detail:+ (${detail})}" || fail "m2: ${name}" "$detail"
  done < <(python3 -c "
import json, sys
for c in json.load(open(sys.argv[1]))['checks']:
    print(c['ok'], c['name'], c['detail'].replace('\t', ' '), sep='\t')" "reports/m2-acceptance-${STAMP}.json")
  log "m2 timings: $(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['timings'])" "reports/m2-acceptance-${STAMP}.json") (total $((SECONDS - start)) s)"
else
  fail "m2 acceptance run" "see reports/m2-acceptance-${STAMP}.json"
fi

log ""; log "## M3: authentication, authorization and friend groups (synthetic identities)"
start=$SECONDS
"${COMPOSE[@]}" run --rm -T tools "riftlab-server m3-check --base-url http://api:8443 --users ${M3_CONCURRENT_USERS:-6} --report /work/m3.json >/dev/null 2>&1; cat /work/m3.json" \
  > "reports/m3-check-${STAMP}.json" 2>/dev/null
m3_total=$(python3 -c "import json,sys; print(len(json.load(open(sys.argv[1]))['checks']))" "reports/m3-check-${STAMP}.json" 2>/dev/null)
if [ -n "$m3_total" ]; then
  while IFS=$'\t' read -r ok name detail; do
    [ "$ok" = True ] && pass "m3: ${name}" || fail "m3: ${name}" "$detail"
  done < <(python3 -c "
import json, sys
for c in json.load(open(sys.argv[1]))['checks']:
    print(c['ok'], c['check'], c['detail'].replace('\t', ' '), sep='\t')" "reports/m3-check-${STAMP}.json")
  log "m3 performance: $(python3 -c "import json,sys; print(json.dumps(json.load(open(sys.argv[1]))['performance']))" "reports/m3-check-${STAMP}.json") (total $((SECONDS - start)) s)"
  log "m3 analytics first-request seconds: $(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['analytics_seconds'])" "reports/m3-check-${STAMP}.json")"
else
  fail "m3 check run" "see reports/m3-check-${STAMP}.json"
fi
log ""; log "## M4: connected desktop API (synthetic identities)"
start=$SECONDS
"${COMPOSE[@]}" run --rm -T tools "riftlab-server m4-check --base-url http://api:8443 --report /work/m4.json >/dev/null 2>&1; cat /work/m4.json"   > "reports/m4-check-${STAMP}.json" 2>/dev/null
m4_total=$(python3 -c "import json,sys; print(len(json.load(open(sys.argv[1]))['checks']))" "reports/m4-check-${STAMP}.json" 2>/dev/null)
if [ -n "$m4_total" ]; then
  while IFS=$'	' read -r ok name detail; do
    [ "$ok" = True ] && pass "m4: ${name}" || fail "m4: ${name}" "$detail"
  done < <(python3 -c "
import json, sys
for c in json.load(open(sys.argv[1]))['checks']:
    print(c['ok'], c['check'], c['detail'].replace('	', ' '), sep='	')" "reports/m4-check-${STAMP}.json")
  log "m4 view seconds: $(python3 -c "import json,sys; v=json.load(open(sys.argv[1]))['view_seconds']; print(json.dumps({'first': v['first_summary'], 'cached': v['cached_summary']}))" "reports/m4-check-${STAMP}.json") (total $((SECONDS - start)) s)"
else
  fail "m4 check run" "see reports/m4-check-${STAMP}.json"
fi
log ""; log "## M5: automatic match synchronization (worker + internal mock Riot, synthetic accounts)"
start=$SECONDS
check "mock-riot service healthy" sh -c "[ \"\$(docker inspect -f '{{.State.Health.Status}}' draftweaver-staging-mock-riot)\" = healthy ]"
check "mock-riot publishes no port" sh -c "[ -z \"\$(docker port draftweaver-staging-mock-riot)\" ]"
[ "$(cli sync status | json 'd["mode"]')" = mock ] && pass "collection mode is mock (live not activated)" || fail "collection mode is mock"
"${COMPOSE[@]}" run --rm -T tools "riftlab-server m5-check --base-url http://api:8443 --mock-url http://mock-riot:8099 --report /work/m5.json >/dev/null 2>&1; cat /work/m5.json"   > "reports/m5-check-${STAMP}.json" 2>/dev/null
m5_total=$(python3 -c "import json,sys; print(len(json.load(open(sys.argv[1]))['checks']))" "reports/m5-check-${STAMP}.json" 2>/dev/null)
if [ -n "$m5_total" ]; then
  while IFS=$'	' read -r ok name detail; do
    [ "$ok" = True ] && pass "m5: ${name}" || fail "m5: ${name}" "$detail"
  done < <(python3 -c "
import json, sys
for c in json.load(open(sys.argv[1]))['checks']:
    print(c['ok'], c['check'], c['detail'].replace('	', ' '), sep='	')" "reports/m5-check-${STAMP}.json")
  log "m5 timings: $(python3 -c "import json,sys; print(json.dumps(json.load(open(sys.argv[1]))['timings'])[:600])" "reports/m5-check-${STAMP}.json") (total $((SECONDS - start)) s)"
else
  fail "m5 check run" "see reports/m5-check-${STAMP}.json"
fi
api_logs=$("${COMPOSE[@]}" logs --no-color api 2>&1)
if ! echo "$api_logs" | grep -qE 'rl[ari]_[A-Za-z0-9_-]{16}|Bearer rl[ari]_|"password"'; then
  pass "API logs contain no tokens, invitation codes or password fields"; else fail "API logs contain no tokens"; fi
[ "$(echo "$api_logs" | grep -c '"level": "ERROR"')" = 0 ] && pass "no error-level API log lines during M3 checks" || fail "API error log lines" "$(echo "$api_logs" | grep '"level": "ERROR"' | tail -3)"
"${COMPOSE[@]}" exec -T api test -s /run/secrets/token_pepper && pass "API holds the token pepper" || fail "API holds the token pepper"
"${COMPOSE[@]}" exec -T worker test ! -e /run/secrets/token_pepper && pass "worker has no token pepper" || fail "worker has no token pepper"
pepper=$(cat staging-secrets/token_pepper)
if [ -s staging-config/backup-public-key.asc ]; then
  job=$(cli jobs enqueue backup --priority 8 | json 'd["id"]')
  if cli jobs wait "$job" --state done --timeout 900 >/dev/null; then
    point=$(cli jobs show "$job" | json 'd["result"]["recovery_point"]')
    users=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['counts'].get('auth_users', 0))" "${BACKUP_HOST}/${point}/manifest.json" 2>/dev/null)
    [ "$(cli backup verify "$point" | json 'd["ok"]')" = True ] && [ "${users:-0}" -gt 0 ] \
      && pass "encrypted recovery point with auth state: ${point} (${users} users counted in manifest)" || fail "recovery point with auth state" "users: ${users}"
    ! grep -rqsF "$pepper" "$BACKUP_HOST" && pass "token pepper absent from backup storage" || fail "token pepper absent from backup storage"
  else fail "recovery point with auth state" "$(cli jobs show "$job" | head -c 400)"; fi
else
  fail "recovery point with auth state" "staging-config/backup-public-key.asc missing"
fi
log "api after M3 checks: $(docker stats --no-stream --format '{{.CPUPerc}} {{.MemUsage}}' draftweaver-staging-api)"

log ""; log "## Resource measurements"
log '```'
log "idle (60 s after start, 6 samples 10 s apart):"
for i in 1 2 3 4 5 6; do
  docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' draftweaver-staging-postgres draftweaver-staging-api draftweaver-staging-worker >>"reports/stats-idle-${STAMP}.txt"
  sleep 10
done
python3 - "reports/stats-idle-${STAMP}.txt" <<'PY' | tee -a "$REPORT"
import collections, re, sys
cpu, mem = collections.defaultdict(list), collections.defaultdict(list)
units = {"B": 1 / 1048576, "KiB": 1 / 1024, "MiB": 1, "GiB": 1024}
for line in open(sys.argv[1]):
    name, c, used, *_ = line.split()
    cpu[name].append(float(c.rstrip("%")))
    value, unit = re.match(r"([\d.]+)(\w+)", used).groups()
    mem[name].append(float(value) * units[unit])
for name in sorted(cpu):
    print(f"  {name:32s} cpu avg {sum(cpu[name])/len(cpu[name]):5.2f}%  max {max(cpu[name]):5.2f}%   mem avg {sum(mem[name])/len(mem[name]):6.1f} MiB  max {max(mem[name]):6.1f} MiB")
PY
log "load test: 400 queued jobs (ping, priority 5) drained by one runner:"
start=$SECONDS
sql "INSERT INTO job_queue (kind, priority, state, payload, attempts, max_attempts, cancel_requested, created_at, updated_at)
     SELECT 'ping', 5, 'queued', '{}', 0, 3, false, now(), now() FROM generate_series(1, 400)" >/dev/null
peak=0
while [ "$(sql "SELECT count(*) FROM job_queue WHERE state='queued' AND kind='ping'" | tr -d '[:space:]')" != 0 ] && (( SECONDS - start < 600 )); do
  m=$(docker stats --no-stream --format '{{.MemUsage}}' draftweaver-staging-worker | awk '{print $1}')
  log "    worker memory ${m}"
  sleep 5
done
log "  drained in $((SECONDS - start)) s"
log "disk:"
docker system df -v 2>/dev/null | grep -E 'draftweaver-staging' | sed 's/^/  /' | tee -a "$REPORT" >/dev/null
log "  image $(docker image inspect "$IMAGE" --format '{{.Size}}' | awk '{printf "%.0f MB", $1/1048576}'), postgres:16 $(docker image inspect postgres:16 --format '{{.Size}}' | awk '{printf "%.0f MB", $1/1048576}')"
log "host after tests: load $(cut -d' ' -f1-3 /proc/loadavg); $(free -m | awk '/Mem:/ {print $7" MiB available"}')"
log '```'

log ""; log "## Result"
log "passed: ${PASSED}   failed: ${FAILED}"
if (( FAILED )); then
  for item in "${FAILURES[@]}"; do log "  - ${item}"; done
  log "STAGING ACCEPTANCE: FAILED"; echo "Report: $REPORT"; exit 1
fi
log "STAGING ACCEPTANCE: PASSED"
echo "Report: $REPORT"
