#!/bin/sh
# Create the host directories that the staging scripts write to, if missing. Safe to rerun: existing directories
# and their permissions are left unchanged. Archives and Git do not carry empty directories, so every entry point
# (init-staging-secrets.sh, preflight.sh, smoke-test.sh) calls this instead of assuming reports/ exists.
#   reports/  mode 700, owned by the deployment user (results and logs; no secrets, but host details)
# Run as the deployment user. As root, pass RIFTLAB_UID/RIFTLAB_GID so ownership goes to that non-root user.
set -eu
cd "$(dirname "$0")"
if [ ! -d reports ]; then
  (umask 077 && mkdir reports)                       # mode 700 without a separate chmod
  if [ "$(id -u)" -eq 0 ] && [ -n "${RIFTLAB_UID:-}" ] && [ -n "${RIFTLAB_GID:-}" ]; then
    chown "${RIFTLAB_UID}:${RIFTLAB_GID}" reports
  fi
  echo "created reports/ (mode 700)" >&2
fi
