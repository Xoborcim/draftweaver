# 21. Group server: go-live runbook (Draftweaver v1.0)

The group server is the **private server for the friend group** (7–9 people). There is no public release and no
other "production". It is built from the staging stack that passed acceptance (same image, hardening, limits, backup
and restore code), with the synthetic Riot service and test jobs removed. It can run on any Linux host with Docker:
a friend's server or the homelab.

Package: `.venv\Scripts\python.exe deploy\build_package.py --group` →
`release/group/draftweaver-group-<version>-<commit>.tar.gz` (+ `.sha256`). It contains source, `deploy/group/` and
these docs only; the build audits every file and refuses keys, databases, exports, real match IDs and PUUIDs.
Members install the desktop app with `Install Draftweaver.cmd` (`docs/GETTING-STARTED.md`).

## Who does what

| Step | Who | Needs the owner's explicit yes |
|---|---|---|
| 1–4. Install, start with collection disabled, HTTPS | Host (`deploy/group/README.md`) | Choosing the host and the HTTPS option |
| Backup key pair | Owner, on ThePC (below) | — (the private key never goes to the server) |
| 5. First admin | Owner | — |
| 6. Real Riot collection | Owner | **Yes**: real Riot requests with the owner's key |
| 7. Track the members' Riot accounts | Owner (admin) | **Yes**: each member agrees to their data being collected |
| 8. Invitations | Owner (admin) | **Yes**: real invitations |
| 9. Backup schedule | Host | **Yes**: production backups |

The host can read the group's data and holds the owner's Riot key: choose a host the group trusts with both.
Nothing in this runbook imports or attaches the original SQLite archive. That is a separate, approved operation
(`riftlab-server import`, verified dry run first; the original file is never modified).

## Steps 1–4: install, start, HTTPS (host)

Follow `deploy/group/README.md` in the package: verify and unpack, `./init-group-secrets.sh`, add the backup public
key, start with Riot collection disabled, then put HTTPS in front (Tailscale serve, or a domain with Caddy) and run
the `https_required` check. In the commands below, `$C` is
`docker compose -p draftweaver-group -f compose.group.yml --env-file group.env --env-file group.ids.env`, run in
`deploy/group/`.

## Backup key pair (owner, on ThePC)

Generate a **new** key for the group server, separate from the staging key. Keep the private key and its passphrase
off the server (ThePC plus an offline copy). Export only the public key and send it to the host:

```powershell
gpg --homedir $env:USERPROFILE\.draftweaver-keys\group\gnupg --quick-gen-key "Draftweaver group backups" rsa4096 encr 5y
gpg --homedir $env:USERPROFILE\.draftweaver-keys\group\gnupg --armor --export "Draftweaver group backups" > backup-public-key.asc
gpgconf --homedir $env:USERPROFILE\.draftweaver-keys\group\gnupg --kill gpg-agent
```

## 5. First admin (owner)

```sh
$C --profile tools run --rm -T tools "riftlab-server auth bootstrap --group 'The group' --username <you> --display-name <you> --password-stdin" <<< '<password>'
```

Then, on ThePC, open Draftweaver › Server › Connection, enter the server's HTTPS address and sign in.

## 6. Real Riot collection (owner; needs approval)

```sh
./set-riot-key.sh                                                 # paste the key; never printed or logged
sed -i 's/^RIFTLAB_RIOT_COLLECTION=disabled$/RIFTLAB_RIOT_COLLECTION=live/' group.env
$C up -d worker
$C --profile tools run --rm tools "riftlab-server sync activate-live --yes --approved-by <you>"
$C --profile tools run --rm tools "riftlab-server sync status"     # mode live, activated true
```

**Stop at any time:** `riftlab-server sync deactivate-live` (immediate; queued jobs wait, nothing is lost). The
worker keeps 20% of the Riot rate budget in reserve for post-game and manual refreshes.

## 7. Members' accounts (owner; each member's agreement)

1. In Draftweaver › Administration › Tracked League accounts, enter each member's Riot ID (Name#TAG, platform NA1).
   This records a *request*; nothing is looked up yet.
2. Approve each request on the server. The worker (the only holder of the Riot key) looks the Riot ID up once with
   Riot's Account-V1, records the PUUID, starts tracking and queues a first synchronization:

   ```sh
   $C --profile tools run --rm tools "riftlab-server auth users"                  # shows the group id
   $C --profile tools run --rm tools "riftlab-server sync resolve-request --group <group id> --riot-id 'Name#TAG'"
   ```

   A misspelled Riot ID fails with `riot_id_unknown` and the request stays pending (fix it in Administration and
   approve again). Periodic refreshes every 30 minutes follow automatically.
3. Members claim their own account under Account › My League accounts; the admin verifies the claim.

Track only accounts whose owners agreed.

## 8. Invitations (owner; real invitations)

Administration › Invitations › Create invitation, one per member. Each code is shown once and is single-use. Send it
privately together with the release zip, the server address and `docs/GETTING-STARTED.md`.

## 9. Backups (host; production backups need approval)

```sh
$C exec -T worker riftlab-server backup create      # prints the recovery point name
$C exec -T worker riftlab-server backup verify <name>
```

Schedule it daily (for example a 04:30 systemd timer or cron entry running the two commands above, then
`riftlab-server backup prune`). Rehearse a restore on ThePC with the private key into a **new** database
(`riftlab-server backup restore`, never the live one), the same way as the staging drill.

## Rollback

* Collection: `riftlab-server sync deactivate-live`, then set `RIFTLAB_RIOT_COLLECTION=disabled`.
* Access: `tailscale serve --https=443 off` (or stop Caddy) removes the HTTPS address. The containers keep running.
* Whole server: `$C down` keeps every volume. Never `down -v` on the group server.
