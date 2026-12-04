# M1 — server foundation: operations, development and rollback

Status: **implemented and verified natively on Windows; Docker Compose files written and statically checked, but not yet started under Docker** (Docker is not installed on the development PC). Not deployed to the homelab. M2 not started.

## What M1 contains

| Area | Implementation |
| --- | --- |
| Application | `riftlab/server/` package; `riftlab-server` command (`api`, `worker`, `migrate`, `health`, `worker-check`, `ping-worker`, `import-dry-run`, `secrets-check`) |
| API | FastAPI with only `/v1/health` (liveness) and `/v1/ready` (database, migrations at head, fresh worker heartbeat). No private data and no Riot passthrough before authentication (M3). OpenAPI and docs disabled. |
| Worker | Heartbeat, persistent priority job queue (`job_queue`), atomic claiming, retry with backoff (30 s, 2 min, 10 min; 3 attempts), cancellation, graceful SIGTERM shutdown. M1 job kinds: `ping`, `db_check`; any other kind fails explicitly. |
| Configuration | `RIFTLAB_*` environment variables (`deploy/.env.example`). Secrets only from files in `RIFTLAB_SECRETS_DIR`: `postgres_password`, `token_pepper`, `riot_api_key`. On Linux, files readable by group or others are refused. Passwords in `RIFTLAB_DATABASE_URL` are refused. |
| Riot key boundary | `ServerConfig.riot_api_key()` works only in the worker role. Compose gives the `riot_api_key` secret to the worker only; the API publishes the only port and never receives the key. |
| Logging | One JSON object per line; messages and fields are sanitized (Riot keys, bearer tokens, `X-Riot-Token`, database URL passwords, PUUID-like strings, and any field named like a secret). |
| Database | SQLAlchemy Core schema (`riftlab/server/db/schema.py`), connection lifecycle and dialect operations (`database.py`), separate Alembic line (`server_alembic_version`, revision `s0001_baseline`). |
| Import dry run | `riftlab/server/importer.py` (described below). |
| Deployment | `deploy/Dockerfile` (non-root, healthcheck), `deploy/compose.yml` (postgres 16, one-shot migrate, api, worker; internal backend network; read-only containers with all capabilities dropped), `deploy/compose.test.yml` (throwaway volume, loopback port), `deploy/init-secrets.sh`, `.dockerignore`. |

## Database abstraction: approach and coverage

No string rewriting. New server code uses SQLAlchemy Core, whose drivers bind parameters natively. The places where engines differ are explicit functions with one implementation per dialect, tested on both:

| Concern | Handling |
| --- | --- |
| Parameter binding | SQLAlchemy Core statements; never string-formatted values |
| Transactions | `Database.transaction()` (commit or roll back as a unit); SQLite uses `BEGIN IMMEDIATE` to serialize writers |
| Conflicts and upserts | `insert_ignore` and `upsert` via the PostgreSQL and SQLite `ON CONFLICT` insert constructs; inserted rows counted with `RETURNING` |
| Dates and times | Server events `DateTime(timezone=True)` in UTC; archive times keep Riot epoch milliseconds (`BigInteger`) unchanged |
| Booleans | `Boolean` for server flags; archive 0/1 flags stay `Integer` so imported values compare exactly |
| JSON | `JSON` type (PostgreSQL `json`; SQLite text) |
| Binary | `LargeBinary` (`bytea` / `BLOB`), byte-identical gzip |
| Generated IDs | `BigInteger` identity (Integer rowid alias on SQLite) |
| Engine-specific functions | `claim_next_job`: PostgreSQL `FOR UPDATE SKIP LOCKED`; SQLite write lock. Anything else raises `UnsupportedDialect`. |
| Schema migrations | Alembic `s0001_baseline`; a test fails if the declared schema and the migrated database drift |
| Connection lifecycle | PostgreSQL pool (pre-ping, recycle 30 min); SQLite one connection per checkout with WAL and a busy timeout |
| Concurrency | Tested with four threads draining 40 jobs: no job is claimed twice on either engine |

The existing desktop modules (≈180 SQLite call sites) are unchanged. They will move to repository methods module by module from M2 onwards, with the same dual-engine tests.

## Import dry run (verified)

Run against isolated targets only: an embedded PostgreSQL 16.15 instance and a separate SQLite file, both throwaway. Source: the production archive, opened read-only (SHA-256 `e773ca87…95e7`, unchanged after every run).

| Check | Result |
| --- | --- |
| Source pre-checks | Archive validation passed (1,092 raw versions); 33/33 regression checks passed |
| Re-derived from raw bytes, equal to stored rows | matches 546, participants 6,338, timeline frames 180,560, timeline deaths 43,536 |
| Loaded and read back (source = target) | accounts 1, discoveries 546, raw responses 1,092, resources 1,092, plus all normalized tables |
| Raw responses | 0 checksum or byte mismatches |
| Owner discoveries, queue classification, dates, participant mappings | Identical |
| 33 regression checks on a SQLite archive rebuilt purely from target rows | All passed; every observed value identical to the source |
| Re-run | Inserts 0 rows (idempotent deduplication) |
| Engines | PostgreSQL and SQLite, both `verified`, 0 discrepancies |

Command (any isolated database):

```powershell
$env:RIFTLAB_DATABASE_URL = "postgresql+psycopg://user@127.0.0.1:5432/riftlab_dryrun"
.\.venv\Scripts\riftlab-server.exe migrate
.\.venv\Scripts\riftlab-server.exe import-dry-run "C:\path\to\riftlab.sqlite3" --workdir "$env:TEMP\riftlab-import" --report "$env:TEMP\riftlab-import\report.json"
```

Exit code 0 means verified; 2 means discrepancies, which are listed in the report. Duo and Team tables, desktop state files and population data are not part of this dry run (M2 and later).

## Development environment (Windows, no Docker)

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[test,server,pgtest]"
.\.venv\Scripts\python.exe -m pytest -q
```

`pgtest` installs `pixeltable-pgserver` (embedded PostgreSQL binaries). The server tests create one throwaway PostgreSQL cluster per test session and a fresh database per test, and skip only the PostgreSQL cases if the package is missing.

## Homelab staging

The first Docker run happens on the homelab staging stack: see [deploy/staging/README.md](../../deploy/staging/README.md). Build the package with `.venv\Scripts\python.exe deploy\build_package.py`.

## Homelab production deployment (not done; after M2 staging)

```sh
git clone <private repo or copy> riftlab && cd riftlab/deploy
cp .env.example .env            # set RIFTLAB_BIND to the host's Tailscale IPv4
./init-secrets.sh               # creates postgres_password and token_pepper; prompts for the Riot key
docker compose build
docker compose up -d
docker compose ps               # postgres healthy, migrate exited 0, api and worker running
curl -s http://<tailscale-ip>:8443/v1/ready
docker compose exec worker riftlab-server ping-worker
```

Isolated test stack on the same host: `./init-secrets.sh --test` in a separate checkout, then `docker compose -f compose.yml -f compose.test.yml -p riftlab-test up -d` (port 18443 on loopback, throwaway volume).

Required before first deploy: install Docker Engine with Compose v2 and Tailscale, then follow the host checklist in `01-deployment.md`. The Compose stack still has to be started for real once Docker is available.

## Rollback

* Nothing in M1 touches the desktop application or the production SQLite archive. The desktop continues to run v0.4.0-rc.1 code paths unchanged.
* Code: check out `v0.4.0-rc.1` (or `feature/live-collector-overlay`). The M1 commit is isolated on `feature/selfhosted-architecture`.
* Server data: the server database is new. Stop the stack and remove the `pgdata` volume (`docker compose down -v`) to return to nothing. Import batches are recorded in `archive_import_batches` and can be deleted by batch ID.
* Dependencies: the `server` and `pgtest` extras are optional; the desktop install (`pip install -e ".[test]"`) is unaffected.

## Architecture changes compared with the design documents

1. **Table prefixes instead of PostgreSQL schemas** (`archive_*`, `job_queue`, `server_*`), so one declaration serves SQLite and PostgreSQL. Separate schemas can be introduced later with a migration.
2. **SQLAlchemy Core replaces the planned hand-written `sql.py` adapter.** Same intent (explicit dialect operations, native binding), less custom code, and it integrates with Alembic.
3. **PostgreSQL 16** pinned (the version used in testing) instead of 17.
4. **A one-shot `migrate` service** runs before the API and worker start.
5. **The backup service moves to M2** together with backup verification.

## Shared definitions for later Draftweaver integration (no coupling in M1)

| Concept | RiftLab today | Recovered Draftweaver | Shared definition to adopt |
| --- | --- | --- | --- |
| Champion | Numeric `championId` and Match-V5 `championName` | Data Dragon string key (`Kaisa`) | `ref.champions(key, id, name, ddragon_version)` built from Data Dragon; both engines map through it |
| Patch | `patch` = major.minor from `gameVersion` | `patchOf(version)` = major.minor | major.minor string; Data Dragon version resolved separately (as in `assets.resolve`) |
| Region | Platform `NA1` plus routing region `americas` | Lowercase platform `na1` | Platform IDs upper-case canonical, plus routing table; lower-case accepted on import |
| Queue | Numeric queue IDs (420, 440, …) | `solo`, `flex`, `clash` | Numeric IDs canonical; Draftweaver names as aliases (420, 440, 700) |
| Role | Match-V5 `teamPosition` | Same five values | Identical (`TOP`, `JUNGLE`, `MIDDLE`, `BOTTOM`, `UTILITY`) |
| Provenance | `archive_import_batches` | `meta.source`, `generatedAt`, `coverage`, `cohortMethod`, `collection` | Future `meta_datasets` table with mandatory source, patch, regions, cohorts, queues, roles, sample size, collection window, refresh time and method; personal and population tables never mix |

The recovered Draftweaver dataset is not imported into any server database.

## Secret ownership model (0.5.0.dev2, after the first homelab run)

The first Docker run on the homelab (dev1) failed: the image ran as UID 999 while the 0600 Compose secret files
belonged to the host user (UID 1000), so `migrate` could not read `postgres_password`. Compose file secrets are bind
mounts that keep the host owner and mode; their `uid`/`gid`/`mode` options do not apply outside Swarm.

Fix (validation unchanged, nothing loosened): the init scripts record the non-root deployment user's numeric
UID/GID (`staging.ids.env` for staging, `.env` for production). The image is built with those IDs, and the app
containers run as them (`user:` in Compose; required values). `riftlab-server preflight --role …` runs automatically
before `migrate`, `api` and `worker`, and `deploy/staging/preflight.sh` checks the host, the image and the volumes. They
report ownership or mode mismatches, missing or forbidden secrets per role, and unwritable directories, with exact
fixes and without revealing contents. PostgreSQL keeps the official image's root-then-`postgres` model. pip downloads
now retry with bounded timeouts. Details, the trade-offs and the dev1 upgrade path are in
[deploy/staging/README.md](../../deploy/staging/README.md).

## Container filesystem ownership audit (0.5.0.dev3)

dev2 passed every secret check on the homelab but the tools container's `/work` tmpfs was mounted root-owned
(Docker creates tmpfs mounts as root unless `uid`/`gid`/`mode` are passed), hiding the image's `/work`. dev3 mounts it
as `/work:size=512m,uid=${RIFTLAB_UID},gid=${RIFTLAB_GID},mode=0750`. Every path below was then audited in both
`deploy/staging/compose.staging.yml` and `deploy/compose.yml`. "App UID" means `RIFTLAB_UID:RIFTLAB_GID`, the
deployment user. All app containers run with `read_only: true`, `cap_drop: [ALL]` and `no-new-privileges`.

| Path | Services | Runtime UID/GID | Expected owner / mode | Created by | Hides image dir? | dev2 state |
| --- | --- | --- | --- | --- | --- | --- |
| `/run/secrets/*` | migrate, api, worker, tools (per role) | App UID | App UID, 0600 (dir on host 0700) | Host (init script), bind mount | n/a | Correct; reuse |
| `/tmp` | migrate, api, worker, tools | App UID | root, 1777 (sticky, shared scratch) | Docker tmpfs | Yes (empty in image) | Ephemeral |
| `/work` | tools | App UID | App UID, 0750 | Docker tmpfs with `uid`/`gid`/`mode` (**fixed in dev3**) | Yes (image: App UID 0750) | Ephemeral |
| `/data` | worker | App UID | App UID, 0750 | Docker named volume, populated from the image directory on first use | Yes; ownership copied from image | Created by dev2 image as App UID; reuse |
| `/backups` | worker (staging bind) | App UID | App UID, 0750, never world-writable | Host (`init-staging-secrets.sh`) | Yes | Correct; reuse |
| `/var/lib/postgresql/data` | postgres | `postgres` (image) | `postgres`, 0700 | Docker named volume, initialized by the official image | Yes | Reusable with the same `staging-secrets/` |
| `/app` (WORKDIR, HOME) | all app services | App UID | root, read-only | Image | No | Nothing writes here: bytecode disabled (`PYTHONDONTWRITEBYTECODE`), no caches at runtime |
| `/backups`, `/work` (image dirs, not mounted) | production worker / api | App UID | App UID 0750 but on the read-only root | Image | — | Unused until M2; preflight checks `/backups` only when it is a mount |
| `reports/`, `staging-backups/` (host) | smoke test, preflight | Host user | Deployment user | Host | — | Correct |

Other findings: migrations need no writable directory (Alembic runs from the installed package; SQLite fixtures in the
tools container write to `/work`, SQLite temp files fall back to `/tmp`). Production has no tools service and no
tmpfs besides `/tmp`, so the `/work` defect affected staging only. Imports, exports and reports inside containers
go to `/work` (tools) or are returned to the host by `cat`; nothing writes to a cache directory.

New checks: host preflight verifies the rendered Compose `/work` tmpfs options for the recorded UID/GID; container
preflight rejects world-writable private directories (`/work`, `/data`, `/backups`), explains root-owned tmpfs mounts
and checks `/backups` when mounted; the smoke test verifies `/work` ownership and mode and `/backups` writability.
A regression test fails if any future tmpfs or volume in either Compose file is not owned by the runtime user or not
covered by preflight.

## M1 homelab validation (0.5.0.dev3) — passed

Grobert deployed `draftweaver-staging-0.5.0.dev3-bb783d6.tar.gz` on the Debian 13 homelab (Dell Precision M4600,
i7-2620M, 7.6 GiB, Docker 26.1.5, Compose 2.26.1, deployment identity 1000:1000). **All 37 smoke checks passed, with
no failures and no skipped checks.** M1 is approved.

| Area | Result |
| --- | --- |
| Host preflight | 16/16 |
| Container preflight | 22/22 |
| Identity | migrate, API, worker and tools run as 1000:1000; PostgreSQL as its own non-root user |
| Hardening | Read-only application filesystems; all capabilities dropped; secrets mode 0600 |
| Secret isolation | API receives only `postgres_password` and `token_pepper`; only the worker receives the (fake) Riot key |
| Network | Worker cannot reach Riot or the internet; PostgreSQL has no published port; API on 127.0.0.1:8773 only |
| Coexistence | Existing homelab services unaffected; production storage untouched |

| Measurement | Value |
| --- | --- |
| Available RAM before deployment / with staging running / minimum during import | 6.04 GB / 5.84 GB / 5.56 GB |
| Swap used | none |
| Idle memory: PostgreSQL / API / worker | 40 MB / 62 MB / 47 MB |
| 400 synthetic jobs | 20 s |
| 300-match synthetic import | 24 s, zero checksum failures |
| Peak system load / CPU temperature | 1.84 / 78 °C |

The staging footprint (about 200 MB including the import peak) is far inside the configured limits
(PostgreSQL 1 GB, API 512 MB, worker 512 MB), which stay unchanged.

**Closeout fix.** A fresh extraction has no `reports/` directory (archives and Git do not carry empty directories), and
the dev3 upgrade path skipped `init-staging-secrets.sh`, so the host preflight failed until `reports/` was created by
hand. `deploy/staging/ensure-staging-dirs.sh` now creates it (mode 700, owned by the deployment user; ownership passed
explicitly when run as root) and is called by `init-staging-secrets.sh`, `preflight.sh` and `smoke-test.sh`. A
clean-extraction regression test builds the package, extracts it and checks that the directory is created.

Checkpoint: tag `v0.5.0-m1` marks this verified infrastructure milestone. It is **not** a production release: there is
no central archive, no authentication and no production deployment yet.
