#!/usr/bin/env bash
# Staging preflight. Run before starting or after changing secrets. Read-only except temporary check containers.
#   ./preflight.sh              host checks + in-container checks (needs the staging image; smoke-test builds it)
#   ./preflight.sh --host-only  host checks only
# Never prints secret values. Exit code 0 only if every check passes. Creates reports/ (mode 700) if missing.
set -uo pipefail
cd "$(dirname "$0")"
COMPOSE=(docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env --env-file staging.ids.env)
OK=0; BAD=0
ok()  { OK=$((OK + 1)); echo "ok    $1"; }
bad() { BAD=$((BAD + 1)); echo "FAIL  $1"; [ -n "${2:-}" ] && echo "      fix: $2"; }

echo "== host"
command -v docker >/dev/null && docker compose version >/dev/null 2>&1 && ok "docker $(docker version --format '{{.Server.Version}}'), compose $(docker compose version --short)" \
  || bad "docker and docker compose available"
if [ ! -f staging.ids.env ]; then
  bad "staging.ids.env present" "run ./init-staging-secrets.sh as the deployment user"
  echo "preflight: ${OK} ok, ${BAD} failed"; exit 1
fi
uid=$(sed -n 's/^RIFTLAB_UID=//p' staging.ids.env); gid=$(sed -n 's/^RIFTLAB_GID=//p' staging.ids.env)
if [[ "$uid" =~ ^[0-9]+$ && "$gid" =~ ^[0-9]+$ && "$uid" -gt 0 && "$gid" -gt 0 ]]; then
  ok "deployment identity ${uid}:${gid} ($(getent passwd "$uid" | cut -d: -f1 || echo 'no local name'))"
else
  bad "deployment identity is numeric and non-root (found '${uid}:${gid}')" "rerun ./init-staging-secrets.sh as the deployment user"
fi
[ "$(id -u)" = "$uid" ] || echo "note  running preflight as UID $(id -u); containers run as ${uid}:${gid}"

dir_owner=$(stat -c '%u:%g %a' staging-secrets 2>/dev/null || echo "missing")
[ "$dir_owner" = "${uid}:${gid} 700" ] && ok "staging-secrets/ owned by ${uid}:${gid}, mode 700" \
  || bad "staging-secrets/ owned by ${uid}:${gid}, mode 700 (found ${dir_owner})" "sudo chown ${uid}:${gid} staging-secrets && chmod 700 staging-secrets"
for name in postgres_password token_pepper riot_api_key; do
  file="staging-secrets/$name"
  if [ ! -f "$file" ]; then bad "$name present" "run ./init-staging-secrets.sh"; continue; fi
  facts=$(stat -c '%u:%g %a %s' "$file")
  read -r owner mode size <<<"$facts"
  [ "$owner" = "${uid}:${gid}" ] && ok "$name owned by ${uid}:${gid}" \
    || bad "$name owned by ${uid}:${gid} (found ${owner})" "sudo chown ${uid}:${gid} $file   (or rerun init with RIFTLAB_UID=${owner%:*} RIFTLAB_GID=${owner#*:})"
  [ "$mode" = 600 ] && ok "$name mode 600" || bad "$name mode 600 (found ${mode})" "chmod 600 $file"
  [ "$size" -gt 0 ] && ok "$name non-empty" || bad "$name non-empty" "delete it and rerun ./init-staging-secrets.sh"
done
if [ -r staging-secrets/riot_api_key ]; then
  grep -q '^STAGING-FAKE-' staging-secrets/riot_api_key && ok "riot_api_key is the generated fake staging key" \
    || bad "riot_api_key is the fake staging key" "staging must never hold a real key: delete it and rerun ./init-staging-secrets.sh"
else
  echo "note  cannot read riot_api_key as UID $(id -u) to confirm it is fake; run preflight as ${uid} to check"
fi
backups=$(stat -c '%u:%g %a' staging-backups 2>/dev/null || echo missing)
backup_mode=${backups##* }
[[ "$backups" == "${uid}:${gid} "* && "$backup_mode" =~ ^[0-7]+$ && $(( 8#$backup_mode & 2 )) -eq 0 ]] \
  && ok "staging-backups/ owned by ${uid}:${gid}, not world-writable" \
  || bad "staging-backups/ owned by ${uid}:${gid}, not world-writable (found ${backups})" "sudo chown ${uid}:${gid} staging-backups && chmod 750 staging-backups"
[ "$(id -u)" = "$uid" ] && ./ensure-staging-dirs.sh
[ -d reports ] && [ -w reports ] && ok "reports/ writable" || bad "reports/ writable" "run ./ensure-staging-dirs.sh as the deployment user (creates reports/ with mode 700)"
# tmpfs mounts are created root-owned on Linux unless Compose passes uid/gid/mode; check the rendered configuration.
want_work="/work:size=512m,uid=${uid},gid=${gid},mode=0750"
if "${COMPOSE[@]}" --profile tools config 2>/dev/null | grep -qF -- "$want_work"; then
  ok "tools /work tmpfs configured for ${uid}:${gid}, mode 0750"
else
  bad "tools /work tmpfs configured as ${want_work}" "use the dev3 compose.staging.yml (tools tmpfs needs uid/gid/mode options)"
fi

[ "${1:-}" = "--host-only" ] && { echo "preflight: ${OK} ok, ${BAD} failed (host only)"; [ "$BAD" = 0 ]; exit; }

echo "== image and volumes"
tag=$(sed -n 's/^STAGING_IMAGE_TAG=//p' staging.env); image="draftweaver-staging-server:${tag}"
if ! docker image inspect "$image" >/dev/null 2>&1; then
  bad "image ${image} built" "docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env --env-file staging.ids.env build migrate"
  echo "preflight: ${OK} ok, ${BAD} failed"; exit 1
fi
image_user=$(docker image inspect "$image" --format '{{.Config.User}}')
[ "$image_user" = "${uid}:${gid}" ] && ok "image built for ${uid}:${gid}" \
  || bad "image built for ${uid}:${gid} (image user ${image_user})" "rebuild: the build arguments come from staging.ids.env"
for volume in draftweaver-staging-workerdata; do
  if docker volume inspect "$volume" >/dev/null 2>&1; then
    owner=$(docker run --rm --network none -v "${volume}:/v" --entrypoint stat "$image" -c '%u:%g' /v 2>/dev/null)
    [ "$owner" = "${uid}:${gid}" ] && ok "volume ${volume} owned by ${uid}:${gid}" \
      || bad "volume ${volume} owned by ${uid}:${gid} (found ${owner})" \
             "it was created by an older image; remove it (staging data is synthetic): docker volume rm ${volume}"
  else
    ok "volume ${volume} absent (will be created with the correct owner)"
  fi
done

echo "== containers (actual runtime identity)"
for pair in migrate:migrate api:api worker:worker tools:tools; do
  service=${pair%%:*}; role=${pair##*:}
  result=$("${COMPOSE[@]}" --profile tools run --rm --no-deps -T --entrypoint riftlab-server "$service" preflight --role "$role" 2>/dev/null)
  if [ "$(printf '%s' "$result" | python3 -c 'import json,sys; print(json.load(sys.stdin)["ok"])' 2>/dev/null)" = True ]; then
    ok "$service preflight as $(printf '%s' "$result" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["uid"], d["gid"], sep=":")')"
  else
    bad "$service preflight" "$(printf '%s' "$result" | python3 -c 'import json,sys; print("; ".join(json.load(sys.stdin)["problems"]))' 2>/dev/null || echo "container did not start; see: ${COMPOSE[*]} --profile tools run --rm --no-deps --entrypoint riftlab-server $service preflight --role $role")"
  fi
done
echo "preflight: ${OK} ok, ${BAD} failed"
[ "$BAD" = 0 ]
