#!/bin/sh
# Create FAKE staging secrets (mode 600) and record the deployment identity. Never asks for a real Riot key.
#
# Identity: the containers run as the numeric UID/GID of the user who owns these files. By default that is the user
# running this script. Run it as the deployment user (not root). To use another non-root account, run as root with
#   RIFTLAB_UID=<uid> RIFTLAB_GID=<gid> ./init-staging-secrets.sh
# and the files are created for (and owned by) that account. Writes staging.ids.env for Docker Compose.
set -eu
cd "$(dirname "$0")"
umask 077

uid=${RIFTLAB_UID:-${SUDO_UID:-$(id -u)}}
gid=${RIFTLAB_GID:-${SUDO_GID:-$(id -g)}}
case "$uid$gid" in *[!0-9]*|"") echo "RIFTLAB_UID/RIFTLAB_GID must be numeric." >&2; exit 1 ;; esac
if [ "$uid" -eq 0 ] || [ "$gid" -eq 0 ]; then
  echo "Refusing to use UID/GID 0. Run this script as the non-root deployment user, or as root with" >&2
  echo "RIFTLAB_UID=<uid> RIFTLAB_GID=<gid> for a specific non-root account." >&2
  exit 1
fi
if [ "$(id -u)" -ne 0 ] && { [ "$(id -u)" -ne "$uid" ] || [ "$(id -g)" -ne "$gid" ]; }; then
  echo "Only root can create files for UID $uid:$gid. Run as that user, or with sudo." >&2
  exit 1
fi

mkdir -p staging-secrets staging-backups
RIFTLAB_UID=$uid RIFTLAB_GID=$gid ./ensure-staging-dirs.sh
for name in postgres_password token_pepper riot_api_key; do
  file="staging-secrets/$name"
  if [ -e "$file" ]; then
    owner=$(stat -c '%u:%g' "$file")
    if [ "$owner" != "$uid:$gid" ]; then
      echo "Existing $file is owned by $owner, not $uid:$gid." >&2
      echo "Either rerun as the owner (RIFTLAB_UID=${owner%:*} RIFTLAB_GID=${owner#*:} with sudo, or as that user)," >&2
      echo "or move staging-secrets aside and start a fresh staging database (see README: upgrading)." >&2
      exit 1
    fi
  fi
done
[ -f staging-secrets/postgres_password ] || head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > staging-secrets/postgres_password
[ -f staging-secrets/token_pepper ] || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > staging-secrets/token_pepper
[ -f staging-secrets/riot_api_key ] && grep -q '^STAGING-FAKE-' staging-secrets/riot_api_key \
  || printf 'STAGING-FAKE-NOT-A-RIOT-KEY-%s' "$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')" > staging-secrets/riot_api_key

if [ "$(id -u)" -eq 0 ]; then
  chown "$uid:$gid" staging-secrets staging-secrets/postgres_password staging-secrets/token_pepper staging-secrets/riot_api_key staging-backups
fi
chmod 700 staging-secrets
chmod 600 staging-secrets/postgres_password staging-secrets/token_pepper staging-secrets/riot_api_key
chmod 750 staging-backups

printf '# Written by init-staging-secrets.sh: numeric identity that owns staging-secrets/.\nRIFTLAB_UID=%s\nRIFTLAB_GID=%s\n' "$uid" "$gid" > staging.ids.env
chmod 644 staging.ids.env
if [ "$(id -u)" -eq 0 ]; then chown "$uid:$gid" staging.ids.env; fi
echo "Fake staging secrets ready in $(pwd)/staging-secrets, owned by UID $uid:$gid, mode 600 (values not printed)."
echo "Containers will run as $uid:$gid (staging.ids.env). Next: ./preflight.sh"
