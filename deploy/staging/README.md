# Draftweaver/RiftLab staging deployment (homelab)

Target: Dell Precision M4600, Debian 13, i7-2620M (2 cores / 4 threads), 7.6 GiB RAM, Docker 26.1.5, Compose 2.26.1.
Staging lives in `/srv/services/draftweaver/staging` and listens on `127.0.0.1:8773` only.

**Staging uses synthetic data and fake credentials only.** It never receives the real Riot key, the production
archive or exports. The worker has no internet route at all, so no Riot request is possible. Nothing here creates
the production environment.

## 1. Copy and verify the package

Package (built on the Windows PC): `release/staging/draftweaver-staging-<version>-<commit>.tar.gz` with its `.sha256`.
Copy both files to the homelab, for example to `/srv/services/draftweaver/`, then:

```sh
cd /srv/services/draftweaver
sha256sum -c draftweaver-staging-*.tar.gz.sha256                 # must print: OK
mkdir -p staging && tar -xzf draftweaver-staging-*.tar.gz -C staging --strip-components=1
cd staging && sha256sum -c SHA256SUMS --quiet && echo "contents verified"
```

## 2. Prepare fake secrets

```sh
cd /srv/services/draftweaver/staging/deploy/staging
./init-staging-secrets.sh
ls -l staging-secrets     # three files, mode -rw------- ; the Riot key file holds STAGING-FAKE-…
```

The resource limits are in `staging.env`: PostgreSQL 1 GB, API 512 MB, worker 512 MB, plus CPU shares. Edit them there.

## 3. Run the acceptance test

```sh
cd /srv/services/draftweaver/staging/deploy/staging
./smoke-test.sh 2>&1 | tee reports/last-run.txt
```

The first run builds the image (expect roughly 3–8 minutes on the i7-2620M; it pulls `python:3.13-slim` and
`postgres:16`), then starts the stack, runs every check, measures resources for about 3 minutes and leaves the stack
running. Later runs can use `./smoke-test.sh --no-build`. Requirements on the host: `curl` and `python3` (both are
standard on Debian 13).

### Expected successful output (shape; timings and figures vary)

```
PASS  clean image build (240 s)
PASS  stack ready after 35 s (cold start)
PASS  postgres accepts connections
PASS  migrate container exited 0
PASS  schema at s0001_baseline
PASS  GET /v1/health
PASS  GET /v1/ready (database, migrations, worker)
PASS  worker heartbeat fresh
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
## Resource measurements
idle … cpu avg …%  mem avg … MiB   (per container)
load test: 400 queued jobs … drained in … s
…
passed: 29   failed: 0
STAGING ACCEPTANCE: PASSED
Report: reports/smoke-<timestamp>.md
```

Send back `reports/smoke-<timestamp>.md` (it contains host, CPU architecture, OS, Docker versions, every result and
the measurements; it holds no secrets). Staging passes only with `failed: 0`.

### Resource acceptance targets (review against the report)

| Measure | Target on this host |
| --- | --- |
| Idle memory | PostgreSQL < 200 MiB, API < 150 MiB, worker < 150 MiB |
| Idle CPU | Each container < 2% averaged over 60 s |
| Cold start | Stack ready < 120 s after `up` (image already built) |
| 400-job drain | No container above 80% of its memory limit; the host keeps > 1 GiB available |
| 300-match import dry run | Completes in the 768 MB tools container |
| Disk | Image ≲ 450 MB; staging volumes ≲ 200 MB after tests |

If a limit is too tight (OOM kill, or a container restarting), raise it in `staging.env` and rerun. Record the change.

## 4. Day-to-day commands

```sh
cd /srv/services/draftweaver/staging/deploy/staging
./healthcheck.sh                                                   # status, health, readiness, heartbeat, resources
docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env logs --tail 50 worker
docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env exec -T worker riftlab-server jobs list
```

## 5. Troubleshooting

| Symptom | Check / fix |
| --- | --- |
| `Run ./init-staging-secrets.sh first` or `Refusing: … not the fake staging key` | Run the init script; staging refuses anything but the generated fake key. |
| Build fails pulling images | Network or Docker Hub rate limit; retry later. `docker pull python:3.13-slim postgres:16` separately. |
| `stack ready` fails | `docker compose … ps -a` and `logs migrate api worker`. Port 8773 in use: `ss -ltnp | grep 8773`; change `STAGING_PORT` in `staging.env`. |
| `migrate container exited 0` fails | `logs migrate`; usually PostgreSQL not ready or a wrong password file. `./cleanup.sh --purge` resets staging. |
| Worker `OOMKilled` (`docker inspect -f '{{.State.OOMKilled}}' draftweaver-staging-worker`) | Raise `STAGING_WORKER_MEM` (for example to 768m) and rerun. |
| `worker cannot reach the internet` fails | The worker must be on `draftweaver-staging-backend` only. Inspect: `docker inspect -f '{{json .NetworkSettings.Networks}}' draftweaver-staging-worker`. |
| Readiness shows `worker: stale` | Worker stopped or throttled by the host: `./healthcheck.sh` shows load and memory; heartbeat runs every 5 s in staging. |
| Bulk jobs never run | By design under load: `riftlab-server resources` explains why (`MAX_LOAD_PER_CPU`, `MIN_AVAILABLE_MB`, `MAINTENANCE_WINDOW`). Urgent jobs (priority ≤ 3) always run. |

## 6. Cleanup and rollback

```sh
cd /srv/services/draftweaver/staging/deploy/staging
./cleanup.sh              # stop staging, keep its volumes
./cleanup.sh --purge      # delete staging volumes, networks and image (asks you to type "delete staging")
cd /srv/services/draftweaver && rm -rf staging   # remove the files, including fake secrets and reports
```

Every command above is scoped to the `draftweaver-staging` project and names. Nothing touches the 19 existing
containers, other volumes, or `/srv/services/draftweaver/production`. Rolling back to an earlier package: purge,
extract the older package into `staging/`, run `init-staging-secrets.sh` and `smoke-test.sh` again.
