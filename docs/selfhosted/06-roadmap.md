# Implementation roadmap

Each milestone ends with: all existing tests passing (71 Python, 7 Node at the start; more as they are added), the 33 production regression checks on the untouched SQLite archive, archive validation, a tagged release candidate, and written rollback steps. Standalone desktop mode (v0.4.0-rc.1 behaviour) remains usable at every step.

## Central scheduler and rate limiting (designed here, built in M2)

* One worker process owns all Riot traffic. Jobs live in `riot.jobs` (type, subject, priority, state, attempts, next run, progress JSON, cancel flag), and survive restarts.
* Priorities (lower runs first):
  1. post-game match synchronization;
  2. user-requested recent sync;
  3. tracked friend recent sync;
  4. official rank observations and metadata refresh;
  5. historical backfill;
  6. population meta collection (future);
  7. derived analytics refresh and validation (no Riot calls, own lane).
* Token buckets per (region, application) and (region, method), seeded with Personal-key limits (20/1 s, 100/120 s) and **replaced by the limits Riot reports** in `X-App-Rate-Limit` and `X-Method-Rate-Limit`. Usage is persisted in `riot.api_requests`, as `riot.py` already does. A 429 pauses the bucket for `Retry-After`; 401/403 pause all Riot jobs and raise a credential-expiry alert; 5xx retries with jittered backoff.
* A low-priority job yields when higher work is queued (checked between requests). Backfill and meta never use the last 20% of a window when any priority 1–3 job is waiting.
* Deduplication: discovery inserts `(puuid, region, match_id)`; detail and timeline fetches are keyed by `match_id` only, so a match shared by five friends is downloaded once.

## Milestones

| # | Milestone | Deliverables | Exit criteria | Rollback |
| --- | --- | --- | --- | --- |
| M0 | Design (this folder) | Architecture, deployment, migration, security, API, backup, roadmap | Reviewed by owner | n/a |
| M1 | Server skeleton | `riftlab-server` package and image, Compose files, `/v1/health`, Alembic PostgreSQL baseline, `sql.py` adapter, CI job running tests against SQLite **and** PostgreSQL | Existing suite green on both dialects for `archive`; stack starts healthy | Delete stack; desktop unaffected |
| M2 | Archive import and worker | Verified import (document 02), scheduler, Riot client in worker, recent sync job, backups with verification | Import report: 546/546/546/1,092, hashes equal, 33/33 regression checks on PostgreSQL equal SQLite; restore drill passes | Drop database; SQLite untouched |
| M3 | Auth and groups | Admin, invitations, devices, sessions, access log, groups, sharing, per-user authorization tests | Authorization test matrix passes; tokens hashed; no secrets in logs | Disable API port; data intact |
| M4 | Multi-subject analytics | `subject` parameter through analytics, Duo/Team, records; derived refresh jobs; group views | Owner's views byte-identical to standalone for the same data; friend views scoped correctly | Feature flag per route |
| M5 | Desktop server mode | Onboarding wizard (server, invitation, Riot account, roles and champions, goals, initial cache), server transport in the main process, offline cache, freshness and connection indicators | Electron window tests in both modes; offline launch with a cached server | Standalone toggle |
| M5.1 | Community and Role Performance Profiles (friend suggestion FS-1) | **Part 1, first after M5 acceptance:** Community page (all group members, external players separate), community overview with deduplicated shared matches, member profiles reusing verified analytics, compare shortcuts. **Part 2:** per-role profiles, RCS, opponent-adjusted retrospective laning from match and timeline data only (no opponent ranks), Team Lab role-assignment explanations, added to profiles as validated. See document 18 | Community acceptance criteria (member visibility, profile accuracy, group authorization, shared-match deduplication, desktop navigation); held-out validation report; no rank or MMR equivalents; no placeholder scores | Feature flag; raw analytics unaffected |
| M5.2 | Draft Buddy (friend suggestion FS-2) | Draftweaver engine in the unified app; manual draft planning with explained, confidence-rated recommendations; live champion-select adapter prepared but **disabled** pending Riot compliance confirmation. See document 18 | Manual planning accepted; no hidden identities, no automation, no unauthorized client data | Feature flag |
| M6 | Packaging | Windows installer (electron-builder NSIS) with the bundled Python runtime for the local sidecar, safe upgrades preserving `%APPDATA%`, guides | Fresh Windows VM install, upgrade and uninstall tests keep data | Previous installer |
| M7 | Hardening | Dependency audit, Electron security review, backup and restore runbook rehearsal, real Practice Tool validation of the local live collector | Checklist signed off | — |

## Test strategy additions

* Dialect-parameterized suite (SQLite and PostgreSQL) for every migrated module.
* Import verification tests on a fixture archive plus a dry run against a copy of the production archive.
* Scheduler tests: priority ordering, preemption between requests, header-driven limits, 429 with Retry-After, 401/403 credential pause, restart resume, cancellation, deduplication across accounts.
* Authorization matrix tests for every endpoint (owner, group member, non-member, revoked device, admin).
* Secret-leak tests: the key never appears in API responses, logs, exports, dumps or the API container environment.
* Backup restore drills in isolated databases.
* Desktop: Electron window tests in standalone, server and offline modes; installer tests on a clean Windows VM.
* Live features: unchanged simulator tests; real-game validation remains open and is reported separately.
