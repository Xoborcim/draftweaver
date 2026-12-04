# M2 acceptance record (0.6.0.dev3, 2026-12-04)

Branch `feature/m2-central-archive`. Homelab: Dell Precision M4600 (i7-2620M, 7.6 GiB), Debian 13, Docker 26.1.5,
Compose 2.26.1. Staging package `draftweaver-staging-0.6.0.dev3-e7a21d0.tar.gz`
(sha256 `f07cec27cabf01a9def68e60e80087297cc18b6f10d54a7e0c84b3bedcb0504c`). All data synthetic.

## Result

| Criterion | Result |
| --- | --- |
| Test suite (SQLite and PostgreSQL) | 203 passed, 2 skipped (POSIX read-only directory tests; exercised by the homelab worker import) |
| Overlapping same-owner imports (commit `7d43b9e`) | Resolved: repeated, partial, older-after-newer, newer-after-older, several accounts per match, several imports per owner, interrupted retries; one canonical record per match; account-to-match relationships preserved |
| Verification on equivalent cohorts | Duo Lab and regression checks run on the source's own match cohort (and the whole server only when the cohorts are equal) |
| Canonical raw versions (dev3) | Version switches are atomic (resource, re-derived rows, Duo Lab invalidation, cache generations); older imports never replace newer canonical data; every raw version kept; every import re-derives all source matches from canonical bytes |
| Homelab smoke suite, unchanged, no bypasses | **62 passed, 0 failed** (`reports/smoke-20261204T073030Z.md`) |
| Clean M1 → M2 upgrade replay | 0.6.0.dev2 reproduces the homelab failure exactly; 0.6.0.dev3 verifies the same history (550 versions replaced, `archive-check` clean) |
| Off-server recovery drill | Passed (below) |
| Stability observation (35 min) | Passed (below) |
| Staging private key | Only on ThePC; homelab, repository and package hold the public key at most (package audit: no key material) |

## Defects found by the homelab runs and fixed

| Run | Result | Defect | Fix |
| --- | --- | --- | --- |
| 0.6.0.dev1 | 47 passed, 3 failed | Dry run crashed on a shared database; WAL archive unreadable from the read-only `/imports` mount; backup job without key left `.partial-` dirs and retried | `72828b9` (0.6.0.dev2): temporary database for dry runs, private snapshot copy, key checked first and job rejected once; no key pairs generated on the homelab |
| 0.6.0.dev2, attempt 1 | Build failed | Network: TLS record-layer failure downloading `pydantic-core` (3/3 attempts) | None needed in code; rerun |
| 0.6.0.dev2, attempt 2 | 61 passed, 1 failed | Canonical resource switched to a newer raw version while normalized rows stayed derived from the old one (M1 and M2 fixtures share match IDs) | `e3fa075` (0.6.0.dev3) |
| 0.6.0.dev3 build | Failed on first package | Network: large TLS downloads corrupted (rejected by TLS) | `e7a21d0`: BuildKit cache mount keeps completed wheels across retries; TLS and wheel verification unchanged |

The inconsistent dev2 staging database was preserved before repair as encrypted recovery point
`staging-preserved/inconsistent-dev2-staging-20261204T070926Z` (outside retention). Restored on ThePC it reproduces
the failure (`archive-check`: 300 of 300 matches inconsistent). On staging, `archive-check` found 300, `--repair`
re-derived 300, a second `--repair` changed nothing, a final check found 0; raw responses (1,100), resources (600),
discoveries and accounts were byte-identical before and after.

## Off-server recovery drill

Staging key: primary `EC82 EBA3 A413 6CF0 A631 A24E 7303 2EFE AEB7 5CD9`, encryption subkey
`5E58 6057 5AC4 B0C4 D8E1 7BFE FBFA 2AC3 4F8E 3FA2`, expires **2027-12-04** (`09-m2-operations.md` §7). Not the
production key; no production key has been generated.

1. Staging fingerprinted (counts, raw digest, revision, per-table row hashes, raw payload re-hash, analytics per
   account), then `riftlab-server backup create` → `staging-20261204T073813Z` (restore check at creation: identical).
2. Staging fingerprinted again: identical apart from the live `worker_heartbeat` row.
3. Copied to ThePC: all five files byte-identical to the homelab copy, `SHA256SUMS` OK.
4. `backup verify` (ciphertext, recipient) OK; decrypted with the staging key and restored into a **new** database
   on a scratch PostgreSQL 16 in 1.7 s; `identical_to_manifest`.
5. Restored vs staging: facts identical; 27 of 27 compared tables identical (heartbeat excluded); 1,100 of 1,100 raw
   payloads re-hash correctly; analytics and match history for `Staging Owner#TEST` (300 matches) identical.
6. Restored database dropped; no plaintext left; staging unchanged after the drill.

## Stability observation

35 one-minute samples, 07:40–08:17 UTC, idle stack plus a worker ping every five minutes:
35/35 samples healthy (API, worker, PostgreSQL), heartbeat fresh, API 200; pings 7/7; 0 error-level log lines;
0 container restarts. Worker ~100 MiB, API 61–88 MiB, PostgreSQL 95–133 MiB; host memory available ≥ 5.3 GB; load
≤ 1.10; temperature ≤ 80 °C.

Smoke-suite timings on the homelab: 300-match dry run 27 s; worker import job 52 s; M2 acceptance import 20.7 s,
repeat 13.8 s, parity desktop 4.47 s / server 8.3 s, derive 2.6 s, analytics miss 0.39 s / hit 0.012 s, encrypted
backup 8.4–12 s; 400 queued jobs drained in 20 s.

## Network failures recorded (not fixed here; investigated separately)

* 06:39 UTC: image build aborted; `pip` downloads of `pydantic-core` failed with `SSL: RECORD_LAYER_FAILURE` (3/3).
* 07:21 UTC: dev3 image build failed on `psycopg_binary` (3.9 MB) and `pyarrow` (55 MB), same error, 3/3.
* Host check: `curl` of the 55 MB wheel on the host itself failed 2/2 with `decryption failed or bad record mac`;
  small transfers succeed. TLS rejected every corrupted transfer; nothing unverified was used.
* 07:27 UTC: build with the cache mount succeeded after three failed attempts.
* Backup transfers in the drill: no failures. (The drill script's first comparison reported false mismatches because
  the two hosts sort file lists differently; the hashes were identical.)

## Not part of M2

M3 (authentication and per-user authorization) has not started. Production is not deployed, the real archive has
not been imported into the homelab, no production backups are scheduled, and no Riot collection was started.
