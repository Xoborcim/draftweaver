#!/bin/sh
# Write the real Riot API key for the group server's worker. Run ONLY after the owner has approved real collection.
# The key is read from stdin (not echoed, not in shell history or the process list) and never printed.
set -eu
cd "$(dirname "$0")"
umask 077
[ -d group-secrets ] || { echo "Run ./init-group-secrets.sh first." >&2; exit 1; }
printf 'Paste the Riot API key, then press Enter: ' >&2
stty -echo 2>/dev/null || true; read -r key; stty echo 2>/dev/null || true; echo >&2
case "$key" in RGAPI-*) ;; *) echo "That does not look like a Riot key (RGAPI-...); nothing written." >&2; exit 1 ;; esac
printf '%s' "$key" > group-secrets/riot_api_key.new
chmod 600 group-secrets/riot_api_key.new
mv group-secrets/riot_api_key.new group-secrets/riot_api_key
echo "Riot key stored in group-secrets/riot_api_key (mode 600, value not printed). Restart the worker to load it."
