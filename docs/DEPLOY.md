# Draftweaver v1.0: what to hand out and how to set it up

Everything is in `release/` on ThePC (built from commit `ed1e94d`, audited: no keys, databases, real match IDs or
PUUIDs). Check each file against its `.sha256` before use.

| File | For | What it is |
| --- | --- | --- |
| `release/group/draftweaver-group-0.9.0.dev1-ed1e94d.tar.gz` | your friend's server | the server: source, compose file, scripts, docs |
| `release/group/draftweaver-group-images-1.0.0-uid1000.tar.gz` | your friend's server (optional) | prebuilt images (266 MB), skips the build |
| `release/desktop/Draftweaver-desktop-ed1e94d.zip` | each member's Windows PC | the desktop app installer |
| `docs/GETTING-STARTED.md` | each member | how to install and sign in |

## A. Your friend (the server host), about 15 minutes

Needs: Linux, Docker Engine 24+ with the Compose plugin, a normal (non-root) user in the `docker` group, about
2.5 GB RAM and 10 GB disk. Copy the `.tar.gz` files and their `.sha256` files to the server, then:

```sh
mkdir -p ~/draftweaver && cd ~/draftweaver            # put the files here
sha256sum -c draftweaver-group-0.9.0.dev1-ed1e94d.tar.gz.sha256
tar -xzf draftweaver-group-0.9.0.dev1-ed1e94d.tar.gz --strip-components=1
sha256sum -c SHA256SUMS --quiet && cd deploy/group
./init-group-secrets.sh                               # makes the database password and token secret
cp ~/backup-public-key.asc group-config/ && chmod 644 group-config/backup-public-key.asc   # from you (step B1)
C="docker compose -p draftweaver-group -f compose.group.yml --env-file group.env --env-file group.ids.env"
```

Then **either** use the prebuilt images (only if `id -u` prints `1000`):

```sh
sha256sum -c ~/draftweaver/draftweaver-group-images-1.0.0-uid1000.tar.gz.sha256 && docker load -i ~/draftweaver/draftweaver-group-images-1.0.0-uid1000.tar.gz
$C config --quiet && $C up -d --no-build
```

**or** build on the server (any UID, 3–8 minutes):

```sh
$C config --quiet && $C build migrate && $C up -d
```

Check: `curl -fsS http://127.0.0.1:8774/v1/ready` → `{"status":"ready",...}`.

HTTPS (the app refuses plain HTTP). Recommended, Tailscale: join the server to your tailnet, then
`sudo tailscale serve --bg --https=443 http://127.0.0.1:8774`. The server address is
`https://<machine>.<tailnet>.ts.net`. (Or a domain with Caddy: see `deploy/group/README.md` step 4.)

Final check from any device that can reach the address: `curl -sS https://<address>/v1/auth/login -H
'content-type: application/json' -d '{}'` must give a validation error, **not** `https_required`.

Details, troubleshooting and day-to-day commands: `deploy/group/README.md` in the package.

## B. You (the owner)

1. **Backup key** on ThePC; send your friend only `backup-public-key.asc` (the private key never leaves ThePC):

   ```powershell
   gpg --homedir $env:USERPROFILE\.draftweaver-keys\group\gnupg --quick-gen-key "Draftweaver group backups" rsa4096 encr 5y
   gpg --homedir $env:USERPROFILE\.draftweaver-keys\group\gnupg --armor --export "Draftweaver group backups" > backup-public-key.asc
   gpgconf --homedir $env:USERPROFILE\.draftweaver-keys\group\gnupg --kill gpg-agent
   ```

2. **First admin** (on the server, in `deploy/group`):
   `$C --profile tools run --rm -T tools "riftlab-server auth bootstrap --group 'Our group' --username <you> --display-name <you> --password-stdin" <<< '<password>'`
3. **Your Riot key and real collection** (your decision): `./set-riot-key.sh` (paste the key; never printed), set
   `RIFTLAB_RIOT_COLLECTION=live` in `group.env`, `$C up -d worker`, then
   `$C --profile tools run --rm tools "riftlab-server sync activate-live --yes --approved-by <you>"`.
   Stop at any time: `riftlab-server sync deactivate-live`.
4. **Members' Riot accounts**: each member links their own under Account › My League accounts (or you enter
   `Name#TAG` in Draftweaver › Administration › Tracked League accounts, with the member's agreement). While live
   collection is on, the worker looks it up with Riot within seconds. One linked while collection was off stays
   *requested* until linked again or resolved by hand:
   `$C --profile tools run --rm tools "riftlab-server sync resolve-request --group <group id> --riot-id 'Name#TAG'"`
   (`riftlab-server auth users` shows the group id as `public_id`). Then approve the member's ownership claim under
   Administration › Ownership claims. A group with no tracked account yet is normal: Administration works from the
   start.
5. **Invitations:** Administration › Invitations › Create invitation, one per member, sent privately with the zip,
   the server address and `docs/GETTING-STARTED.md`.
6. **Backups:** ask your friend to schedule `backup create` + `backup verify` daily (`deploy/group/README.md`,
   "Day to day"). Never `docker compose down -v` on the server: it deletes the database.

## C. Each member (Windows)

First install Python 3.11+ (tick **Add python.exe to PATH**) and Node.js 22 LTS. Unzip `Draftweaver-desktop-ed1e94d.zip`, double-click `Install Draftweaver.cmd` (installs Python and Node packages,
about 2–5 minutes), then open **Draftweaver** from the desktop shortcut. Server › Connection: enter the server
address, then register with the invitation code. Full steps: `docs/GETTING-STARTED.md`.

Draft Buddy: tick **Follow champion select** during champ select (reads the League client on that PC only).

## Updating later

Build a new package on ThePC (`deploy\build_package.py --group`); on the server, unpack it over the folder (secrets,
config, backups are kept) and run `$C build migrate && $C up -d`. Rollback: unpack the previous package the same way.
