#!/bin/sh
# Create FAKE staging secrets (mode 600). Never asks for, reads or stores a real Riot API key.
set -eu
cd "$(dirname "$0")"
umask 077
mkdir -p staging-secrets staging-backups reports
chmod 700 staging-secrets
[ -f staging-secrets/postgres_password ] || head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > staging-secrets/postgres_password
[ -f staging-secrets/token_pepper ] || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > staging-secrets/token_pepper
printf 'STAGING-FAKE-NOT-A-RIOT-KEY-%s' "$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')" > staging-secrets/riot_api_key
chmod 600 staging-secrets/*
echo "Fake staging secrets ready in $(pwd)/staging-secrets (values not printed)."
