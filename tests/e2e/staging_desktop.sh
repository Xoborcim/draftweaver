#!/usr/bin/env bash
# Drive the real Windows desktop against the isolated homelab staging API through a scoped SSH tunnel.
#
#   bash tests/e2e/staging_desktop.sh OUTDIR
#
# * The tunnel forwards 127.0.0.1:18773 on this PC to 127.0.0.1:8773 on the homelab only (the staging API's loopback
#   bind). Nothing is exposed publicly and no Tailscale policy changes. The desktop uses http://127.0.0.1:18773 with the
#   explicit loopback opt-in, because the SSH tunnel provides the encryption on the network path.
# * A synthetic fixture user (m4d…) is created for the run and disabled afterwards. Its generated password exists only
#   in OUTDIR/world.json for the duration of the run, which is deleted at the end.
set -euo pipefail
OUT=${1:?output directory}
KEY=~/.ssh/id_ed25519_homelab
HOST=homelab@100.113.168.114
DIR=/srv/services/draftweaver/staging/deploy/staging
C="docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env --env-file staging.ids.env"
remote() { ssh -i "$KEY" -o BatchMode=yes "$HOST" "cd $DIR && $*"; }

mkdir -p "$OUT"
remote "$C run --rm -T tools 'riftlab-server m4-desktop-fixture --base-url http://api:8443'" | tail -1 > "$OUT/world.json"
USERNAME=$(python -c "import json,sys; print(json.load(open(sys.argv[1]))['username'])" "$OUT/world.json")
cleanup() {
  remote "$C run --rm -T tools 'riftlab-server m4-desktop-cleanup $USERNAME'" || true
  rm -f "$OUT/world.json"
  [ -n "${TUNNEL:-}" ] && kill "$TUNNEL" 2>/dev/null || true
}
trap cleanup EXIT

ssh -i "$KEY" -o BatchMode=yes -o ExitOnForwardFailure=yes -N -L 127.0.0.1:18773:127.0.0.1:8773 "$HOST" &
TUNNEL=$!
for _ in $(seq 1 30); do curl -fsS http://127.0.0.1:18773/v1/compat >/dev/null 2>&1 && break; sleep 1; done

# The harness runs these through the Windows shell (cmd.exe): Windows key path and double quotes only.
WKEY=$(cygpath -w "$KEY")
STOP="ssh -i $WKEY -o BatchMode=yes $HOST \"cd $DIR && $C stop api\""
START="ssh -i $WKEY -o BatchMode=yes $HOST \"cd $DIR && $C start api\""
.venv/Scripts/python.exe tests/e2e/run_m4_electron.py --out "$OUT" --only providers,lifecycle \
  --server http://127.0.0.1:18773 --world "$OUT/world.json" --stop-cmd "$STOP" --start-cmd "$START"
