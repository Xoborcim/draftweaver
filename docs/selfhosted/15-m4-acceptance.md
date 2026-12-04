# M4 acceptance record (0.8.0.dev2, 2026-12-04)

Branch `feature/m4-connected-desktop`, started from checkpoint `v0.7.0-m3` (`2f3cef9`). Homelab: Dell Precision M4600
(i7-2620M, 7.6 GiB), Debian 13, Docker 26.1.5, Compose 2.26.1. Desktop: Windows 11 (ThePC), Electron 44.

Every identity, group, invitation and League account used here is synthetic. No Riot API requests were made. Nothing
was deployed to production, no real friend access was granted and no real archive account was attached. Nothing is
merged into `main` or pushed.

Design: `14-m4-design.md`, covering architecture, diagnostics, transport, the credential model, IPC, the
screen-by-screen migration, states, offline behaviour, account and admin screens, identities, private data, future
interfaces and server changes.

## Commits

| Commit | Content |
| --- | --- |
| `815b1f4` | M3 closeout: protected recovery points are excluded from retention (`backup create --protect`, `backup protect` / `unprotect`). Committed separately; the backup subsystem itself is not redesigned |
| `3022dab` | M4 connected desktop (0.8.0.dev1) |
| `57e78ad` | Fix: `opentelemetry-api<1.46` (found by the first staging build, below) |
| `ddef8f6` | 0.8.0.dev2 version bump |
| `d19b7c9` | `tests/e2e/staging_desktop.sh`, which drives the real desktop against staging through an SSH tunnel |
| (this commit) | Acceptance record, screenshots, harness robustness fixes |

## Package

The accepted package is `release/staging/draftweaver-staging-0.8.0.dev2-d19b7c9.tar.gz`:

* 117 files, 323,507 bytes;
* sha256 `1b3a7aacbf1b798caba2b8d29076cf8e8c4074af274df47b62ead3fe5db1a141`;
* package audit passed: no keys, databases, exports, real match IDs or PUUIDs;
* transferred to the homelab and checked against its `.sha256` before unpacking; `SHA256SUMS` inside the package was
  verified after unpacking.

The superseded package `draftweaver-staging-0.8.0.dev1-3022dab.tar.gz` (sha256 `a0141d73…ebdff400`) failed staging
(see below). It stays on the homelab only as a record.

## Result

| Criterion | Result |
| --- | --- |
| Python suite (SQLite and PostgreSQL) | **298 passed, 2 skipped** on the dev2 tree (the 2 POSIX skips as before) |
| Desktop unit tests (Node, main-process modules) | **19 passed:** connection lifecycle, vault, allowlists, address rules, diagnostics, certificate pin |
| Real Electron window, local synthetic server | **All phases passed, 0 failed steps, 0 renderer errors.** Phases: providers 193 steps, lifecycle 40, invitation 41, diagnostics 50 + 3 × 8 |
| Real Electron window against homelab staging (SSH tunnel) | **Passed:** providers 193 steps, lifecycle 40, 0 failures, 0 renderer errors |
| Secrets in desktop user data and logs | **None found** in any run: no tokens, invitation codes or passwords in user-data files, Electron logs or server logs |
| Homelab smoke suite | **174 passed, 0 failed** (`reports/smoke-20261204T173412Z.md`). All 125 M3-era checks keep their labels; the 49 new checks are 47 M4 checks and 2 password-change checks added to the M3 section |
| Historical metric definitions | Unchanged. Connected screens call the M2 analytics through the M3 permission layer; the same synthetic archive gives the same numbers in both modes (parity, below) |
| Existing homelab services | Healthy throughout (below) |
| Stability observation | **Passed:** 20/20 samples healthy, 0 restarts, 0 error lines, 0 token-like strings (below) |
| Network failures | **None.** Both uploads verified on the first attempt; image builds took 35 s and 31 s with no TLS, checksum or pip retry messages |

## Finding: the first 0.8.0.dev1 staging build failed (dependency release)

The image installs dependencies by version range. Between the local test run and the staging build,
`opentelemetry-api` 1.46.0 was resolved, a dependency pulled in by FastAPI. FastAPI 0.165's built-in telemetry calls
`opentelemetry._logs.get_logger(...)` with the pre-1.46 signature, so **every API request returned HTTP 500**:

```
TypeError: get_logger() takes 1 positional argument but 3 positional arguments (and 1 keyword-only argument) were given
```

ThePC still had 1.45.3, so the local suite and the local Electron runs did not see it.

What the smoke suite caught:
* `stack ready` failed, along with `/v1/health`, `/v1/ready` and the privacy-endpoint checks (HTTP 500);
* the run was stopped in the recovery section and the stack was brought down;
* no data was changed apart from synthetic smoke fixtures.

The fix is `opentelemetry-api<1.46` in `pyproject.toml`, released as 0.8.0.dev2. The traceback was reproduced inside
the failing container before the fix. On dev2 the container resolves a compatible version, and the full smoke suite
passed.

The real cause is that image dependencies are not locked. Any future upstream release can change a staging or
production build without a code change. See the operator decisions below.

## Upgrade on the homelab (0.7.0.dev1 → 0.8.0.dev2)

1. **Pre-upgrade recovery point** `staging-20261204T172425Z`, created with 0.7.0.dev1 and verified ok.
   * Manifest counts: 300 matches, 1,100 raw responses, 13 users, 76,190 frames, 750 deaths.
2. Package uploaded and checksum verified, old stack brought down.
3. `staging` moved to `staging-0.7.0.dev1`, which is kept for rollback.
4. The new package was unpacked as `staging`.
5. `staging-secrets`, `staging.ids.env`, `staging-config`, `staging-imports` and `staging-backups` were copied across
   with `cp -a` (ownership and modes preserved).
6. dev1 failed as described above. Its directory was kept as `staging-0.8.0.dev1`, and dev2 was installed the same way,
   copying the same five items from it.
7. Schema unchanged (`s0003_auth`); `migrate` exited 0.
8. **Recovery point protection.**
   * The 0.7.0 retention had already pruned the M3 drill point `staging-20261204T095426Z`, because 0.7.0 has no
     protection marker. The drill copy remains on ThePC.
   * The smoke suite's `backup create` then pruned the pre-upgrade point from the active backup directory: retention
     keeps the newest point per day, and the point was not yet protected.
   * The untouched copy in `staging-0.7.0.dev1/deploy/staging/staging-backups/` was copied back, `backup verify`
     returned `{"ok": true}`, and `backup protect` marked it `PROTECTED` (reason "pre-upgrade 0.7.0.dev1 to 0.8.0 (M4)").
   * Future upgrades should use `backup create --protect REASON` for the pre-upgrade point, so it is never exposed to
     retention.

### Rollback

M4 does not change the schema, so rollback needs no database restore:

1. `$C down` in `staging`.
2. Move `staging` aside and move `staging-0.7.0.dev1` back to `staging`.
3. `$C up -d`. 0.7.0.dev1 runs against `s0003_auth` unchanged.

Restore the protected point `staging-20261204T172425Z` only if data written under 0.8.0 must be discarded, and
restore it into a new isolated database first (`12-m3-operations.md`).

M4 desktops refuse servers below API revision 2 with a clear "incompatible" diagnosis. After a rollback, desktops
must use standalone mode until the server is upgraded again.

## M4 smoke checks (homelab, synthetic)

The 47 `m4-check` checks:

* `/v1/compat` is public and reveals only the API contract (no package version);
* every desktop view is readable by a member, denied to an outsider and refused anonymously: analytics, explorer,
  records, sessions, activity, search, status, team member;
* match and champion views;
* explorer id filter and bounds;
* no PUUIDs or private desktop data (notes, training) in any view;
* cross-group accounts refused; team explorer denied to outsiders;
* refresh failure reasons: `refresh_replay`, `session_revoked`, `device_revoked`, `password_changed`;
* admin-approved ownership labelled `admin_approved`, and nothing claims Riot verification;
* synthetic check users removed and disabled afterwards.

View latency through the API container (0.5 CPU), 8 views:

| Request | p50 | p95 / max |
| --- | --- | --- |
| First request | 0.24 s | 5.58 s (cold analytics for the 300-match account) |
| Cached | 0.17 s | 0.52 s |

## Real desktop against staging (SSH tunnel)

`tests/e2e/staging_desktop.sh` sets up the tunnel and the fixture:

* **Tunnel.** `ssh -N -L 127.0.0.1:18773:127.0.0.1:8773`. Both ends are loopback; nothing is exposed publicly and no
  Tailscale policy was touched.
* **Desktop transport.** The desktop used `http://127.0.0.1:18773` with the explicit loopback opt-in; the SSH tunnel
  encrypts the network path.
* **Fixture.** `riftlab-server m4-desktop-fixture` creates a synthetic admin `m4d…` in a fresh group with the staging
  owner and friend accounts attached. The generated password exists only in a temporary file, which is deleted at the
  end, and the user is disabled by `m4-desktop-cleanup`.

| Phase | Steps | Result | Wall time | Peak Electron tree memory |
| --- | --- | --- | --- | --- |
| providers: first launch, standalone, server test, failed sign-in, sign-in, account, admin tabs, viewing a friend, 20 screens in both modes, IPC and renderer security probe | 193 | passed | 37 s | 654 MB |
| lifecycle: restart and restore, device revoked from another device, sign-in again, staging API stopped, offline banner and stale label, standalone fallback, API restarted, reconnect | 40 | passed | 26 s | 514 MB |

Lifecycle timings:

* **Session restore after a desktop restart:** 27 ms to the restored state (refresh token from DPAPI storage, new
  access token in memory).
* **Revoked device.** Revoking from another device moved the window to "Signed out" with no silent
  re-authentication. The view shows the unauthorized state, not data.
* **API stop.** The staging API was stopped with `$C stop api`. The badge turned red and showed "Stale · updated 1 min
  ago", and the banner said nothing on screen is current, with bounded retries (2 s, attempt 1 of 8). Standalone
  fallback showed the local archive with the "Standalone · Local archive" badge.
* **API restart.** `$C start api` took 5.5 s including the `migrate` gate. "Use connected" reconnected in 0.34 s, and
  the next screen loaded from the server.
* **Screen settle times over the tunnel** (wait until no skeletons and no pending requests):
  * cached or small views: 0–380 ms;
  * first analytics and overview load for the 300-match account: about 1 s;
  * champion page: 0.6 s.

Staging holds the 300-match synthetic staging fixture while the desktop's local archive is the 27-game E2E world, so
the staging run checks function and security, not number parity. Parity is measured on the local run, where both
providers read the same archive.

## Parity: the same archive through both providers (local run)

The real window visited every screen in standalone mode and then connected to the synthetic server holding the same
archive. Each screen's numeric content was compared, along with panel counts and the absence of failure states.

| Screen | Result |
| --- | --- |
| Overview, match detail, analytics (career/roles/rolling, laning, economy, death maps), champions, champion, personal records, activity, Duo Lab, training, bookmarks, compare, settings, live | **Same numbers** in both modes. Text differs only in the connection badge and relative "updated" labels |
| Match history | Same matches; the training-block filter options are local-only, so the filter bar differs |
| Team Lab | Same teammates except `Friend2`, who is not tracked by the server group. Only tracked accounts appear, by design |
| Players | Connected mode shows the distinct "unavailable" state; player profiles are built only from the local archive |
| Data sync | Connected mode shows server coverage instead of local collection controls |

Settle times, local run:

* connected: 0–330 ms on every screen (Duo Lab 611 ms);
* standalone: 0–640 ms;
* desktop memory: renderer about 166–189 MB, browser process about 122–139 MB;
* synthetic server: about 112–115 MB RSS.

## Diagnostics in the real window (local run)

| Situation | Window shows |
| --- | --- |
| Malformed address | "Invalid address" |
| `http://` to a non-loopback host | "HTTPS required" |
| `http://127.0.0.1` without the opt-in | Asks for the explicit loopback opt-in |
| Nothing listening | "Server unreachable" |
| Unknown host name | DNS failure (name not resolved) |
| Server reporting an old API revision | "Incompatible server version" |
| Self-signed certificate | "Certificate not trusted" (TLS); verification is never disabled |
| Expired certificate (no pin) | TLS diagnosis; the connection is refused |
| Certificate for another name | TLS diagnosis (name mismatch) |
| Test pin (`RIFTLAB_TEST_MODE`), matching valid certificate | Accepted |
| Test pin, expired or wrong-name certificate | Still rejected with the specific TLS reason |

Invalid credentials, expired session, revoked device, removed membership and suspended account are covered by the
providers, lifecycle and invitation phases and by the Node tests. The invitation phase also covers:

* redemption, after which the code is not retained;
* a member without admin rights;
* sign-out, which removes session material;
* a server change, which needs confirmation and drops the old server's credentials.

## Security results

* **Renderer probe (real window).**
  * No `require`, `process` or `module`; the bridge exposes only the narrow API.
  * Refresh, login, password, absolute URL, path traversal and raw view calls through the data bridge are refused.
  * Navigation away is blocked and popups return null.
  * `localStorage` and `sessionStorage` hold no session material, and there are no cookies.
* **Credential files.**
  * The refresh token is stored only through Electron `safeStorage` (DPAPI), scoped per server origin.
  * The access token lives in main-process memory only; passwords and invitation codes are never written.
* **Secret scans.** Every user-data directory and log of every run, including the staging run, was scanned for token,
  invitation-code and password patterns. Nothing was found.
* **Staging smoke.** API logs contain no tokens, invitation codes or password fields. The worker holds no token pepper,
  and the pepper is absent from backup storage.

## Resources (homelab, from the smoke suite)

```
idle:   api 93.8 MiB (cpu avg 8.5 %, health-check peaks 49 %), worker 107.5 MiB, postgres 150.6 MiB
load:   400 queued jobs drained by one runner in 21 s; worker 105 MiB
image:  416 MB (postgres:16 446 MB)
host:   load 0.57 0.99 0.81 after the tests; 5,609 MiB available
```

## Stability observation

Twenty one-minute samples, 17:48–18:08 UTC, on the idle stack after the smoke run and the desktop run. The script is
`reports/stability-m4.sh` and is read-only.

* 20/20 samples with API, worker and PostgreSQL healthy.
* 0 container restarts.
* 0 error-level lines in the API and worker logs.
* 0 token-like strings (RiftLab token prefixes, bearer values, password fields), both in the observation window and in
  the containers' full logs.
* API: 88–125 MiB, with brief health-check CPU peaks up to 50 % of its 0.5 CPU limit.
* Worker: 105 MiB, CPU ≤ 1.1 %.
* PostgreSQL: 105–144 MiB.
* Host: load 0.19–0.63, 5,573–5,663 MiB available.

The API container's log covers the period since its restart in the desktop lifecycle test, which included sign-in,
revocation and reconnect traffic.

## Existing homelab services

Checked after the smoke run and the desktop run. Up and healthy where a health check exists:

* afk-battle-lab, afk-tier-list;
* nextcloud with its db, redis and cron;
* pihole, raccoon;
* typerank-bot and typerank-db;
* utmcs-postgres, vaultwarden.

`tailscaled`, `docker` and `ssh` are active. No networking, Tailscale or hardware change was made.

## Screenshots

`m4-screenshots/` holds 38 images: `local-*` from the local synthetic run and `staging-*` from the run against
homelab staging. Highlights:

* `local-01-first-launch.png`: the mode choice on first launch.
* `local-02-server-test.png`: the connectivity test.
* `local-03-sign-in-failed.png`: wrong password.
* `local-04-connected.png` / `staging-04-connected.png`: connected, with badge, group and viewed-account selector.
* `local-05-account.png`: identity panel separating the RiftLab user, viewed account, tracked accounts and the local
  League account, plus devices and ownership.
* `local-06-admin-*.png`: members, ownership claims (admin-approved, not Riot-verified), audit log.
* `local-connected-overview.png` vs `local-standalone-overview.png`: same numbers, different source badge.
* `local-connected-players.png`: the distinct "unavailable" state.
* `staging-10..14-*.png`: restore, revoked device, server offline with stale label, standalone fallback, reconnected.
* `local-30-diag-*.png`: HTTPS required, unreachable, incompatible, untrusted, expired and mismatched certificates.

The invitation-redemption screenshot is left out because it shows a (synthetic, redeemed) invitation code.

## Known limitations

* **No persistent remote cache.** Offline, the desktop keeps the last screen visibly marked stale and offers the
  standalone archive. It never shows server data as current. This is the fallback the milestone allowed.
* **Local-only screens.** Players and player profiles, training and Live & overlay stay local-only. Role-preference
  saving, friend registration, rank refresh, teammate indexing and exports work only in standalone mode; connected
  mode disables them with a note.
* **Device labels** include the Windows computer name ("RiftLab desktop · ThePC"). It is visible to the user and group
  admins in the devices list.
* **Tunnel latency.** First analytics loads take about 1 s over the tunnel at 0.5 CPU (5.6 s p95 cold in the API-only
  measurement for the 300-match account).
* **Offline banner wording.** When the tunnel is up but the API is down, the headline says "Server unreachable" and
  the body uses the "server is down" text. Both are accurate, but the wording could be unified.
* **Recovery points pruned on the homelab.** The M3 drill point was pruned by 0.7.0 retention; the copy is on ThePC.

## Decisions requiring operator approval

1. **Lock image dependencies.** Replace version ranges with a hashed lock or constraints file for the image build, so
   an upstream release cannot change a build again. This is recommended before any production deployment.
2. **Production transport.** Production will use a loopback bind behind `tailscale serve` with HTTPS, as already
   approved. The desktop needs only the `https://…ts.net` address; nothing in the desktop configures Tailscale.
3. **Real friend access and real archive accounts.** Still not granted or attached.
4. **Scheduled jobs.** Daily audit cleanup with 180-day retention is prepared but not scheduled; production backups are
   not scheduled.
5. **Retention of the kept rollback directories** on the homelab (`staging-0.6.*`, `staging-0.7.0.dev1`,
   `staging-0.8.0.dev1`).

## Gate

M4 passes homelab staging acceptance on 0.8.0.dev2, pending the operator's review of this record. M5 stays blocked
until the operator accepts M4. Nothing is merged into `main`, pushed or deployed to production.
