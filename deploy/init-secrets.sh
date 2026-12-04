#!/bin/sh
# Create secret files with mode 600. The Riot key is read from stdin so it never appears in shell history.
# Usage: ./init-secrets.sh            (prompts for the Riot key)
#        ./init-secrets.sh --test     (random test values; no Riot key)
set -eu
cd "$(dirname "$0")/secrets"
umask 077
[ -f postgres_password ] || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > postgres_password
[ -f token_pepper ] || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > token_pepper
if [ "${1:-}" = "--test" ]; then
  printf 'test-key-not-valid' > riot_api_key
elif [ ! -f riot_api_key ]; then
  printf 'Paste the Riot API key, then press Enter: ' >&2
  stty -echo 2>/dev/null || true; read -r key; stty echo 2>/dev/null || true; echo >&2
  printf '%s' "$key" > riot_api_key
fi
chmod 600 postgres_password token_pepper riot_api_key
echo "Secrets ready in $(pwd) (values not shown)." >&2
