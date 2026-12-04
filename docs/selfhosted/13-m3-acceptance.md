# M3 acceptance record (0.7.0.dev1, 2026-12-04)

Branch `feature/m3-auth`, started from checkpoint `v0.6.0-m2` (`2b1a866`). Homelab: Dell Precision M4600
(i7-2620M, 7.6 GiB), Debian 13, Docker 26.1.5, Compose 2.26.1. All identities, groups and League accounts are
synthetic. No Riot API requests were made, no production deployment, no real friend access, nothing merged to `main`.

Design: `11-m3-design.md` (architecture, security design, threat model, migration, auth lifecycle). Operations:
`12-m3-operations.md` (endpoint inventory, permission matrix, operator CLI, upgrade, rollback, operator decisions).

## Package

`release/staging/draftweaver-staging-0.7.0.dev1-544bf6a.tar.gz`: 114 files, 303,667 bytes,
sha256 `b63bd6d4bde513ac4c44a2548e76137e35d05ce02bc1e358747b9fc3a826ad41`. The package audit passed: no Riot keys,
private keys, databases, exports, real match IDs, PUUID-like literals, RiftLab tokens or password hashes. Transferred to
the homelab and checked against its `.sha256` before unpacking.

## Result

| Criterion | Result |
| --- | --- |
| Test suite (SQLite and PostgreSQL) | **263 passed, 2 skipped** — the 203 M2 tests unchanged in substance (2 POSIX skips as before) plus 60 M3 tests (30 per engine) |
| Historical metric definitions | Unchanged. Protected endpoints call the M2 analytics; tests assert byte-equal results to the unprotected M2 functions |
| Homelab smoke suite | **125 passed, 0 failed** (`reports/smoke-20261204T094512Z.md`): the 62 M2 checks plus 63 M3 checks |
| Upgrade from the M2 staging checkpoint | Passed: backup first, verified, then `s0002_central_archive` → `s0003_auth`; all M2 data preserved (below) |
| Encrypted backup and isolated restore with the auth schema | Passed (below) |
| Stability observation | Passed (below) |
| Network failures during this build | **None.** Image build 37 s, no TLS or checksum errors, no retries |

### Test matrix covered by the suite

Bootstrap (idempotent, refuses replacement, no default credentials), duplicate usernames (case-insensitive), invalid
credentials (generic 401, dummy hash for unknown users), login rate limits; invitation expiry, revocation, single use
under concurrent redemption, role and group fixed by the invitation; session expiry, refresh rotation, refresh replay
(family revoked), device listing and revocation, revoke-all, password change revoking every session,
`must_change_password` gate; anonymous / member / admin / unrelated-group-member matrix over every route;
cross-group IDOR on group, account, match, member and invitation IDs; privilege escalation (role self-promotion,
group admin to operator, final-admin removal); removed and suspended members' tokens; authorization before cached
results; ownership ambiguity (claims vs verified, one verified owner, archive identity ambiguity → 409); Team Lab
masking of untracked teammates; audit redaction; migration from a populated M2 database on both engines; HTTPS and
trusted-proxy enforcement; body size limit; no token material in logs.

## Upgrade from the M2 staging checkpoint

1. Pre-migration recovery point `staging-20261204T094439Z` (revision `s0002_central_archive`), `backup verify` ok.
   Manifest counts: accounts 1, discoveries 300, import batches 6, matches 300, participants 3,000, raw responses
   1,100, resources 600, teammate accounts 1,200, deaths 750, frames 76,190, job queue 1,646.
2. Stack stopped; package unpacked to a new directory and checked; the 0.6.0.dev3 directory kept as
   `staging-0.6.0.dev3` for rollback; state carried over; host preflight 16/16.
3. Smoke run: schema `s0003_auth`, all 62 M2 checks pass on the migrated data (archive, overlapping imports, canonical
   versions, SQLite/PostgreSQL parity, backups, personal/population separation). Existing archives are not visible to
   any user until an operator attaches an account and a group admin's request is approved.

## M3 smoke checks (homelab, synthetic)

Probes reveal only a status (no version, no docs or OpenAPI); anonymous requests refused; bootstrap idempotent and
refuses replacement; invitation registration as member; duplicate username; concurrent redemption admits exactly one;
revoked and expired invitations; generic 401; login rate limit; refresh rotation and replay; second device and device
revocation; password change; all 14 analytics surfaces readable by a member and refused for an outsider (Duo Lab,
Team Lab, matchups, matches, ranks, overview, champions, roles, rolling, sessions, laning, economy, deaths, records;
match details covered by the test suite); cached result served only after authorization; cross-group account ID
refused; member and other-group admin cannot administer; final admin cannot leave; removed member loses access; no
secrets stored in clear; group audit visible to admins without client references and refused for members; synthetic
users removed and disabled; API logs free of tokens, invitation codes and password fields; no error-level log lines;
token pepper only in the API container; recovery point with auth state; pepper absent from backup storage.

## Benchmarks (homelab)

| Measurement | Result |
| --- | --- |
| Argon2id verify (t=3, m=64 MiB, p=1), tools container | p50 0.177 s, p95 0.187 s (ThePC: 0.172 s) |
| 6 concurrent logins (API at 0.5 CPU, hash concurrency 2) | p50 4.15 s, p95 4.96 s, all 200 |
| 36 analytics reads from 6 concurrent users | p50 0.303 s, p95 0.498 s, max 0.584 s, all 200 |
| First analytics request per surface | 0.05–0.25 s; Team Lab 0.51 s; matchups 0.43 s |
| API memory | 88.6 MiB after checks; idle 89–110 MiB (M2: 61–76 MiB) |
| Idle CPU | API averages 17 % with 50 % peaks from the image health check every 15 s (same pattern in M2) |
| Worker | 400 queued jobs drained in 20 s, 112 MiB |
| Host after tests | load 0.66, 5,612 MiB available |

Login latency under concurrency is dominated by the API's 0.5-CPU limit: each Argon2id verify costs about 0.18 s of
one core, and the CPU quota stretches six simultaneous logins to about 5 s. Logins are rare (access tokens last 15
minutes and refresh for 30 days without hashing), so this is acceptable for a friend group, but it is listed as an
operator decision below.

## Off-server recovery drill with auth state

Staging key only (primary `EC82 EBA3 A413 6CF0 A631 A24E 7303 2EFE AEB7 5CD9`, encryption subkey
`5E58 6057 5AC4 B0C4 D8E1 7BFE FBFA 2AC3 4F8E 3FA2`). No key was generated on the homelab; the private key never
left ThePC.

1. Staging fingerprinted (counts, revision, per-table row hashes, raw payload re-hash, analytics, and an auth section:
   users, admins, active sessions, `permissions_sha256` computed through the authorization layer for every user,
   a digest of all password hashes, and that every hash is Argon2id). Then `backup create` →
   `staging-20261204T095426Z` (restore check at creation: identical). Fingerprinted again: identical apart from
   the live `worker_heartbeat` row.
2. Copied to ThePC; `SHA256SUMS` OK for all files.
3. `backup verify` ok; decrypted with the staging key and restored into a **new** database on a scratch PostgreSQL 16
   in 1.8 s; `identical_to_manifest`. Restored counts include auth users 13, groups 2, memberships 14, invitations 14,
   devices 20, sessions 21, audit events 96, League accounts 2, group grants 2.
4. Restored vs staging: facts identical; 39 of 39 compared tables identical; 1,100 of 1,100 raw payloads re-hash
   correctly; analytics for `Staging Owner#TEST` (300 matches) identical; **auth section identical** (13 users,
   2 admins, permissions digest `8d2cde1b…875ff`, password-hash digest equal, all Argon2id).
5. Restored database dropped; no plaintext left in the work directory; gpg-agent stopped.

The token pepper is not in backups. Restoring with the same pepper keeps sessions valid; a restore into a new
environment uses a new pepper, so everyone logs in again and open invitations are reissued (`12-m3-operations.md` §6).

## Stability observation

Twenty one-minute samples, 09:58–10:18 UTC, idle stack after the smoke run and drill:

* 20/20 samples with API, worker and PostgreSQL healthy.
* 0 container restarts.
* 0 error-level log lines.
* 0 token-like strings anywhere in the API or worker logs.
* API: 89–106 MiB, with brief health-check CPU peaks up to 51 %.
* Worker: about 113 MiB.
* PostgreSQL: 108–149 MiB.
* Host: load ≤ 0.63, ≥ 5,550 MiB available.

This window is shorter than M2's 35-minute observation. The M3 changes do not touch the worker or the import path.

## Notes for the operator

* **Retention pruned same-day recovery points.** `backup create` keeps the newest point per day. On the homelab it
  pruned the M2 drill point `staging-20261204T073813Z` and `staging-20261204T073432Z`, then the M3 smoke point
  `staging-20261204T095146Z` when the drill point `staging-20261204T095426Z` was created. Working as designed; the
  M2 drill copy is on ThePC, and the preserved dev2 snapshot outside retention is untouched.
* `staging-0.6.0.dev3` is kept on the homelab for rollback A or B (`12-m3-operations.md` §5). 0.6.0.dev3 cannot run
  against `s0003_auth`.
* The ThePC drill must use the PostgreSQL 16 client tools (`pixeltable_pgserver/pginstall/bin`). The PG18 tools in
  the same package write `transaction_timeout`, which a PG16 server rejects.

## Known limitations

* No desktop authentication UI or server connection (M4). Desktop-only data is not migrated.
* Account ownership is an admin judgment (claimed → verified); there is no cryptographic proof until Riot Sign-On is
  available and approved. Ranks are only the official observations already in the archive.
* Rate limits are fixed windows in PostgreSQL; a burst at a window boundary can reach twice the per-minute limit.
* `auth prune` (audit retention, expired sessions and windows) is a manual CLI task; nothing is scheduled.
* Password reset is operator-only through the local CLI. There is no self-service recovery by design.
* The trusted-proxy HTTPS layout is documented and tested, but not deployed.

## Decisions requiring operator approval

See `12-m3-operations.md` §8: real friend access, attaching real archive accounts, the production transport
(loopback bind plus `tailscale serve`), the Argon2id cost and API CPU limit (raising the API to 1 CPU should roughly halve
concurrent login latency; not measured), audit retention and scheduled pruning, and the ownership verification procedure.

## Gate

M3 passes homelab staging acceptance on 0.7.0.dev1. M4 stays blocked until the operator confirms it. Nothing is
merged into `main`, pushed or deployed to production.
