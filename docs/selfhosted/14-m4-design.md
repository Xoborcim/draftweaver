# M4 design: connected desktop

Version `0.8.0.dev2` (server API generation 1, revision 2; schema unchanged at `s0003_auth`). 0.8.0.dev1 failed its
first staging build on a dependency release; dev2 only adds the pin (`15-m4-acceptance.md`). Branch
`feature/m4-connected-desktop` from `v0.7.0-m3` (`2f3cef9`). Acceptance: `15-m4-acceptance.md`.

M4 lets the existing Windows desktop use the central server. It does not rebuild the desktop: every screen, the
analytics, Duo Lab, Team Lab, training and the overlay are the M2 code paths. What is new is a connection layer in the
Electron main process, a second data provider, and the screens to set up, sign in and administer a group.

Approved decisions that shape this design:
* registration stays invitation-only;
* no real friend access, no real archive accounts attached, no Riot collection, no production deployment;
* production will be reached on localhost behind Tailscale Serve (the desktop never installs or configures Tailscale);
* ownership approved by a group administrator is labelled `admin_approved` and is never presented as Riot-verified.

## 1. Architecture

```
 renderer (React, sandboxed, contextIsolation)           main process (trusted)                        elsewhere
 ─────────────────────────────────────────────           ───────────────────────────────────           ──────────────────────
 window.riftlab.request(GET "/analytics?…") ──IPC──► dataRequestAllowed ─► ConnectionManager.data
                                                         │ sourceOf(path, mode)
                                                         ├─ private  ──────────────────────────────► local Python backend
                                                         ├─ local    (standalone) ─────────────────► (loopback, session secret)
                                                         └─ server   ─► remoteProvider ─► RemoteClient ─HTTPS─► RiftLab API
                                                                                       (tokens live here only)
 window.riftlab.remote(verb, "/v1/me/…") ───IPC──► remoteAllowed ─► ConnectionManager.api ─► RemoteClient
 window.riftlab.connectionAction(…) ────────IPC──► test | server | login | register | password | logout |
                                                   standalone | connected | select | reconnect | refresh
 window.riftlab.onConnection(listener) ◄──IPC───── PublicState (no tokens, no passwords)
```

* **One data contract.** The renderer keeps asking for the paths it always used (`/analytics`, `/matches`,
  `/matches/{id}`, `/champions/{name}`, `/records`, `/sessions`, `/activity`, `/search`, `/duo`, `/team…`, `/settings`,
  `/coverage`). Both providers answer with the standalone response shapes, so no screen has two code paths.
* **No duplicated analytics.** The server's desktop views (`/v1/groups/{g}/accounts/{a}/views/*`) call the same
  `riftlab.profiles`, `riftlab.analytics` and `riftlab.team` functions as the local backend, over the server's
  derived-summary cache. Filters, definitions and sample criteria are therefore identical; the parity tests compare
  the two backends on the same synthetic archive.
* **Explicit source.** Every response carries its source (`local`, `server`, `private`) and time. A remote failure is
  reported as a failure; the remote provider never answers with local analytics.
* **Context generation.** Any change of server, user, group, viewed account or mode increments `generation`. The
  renderer drops its whole cache on a new generation, and the main process discards responses that started under an
  older one (`context_changed`), so data of one account can never be shown under another.

### Modules (`riftlab/desktop/`)

| Module | Responsibility |
| --- | --- |
| `address.ts` | Parse and normalise a server address to a bare origin; HTTPS required except loopback with an explicit opt-in |
| `diagnostics.ts` | Classify network and API failures into specific kinds with user-facing explanations |
| `remote.ts` | `RemoteClient`: compat handshake, login/register/restore, single-flight refresh, request with one retry after 401, timeouts (15 s), 4 concurrent requests, cancellation, redirects refused |
| `vault.ts` | `SessionVault`: refresh token encrypted with Windows DPAPI (`safeStorage`), one file per server origin |
| `connection.ts` | `ConnectionManager`: mode, server, identity, group/account selection, offline backoff, generation |
| `provider.ts` | Remote provider: maps the renderer contract to the server views; private paths stay local |
| `allowlist.ts` | IPC allowlists for data requests and account/administration calls |
| `pin.ts` | Test-mode certificate pin (tests only) |
| `e2e.ts` | Test-mode driver for the real Electron window (tests only) |
| `future.ts` | Declarations reserved for later milestones (§11) |

## 2. Connection setup

First launch shows a choice: standalone (local archive) or connect to a server. The Connection screen offers address
entry, **Test connection** (reachability, TLS, `GET /v1/compat`), save, sign-in, invitation redemption, sign-out,
switching to standalone and back, and changing the server.

* The address is normalised to an origin; user info, paths, queries and fragments are refused. No address is built in.
* Plain HTTP is accepted only for a loopback host (`127.0.0.0/8`, `::1`, `localhost`) and only after the user ticks
  "Allow unencrypted HTTP to this PC only" (SSH tunnel or development). It is shown as such in the badge.
* `GET /v1/compat` must answer `service: riftlab`, `api: 1`, `revision ≥ 2`, and a `minimum_desktop` this build meets.
* The server, the loopback opt-in, the server-assigned device id and the last group/account per user are remembered in
  `connection.json` (no secrets).
* **Changing the server** asks for confirmation, signs out of the old server, deletes its saved session, device id and
  selections, and starts signed out on the new one. Local private data is not touched.
* Device registration happens at sign-in: the desktop sends a label (`RiftLab desktop · <computer name>`) and the
  server's device id is reused on later sign-ins.

### Diagnostics

| Condition | Kind | What the user sees |
| --- | --- | --- |
| Malformed address | `invalid_address` | Invalid server address |
| Remote `http://` | `https_required` | HTTPS required |
| Loopback HTTP without opt-in | `loopback_opt_in` | Unencrypted loopback is off |
| Tailscale address and no Tailscale interface up | `tailscale_disconnected` | Tailscale disconnected (RiftLab does not install or configure Tailscale) |
| Connection refused / reset / no route | `unreachable` | Server unreachable |
| Name does not resolve | `dns` | Server name not found |
| No answer in 15 s | `timeout` | Connection timed out |
| Untrusted, expired or mismatched certificate | `tls` | Invalid certificate, with the specific reason |
| Not a RiftLab compat answer | `not_riftlab` | Not a RiftLab server |
| API or desktop too old | `incompatible` | Incompatible server, with both versions |
| Wrong user name or password | `invalid_credentials` | Sign-in failed (generic) |
| Session past its maximum age | `session_expired` | Session expired |
| Logged out elsewhere, refresh replay | `session_revoked` | Session ended |
| Device removed | `device_revoked` | Device revoked |
| Password changed elsewhere | `password_changed` | Password changed |
| Account disabled or suspended | `account_suspended` | Account suspended |
| Group membership removed | `membership_removed` | No longer a group member (selection and data cleared) |

The refresh endpoint now tells the holder of a matching refresh token why it was refused (`error.reason`); an unknown
token still gets only the generic answer.

## 3. Transport security

* Remote traffic uses a dedicated Electron session partition (`riftlab-remote`, no cache, no cookies sent, credentials
  omitted) with Chromium's normal certificate verification against the Windows trust store. Redirects are refused, so
  tokens only ever go to the configured origin.
* Certificate verification is never disabled. The only exception is test mode (`RIFTLAB_TEST_MODE=1` together with
  `RIFTLAB_TEST_TRUSTED_CERT=sha256/…`): that one certificate is accepted in place of a certificate authority, but its
  validity period and host name are still checked (`pin.ts`); the interface shows "test certificate pin active".
* Production is expected at `https://<host>.<tailnet>.ts.net` via Tailscale Serve with a publicly trusted certificate.

## 4. Credential security model

| Material | Where it lives | Lifetime |
| --- | --- | --- |
| Password | Typed into the renderer, passed once over IPC to the main process, sent to the server; the field is cleared on submit | Never stored |
| Invitation code | Same path as the password; the field is cleared on submit | Never stored after redemption |
| Access token (15 min) | Main-process memory only | Until expiry, sign-out or context end |
| Refresh token (30 days, family 90 days) | `credentials/<sha256(origin)>.session`, encrypted with `safeStorage` (DPAPI, current Windows user) | Until rotation, sign-out, revocation or server change |
| Server origin, device id, selections, mode | `connection.json` | Until changed |

* If OS encryption is unavailable the session is kept in memory for the run only (shown in the Session panel); it is
  never written in clear. A corrupt or undecryptable file is deleted.
* Refresh is single-flight: concurrent requests that meet an expired access token wait for one refresh. A refused
  refresh ends the session locally (vault cleared) and explains why; there is no silent re-authentication with stored
  passwords because none are stored.
* Sign-out calls `POST /v1/auth/logout`, then deletes the vault file whatever the outcome.
* Changing the password goes through the main process, which signs in again with the new password; the server ends
  every other session.
* No token, password or invitation ever reaches the renderer, `localStorage`, `sessionStorage`, cookies, logs or crash
  reports. The Electron tests scan the whole profile directory and the logs for token prefixes, the synthetic
  password and the invitation.

### Renderer isolation and IPC

`contextIsolation`, `sandbox`, no `nodeIntegration`; navigation and new windows are blocked; every handler checks the
sender frame. The preload exposes `request`, `remote`, `connection`, `connectionAction`, `onConnection` plus the
existing desktop functions. `request` accepts only `GET`/`POST` on the renderer data paths. `remote` accepts only the
listed account and administration routes (`/v1/me`, devices, accounts, groups, members, invitations, tracked accounts,
claims, audit, sync status, ranks); never `/v1/auth/*`, never the password route, never the analytics views directly,
never absolute URLs or path traversal.

## 5. Screen migration

| Screen | Renderer paths | Connected source | Status |
| --- | --- | --- | --- |
| Overview | `/analytics`, `/matches?limit=6`, `/sessions`, `/settings`, `/coverage` | views `analytics`, `explorer`, `sessions`, `status` | Migrated |
| Match history (Match Explorer) | `/matches?…` | view `explorer` (filters, paging, `ids` for bookmarks) | Migrated; training-block filter local-only |
| Match detail (all tabs) | `/matches/{id}` | view `matches/{id}` (summary, neighbours, coaching without training) | Migrated |
| Analytics: career, roles, rolling | `/analytics` | view `analytics` | Migrated |
| Analytics: laning and economy | `/analytics` | view `analytics` | Migrated |
| Analytics: death maps | `/analytics` | view `analytics` (heat-map points capped at 5,000) | Migrated |
| Champions, matchups | `/analytics`, `/champions/{name}` | views `analytics`, `champions/{name}` | Migrated |
| Ranked sessions | `/sessions?ranked=true` | view `sessions` | Migrated |
| Personal records | `/records` | view `records` | Migrated |
| Activity | `/activity` | view `activity` | Migrated |
| Duo Lab | `/duo` | M3 `duo` | Migrated; teammate indexing and exports local-only |
| Team Lab (roles, groups, pairs, configurations, ranks) | `/team…` | M3 `team`, views `team/members/{m}`, `team/pairs`, `team/explore` | Migrated; only teammates tracked by the group appear; role-preference saving, friend registration, rank refresh and exports local-only |
| Official ranks | inside Team Lab and profiles | M3 `ranks` | Migrated (observations only, no estimates) |
| Compare | `/matches/{id}` ×2 | view `matches/{id}` | Migrated |
| Bookmarks | `/matches?bookmarked=true` | view `explorer?ids=` with the local bookmark list | Migrated (bookmarks stay local) |
| Global search | `/search` | view `search` (champions and matches; no players) | Migrated |
| Players, player profiles | `/players…` | — | Local-only (built from the local archive) |
| Training | `/training` | local | Local-only by design |
| Live & overlay | `/live…` | local | Local-only by design |
| Data sync | `/sync`, `/coverage` | view `status` (server coverage) | Connected mode shows server coverage; collection is server-side |
| Settings | `/settings?scope=local` | local | Local preferences in both modes |

Every migrated screen was exercised in the real Electron window against both providers on the same synthetic
archive; results are in `15-m4-acceptance.md`.

## 6. States the user can tell apart

`Failure` renders a family per kind, with its own class, wording and actions:
offline (reconnect, use standalone), unauthorized (sign in — not shown for "no permission"), unavailable (switch to
standalone), missing (no data for this account), busy (rate limited), error. Loading uses skeletons and empty states
use the existing empty panel, so loading, empty, unauthorized, unavailable and offline are visibly distinct.

## 7. Offline behaviour

* The topbar badge always shows the mode, the source, the viewed account and "updated … ago". When the connection is
  not online the badge says *Stale* and a banner states that nothing on screen is current, with the time of the last
  successful refresh.
* Network failures put the connection offline and schedule bounded reconnects at 2, 4, 8, 16, 32, 60, 60, 60 s, then
  stop; **Reconnect now** restarts the sequence. Switching context cancels all in-flight requests.
* **No remote data is cached on disk.** Secure offline caching per user, server and group was not built in M4; the
  offline fallback is the existing standalone archive, which the user chooses explicitly (banner button). It is
  labelled "Local archive" in the badge, so local data is never mistaken for server data.

## 8. Account and group screens

* **Account**: display name, group and role, the four identities (§9), claimed League accounts with main-account
  selection and ownership labels ("Admin-approved (not Riot-verified)", "Claimed (awaiting admin approval)"),
  sessions and devices (revoke one, sign out other devices), password change.
* **Sidebar**: group selector (when more than one group), viewed-account selector listing only accounts the server
  reports as tracked for that group.
* **Administration** (group admins only; the server remains authoritative): members (role, suspend/reinstate,
  remove), invitations (create — code shown once — and revoke), tracked accounts (track, stop tracking), ownership
  claims (approve as admin-approved, reject), server data status, audit log. No operator functions, database
  commands, backup material or Riot key are reachable from the desktop.

## 9. Identities

| Identity | Source | Used for |
| --- | --- | --- |
| RiftLab user | Server session | Authorization, account and admin screens |
| Viewed analytics account | Selection from the group's tracked accounts | Server analytics only |
| Tracked friend account | Group's tracked accounts | Duo/Team Lab within the group |
| Local League account | League client on this PC / local archive owner | Live collection, overlay, post-game reports, training |

Switching the viewed account changes only the analytics source. Live collection, the overlay and training read the
local client and local profile regardless; the Electron tests switch to a friend's account and confirm the live state,
overlay and training are unchanged. No live client credentials or LCU details are sent to the server, live telemetry
is never uploaded, and the post-game-only defaults are unchanged.

## 10. Private local data

Replay notes, bookmarks, favourites, training goals and history, overlay settings, local logs, League client
credentials and preferences stay in the local workspace in both modes. Nothing is uploaded on connect. Bookmarks and
favourites are merged into server results on this PC (by match id and champion name) without being sent anywhere.
Training is always the local profile's, so another account's training data cannot be edited from the viewed account.

## 11. Prepared, not implemented

`riftlab/desktop/future.ts` declares provider interfaces for match sync status, population analytics, draft
recommendations, retrospective RCS, coaching and group review. None is implemented, wired to IPC or offered by the
server. The recovered 25,000-match population dataset is not modified or recollected; RCS remains retrospective and
experimental.

## 12. Server changes in 0.8.0 (dev1, dev2)

* `GET /v1/compat` (public): `{service, api, revision, minimum_desktop}`; no package version.
* Desktop views under `/v1/groups/{g}/accounts/{a}/views/`: `analytics`, `explorer`, `matches/{match_id}`,
  `champions/{name}`, `records`, `sessions`, `activity`, `search`, `status`, `team/members/{member}`, `team/pairs`,
  `POST team/explore`. Same authorization as the M3 sections (member of the group, account tracked and not withheld;
  404 otherwise), no PUUIDs, no private desktop data, explorer bounds validated.
* Refresh failures carry `error.reason` for the token holder: `session_expired`, `session_revoked`,
  `device_revoked`, `password_changed`, `refresh_replay`, `account_suspended`.
* Ownership entries carry `verification: "admin_approved"` when an administrator approved them (otherwise null).
* The per-user analytics rate limit is 120 requests per minute (a desktop screen issues several view requests).
* Operator: `riftlab-server backup create --protect REASON`, `backup protect`, `backup unprotect` (M3 closeout,
  committed separately); `riftlab-server m4-check` for staging.
* dev2: `opentelemetry-api<1.46` in the package dependencies. FastAPI 0.165's built-in telemetry calls
  `opentelemetry._logs.get_logger` with the pre-1.46 signature, so with 1.46.0 every request failed with HTTP 500.
