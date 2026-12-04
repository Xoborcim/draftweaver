# Self-hosted RiftLab — architecture audit and target design

Status: **design, not implemented.** Baseline: `v0.4.0-rc.1` (71 Python tests, 7 Node tests, 33/33 production regression checks, archive validation clean). The Phase 3–4 live features are simulator-validated only; no real game has been observed.

Documents in this folder:

| # | Document | Contents |
| --- | --- | --- |
| 00 | this file | Audit, target architecture, Draftweaver readiness |
| 01 | [deployment](01-deployment.md) | Docker Compose design for a Linux homelab |
| 02 | [database migration](02-database-migration.md) | PostgreSQL decision, schemas, verified archive import, rollback |
| 03 | [security and authentication](03-security-auth.md) | Threat model, Tailscale plus application auth, Riot key handling |
| 04 | [API contract](04-api-contract.md) | Versioned endpoints between desktop and server |
| 05 | [backup and recovery](05-backup.md) | Schedules, retention, restore drills |
| 06 | [roadmap](06-roadmap.md) | Milestones, scheduler design, tests, rollback per step |
| 07 | [M1 operations](07-m1-operations.md) | What M1 built, verification results, development, deployment, rollback, design changes |
| 08 | [M2 plan](08-m2-plan.md) | Remaining M2 work, hardware-aware scheduling, local versus shared data |
| — | [Staging guide](../../deploy/staging/README.md) | Homelab staging package, commands, smoke test, troubleshooting, cleanup |

## 1. Audit of the current system

### Components

| Layer | Technology | Notes |
| --- | --- | --- |
| Desktop shell | Electron 44, React 19, esbuild | `desktop-main.ts` spawns the Python backend on an ephemeral loopback port with a per-launch session secret; renderer sandboxed with context isolation; `rlasset:` protocol for images. |
| Local backend | FastAPI + uvicorn (Python 3.13) | `desktop_server.py`, single process, one user. |
| Archive engine | Python `sqlite3`, Alembic 0001–0003 | `archive.py`, `sync.py`, `riot.py` (HTTPX client, persisted rate-limit windows and Retry-After), `exports.py`. Raw Riot responses stored as gzip bytes keyed by SHA-256; normalized rows are reproducible from raw bytes (`Archive.validate`). |
| Analytics | Pure Python over archive rows | `analytics.py`, `report.py`, `ranked_metrics.py`, `profiles.py`, `match_detail.py`, `duo*.py`, `team.py`, `coaching.py`. |
| Local state files | SQLite | `derived-cache.sqlite3` (summaries, salted player keys), `workspace.sqlite3`, `training.sqlite3`, `live.sqlite3`, `ddragon/` cache. |
| Live features | Python + Electron | `live_*.py`, overlay window; local Live Client Data API only. |
| Credentials | Windows Credential Manager | `win_credentials.py`; key read only by the Python process. |

### Coupling findings that drive the migration

* About 180 SQL call sites use SQLite DB-API conventions: `?` placeholders, `INSERT OR IGNORE`/`OR REPLACE`, `PRAGMA`, `rowid`, `sqlite_master`, `sqlite3.Row`, and a lock implemented as a second SQLite file (`db.sync_lock`). Heaviest modules: `archive.py` (27), `live_store.py` (23), `derived.py` (22), `duo_store.py` (18), `workspace.py`, `coaching.py` (16 each).
* Alembic exists, but revision 0001 replays SQLite DDL text (`COLLATE NOCASE`, `BLOB`), so it is not portable as-is.
* The archive is engine-independent where it matters: raw bytes plus deterministic normalization (`models.detail_from`, `timeline_from`) mean any target database can be rebuilt and checked against the source byte for byte.
* Single-tenant assumptions: `Settings.riot_id` is one configured owner, `Archive.account()` resolves that owner, Duo/Team key everything to `owner_puuid`, and analytics read "the account". Multi-user operation needs an explicit "subject account" parameter instead of the global setting.
* Desktop-only assumptions: the backend trusts one Electron parent through a launch secret, and the Riot key comes from Windows Credential Manager.
* `riot.RiotClient` already honours Riot's application and method limits and Retry-After, but each process and region keeps its own view. A server needs one scheduler that owns all Riot traffic.

### Overlap with the recovered Draftweaver snapshot

A copy of the Draftweaver workspace was recovered from Cursor's snapshot cache to `C:\Users\sebsp\Projects\Draftweaver-recovered-snapshot-2026-11-23` (untouched, with SHA-256 sums). It is a dependency-free JavaScript front end with a Python standard-library collector and server. It has its own Riot client, DPAPI key storage, pacing, an LCU reader and a `matches(id, body)` cache of normalized player rows. `dist/data.json` holds 25,000 patch-16.23 matches (champion, team, role and win per player; ladder cohorts NA1/EUW1/KR/OC1), and `data.status.json` reports 39,969 collected. The full `.cache/rift-draft.sqlite3` and Git history are not in the snapshot. As instructed, nothing has been integrated or rebuilt; the plan below only reserves space for it.

## 2. Target architecture

```
                         Tailscale tailnet (private)                      Linux homelab (Docker Compose)
┌───────────────────────────┐    HTTPS + bearer device token    ┌───────────────────────────────────────────────┐
│ Windows desktop (each user) │ ─────────────────────────────────▶ │ api      FastAPI: auth, groups, analytics, archive │
│ Electron UI (existing views)│ ◀───────────────────────────────── │          read APIs, job submission                 │
│ Local Python sidecar:       │        JSON, cached locally        │ worker   scheduler + Riot client (only holder of │
│  · offline cache (SQLite)   │                                    │          the key), sync, backfill, meta, derive  │
│  · Live Client collector    │                                    │ postgres archive · personal · meta · app schemas │
│  · LCU reader (later)       │                                    │ backup   pg_dump + raw export, retention         │
│  · milestones, overlay      │                                    └───────────────────────────────────────────────┘
└───────────────────────────┘   127.0.0.1 only: League client, Live Client API (never reachable from the server)
```

### Responsibilities

| Concern | Homelab | Desktop |
| --- | --- | --- |
| Riot API key, rate limiting, all Riot Web API calls | ✓ (worker only) | never |
| Shared archive (raw + normalized), deduplicated across accounts | ✓ | read-through cache |
| Personal analytics, Match Explorer data, Duo/Team Lab, groups | ✓ computes and serves | renders; caches responses |
| Population meta datasets (future Draftweaver) | ✓ separate schema | cached snapshots |
| Backups | ✓ | local cache export only |
| League Client API, Live Client API, overlay, milestone evaluation | — | ✓ |
| Private notes | — (unless explicitly shared) | ✓ |
| Training goals, live session summaries | stored if the user opts to share | ✓ source of truth |

### Standalone mode

Kept as a supported mode: the desktop runs the existing local backend with its own SQLite archive and key, exactly as today (v0.4.0-rc.1 behaviour). Server mode is selected in onboarding. Both modes call the same analytics code; only the storage adapter and key holder differ. This is also the rollback path.

### Reuse strategy

* Analytics, match detail, Duo/Team Lab and coaching code is reused unchanged in logic. It gains an explicit `subject` (the Riot account being viewed) and a storage adapter (`riftlab/sql.py`, see document 02) instead of new implementations.
* `riot.RiotClient` is reused inside the worker behind a shared scheduler.
* The Electron UI keeps its views. The preload bridge gains a "server" transport. Requests still go through the main process, which attaches the device token, so the renderer never sees secrets.
* Live collection, overlay and milestones stay local and unchanged. Only post-game summaries (opt-in) and "please sync my last match" requests go to the server.

## 3. Draftweaver integration readiness

* Separate PostgreSQL schema `meta` for population statistics, with a mandatory provenance record per dataset: source, patch, region, rank cohort, queue, role coverage, sample size, collection window, refresh time and calculation method. Personal tables never feed `meta`, and `meta` never feeds personal analytics.
* Shared reference tables (`ref.champions`, `ref.patches`, role mapping) used by both, populated from Data Dragon.
* A `meta.import_batches` path that can load Draftweaver's `data.json` format verbatim later, preserving its own provenance fields, without recollection.
* Planned merges, in order: meta statistics → matchup explorer → manual draft analysis (offline, explainable, configurable weights) → personal champion statistics in draft → friend-group pairing evidence → local champion-select reader (desktop side, read-only, behind gates).
