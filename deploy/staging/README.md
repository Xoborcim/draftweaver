# Draftweaver/RiftLab staging deployment (homelab) — 0.8.0.dev1 (M4)

Target: Dell Precision M4600, Debian 13, i7-2620M (2 cores / 4 threads), 7.6 GiB RAM, Docker 26.1.5, Compose 2.26.1.
Staging lives in `/srv/services/draftweaver/staging` and listens on `127.0.0.1:8773` only.

**Staging uses synthetic data, synthetic identities and fake credentials only.** It never receives the real Riot
key, the production archive, real users or exports. The worker has no internet route, so no Riot request is
possible. Nothing here creates the production environment, changes Tailscale or schedules a production backup.

## Status

* M1 (tag `v0.5.0-m1`) and M2 (0.6.0.dev3, tag `v0.6.0-m2`, 62/62 smoke checks, recovery drill and stability
  observation; `docs/selfhosted/10-m2-acceptance.md`) passed on the homelab.
* 0.7.0.dev1 (M3: authentication, authorization, friend groups, tag `v0.7.0-m3`) passed homelab staging acceptance on
  2026-12-04: 125/125 smoke checks, recovery drill with auth state, stability observation
  (`docs/selfhosted/13-m3-acceptance.md`).
* **0.8.0.dev1 (M4: connected desktop) is in homelab staging acceptance** (`docs/selfhosted/14-m4-design.md`,
  `docs/selfhosted/15-m4-acceptance.md`). The smoke test keeps the 125 M3 checks and adds the `m4-check` section.
  M5 stays blocked until M4 is accepted.

## What is new in 0.7.0 (M3)

* Schema `s0003_auth` (the `migrate` container applies it; **additive**: twelve new tables, no M2 row changes, no
  archive becomes visible to anyone). Design: `docs/selfhosted/11-m3-design.md`; endpoints, permission matrix and
  operator commands: `docs/selfhosted/12-m3-operations.md`.
* The API now serves authenticated endpoints:
  * invitation-only registration;
  * login with opaque access and refresh tokens (rotation, replay detection);
  * devices and groups;
  * League account claims and verification;
  * an audit log;
  * the protected analytics surfaces.
  `/v1/health` and `/v1/ready` reveal only status words (no version).
* The API uses the existing `token_pepper` secret (API container only; never the worker or tools). Passwords are
  Argon2id (64 MiB, 3 passes, at most 2 at a time).
* `riftlab-server auth …` operator commands (tools container): bootstrap, reset-password, recover-admin,
  attach-account, approve-request, prune and others. None of these exist in the API.
* The smoke test keeps every M2 check (the schema check now expects `s0003_auth`) and adds an M3 section:
  * `riftlab-server m3-check` drives the real API from the tools container with synthetic users;
  * log scans for tokens;
  * pepper isolation;
  * a recovery point taken after the auth checks, with auth tables counted and the pepper absent from backup
    storage;
  * a concurrent login and analytics sample.

## 1. Upgrade from 0.6.0.dev3 (Grobert: start here)

The upgrade keeps the identity, fake secrets, database, backups, imports, config and reports. **Back up and verify
before migrating:**

```sh
cd /srv/services/draftweaver/staging/deploy/staging
C="docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env --env-file staging.ids.env"
$C exec -T worker riftlab-server backup create        # prints the recovery point name
$C exec -T worker riftlab-server backup verify <name> # must print "ok": true; note the counts
$C --profile tools down --remove-orphans
```

Then verify and unpack 0.7.0.dev1 next to the old folder and carry the state over:

```sh
cd /srv/services/draftweaver
sha256sum -c draftweaver-staging-0.7.0.dev1-*.tar.gz.sha256          # must print: OK
mkdir staging-next && tar -xzf draftweaver-staging-0.7.0.dev1-*.tar.gz -C staging-next --strip-components=1
(cd staging-next && sha256sum -c SHA256SUMS --quiet && echo "contents verified")
mv staging staging-0.6.0.dev3 && mv staging-next staging
for item in staging.ids.env staging-secrets staging-backups staging-imports staging-config reports; do
  [ -e staging-0.6.0.dev3/deploy/staging/$item ] && cp -a staging-0.6.0.dev3/deploy/staging/$item staging/deploy/staging/
done
cd staging/deploy/staging && ./ensure-staging-dirs.sh && ./preflight.sh --host-only
./smoke-test.sh 2>&1 | tee reports/last-run.txt     # builds 0.7.0.dev1, migrates s0002 -> s0003, runs M1+M2+M3 checks
```

If an earlier staging folder named `staging-0.6.0.dev3` already exists, choose another name for the old folder (for
example `staging-0.6.0.dev3-m2`) in the `mv` and `cp` lines.

Rollback: `docs/selfhosted/12-m3-operations.md` §5. 0.6.0.dev3 cannot start on an `s0003` database; drop the
twelve M3 tables (rollback A), or restore the recovery point taken above.

Optional, after the smoke test: inspect the synthetic identity state (no secrets are printed):

```sh
$C run --rm -T tools "riftlab-server auth users"
$C run --rm -T tools "riftlab-server auth audit --limit 20"
```

## 2. Copy and verify the package (fresh install)

Copy `draftweaver-staging-0.7.0.dev1-<commit>.tar.gz` and its `.sha256` to `/srv/services/draftweaver/`, then:

```sh
cd /srv/services/draftweaver
sha256sum -c draftweaver-staging-0.7.0.dev1-*.tar.gz.sha256          # must print: OK
mkdir staging && tar -xzf draftweaver-staging-0.7.0.dev1-*.tar.gz -C staging --strip-components=1
cd staging && sha256sum -c SHA256SUMS --quiet && echo "contents verified"
```

Earlier upgrade notes (0.6.0.dev1 → dev2 → dev3) are in the 0.6.0.dev3 package's README and in
`docs/selfhosted/09-m2-operations.md`.

## 3. Create fake secrets and check ownership

Run as the **deployment user** that will own the staging files (the account that normally runs `docker`; not root
and not `sudo`):

```sh
cd /srv/services/draftweaver/staging/deploy/staging
./init-staging-secrets.sh            # prints the UID:GID the containers will use
cat staging.ids.env                  # RIFTLAB_UID=… RIFTLAB_GID=…
./preflight.sh --host-only           # every line "ok"; fails with a "fix:" line otherwise
```

To use a different non-root account than the one running the script: `sudo RIFTLAB_UID=<uid> RIFTLAB_GID=<gid> ./init-staging-secrets.sh`.

## 4. Run the acceptance test

```sh
cd /srv/services/draftweaver/staging/deploy/staging
./ensure-staging-dirs.sh && ./smoke-test.sh 2>&1 | tee reports/last-run.txt
```

It runs the host preflight, builds the image for your UID/GID (3–8 minutes on the i7-2620M the first time), runs the
container preflight for migrate, API, worker and tools under their real identity, starts the stack, runs the 62
M1/M2 checks plus about 65 M3 checks (m3-check, log scans, pepper isolation, recovery point with auth state),
measures resources for about 3 minutes and leaves the stack running. Later runs: `./smoke-test.sh --no-build`.
Requirements: `curl`, `python3`, `stat` (standard on Debian 13).

### Expected successful output (shape; timings and figures vary)

```
PASS  host preflight: identity 1000:1000, secret ownership and modes, directories
PASS  clean image build (240 s)
PASS  container preflight: image user, volume ownership, migrate/api/worker/tools secret access under their real identity
PASS  stack ready after 35 s (cold start)
PASS  postgres accepts connections
PASS  migrate container exited 0
PASS  schema at s0002_central_archive
PASS  GET /v1/health
PASS  GET /v1/ready (database, migrations, worker)
PASS  worker heartbeat fresh
PASS  migrate, api and worker run as non-root 1000:1000
PASS  PostgreSQL processes run as non-root (UID 999)
PASS  worker data volume writable by 1000
PASS  worker /backups bind mount writable by 1000
PASS  tools /work tmpfs owned by 1000:1000, mode 750, writable
PASS  secret files still mode 600 on the host
PASS  job scheduling and claiming (ping round trip)
PASS  priority job completed
PASS  retry with backoff (succeeded on attempt 3)
PASS  cancel a queued job
PASS  cancel a running job
PASS  logs sanitized (synthetic secrets, key and DB password absent)
PASS  API container has no Riot key
PASS  worker has its (fake) key file
PASS  no secret values in container environments
PASS  PostgreSQL has no published port
PASS  worker has no published port
PASS  API published on 127.0.0.1:8773 only
PASS  backend network is internal
PASS  worker cannot reach the internet or Riot
PASS  no unauthenticated private-data or generic Riot proxy endpoints
PASS  worker recovers after container restart
PASS  stack recovers after PostgreSQL restart
PASS  graceful worker shutdown (2 s, exit 0, heartbeat 'stopped')
PASS  warm restart of the whole stack (20 s)
PASS  database persisted across restarts (… jobs)
PASS  300-match synthetic import verified (… s; matches, raw-checksum failures: 300 0)
PASS  worker archive_import job verified (… s)
PASS  import job refuses paths outside /imports
PASS  worker derive_analytics job (… s, … matches derived)
PASS  worker analytics_warm job (… s)
PASS  worker backup job: encrypted recovery point staging-…Z (… s, ciphertext verified)
PASS  no partial recovery points left in backup storage
PASS  backup storage holds only ciphertext, manifests, checksums and markers
PASS  no credentials in backup storage
PASS  m2: central import of 120-match social fixture verified (…)
PASS  m2: regression checks recomputed from the server database identical to source (33 checks)
PASS  m2: Duo Lab teammate data regenerated identical to source (…)
PASS  m2: repeat import is idempotent (verified, no duplicates) (…)
PASS  m2: source archive unchanged by import
PASS  m2: desktop SQLite and server PostgreSQL analytics identical (21 surfaces; differing: none)
PASS  m2: derived summaries built incrementally (…)
PASS  m2: analytics cache: miss, hit, explicit invalidation (…)
PASS  m2: private desktop notes absent from the server database
PASS  m2: teammate preferences carry no notes column
PASS  m2: backup tools present (gpg, pg_dump 16, pg_restore 16)
PASS  m2: encrypted recovery point created with restore check (…)
PASS  m2: recovery point encrypted to the configured public key (operator key <fingerprint>)
PASS  m2: ciphertext integrity verified without the private key
PASS  m2: live database untouched by backup
PASS  m2: tampered recovery point is detected
PASS  m2: retention keeps the newest verified point (…)
m2 timings: {...}
## M3: authentication, authorization and friend groups (synthetic identities)
PASS  m3: health reveals only a status
PASS  m3: stack ready
PASS  m3: ready reveals no version
…     (about 60 m3 checks: bootstrap, invitations, concurrent redemption, rate limiting, refresh rotation and
       replay, devices, password change, every analytics surface for a member, denial for an outsider,
       cross-group ids, last-admin protection, removed member, audit redaction, cleanup)
m3 performance: {"concurrent_users": 6, "logins": {...}, "analytics_reads": {...}}
PASS  API logs contain no tokens, invitation codes or password fields
PASS  no error-level API log lines during M3 checks
PASS  API holds the token pepper
PASS  worker has no token pepper
PASS  encrypted recovery point with auth state: staging-…Z (… users counted in manifest)
PASS  token pepper absent from backup storage
## Resource measurements …
passed: ~125   failed: 0
STAGING ACCEPTANCE: PASSED
```

(The numbers 1000 and 999 are examples; yours are whatever `staging.ids.env` and the postgres image use.)

Send back `reports/smoke-<timestamp>.md`, `reports/m2-acceptance-<timestamp>.json`,
`reports/m3-check-<timestamp>.json` and `reports/preflight-<timestamp>.log`. They contain host, architecture,
OS, Docker versions, UIDs, results and measurements, and no secrets. Staging passes only with `failed: 0`.

### Resource acceptance targets

| Measure | Target on this host |
| --- | --- |
| Idle memory | PostgreSQL < 200 MiB, API < 150 MiB, worker < 150 MiB |
| Idle CPU | Each container < 2% averaged over 60 s |
| Cold start | Stack ready < 120 s after `up` (image already built) |
| 400-job drain | No container above 80% of its memory limit; host keeps > 1 GiB available |
| 300-match import dry run | Completes in the 768 MB tools container |
| M2 acceptance (120-match social fixture, incl. backup and restore) | Completes in the 768 MB tools container |
| Worker import, derivation and backup jobs | Worker stays below its 512 MB limit (tmpfs use counts toward it) |
| Disk | Image ≲ 450 MB; staging volumes ≲ 200 MB after tests |

Limits live in `staging.env` (`STAGING_POSTGRES_MEM=1g`, `STAGING_API_MEM=512m`, `STAGING_WORKER_MEM=512m`, CPU shares).

## 5. Day-to-day commands

```sh
cd /srv/services/draftweaver/staging/deploy/staging
./healthcheck.sh
./preflight.sh                                   # after changing secrets, the deployment user or the image
docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env --env-file staging.ids.env logs --tail 50 worker
```

## 6. Troubleshooting

| Symptom | Fix |
| --- | --- |
| `missing RIFTLAB_UID - run ./init-staging-secrets.sh` from Compose | `staging.ids.env` is missing or not passed; run the init script and use both `--env-file` options. |
| Preflight: `owned by UID X:Y but the container runs as UID A:B` | Secrets and identity disagree. Rerun `./init-staging-secrets.sh` as the owner, or `sudo chown X:Y staging-secrets/*`, then rebuild (`./smoke-test.sh`). |
| Preflight: `mode 0640; it must be 0600` | `chmod 600 staging-secrets/*` (never loosen it). |
| Preflight: `/data is not writable … owned by UID 999` | Volume from dev1: `docker volume rm draftweaver-staging-workerdata` (section 1). |
| Preflight: `/work is not writable … It is a tmpfs mount` | Old compose file: use the dev3 `compose.staging.yml` (tools tmpfs with `uid`/`gid`/`mode`). |
| Preflight: `Directory X is world-writable` | `chmod 750` it (host directory) or fix the tmpfs `mode=`; never 777. |
| Preflight: `image built for A:B (image user C:D)` | Rebuild; the build reads the IDs from `staging.ids.env`. |
| `Refusing to use UID/GID 0` | Run the init script as the deployment user, not root, or pass non-root `RIFTLAB_UID`/`RIFTLAB_GID` with sudo. |
| Build: SSL or connection errors during pip install | Retried automatically (8 retries per download, 3 install attempts). Persistent failures: check DNS/time sync (`timedatectl`) and rerun; TLS verification is never disabled. |
| `stack ready` fails | `docker compose … ps -a`, `logs migrate api worker`. A container exiting with code 78 printed preflight problems in its log. |
| Worker `OOMKilled` | Raise `STAGING_WORKER_MEM` in `staging.env` and rerun. |
| `backup` job: `Backup public key … is missing` | Install the operator's staging public key in `staging-config/backup-public-key.asc`. The job is rejected without retries and writes nothing. |
| Backup: `pg_dump not found` or version mismatch | Rebuild the image (`./smoke-test.sh`); it installs `postgresql-client-16`. |
| `/backups` not writable on the exFAT disk | Mount options must map files to UID/GID 1000 (`uid=1000,gid=1000,umask=077`). |
| Backup: `The key file contains private key material` | Only a public key belongs on the homelab: `gpg --armor --export <fingerprint>`. |
| `worker cannot reach the internet` fails | The worker must be on `draftweaver-staging-backend` only. |

## 7. Cleanup and rollback

```sh
cd /srv/services/draftweaver/staging/deploy/staging
./cleanup.sh              # stop staging, keep its volumes
./cleanup.sh --purge      # delete staging volumes, networks and image (asks you to type "delete staging")
```

Everything is scoped to `draftweaver-staging`; nothing touches the other containers, their volumes or
`/srv/services/draftweaver/production`.

Rollback to 0.6.0.dev3 (M2): `s0003` is forward-only and 0.6.0.dev3 does not know it, so its stack cannot start on
the upgraded database. Either drop the twelve M3 tables (rollback A in `docs/selfhosted/12-m3-operations.md` §5,
after a verified backup) and start `staging-0.6.0.dev3/deploy/staging`, or restore the pre-upgrade recovery point
(rollback B). Encrypted recovery points in `staging-backups/` are kept by `cleanup.sh` either way.
