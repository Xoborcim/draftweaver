# M2 operations: central archive, server analytics, privacy boundaries and backups

Server version 0.6.0.dev3, schema `s0002_central_archive`. Everything here was developed and tested against synthetic
fixtures and an isolated copy of the desktop archive; the original archive was opened read-only and never modified.
Authentication is M3: **no endpoint in this version serves archive, analytics or social data**. The API still exposes
only `/v1/health` and `/v1/ready`.

## 1. Central archive

### Schema (`s0002_central_archive`, forward-only, additive)

`s0001_baseline` now creates exactly the twelve M1 tables (`BASELINE_TABLES`); `s0002` adds the M2 tables and two
indexes without touching M1 rows (tested: an `s0001` database with jobs and accounts upgrades in place, on SQLite and
PostgreSQL).

| Group | Tables | Kind |
| --- | --- | --- |
| Riot source records | `archive_accounts`, `archive_discoveries`, `archive_raw_responses` (gzip bytes + SHA-256), `archive_resources`, `archive_matches`, `archive_participants`, `archive_timeline_frames`, `archive_timeline_deaths` | Source |
| Sync metadata | `archive_scans`, `archive_scan_pages` | Source |
| Owner choices | `archive_teammate_accounts`, `archive_teammate_preferences` (no notes column), `archive_team_members`, `archive_team_owner_preferences`, `archive_official_rank_observations` | Source (owner-private) |
| Duo Lab index | `archive_teammate_appearances`, `archive_teammate_aliases`, `archive_recurring_groups` | **Derived**: regenerated from raw details, never imported |
| Analytics caches | `derived_match_summaries`, `derived_player_rows`, `derived_player_accounts`, `derived_analytics_cache` | **Derived**: regenerable at any time |
| Import bookkeeping | `archive_import_batches`, `archive_import_progress`, `archive_owner_state` | Provenance, resume, cache generations |

Raw Match-V5 detail and timeline responses are stored byte-identical (same gzip bytes, same SHA-256), so every field
Riot returned remains available to future features (for example RCS, `docs/rcs/relative-contribution-score.md`)
without recollection.

### Import (`riftlab-server import`, worker kind `archive_import`)

1. Hash the source file, copy it with SQLite's online backup API (source opened `mode=ro`), validate the copy
   (decompression, hashes, normalized rows reproduce from raw bytes) and run the 33 regression checks.
2. Load table by table in bounded chunks (`--chunk-rows`, default 2000), one transaction per chunk, recording progress
   per source SHA-256 and table. An interrupted or cancelled import resumes at the next chunk; completed tables are
   skipped.
3. Merge rules: immutable rows insert-or-ignore; accounts take the newer `resolved_at`; resources take the newer
   `checked_at` but a `stored`/`invalid` resource is never downgraded; scans take the larger offset; owner choices
   already on the server are authoritative after the first import. **An older source never replaces newer server rows.**
4. Regenerate the Duo Lab index for the archive's owners from verified raw details and compare it with the source's
   own index (must be identical).
5. Verify every source row in the target (missing, differing, kept-newer), re-hash raw responses, recompute the 33
   regression checks **from the server database** through the compatibility layer and require equality with the source.
6. Bump each owner's generation (cache invalidation) and record the batch with its report.

### Overlapping archives (since the overlap fix)

The shared server receives repeated imports, older and newer snapshots of one account, and friends' archives that
contain the same matches. Each match stays **one canonical record** (matches, participants, frames, raw responses and
resources keyed by match); every account keeps its own discovery rows, so account-to-match relationships are
preserved. Verification compares **equivalent cohorts**, never a snapshot with the owner's whole server history:

* **Row checks**: content columns must be identical. Per-archive provenance (discovery `ordinal`, raw `fetched_at`)
  keeps the first import's value and is reported as `provenance_differs`. Conflicting owner choices keep the server
  copy and are reported as `kept_server_choice`. Newer accounts, resources and scans are reported as `kept_newer`.
* **Duo Lab** (`riftlab.server.import_verify`): on the source's own candidate matches, server appearances must equal
  a derivation from the source's raw details exactly (by teammate PUUID). The server's whole index for the owner must
  equal a fresh derivation from the server's raw details, and its recurring groups a recomputation. Every source alias
  range must lie within the server's. A stale desktop index (not refreshed after a sync) is reported; a source row that
  the raw details contradict is a discrepancy.
* **Canonical versions**: raw responses are content-addressed, so desktops can hold different bytes for the same
  match. The server keeps every version and `archive_resources` names the canonical one. A newer source version
  replaces the canonical record (its normalized rows and Duo Lab appearances are deleted and reloaded in the same
  transaction, reported as `versions_replaced`); when the server keeps a newer version, the source's normalized rows
  for that match are not loaded (`rows_of_other_server_versions_skipped`). Every import re-derives the normalized rows
  of all source matches from the server's canonical raw bytes and requires equality (`canonical_versions`).
* **Regression checks**: recomputed on a SQLite archive rebuilt from the **server's rows for exactly the source's
  keys** (for matches where the server keeps another version, from the source's version, which the server still
  holds byte for byte). When the server holds the same matches for the account as the source and no other versions,
  they are also computed directly from the server database.
* `riftlab-server archive-check` re-derives every match from its canonical raw version and lists inconsistent
  matches; `--repair` replaces their normalized rows (raw responses and resources are never changed). 0.6.0.dev2 and
  earlier did not re-derive rows when a resource switched versions, so run it once on databases they wrote.
  The check only reads; the repair works in transactions of 50 matches (rows, Duo Lab invalidation and cache
  generations together) and a second run changes nothing.
* A version switch is one transaction: the canonical resource, the re-derived normalized rows of that match and kind
  (detail → matches and participants, timeline → frames and deaths), the invalidation of the Duo Lab index (appearances
  and aliases) of every account that discovered the match, and the analytics cache generations of those accounts. An
  interrupted import therefore never leaves mixed or missing rows; Duo Lab indexes are rebuilt from the canonical raw
  details by the same or the next import, and match summaries are rebuilt because their fingerprints include the raw
  SHA-256 of both kinds.

Upgrade replay (2026-12-04, embedded PostgreSQL 16, isolated databases): M1 code (`v0.5.0-m1`) loads its 300-match
fixture as the M1 staging smoke test did, then the M2 worker import of the current fixture runs. 0.6.0.dev2 reproduces
the homelab failure exactly (299 match, 2,999 participant, 70,180 frame and 750 death rows from the superseded
version); 0.6.0.dev3 verifies the same history with 550 versions replaced and `archive-check` finds nothing.

Tested on SQLite and PostgreSQL (`tests/test_server_m2_overlap.py`): repeated archives, older after newer, newer after
older, partial overlaps across four imports, two owners sharing matches in both orders, interrupted overlapping import
with retry, stale and contradicting desktop indexes, conflicting owner choices, a newer raw version replacing the
canonical record, an older version imported after a newer one, interrupted version replacement with retry, detection
of rows that do not derive from the canonical version, and repair.

Not imported: `api_requests`, `api_limits`, `api_cooldowns` (desktop rate-limit state), Duo snapshot tables (derived
display caches) and `teammate_preferences.notes` (private free text).

### Compatibility layer (`riftlab.server.compat`)

The desktop analytics modules run **unchanged** against the server database. `ArchiveSession` maps each exact,
normalized desktop SQL statement to an explicit SQLAlchemy Core handler that reproduces SQLite semantics (NULL
ordering, `COLLATE "C"`, ASCII `NOCASE`, rowid order where the desktop relied on it). Unregistered statements raise
`UnsupportedStatement`; there is no SQL translation and the session is read-only (no `executemany`, no transactions).
Metric definitions, filters, uncertainty treatment and sample inclusion are therefore the desktop's own.

| Module (desktop) | Server status |
| --- | --- |
| `analytics` (career, rolling form, role, champion, history, checkpoints, economy and phases, death timing and locations, matchups, records) | Ported read path; identical on the copied archive and fixtures |
| `match_detail`, `analytics.match_roster` | Ported; identical |
| `profiles.member_history`, ranked sessions, records | Ported; identical |
| `regression` (33 checks) | Ported; identical from PostgreSQL |
| `duo.analyze`, `duo_store.visible_partners` | Ported read path; index regenerated by `riftlab.server.teammates` |
| `team` (members, profile, group analysis, pair profile, role-assignment exploration, rank history) | Ported read path; identical |
| `derived` summaries | Server-side incremental cache (`ServerDerivedCache`) |
| Writes: preferences, Team Lab roles, rank refresh, sync | Not on the server yet: need M3 authorization (and sync needs approval for Riot collection) |
| Live, overlay, training goals, notes, bookmarks, exports | Desktop only by design (section 3) |

Equivalence, compared value for value between desktop SQLite and server PostgreSQL: 20 surfaces on the isolated copy
of the 546-match archive (analytics under seven filter sets, history, rosters, match details, member history, Duo Lab
under three filter sets, partners, Team Lab members, group analysis and own profile) and 21 surfaces on synthetic
social fixtures (adding friend profiles, pair profile and role-assignment exploration) — all identical. The desktop
remains a complete standalone fallback.

## 2. Incremental analytics on the dual-core host

* **Per-match summaries** carry the SHA-256 fingerprints of their raw detail and timeline plus the derivation version.
  A refresh derives only new or changed matches, in batches (default 25), checks cancellation between batches and
  resumes naturally after interruption. No full recalculation per match.
* **Analytics results** are cached per (owner, kind, parameters) and valid only for the owner's current
  **generation**. Imports bump the generation; `invalidate` bumps it explicitly. Stale results are never served and are
  purged on the next write.
* **Worker kinds** `archive_import`, `derive_analytics`, `analytics_warm` and `backup` are exclusive (at most one
  expensive task at a time) and run at bulk priorities 6–8, so the existing load/memory gate pauses them first.
* Indexes: `ix_archive_resources_status (kind, status, match_id)` and `ix_archive_discoveries_ordinal (puuid, region,
  ordinal)` serve the hot desktop queries; raw bytes are read one match at a time.

## 3. Privacy boundaries

| Data | Where it lives |
| --- | --- |
| Riot source records, owner choices, rank observations | Central (owner-private; no endpoints before M3) |
| Duo/Team derived data, analytics caches | Central, derived, regenerable |
| Teammate notes, replay notes, live session logs, overlay positions and preferences, local League Client data and credentials, training preferences, bookmarks and favorites | **Desktop only.** No server table or column exists for them; tests search every server text column for the fixture's private note marker |
| Live telemetry | Never uploaded |

Design for later (not implemented): optional sync of private preferences into a per-user space encrypted or at least
scoped to that user, never readable by friends or group members, opt-in per category. The *viewed* historical account
(the owner whose archive is analysed) is always explicit (`--riot-id`, job payload `riot_id`) and separate from any
future signed-in account; M3 will bind the two through authorization, not by default.

PUUIDs never leave the server: analytics expose salted player keys (`server_settings.player_key_salt`, random per
server) and `derived_player_accounts` stays internal.

## 4. Backups

### What a recovery point contains

`<env>-YYYYMMDDTHHMMSSZ/` (no colons; exFAT-safe):

| File | Content |
| --- | --- |
| `db.dump.gpg` | `pg_dump --format=custom` of the whole database, encrypted to the off-server public key |
| `config.json.gpg` | Non-secret `RIFTLAB_*` settings only (names containing PASSWORD, SECRET, KEY, TOKEN or PEPPER are excluded) |
| `manifest.json` | Plaintext: versions, dump SHA-256 and size, recipient fingerprints, row counts, raw-response digest, migration revision, restore-check result |
| `SHA256SUMS` | Checksums of the three files above |
| `COMPLETE` | Written last, by atomic rename, after verification |

There is no raw data outside PostgreSQL (raw Riot responses live in `archive_raw_responses`), so the dump is the whole
state. Secrets, the Riot key and desktop data are never included.

### Creation

1. One `REPEATABLE READ, READ ONLY` transaction exports a snapshot; counts, the raw digest and `pg_dump --snapshot`
   all see the same consistent state while the system keeps running.
2. `pg_restore --list` sanity check, then a **restore check**: the plaintext dump is restored into a throwaway database,
   compared with the snapshot facts, and the throwaway database is dropped.
3. Encryption with `gpg --recipient-file <public key>`: no keyring, no gpg-agent, no trust database. The key file is
   rejected if it contains any private key material or more than one key.
4. Files are written to `.partial-<name>`, fsynced, renamed to the final name; `COMPLETE` is written last; the new
   point is verified before success is reported. Plaintext lives only in the private work directory (tmpfs in
   containers) and is deleted in all cases.

A failed backup leaves at most a `.partial-` directory, which never counts as a recovery point; earlier points are
untouched. Retention runs only after a new point completed and verified.

### Retention (`prune`)

Grandfather-father-son over **complete** points: newest per day for 14 days with backups, per ISO week for 8 weeks,
per month for 6 months. The newest complete point is always kept, so age alone never deletes everything. Incomplete
points are never deleted by retention; `.partial-` directories are removed only after 24 hours. If the newest complete
point fails verification, nothing is deleted.

### Protected recovery points (added in 0.8.0)

Pre-migration and milestone checkpoints must outlive ordinary retention (in M3 a same-day `backup create` pruned
the pre-migration point). A point carrying a `PROTECTED` marker (JSON: reason, time) is never deleted by `prune` and
takes no daily, weekly or monthly slot: ordinary points are retained as if it did not exist. `prune` re-checks the
marker immediately before each deletion and lists protected points in its output.

```sh
riftlab-server backup create --protect "pre-migration s0003 to s0004"   # protected from the moment it completes
riftlab-server backup protect <name> --reason "milestone v0.8.0-m4"     # an existing, verified point
riftlab-server backup list                                              # shows "protected" and the reason
riftlab-server backup unprotect <name> --confirm <name>                 # exact name required
```

* The reason is required (3–120 characters, plain text). Protecting an already protected point keeps the first reason.
* Only complete points that pass `verify` can be protected. The marker is not part of `SHA256SUMS`, so protecting or
  unprotecting never changes what `verify` checks.
* **Removing protection** deletes nothing; the point follows ordinary retention from the next `prune` (which runs after
  the next successful `backup create`). Unprotect a pre-migration point only after the upgrade it guards was accepted
  and a newer protected point exists. Deleting a protected point otherwise needs a deliberate manual `rm` by the operator.
* Protection lives only in the local CLI; there is no API or worker job for it. Protected points still use backup
  storage: review `backup list` when disk usage grows.
* **Upgrades: always create the pre-upgrade point with `--protect`** (`backup create --protect "pre-upgrade 0.8.0 to
  0.9.0"`). The marker is written before `COMPLETE`, so no prune, including the one at the end of the same command,
  can see that point unprotected.
* **Upgrade boundary safety net (added in 0.9.0).** Even without a marker, retention keeps the newest point made by
  each earlier server version or schema revision (read from the plaintext `manifest.json`) for 30 days after the next
  release's first point. `prune` lists these under `upgrade_boundary`. This covers a pre-upgrade point created by an
  older release that cannot protect points: in M4, 0.7.0.dev1 made the pre-upgrade point and a same-day 0.8.0
  smoke backup pruned it. It is a safety net, not a replacement for `--protect`.
* **A failed backup deletes nothing.** `create` raises before retention runs, leaves at most a `.partial-` directory
  (removed only after 24 hours, never counted as a recovery point), and the CLI exits non-zero without pruning.

### Two different checks

* `riftlab-server backup verify <name>` — **ciphertext integrity only**: `COMPLETE` present, checksums match, both
  files are OpenPGP public-key encrypted messages addressed to the manifest's key (PKESK packets parsed, no private key
  needed). This proves the files are intact and addressed correctly. It does **not** prove they decrypt or restore.
* `riftlab-server backup restore <name> --gnupg-home <dir>` — **actual recovery**: decrypt with the private key,
  check the dump's SHA-256 against the manifest, restore into a **new** database (`riftlab_restore_<stamp>_<random>`;
  the live database and existing databases are refused), compare counts, raw digest and revision, re-hash a sample of
  raw payloads, then drop it (or keep it with `--keep` for inspection). Only this proves recoverability.

The homelab holds only the public key. Restore drills therefore run where the private key is: an off-server machine
with PostgreSQL 16 client tools and a copy of the recovery point, pointed at a scratch PostgreSQL server. Suggested
cadence: monthly, and after any change to the backup path.

### Homelab storage

`/srv/storage/homelab_backups/draftweaver/<env>/` is exFAT: no POSIX owners or modes, no `:` in names (none are used).
The filesystem must be mounted so the deployment user (UID/GID 1000) can write, e.g. `uid=1000,gid=1000,umask=077`
(or `fmask=177,dmask=077`). Staging defaults to `./staging-backups`; set `STAGING_BACKUP_DIR` in `staging.env` to use
the exFAT path. Production backups are **not scheduled**; scheduling is to be agreed with Grobert.

Configuration: `RIFTLAB_BACKUP_DIR`, `RIFTLAB_BACKUP_PUBLIC_KEY` (public key file, mounted read-only, e.g.
`/run/config/backup-public-key.asc`), `RIFTLAB_WORK_DIR` (private tmpfs), `RIFTLAB_ENVIRONMENT`. The image ships
`pg_dump`/`pg_restore` 16 from the PostgreSQL apt repository (`RIFTLAB_PG_BIN=/usr/lib/postgresql/16/bin`) and `gnupg`.

## 5. Draftweaver boundaries

* The recovered 25,000-match dataset (`Draftweaver-recovered-snapshot-2026-11-23/files/dist/data.json`, SHA-256
  `bab18484…91f5`, matching the snapshot's own `SHA256SUMS.txt`) was read once, read-only, for format notes. It was not
  imported, rebuilt, overwritten or recollected.
* Its format: per match `id`, `patch`, `region` (lower-case platform), `cohort` (seed ladder tier), `queue`
  (`solo`/`flex`), `timestamp`, `players` (champion **name**, team, role, win) and `bans`. No per-player statistics.
* Population statistics will live in separate tables (schema `meta`, later) and never mix with personal data in either
  direction. No `meta`/population table exists in M2 (tested).
* Shared identifiers: `riftlab/definitions.py` — champion (numeric ID; `champion_key` joins Draftweaver's names),
  role (Match-V5 `teamPosition`, identical labels), queue (`solo`/`flex` ↔ 420/440), patch (`major.minor` from game or
  asset versions, identical to the desktop parser) and region (platform → routing region, same table as the desktop).

## 6. Staging acceptance (M2 additions)

`smoke-test.sh` keeps all M1 checks and adds:

* worker `archive_import` job (synthetic 300-match archive from `staging-imports/`, read-only mount), path-escape
  refusal, `derive_analytics` and `analytics_warm` jobs;
* worker `backup` job encrypted to the operator's staging **public** key in `staging-config/backup-public-key.asc`
  (required; the homelab never generates or holds a private key), ciphertext verification, no leftover `.partial-`
  directories, storage contents and credential scans;
* `riftlab-server m2-acceptance` in the tools container, in a **temporary database** that is dropped afterwards:
  social fixture import and repeat import, regression from PostgreSQL, Duo Lab regeneration, 21-surface parity,
  incremental derivation, cache hit/invalidation, private-note absence, and backup create → recipient fingerprint →
  ciphertext verify → tamper detection → retention, encrypted to the operator public key. Its recovery points describe
  the temporary database, so they live in `<backup dir>/acceptance/` and are removed afterwards. Decryption and the
  isolated restore are the **off-server recovery drill** (section 7); `--ephemeral-key` (development only) also
  decrypts and restores locally with a throwaway key pair.
* `import-dry-run` (the M1 rehearsal) loads into a new temporary database and drops it; it refuses a target that
  already holds other matches before writing anything. Central imports read archives from read-only directories by
  copying a WAL archive privately when SQLite cannot open it in place; the source is never written.

## 7. Backup keys and the off-server recovery drill

### Keys

| Key | Purpose | Fingerprint | Expires | Private half |
| --- | --- | --- | --- | --- |
| Draftweaver **staging** backup key (TEST ONLY) | Staging recovery points and the M2 recovery drill | primary `EC82 EBA3 A413 6CF0 A631  A24E 7303 2EFE AEB7 5CD9`, encryption subkey `5E58 6057 5AC4 B0C4 D8E1  7BFE FBFA 2AC3 4F8E 3FA2` (ed25519 / cv25519) | **2027-12-04** | Operator workstation (ThePC) only, in a dedicated GnuPG home outside the repository with a user-only ACL |
| Production backup key | Production recovery points | not generated yet | — | Off-server; generated only when production is planned, never reused from staging |

* Generated 2026-12-04 on ThePC. Only the exported public key (`backup-public-key.asc`, SHA-256
  `ac11f941f795f5ec1ec3f1b6c97ebfe12e1af619589a657f7fb0d15439340558`) went to the homelab
  (`deploy/staging/staging-config/`); its fingerprint was checked there with `gpg --show-keys`.
* The staging key never encrypts production data, and the production key will be a separate key pair. Before
  2027-12-04, either extend the staging key's expiry on ThePC (`gpg --quick-set-expire`) and re-export the public key,
  or generate a new staging key; recovery points encrypted to an expired key stay decryptable with its private half.
* The package builder refuses PGP private key blocks, and `.gpg`/`.asc` files are not in the package allowlist.

### Drill (per recovery point)

1. On the homelab: create a staging recovery point (worker `backup` job or `riftlab-server backup create` in the
   tools container) and record the staging database fingerprint (counts, raw digest, revision, per-table row hashes,
   analytics digests per account).
2. Copy the whole recovery-point directory to the operator workstation (ciphertext only).
3. On the workstation: `backup verify` (checksums, COMPLETE marker, recipient), then `backup restore` with the
   staging GnuPG home into a **new** database on a scratch PostgreSQL 16 server.
4. Compare the restored fingerprint with the staging one: identical counts, raw digest and revision, per-table
   hashes, full raw-payload re-hash with zero mismatches, identical analytics digests.
5. Re-fingerprint staging: it must be unchanged by the backup. Drop the restored database and delete the local
   plaintext; keep the ciphertext only as long as needed.
