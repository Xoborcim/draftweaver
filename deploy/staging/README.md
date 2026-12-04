# Draftweaver/RiftLab staging deployment (homelab) — 0.6.0.dev3 (M2)

Target: Dell Precision M4600, Debian 13, i7-2620M (2 cores / 4 threads), 7.6 GiB RAM, Docker 26.1.5, Compose 2.26.1.
Staging lives in `/srv/services/draftweaver/staging` and listens on `127.0.0.1:8773` only.

**Staging uses synthetic data and fake credentials only.** It never receives the real Riot key, the production
archive or exports. The worker has no internet route, so no Riot request is possible. Nothing here creates the
production environment, and no production backup is scheduled.

## Status

* M1 (0.5.0.dev3, tag `v0.5.0-m1`) passed on the homelab: 37/37 smoke checks, host preflight 16/16, container 22/22.
* 0.6.0.dev1 (M2) homelab run 2026-12-04: 47 passed, 3 failed (see below); fixed in 0.6.0.dev2.
* 0.6.0.dev2 run 2026-12-04: 61 passed, 1 failed (worker import found matches whose rows came from a superseded
  raw version); fixed in 0.6.0.dev3.
* **0.6.0.dev3 (M2) passed homelab acceptance on 2026-12-04**: 62/62 smoke checks, off-server recovery drill and a
  35-minute stability observation (`docs/selfhosted/10-m2-acceptance.md`). M3 (authentication) starts only after it passes, together
  with the off-server recovery drill.

## Fixed in 0.6.0.dev3 (same schema `s0002`, no migration)

* Different desktops (or fixture generator versions) can hold different raw bytes for the same match. When an import
  switched a match's canonical resource to another raw version, the normalized rows stayed derived from the old one;
  verification caught it and failed the import. Imports now replace those rows in the same transaction, never mix
  versions, and re-derive every source match from its canonical raw bytes during verification.
* `riftlab-server archive-check [--repair]` finds (and re-derives) matches whose rows do not come from their canonical
  raw version. The staging database written by dev1/dev2 needs it once after the upgrade:

```sh
docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env --env-file staging.ids.env run --rm -T tools "riftlab-server archive-check"            # lists them
docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env --env-file staging.ids.env run --rm -T tools "riftlab-server archive-check --repair"   # re-derives them
```

Upgrade from 0.6.0.dev2: as below with `0.6.0.dev3` packages and `staging-0.6.0.dev2` as the old folder name, then
start the stack (`./smoke-test.sh` builds and starts it) or run `archive-check --repair` after `up -d`.

## Fixed in 0.6.0.dev2 (same schema `s0002`, no migration)

* `import-dry-run` crashed (`KeyError`) on a staging database that already held other synthetic matches. The rehearsal
  now loads into a temporary database that is dropped afterwards, and refuses a shared target before writing.
* The worker `archive_import` job failed with `OperationalError` because SQLite cannot open a WAL archive inside the
  read-only `/imports` mount. The import now copies such an archive privately into `/work` first; the source is
  never written.
* A backup job without the public key left `.partial-*` directories and was retried three times. The key is now
  checked before anything is written and the job is rejected once.
* No key pair is generated on the homelab any more: the worker backup job and `m2-acceptance` encrypt to the
  operator's staging public key (`staging-config/backup-public-key.asc`, required). Decryption and isolated restore
  are the off-server recovery drill.

Upgrade from 0.6.0.dev1 (keeps the identity, fake secrets, database, backups, imports, config and reports):

```sh
cd /srv/services/draftweaver
sha256sum -c draftweaver-staging-0.6.0.dev*-*.tar.gz.sha256          # must print: OK
mkdir staging-next && tar -xzf draftweaver-staging-0.6.0.dev*-*.tar.gz -C staging-next --strip-components=1
(cd staging-next && sha256sum -c SHA256SUMS --quiet && echo "contents verified")
cd staging/deploy/staging
docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env --env-file staging.ids.env --profile tools down --remove-orphans
find staging-backups -maxdepth 1 -type d -name '.partial-*' -empty -print -delete   # empty leftovers of the dev1 bug
cd /srv/services/draftweaver && mv staging staging-0.6.0.dev1 && mv staging-next staging
for item in staging.ids.env staging-secrets staging-backups staging-imports staging-config reports; do
  [ -e staging-0.6.0.dev1/deploy/staging/$item ] && cp -a staging-0.6.0.dev1/deploy/staging/$item staging/deploy/staging/
done
cd staging/deploy/staging && ./ensure-staging-dirs.sh && ./preflight.sh --host-only
./smoke-test.sh 2>&1 | tee reports/last-run.txt
```

## What is new in 0.6.0 (M2)

* Schema `s0002_central_archive` (applied automatically by the `migrate` container; additive, existing rows kept):
  central archive, Duo Lab and Team Lab tables, import progress, derived analytics caches.
* Worker jobs `archive_import`, `derive_analytics`, `analytics_warm` and `backup` (one expensive job at a time, bulk
  priority, paused under load). No new API endpoints: archive and analytics data stay unreachable until M3.
* Encrypted backups: the image now contains the PostgreSQL 16 client (`pg_dump`, `pg_restore`, from the official
  PostgreSQL apt repository) and `gnupg`. Recovery points are encrypted to a **public** key; the private key never
  comes to the homelab. Details: `docs/selfhosted/09-m2-operations.md`.
* New host directories, created by `ensure-staging-dirs.sh` (mode 700, deployment user): `staging-backups/`
  (encrypted recovery points, `/backups`), `staging-imports/` (synthetic archives, read-only `/imports`),
  `staging-config/` (non-secret configuration, read-only `/run/config`).
* The worker gets a private `/work` tmpfs (`STAGING_WORK_TMPFS`, default 384m, mode 0700, your UID/GID) where
  plaintext dumps exist only while a backup runs.
* The smoke test keeps all M1 checks and adds M2 checks: worker import/derive/warm/backup jobs, backup storage scans,
  and `riftlab-server m2-acceptance` (import, idempotency, regression from PostgreSQL, Duo/Team parity, caches,
  privacy, backup → verify → decrypt and restore into a new database → tamper detection → retention) in a temporary
  database that is dropped afterwards.

Required: the operator's dedicated staging **public** key in `staging-config/backup-public-key.asc` (mode 0600 or
0644, owned by UID 1000). The worker's backup job and `m2-acceptance` encrypt to it; the private half stays off the
homelab and is used only for the off-server recovery drill. Nothing on the homelab generates key pairs. To write recovery points to the exFAT backup disk instead of
`staging-backups/`, set `STAGING_BACKUP_DIR=/srv/storage/homelab_backups/draftweaver/staging` in `staging.env`; the
filesystem must be mounted writable for UID/GID 1000 (e.g. `uid=1000,gid=1000,umask=077`).

## Identity and secret ownership (unchanged since dev2/dev3)

* `init-staging-secrets.sh` creates the fake secrets as the **deployment user** (never root), mode 0600 in a 0700
  folder, and records that user's numeric IDs in `staging.ids.env`.
* The image is built with those IDs and every app container runs as `${RIFTLAB_UID}:${RIFTLAB_GID}`; tmpfs mounts use
  the same IDs. PostgreSQL keeps the official image's own non-root `postgres` user.
* Preflight (`preflight.sh`, and `riftlab-server preflight` in every container) checks identity, ownership, modes,
  per-role secrets and writable directories, including the worker's `/backups` and `/work` mounts, and fails with the
  exact fix. Nothing is world-writable; TLS verification is never disabled.

## 1. Upgrade from dev3 (Grobert: start here)

No volume deletion is needed: `migrate` upgrades the staging database from `s0001_baseline` to `s0002_central_archive`
in place.

```sh
cd /srv/services/draftweaver/staging/deploy/staging
docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env --env-file staging.ids.env --profile tools down --remove-orphans
cd /srv/services/draftweaver
mv staging staging-dev3                                   # keep dev3; its identity and fake secrets are reused
```

Verify and unpack 0.6.0.dev2 (section 2), then carry the dev3 identity and fake secrets over:

```sh
cp -p staging-dev3/deploy/staging/staging.ids.env staging/deploy/staging/
cp -a staging-dev3/deploy/staging/staging-secrets staging/deploy/staging/     # -a keeps owner, mode 700/600
[ -d staging-dev3/deploy/staging/staging-backups ] && cp -a staging-dev3/deploy/staging/staging-backups staging/deploy/staging/
cd staging/deploy/staging && ./ensure-staging-dirs.sh && ./preflight.sh --host-only
./smoke-test.sh 2>&1 | tee reports/last-run.txt          # rebuilds the image (adds the PostgreSQL client and gnupg)
```

Fresh install instead: sections 2–4. Rollback to dev3: section 7.

## 2. Copy and verify the package

Copy `draftweaver-staging-0.6.0.dev2-<commit>.tar.gz` and its `.sha256` to `/srv/services/draftweaver/`, then:

```sh
cd /srv/services/draftweaver
sha256sum -c draftweaver-staging-0.6.0.dev2-*.tar.gz.sha256          # must print: OK
mkdir staging && tar -xzf draftweaver-staging-0.6.0.dev2-*.tar.gz -C staging --strip-components=1
cd staging && sha256sum -c SHA256SUMS --quiet && echo "contents verified"
```
```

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
container preflight for migrate, API, worker and tools under their real identity, starts the stack, runs about 61
checks (37 from M1, 24 for M2), measures resources for about 3 minutes and leaves the stack running. Later runs: `./smoke-test.sh --no-build`.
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
## Resource measurements …
passed: 61   failed: 0
STAGING ACCEPTANCE: PASSED
```

(The numbers 1000 and 999 are examples; yours are whatever `staging.ids.env` and the postgres image use.)

Send back `reports/smoke-<timestamp>.md`, `reports/m2-acceptance-<timestamp>.json` and
`reports/preflight-<timestamp>.log`. They contain host, architecture,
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

Rollback to dev3: `s0002` is forward-only and dev3 does not know it, so the dev3 stack cannot start on the upgraded
database. Staging holds synthetic data only, so roll back with a fresh database: `./cleanup.sh --purge` in the
0.6.0 folder, then `./smoke-test.sh` in `staging-dev3/deploy/staging` (dev3 image tag `0.5.0-dev3`). Encrypted
recovery points in `staging-backups/` are kept by `cleanup.sh` either way.
