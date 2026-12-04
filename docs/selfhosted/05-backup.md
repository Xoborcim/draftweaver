# Backup and recovery strategy

## What is backed up

| Data | Method | Frequency |
| --- | --- | --- |
| Central PostgreSQL (archive incl. raw responses, personal, social, app, meta, ref) | `pg_dump --format=custom` from the `backup` container | Daily 04:00, plus before every migration and every import |
| Raw-response integrity manifest | `(match_id, kind, sha256)` list exported with each dump | Same as dump |
| Population meta datasets | Included in the dump; large imported source files (for example Draftweaver `data.json`) kept as read-only originals with SHA-256 | On import |
| Server configuration | `.env`, Compose files (no secrets) | On change (Git) |
| Desktop local data (cache, live sessions, private notes, settings) | Desktop "backup now" and scheduled local backups (SQLite online backup API) to `%APPDATA%\RiftLab\backups` | Daily while running; before desktop migrations |

**Never included:** `/srv/riftlab/secrets`, the Riot key, token pepper, device tokens, Windows Credential Manager entries.

## Storage and retention

* Backups go to `/srv/riftlab/backups`, on a different disk or dataset than `pgdata`. An optional second copy goes to another homelab machine or NAS (rsync over the tailnet).
* Retention (configurable): 14 daily, 8 weekly, 6 monthly. Pre-migration and milestone points are **protected**
  (`backup create --protect REASON`): never pruned until an operator explicitly unprotects them (`09-m2-operations.md`).
* Every dump has a manifest: tool version, schema revision, row counts per table, raw-response count and hash list digest, start and end time, file SHA-256. Optional encryption with `age` to a key held off the server.

## Verification (automatic, after every dump)

The `backup` service restores each new dump into a throwaway database (`riftlab_verify_<timestamp>`) on the same Postgres instance. It then compares row counts with the manifest, checks every raw-response hash, runs the archive validation and the production regression checks for the owner account, and drops the throwaway database. The result is written to the manifest and shown under Admin → Backups. A failed verification raises a health warning.

## Commands (documented in the operations guide)

```
docker compose exec backup riftlab-server backup now                 # manual backup + verification
docker compose exec backup riftlab-server backup list
docker compose exec backup riftlab-server backup verify <file>
docker compose exec backup riftlab-server restore <file> --into riftlab_restore   # never overwrites the live DB
docker compose exec api riftlab-server admin switch-database riftlab_restore      # explicit cut-over, after review
```

Restores always go into a new database. Switching the live database is a separate, explicit administrator step, and the previous database is kept until deleted manually.

## Restore drills

Tests restore into isolated containers (CI and a local `compose -f compose.test.yml` stack): restore, validate, compare against the source manifest, and run the API smoke tests against the restored database. The production database is never the restore target in a test.
