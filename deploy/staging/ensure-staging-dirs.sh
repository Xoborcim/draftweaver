#!/bin/sh
# Create the host directories that the staging scripts write to, if missing. Safe to rerun: existing directories
# and their permissions are left unchanged. Archives and Git do not carry empty directories, so every entry point
# (init-staging-secrets.sh, preflight.sh, smoke-test.sh) calls this instead of assuming reports/ exists.
#   reports/          results and logs (no secrets, but host details)
#   staging-backups/  encrypted staging recovery points (bind-mounted at /backups)
#   staging-imports/  synthetic archives offered to the worker read-only (/imports)
#   staging-config/   non-secret configuration such as backup-public-key.asc (read-only at /run/config)
# All mode 700 and owned by the deployment user. Docker would otherwise create missing bind-mount sources as root.
# Run as the deployment user. As root, pass RIFTLAB_UID/RIFTLAB_GID so ownership goes to that non-root user.
set -eu
cd "$(dirname "$0")"
for dir in reports staging-backups staging-imports staging-config; do
  if [ ! -d "$dir" ]; then
    (umask 077 && mkdir "$dir")                      # mode 700 without a separate chmod
    if [ "$(id -u)" -eq 0 ] && [ -n "${RIFTLAB_UID:-}" ] && [ -n "${RIFTLAB_GID:-}" ]; then
      chown "${RIFTLAB_UID}:${RIFTLAB_GID}" "$dir"
    fi
    echo "created $dir/ (mode 700)" >&2
  fi
done
