# Database migration strategy

## Decision: PostgreSQL for the server, SQLite kept for standalone and the desktop cache

PostgreSQL is compatible with the archive model and is the better fit for a multi-user server: concurrent API and worker access, real roles and permissions, `pg_dump` backups, row-level isolation by user and group, advisory locks for job coordination, `jsonb` for provenance and preferences, and `bytea` for raw responses.

It is **not** a drop-in replacement for the current code, because of the ~180 SQLite-specific call sites (document 00). So the migration introduces a storage adapter rather than rewriting the modules:

* `riftlab/sql.py` (new): a DB-API connection wrapper with one dialect interface:
  * placeholder translation `?` → `%s` for psycopg 3;
  * dict-like rows (same access pattern as `sqlite3.Row`);
  * dialect helpers `insert_ignore(table, cols)`, `upsert(table, cols, keys)`, `table_exists(name)`, `advisory_lock(key)` (replaces the `.sync.sqlite3` file lock), `json` and binary column codecs;
  * no `PRAGMA` or `rowid` in shared code. Each use is replaced with an explicit ordinal column or an engine-specific helper.
* Modules move to the adapter one at a time, in dependency order: `archive` → `sync`/`riot` limit tables → `exports` reads → `derived` → `duo_store` → `team` → `coaching` → `workspace` (server copy only). After each module moves, the **entire existing test suite runs against both SQLite and PostgreSQL** (pytest parameterized on a `dialect` fixture; PostgreSQL from a disposable container).
* Alembic gets a new PostgreSQL revision line (`pg_0001_baseline` …) with portable DDL. The SQLite line (0001–0003) stays untouched for standalone archives.

## Schemas

| Schema | Tables (summary) | Owner | Notes |
| --- | --- | --- | --- |
| `archive` | `accounts`, `discoveries`, `scans`, `scan_pages`, `raw_responses` (bytea gzip + sha256), `resources`, `matches`, `participants`, `timeline_frames`, `timeline_deaths`, `import_batches` | worker writes, api reads | Same columns as SQLite; `raw_responses` unchanged byte for byte; `discoveries` keyed by (puuid, region, match_id) so overlapping friends share one detail and timeline |
| `riot` | `api_requests`, `api_limits`, `api_cooldowns`, `jobs`, `job_events`, `worker_heartbeat` | worker | Central scheduler state (document 06) |
| `personal` | `summaries`, `player_rows`, `player_accounts`, training goal versions and blocks (shared copies), live session summaries (opt-in) | worker derives, api reads | Rebuildable from `archive` |
| `social` | `teammate_*`, `duo_*`, `team_*`, `groups`, `group_members`, `group_notes`, `shares` | api | Groups replace the single-owner assumption |
| `app` | `users`, `invitations`, `devices`, `sessions`, `permissions`, `access_log`, `user_riot_accounts`, `preferences` | api | Authentication (document 03) |
| `ref` | `champions`, `patches`, `roles`, `queues` | worker | From Data Dragon and Riot static docs |
| `meta` | `datasets` (provenance), `match_rows`, `aggregates`, `import_batches` | worker | Population data only (future Draftweaver) |

Personal and population data never share tables. `meta.datasets` provenance fields are mandatory (`NOT NULL`).

## Verified import of the existing archive (546 matches)

The import never opens the production file for writing. It works from a consistent copy:

1. **Snapshot:** `sqlite3` online backup API → `/imports/riftlab-<sha>.sqlite3`; record the SHA-256 of the file.
2. **Pre-checks on the copy:** `PRAGMA integrity_check`, foreign-key check, `Archive.validate()` (decompresses every raw response, re-hashes it and re-derives normalized rows), and the 33 regression checks. The import aborts if any fail.
3. **Copy raw responses:** `raw_responses` rows inserted with identical `(match_id, kind, sha256, body_gzip, fetched_at)`; `resources` copied with status and reasons. Inserts are idempotent (`ON CONFLICT DO NOTHING`), so a re-run deduplicates.
4. **Re-derive, do not copy, normalized rows:** `matches`, `participants`, `timeline_frames` and `timeline_deaths` are rebuilt from the raw bytes with the existing parsers. They must equal the SQLite rows exactly; any difference aborts the batch.
5. **Copy state:** `accounts`, `discoveries` (with original ordinals), `scans`, `scan_pages`, Duo/Team tables, `official_rank_observations`; desktop state files (`training`, `workspace` bookmarks and favorites, `live`) go to the owner's user scope only, with private notes marked private.
6. **Provenance:** one `archive.import_batches` row with source path, source SHA-256, schema revision, counts per table, tool version and timestamp. Imported raw rows reference their batch.
7. **Post-checks on PostgreSQL:** row counts per table equal the source; every `raw_responses.sha256` matches the decompressed bytes; `Archive.validate()` through the adapter; the 33 regression checks run against PostgreSQL and must equal the SQLite results value for value; a set comparison of `(match_id, kind, sha256)` between source and target.
8. **Report:** a signed-off JSON report stored in the batch row and in `/backups/import-reports/`.

Expected counts for the current archive: 546 matches, 546 stored details, 546 stored timelines, 1,092 raw responses, 6,338 participants, 180,560 timeline frames.

## Rollback

* The production SQLite archive is never modified, so standalone mode keeps working throughout.
* The PostgreSQL import runs in one transaction per stage. A failed stage rolls back, and `import_batches` records the failure.
* A completed import can be removed by dropping the database (it is new) or by deleting rows by `import_batch_id`.
* Before every server schema migration, `backup --pre-migration` writes a dump; rollback restores it into a fresh database (document 05).
