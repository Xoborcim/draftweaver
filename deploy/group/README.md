# Draftweaver group server: quick start for the host

This package runs the private Draftweaver server for one friend group (7–9 people) with Docker. The full go-live
procedure, with who does what and the rollback, is `docs/selfhosted/21-group-server.md`.

## Requirements

* Linux with Docker Engine 24+ and the Compose plugin 2.20+ (`docker compose version`).
* About 2.5 GB of RAM and 2 CPU cores for the stack; 10 GB of disk to start (match data grows slowly).
* HTTPS in front of the API: **Tailscale** (recommended) or a **domain name with Caddy**. The desktop app refuses
  plain HTTP and invalid certificates.
* Run everything as an ordinary (non-root) user that is in the `docker` group.

## 1. Unpack and verify

```sh
mkdir -p ~/draftweaver && cd ~/draftweaver
sha256sum -c draftweaver-group-*.tar.gz.sha256
tar -xzf draftweaver-group-*.tar.gz --strip-components=1
sha256sum -c SHA256SUMS
cd deploy/group
```

## 2. Secrets and the backup key

```sh
./init-group-secrets.sh        # database password and token pepper (mode 600); the Riot key is NOT asked for
```

The group owner sends you `backup-public-key.asc` (a PUBLIC key; the private key never leaves the owner's PC, so
backups on this server cannot be read here). Put it in `group-config/`:

```sh
cp ~/backup-public-key.asc group-config/ && chmod 644 group-config/backup-public-key.asc
```

## 3. Start (Riot collection stays disabled)

```sh
C="docker compose -p draftweaver-group -f compose.group.yml --env-file group.env --env-file group.ids.env"
$C config --quiet && $C build migrate && $C up -d   # one build: every service shares the image
$C ps                                          # postgres, api, worker healthy; migrate exited 0
curl -fsS http://127.0.0.1:8774/v1/ready       # {"status": "ready"}
```

**Without building (optional).** If the owner sent you `draftweaver-group-images-<tag>-uid1000.tar.gz` and your
user's `id -u` is 1000, skip `$C build migrate`:

```sh
sha256sum -c draftweaver-group-images-*.tar.gz.sha256 && docker load -i draftweaver-group-images-*.tar.gz
$C config --quiet && $C up -d --no-build
```

(Whoever built the images made the archive with `./save-images.sh`. With another UID, build as above.)

If `172.31.250.0/24` is already used on this host, change `GROUP_EDGE_SUBNET`, `GROUP_EDGE_GATEWAY` and
`RIFTLAB_TRUSTED_PROXIES` in `group.env` together, then `$C up -d`.

## 4. HTTPS (choose one)

**A. Tailscale (recommended: the server is reachable only by the group's devices).** Join this machine to the
group's tailnet, then:

```sh
sudo tailscale serve --bg --https=443 http://127.0.0.1:8774
```

The server address for the app is `https://<machine>.<tailnet>.ts.net`.

**B. A domain name with Caddy installed on this host.** Point a DNS name at the server, open ports 80 and 443, and
use this `Caddyfile`; Caddy obtains the certificate itself:

```
draftweaver.example.org {
    reverse_proxy 127.0.0.1:8774
}
```

The API is then reachable from the internet. Registration is by invitation only, passwords are Argon2id and
sign-in is rate limited, but Tailscale keeps the attack surface much smaller.

Both options reach the API from the edge network gateway, which `group.env` trusts. **Check before inviting
anyone** (from any machine that can reach the address):

```sh
curl -sS https://<server address>/v1/auth/login -H 'content-type: application/json' -d '{}'
```

You must get a validation error, **not** `https_required`. If you get `https_required`, set
`RIFTLAB_TRUSTED_PROXIES` to the output of
`docker network inspect draftweaver-group-edge --format '{{(index .IPAM.Config 0).Gateway}}'` and run `$C up -d api`.

## 5. Hand over to the group owner

The owner creates the first admin, then enables real Riot collection with their own key (steps 5–8 of
`docs/selfhosted/21-group-server.md`). For the key, the owner runs `./set-riot-key.sh` themselves, or you run it
while they paste the key. It is never printed or logged, and only the worker container can read it.

## Day to day

```sh
$C ps                                                              # health
$C logs --since 1h worker | tail -50                               # recent worker activity
$C exec -T worker riftlab-server backup create                     # then: backup verify <name>
$C --profile tools run --rm tools "riftlab-server sync status"     # collection mode and queue
$C --profile tools run --rm tools "riftlab-server sync deactivate-live"   # stop Riot collection at once
```

Updating: unpack the new package over this folder (your `group-secrets/`, `group-config/`, `group-backups/` and
`group.ids.env` are not in the package and are kept), then `$C build migrate && $C up -d`. Never run `$C down -v`: it deletes
the database.

**As the host you can read the group's data and you hold the owner's Riot key.** Only host for a group that trusts
you with both.
