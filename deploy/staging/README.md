# Draftweaver/RiftLab staging deployment (homelab) — 0.5.0.dev3

Target: Dell Precision M4600, Debian 13, i7-2620M (2 cores / 4 threads), 7.6 GiB RAM, Docker 26.1.5, Compose 2.26.1.
Staging lives in `/srv/services/draftweaver/staging` and listens on `127.0.0.1:8773` only.

**Staging uses synthetic data and fake credentials only.** It never receives the real Riot key, the production
archive or exports. The worker has no internet route, so no Riot request is possible. Nothing here creates the
production environment.

## Status

**dev3 passed the homelab acceptance run: 37/37 smoke checks, host preflight 16/16, container preflight 22/22**
(see `docs/selfhosted/07-m1-operations.md`, "M1 homelab validation"). M1 closeout adds `ensure-staging-dirs.sh`, which
creates `reports/` (mode 700) on a fresh extraction; every entry point calls it.

## What changed in dev3: tmpfs ownership

dev2 fixed secret ownership (all host and migrate/API/worker preflight checks passed on the homelab), but the tools
container's `/work` tmpfs was mounted root-owned on Linux, hiding the image's `/work` (owned by the deployment user).
Preflight correctly refused: `Directory /work is not writable by UID 1000 (owned by UID 0)`. dev3 mounts it as

```yaml
tmpfs:
  - "/tmp"
  - "/work:size=512m,uid=${RIFTLAB_UID},gid=${RIFTLAB_GID},mode=0750"
```

using the same IDs from `staging.ids.env` (not a hard-coded 1000). Nothing else about identity changed. Added checks:
host preflight verifies the rendered Compose tmpfs options; container preflight explains a root-owned tmpfs, rejects
world-writable private directories (`/work`, `/data`, `/backups`; `/tmp` keeps Docker's sticky 1777) and checks the
worker's `/backups` bind mount when it is mounted; the smoke test adds two checks (37 in total). A full audit of every
writable path is in `docs/selfhosted/07-m1-operations.md` ("Container filesystem ownership audit").

## Secret ownership (since dev2)

dev1 failed because the image ran as UID 999 while the 0600 secret files belonged to the host user (UID 1000).
Compose file-based secrets are bind mounts: they keep the host file's owner and mode, and Compose's `uid`/`gid`/
`mode` secret options do not change them outside Swarm. dev2 makes the identity explicit:

* `init-staging-secrets.sh` creates the secrets as the **deployment user** (whoever runs it; never root), mode 0600 in a
  0700 folder, and records that user's numeric IDs in `staging.ids.env` (`RIFTLAB_UID`, `RIFTLAB_GID`).
* The image is **built** with those IDs (fresh volumes get matching ownership) and the migrate, API, worker and tools
  containers **run** as `${RIFTLAB_UID}:${RIFTLAB_GID}`. Compose refuses to start if the IDs are missing.
* PostgreSQL keeps the official image's model: its entrypoint reads `POSTGRES_PASSWORD_FILE` as root during first
  initialization, then runs the server as its own non-root `postgres` user.
* The application's strict check is unchanged: a secret readable by group or others is rejected.
* **Preflight** (`preflight.sh`, plus `riftlab-server preflight` inside every container, which also runs automatically
  before `migrate`, `api` and `worker`) checks identity, ownership, modes, required and forbidden secrets per role, and
  writable directories. It fails with the exact fix before anything touches the database.
* Image builds retry pip downloads (8 retries, 60 s timeout, up to 3 install attempts) with TLS verification on.

Trade-offs: the image is tied to one UID/GID per host (rebuild if the deployment user changes); in return there is no
root entrypoint, no secret copying and no permission loosening. A root entrypoint that copies secrets into tmpfs and
drops privileges was considered and not needed, because a matching runtime identity satisfies every requirement.
Production (`deploy/compose.yml`, `deploy/init-secrets.sh`) uses the same model.

## 1. Upgrade from the failed dev2 run (Grobert: start here)

**No volume deletion is needed.** The dev2 volumes are compatible:

* `draftweaver-staging-workerdata` was created by the dev2 image with your UID/GID (preflight confirmed it).
* `draftweaver-staging-pgdata` probably does not exist yet (the run stopped at container preflight, before
  PostgreSQL started). If it does, it was initialized with the dev2 `staging-secrets/postgres_password`: keep that
  folder (and `staging.ids.env`) and the database is reused as is; migrations are idempotent. Check with
  `docker volume ls --filter name=draftweaver-staging`.
* The tmpfs mounts are recreated on every container start, so nothing persists from the failure.

```sh
cd /srv/services/draftweaver/staging/deploy/staging
docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env --env-file staging.ids.env --profile tools down --remove-orphans
cd /srv/services/draftweaver
mv staging staging-dev2                                   # keep dev2 for reference; its secrets are reused below
```

Then verify and unpack dev3 (section 2), and carry the dev2 identity and fake secrets over instead of running init:

```sh
cp -p staging-dev2/deploy/staging/staging.ids.env staging/deploy/staging/
cp -a staging-dev2/deploy/staging/staging-secrets staging/deploy/staging/     # -a keeps owner, mode 700/600
cp -a staging-dev2/deploy/staging/staging-backups staging/deploy/staging/
cd staging/deploy/staging && ./preflight.sh --host-only                          # now 16 checks, all "ok"
./ensure-staging-dirs.sh && ./smoke-test.sh 2>&1 | tee reports/last-run.txt
```

If you prefer a completely fresh synthetic database instead, run `./cleanup.sh --purge` in `staging-dev2/deploy/staging`
first and follow sections 2–4 (new secrets). Optional: `docker image rm draftweaver-staging-server:0.5.0-dev2`.

## 1b. Upgrade the failed dev1 deployment (only if dev1 is still installed)

The dev1 volumes hold no useful data (synthetic staging only, migrations never ran). `draftweaver-staging-workerdata`
was created by the dev1 image and is owned by UID 999, so it **must** be recreated. `draftweaver-staging-pgdata` was
initialized with dev1's password file; it could be reused only together with the old `staging-secrets/` folder. For
a clean acceptance run, **start a fresh synthetic staging database**. Only `draftweaver-staging-*` objects are touched:

```sh
cd /srv/services/draftweaver
mv staging staging-dev1-failed                         # keep dev1 files, fake secrets and reports for reference
cd staging-dev1-failed/deploy/staging
docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env down --remove-orphans
docker volume rm draftweaver-staging-workerdata draftweaver-staging-pgdata
docker image rm draftweaver-staging-server:0.5.0-staging     # optional: the dev1 image is no longer used
docker network ls --filter name=draftweaver-staging          # should list nothing (Compose removed them)
```

Keep the dev1 package file (`draftweaver-staging-0.5.0.dev1-c92d6f8.tar.gz`) for reproducibility.

## 2. Copy and verify the dev3 package

Copy `draftweaver-staging-0.5.0.dev3-<commit>.tar.gz` and its `.sha256` to `/srv/services/draftweaver/`, then:

```sh
cd /srv/services/draftweaver
sha256sum -c draftweaver-staging-0.5.0.dev3-*.tar.gz.sha256          # must print: OK
mkdir staging && tar -xzf draftweaver-staging-0.5.0.dev3-*.tar.gz -C staging --strip-components=1
cd staging && sha256sum -c SHA256SUMS --quiet && echo "contents verified"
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
container preflight for migrate, API, worker and tools under their real identity, starts the stack, runs 37 checks,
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
PASS  schema at s0001_baseline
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
## Resource measurements …
passed: 37   failed: 0
STAGING ACCEPTANCE: PASSED
```

(The numbers 1000 and 999 are examples; yours are whatever `staging.ids.env` and the postgres image use.)

Send back `reports/smoke-<timestamp>.md` and `reports/preflight-<timestamp>.log`. They contain host, architecture,
OS, Docker versions, UIDs, results and measurements, and no secrets. Staging passes only with `failed: 0`.

### Resource acceptance targets

| Measure | Target on this host |
| --- | --- |
| Idle memory | PostgreSQL < 200 MiB, API < 150 MiB, worker < 150 MiB |
| Idle CPU | Each container < 2% averaged over 60 s |
| Cold start | Stack ready < 120 s after `up` (image already built) |
| 400-job drain | No container above 80% of its memory limit; host keeps > 1 GiB available |
| 300-match import dry run | Completes in the 768 MB tools container |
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
| `worker cannot reach the internet` fails | The worker must be on `draftweaver-staging-backend` only. |

## 7. Cleanup and rollback

```sh
cd /srv/services/draftweaver/staging/deploy/staging
./cleanup.sh              # stop staging, keep its volumes
./cleanup.sh --purge      # delete staging volumes, networks and image (asks you to type "delete staging")
```

Everything is scoped to `draftweaver-staging`; nothing touches the other containers, their volumes or
`/srv/services/draftweaver/production`. Return to dev1 for reproduction only: purge, then extract the dev1 package
into a separate folder (it will fail the same way; that is expected).
