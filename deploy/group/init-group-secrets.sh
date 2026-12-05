#!/bin/sh
# Create GROUP server secrets (mode 600) and record the deployment identity.
# The Riot key is NOT asked for here: it is written at go-live with ./set-riot-key.sh, only after the owner approves
# real collection. Until then the worker holds a placeholder and collection stays disabled.
#
# Identity: the containers run as the numeric UID/GID of the user who owns these files. By default that is the user
# running this script. Run it as the deployment user (not root). To use another non-root account, run as root with
#   RIFTLAB_UID=<uid> RIFTLAB_GID=<gid> ./init-group-secrets.sh
# and the files are created for (and owned by) that account. Writes group.ids.env for Docker Compose.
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

mkdir -p group-secrets group-backups
RIFTLAB_UID=$uid RIFTLAB_GID=$gid ./ensure-group-dirs.sh
for name in postgres_password token_pepper riot_api_key; do
  file="group-secrets/$name"
  if [ -e "$file" ]; then
    owner=$(stat -c '%u:%g' "$file")
    if [ "$owner" != "$uid:$gid" ]; then
      echo "Existing $file is owned by $owner, not $uid:$gid." >&2
      echo "Either rerun as the owner (RIFTLAB_UID=${owner%:*} RIFTLAB_GID=${owner#*:} with sudo, or as that user)," >&2
      echo "or fix ownership (never delete group-secrets: the token pepper protects every sign-in)." >&2
      exit 1
    fi
  fi
done
[ -f group-secrets/postgres_password ] || head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > group-secrets/postgres_password
[ -f group-secrets/token_pepper ] || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > group-secrets/token_pepper
[ -f group-secrets/riot_api_key ] || printf 'NOT-SET-RUN-set-riot-key.sh' > group-secrets/riot_api_key

if [ "$(id -u)" -eq 0 ]; then
  chown "$uid:$gid" group-secrets group-secrets/postgres_password group-secrets/token_pepper group-secrets/riot_api_key group-backups
fi
chmod 700 group-secrets
chmod 600 group-secrets/postgres_password group-secrets/token_pepper group-secrets/riot_api_key
chmod 750 group-backups

printf '# Written by init-group-secrets.sh: numeric identity that owns group-secrets/.\nRIFTLAB_UID=%s\nRIFTLAB_GID=%s\n' "$uid" "$gid" > group.ids.env
chmod 644 group.ids.env
if [ "$(id -u)" -eq 0 ]; then chown "$uid:$gid" group.ids.env; fi
echo "Group server secrets ready in $(pwd)/group-secrets, owned by UID $uid:$gid, mode 600 (values not printed)."
echo "Containers will run as $uid:$gid (group.ids.env). Next: docs/selfhosted/21-group-server.md step 3"
