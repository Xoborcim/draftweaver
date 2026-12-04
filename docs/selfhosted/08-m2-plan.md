# M2 implementation plan (not started)

**Gate:** M2 starts only after the homelab staging run (`deploy/staging/smoke-test.sh`) reports `STAGING ACCEPTANCE: PASSED` with `failed: 0`, and its resource report has been reviewed against the targets in `deploy/staging/README.md`. Production is not created before M2's own staging pass.

## Hardware profile and what is already in place

Host: i7-2620M (2 cores / 4 threads), 7.6 GiB RAM shared with Ollama, Nextcloud, Vaultwarden and about 16 other containers; services SSD with about 105 GB free.

| Requirement | Status |
| --- | --- |
| Configurable CPU and memory limits | Done in staging Compose (`STAGING_*_MEM`, `STAGING_*_CPUS`); defaults PostgreSQL 1 GB, API 512 MB, worker 512 MB; PostgreSQL tuned for 1 GB |
| Bounded worker concurrency | Done: `RIFTLAB_WORKER_CONCURRENCY` (default 1, max 4) |
| No simultaneous expensive workloads | Done: exclusive kinds (`derive_analytics`, `meta_aggregate`, `backfill`, `backup`, `db_check`) never overlap |
| Backpressure under host load | Done: bulk jobs (priority > `URGENT_PRIORITY`, default 3) pause when load per CPU > 1.5, available memory < 768 MB, or the worker exceeds 85% of its memory limit; heartbeat reports `throttled` |
| Maintenance windows | Done: `RIFTLAB_MAINTENANCE_WINDOW` ("HH:MM-HH:MM" UTC) restricts bulk work |
| Post-game first | Done: priority ordering; urgent work ignores backpressure and windows |
| Graceful shutdown and restart recovery | Done: SIGTERM finishes the current step; heartbeat thread; job loop survives database restarts |
| Efficient batch writes | Done for imports (batched `ON CONFLICT DO NOTHING`); M2 extends it to sync |
| Resumable collection | M2 (below) |
| Incremental analytics and persistent caching | M2 (below) |

Priorities used from M2: 0 post-game sync · 1 user-requested recent sync · 2 tracked friend sync · 3 rank observations and metadata · 5 historical backfill · 7 derived analytics refresh · 8 validation and backups · 9 population meta collection (future, Draftweaver).

## Work items

1. **Full central archive migration.** Production import with the verified dry-run pipeline (all 33 checks, byte-identical raw responses), run in a maintenance window, with a pre-import backup. Adds Duo/Team/teammate tables and official rank observations to the import. The desktop archive stays untouched as the standalone fallback.
2. **Duo Lab persistence.** `teammate_accounts`, `teammate_appearances`, `teammate_aliases`, `teammate_preferences`, `duo_*` snapshots and recurring groups as server tables keyed by owner. Indexing becomes incremental (only new matches), never a full rebuild.
3. **Team Lab persistence.** `team_members`, owner preferences and rank observations; tracked members become server users' Riot accounts.
4. **Tracked friend identities.** `app_riot_accounts(user_id, puuid, platform, region, confirmed_by, confirmed_at)`, with PUUIDs never leaving the server; desktops see salted account keys. Identity claims are confirmed by an administrator (no RSO with a Personal key).
5. **Desktop settings migration.** One-time, opt-in upload of selected settings (roles, champion focus, sharing defaults). Machine-specific settings stay local.
6. **Training goals.** Goal versions and blocks stay local by default; the user chooses whether to share them with a group. The server stores shared copies with version history.
7. **Bookmarks.** Personal bookmarks sync to the user's own server space, private to the user by default.
8. **Notes.** Private notes never leave the desktop unless the user shares a specific note; shared notes are stored with author and group scope.
9. **Live session records.** Raw live samples stay local. Optional upload of a post-game summary only (own values and milestone outcomes, no other players' names), linked after reconciliation.
10. **Automatic backup service.** `backup` worker kind (exclusive, priority 8, maintenance window): `pg_dump -Fc` to the backup directory on a separate dataset, manifest with row counts and the raw-response hash digest, 14/8/6 retention.
11. **Verified restoration.** After each backup, restore into a throwaway database, compare counts and hashes, rerun the regression checks, then drop it. `restore` never targets the live database; switching databases is a separate admin step.
12. **Incremental server-side synchronization.** The worker owns the Riot client and key; it uses persisted rate-limit windows and Retry-After (existing `riot.py`), global token buckets per region and method, and resumable cursors per account (`scans` table) so restarts continue where they stopped. Matches shared by friends are fetched once.

### Incremental analytics and caching (required by the hardware)

* Per-match summaries are derived once when a match's raw responses arrive (the desktop's `derived` cache logic, moved server-side) and stored with the source hashes; a new match never triggers a full recomputation.
* Aggregates (career, champion, role, duo, group) are maintained incrementally: add the new match's contribution to stored counters and sums, and recompute Bayesian and interval statistics from those sufficient statistics on read.
* Cached query results are keyed by (subject, filters, archive generation), invalidated only when the subject gains new matches.
* Full rebuilds run only on explicit admin request or derivation-version changes, as an exclusive priority-7 job inside the maintenance window.
* Population meta (Draftweaver, later) gets its own tables and incremental aggregates; personal analytics never read it.

## What stays local and what is shared

| Data | Desktop (local) | Homelab (shared) |
| --- | --- | --- |
| Riot API key | Never | Worker only |
| Raw Riot responses and normalized archive | Read-through cache | Source of truth |
| Personal analytics, Match Explorer data | Cache | Computed and served |
| Duo/Team Lab, groups, tracked friends | Cache | Source of truth |
| Training goals and blocks | Source of truth | Copy only if shared |
| Private notes | Source of truth | Never, unless a note is shared |
| Shared notes, group notes | Cache | Source of truth |
| Bookmarks and favorites | Cache | User's private space |
| Live samples, events, overlay settings, compliance gates | Always local | Never |
| Live post-game summaries | Source | Only if shared |
| Local League Client and Live Client data | Always local | Never |
| Draftweaver population data | Cached snapshots | Separate meta tables (later) |

## M2 acceptance

* Dual-engine test suite, including new repositories for every migrated module.
* Production-archive import dry run, then real import in staging with synthetic plus copied-archive data (the copy never leaves the homelab's staging volume and is deleted afterwards).
* Backup → verified restore drill in isolation.
* Staging resource report under a simulated week of friend syncs, with all Riot calls replaced by recorded synthetic responses. Staging never gets the real key.
* Only then a separate production deployment plan for `/srv/services/draftweaver/production` (loopback 8774, tailnet 8454 through the dedicated Tailscale sidecar).
