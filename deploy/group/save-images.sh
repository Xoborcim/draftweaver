#!/bin/sh
# Save the group server images to one archive, so a host can start the server without building it.
#   ./save-images.sh            (run in deploy/group/ after a successful "$C build migrate", on any Docker host)
# Output: draftweaver-group-images-<tag>-uid<uid>.tar.gz and its .sha256, both in this directory.
# The host verifies, loads and starts with:  sha256sum -c <file>.sha256 && docker load -i <file> && $C up -d --no-build
# The image runs as the UID/GID it was built for (group.ids.env); a host whose user has another UID builds instead.
set -eu
cd "$(dirname "$0")"
[ -f group.ids.env ] || { echo "group.ids.env missing: run ./init-group-secrets.sh first" >&2; exit 1; }
. ./group.ids.env
tag="${GROUP_IMAGE_TAG:-1.0.0}"
server="draftweaver-group-server:$tag"
docker image inspect "$server" >/dev/null 2>&1 || { echo "$server not built: run \$C build migrate first" >&2; exit 1; }
docker image inspect postgres:16 >/dev/null 2>&1 || docker pull postgres:16
out="draftweaver-group-images-$tag-uid$RIFTLAB_UID.tar.gz"
docker save "$server" postgres:16 | gzip -6 > "$out.partial"
mv "$out.partial" "$out"
sha256sum "$out" > "$out.sha256"
echo "wrote $out ($(du -h "$out" | cut -f1)); images: $server (UID $RIFTLAB_UID:$RIFTLAB_GID), postgres:16"
