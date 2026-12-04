#!/bin/sh
# Create secret files (mode 600, owned by the non-root deployment user) and record that user's UID/GID in .env.
# The Riot key is read from stdin so it never appears in shell history or the process list.
# Usage: ./init-secrets.sh            (prompts for the Riot key)
#        ./init-secrets.sh --test     (random test values; no Riot key)
# Run as the deployment user, or as root with RIFTLAB_UID=<uid> RIFTLAB_GID=<gid> for another non-root account.
set -eu
cd "$(dirname "$0")"
umask 077
uid=${RIFTLAB_UID:-${SUDO_UID:-$(id -u)}}
gid=${RIFTLAB_GID:-${SUDO_GID:-$(id -g)}}
case "$uid$gid" in *[!0-9]*|"") echo "RIFTLAB_UID/RIFTLAB_GID must be numeric." >&2; exit 1 ;; esac
if [ "$uid" -eq 0 ] || [ "$gid" -eq 0 ]; then echo "Refusing to use UID/GID 0 for the containers." >&2; exit 1; fi
if [ "$(id -u)" -ne 0 ] && { [ "$(id -u)" -ne "$uid" ] || [ "$(id -g)" -ne "$gid" ]; }; then
  echo "Only root can create files for UID $uid:$gid." >&2; exit 1
fi
[ -f .env ] || { echo "Copy .env.example to .env first." >&2; exit 1; }
mkdir -p secrets
for name in postgres_password token_pepper riot_api_key; do
  if [ -e "secrets/$name" ] && [ "$(stat -c '%u:%g' "secrets/$name")" != "$uid:$gid" ]; then
    echo "secrets/$name is owned by $(stat -c '%u:%g' "secrets/$name"), not $uid:$gid. Fix ownership first." >&2; exit 1
  fi
done
[ -f secrets/postgres_password ] || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > secrets/postgres_password
[ -f secrets/token_pepper ] || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > secrets/token_pepper
if [ "${1:-}" = "--test" ]; then
  printf 'test-key-not-valid' > secrets/riot_api_key
elif [ ! -f secrets/riot_api_key ]; then
  printf 'Paste the Riot API key, then press Enter: ' >&2
  stty -echo 2>/dev/null || true; read -r key; stty echo 2>/dev/null || true; echo >&2
  printf '%s' "$key" > secrets/riot_api_key
fi
if [ "$(id -u)" -eq 0 ]; then
  chown "$uid:$gid" secrets secrets/postgres_password secrets/token_pepper secrets/riot_api_key
fi
chmod 700 secrets
chmod 600 secrets/postgres_password secrets/token_pepper secrets/riot_api_key
grep -v -e '^RIFTLAB_UID=' -e '^RIFTLAB_GID=' .env > .env.tmp
printf 'RIFTLAB_UID=%s\nRIFTLAB_GID=%s\n' "$uid" "$gid" >> .env.tmp
mv .env.tmp .env
echo "Secrets ready in $(pwd)/secrets, owned by $uid:$gid, mode 600 (values not shown). .env records RIFTLAB_UID/GID." >&2
