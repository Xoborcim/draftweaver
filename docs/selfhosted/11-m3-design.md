# M3 design: authentication, authorization and friend groups

Status: implemented in `0.7.0.dev1` on branch `feature/m3-auth` (from `v0.6.0-m2`, commit `2b1a866`). Operations,
upgrade and rollback: `12-m3-operations.md`. Acceptance record: `13-m3-acceptance.md`.

M3 is the server side only: identity, sessions, groups, permissions and protected analytics endpoints. The desktop
connection experience (login screen, credential storage, server mode) is M4 and is not built here.

This document supersedes the authentication sections of `03-security-auth.md` where they differ. The differences
are listed in §13.

## 1. Scope and principles

* The service is a private app for one small friend group on a homelab (2 cores, 7.6 GB). The schema and
  authorization model support several isolated groups.
* **Tailscale is transport and network admission, not authentication.** Every request other than the two health
  probes needs an application session.
* **Authorization lives in the service layer.** Route handlers never run a query on an identifier from the request
  until `Access` (see §6) has resolved it inside the caller's group. Hiding a control in a frontend is never
  authorization.
* **Nothing private is public.** Anonymous callers get only `{"status": ...}` from `/v1/health` and `/v1/ready`:
  no version and no other server information.
* PostgreSQL holds all authentication state: sessions, rate-limit counters and audit events. There is no Redis and
  no separate identity provider. Both would add memory and moving parts that a group of five does not need.
* There are no Riot requests, no Riot authentication (RSO) and no generic Riot proxy. Staging uses synthetic
  accounts only.

## 2. Components

```
desktop (M4) ──HTTPS (tailscale serve)──► api container (uvicorn, loopback/tailnet)
                                            ├─ riftlab.server.auth.*      identity, sessions, groups, audit
                                            ├─ riftlab.server.protected   authorized analytics facade
                                            └─ riftlab.server.analytics_service (M2, unchanged) ─► PostgreSQL
operator (ssh) ──► tools container: riftlab-server auth … (bootstrap, reset, recovery, accounts, audit)
```

| Module | Responsibility |
| --- | --- |
| `auth/passwords.py` | Argon2id hashing in a bounded worker pool, password policy, dummy verification for unknown users |
| `auth/tokens.py` | Opaque random tokens; HMAC-SHA-256 digests with the `token_pepper` secret |
| `auth/ratelimit.py` | Fixed-window counters in the database (per username and per client) |
| `auth/audit.py` | Append-only audit events with redaction, group-scoped reads, retention pruning |
| `auth/service.py` | Users, registration, login, refresh rotation and replay detection, devices, password changes |
| `auth/groups.py` | Groups, memberships, invitations, League account associations, the `Access` authorization object |
| `auth/operator.py` | Local operator operations: bootstrap, password reset, admin recovery, account attachment |
| `protected.py` | The analytics surfaces, computed by the unchanged M2 functions after authorization |
| `api_v1.py` | HTTP routes: validation, bounds, error mapping. It holds no authorization logic of its own |

## 3. Identity

* **Users** have a unique `username` and an editable `display_name`. Usernames are 3–32 characters
  `[a-z0-9_.-]` and are compared case-insensitively (stored lower-case). They cannot be changed in M3. Display
  names are 1–48 printable characters. There is no email address.
* **Passwords:** 12–128 characters. A password that equals or contains the username is rejected, as is a short
  list of very common passwords. Only the Argon2id hash is stored.
* **Argon2id parameters:** `time_cost=3`, `memory_cost=65536` KiB (64 MiB), `parallelism=1`, 16-byte salt, 32-byte
  hash (argon2-cffi, RFC 9106). The parameters live in the encoded hash, so they can be raised later; `needs_rehash`
  then upgrades a hash at the next successful login.
  * Measured cost is recorded in `13-m3-acceptance.md`.
  * At most **2** hashes run at once (`RIFTLAB_AUTH_HASH_CONCURRENCY`, 1–4). Peak hashing memory is therefore
    128 MiB inside the 512 MiB API limit.
  * A caller that waits more than 5 s for a slot gets `503 busy` with `Retry-After`. The request queue cannot grow
    without bound.
* **Pepper:** the `token_pepper` secret (API container only) keys the HMAC digests of tokens and of rate-limit and
  client identifiers. Passwords are *not* peppered: the operator CLI must set and reset passwords from the tools
  container, which by design holds no API secret. Argon2id with 64 MiB per guess is the password defence.
* **Unknown users** cost the same as known ones. Login verifies against a fixed dummy hash, and the response is a
  generic `invalid_credentials`.

## 4. Sessions and devices

| Token | Format | Lifetime | Stored as |
| --- | --- | --- | --- |
| Access | `rla_` + 32 random bytes (base64url) | 15 min (`RIFTLAB_ACCESS_TTL_SECONDS`, 60–3600) | HMAC-SHA-256 digest |
| Refresh | `rlr_` + 32 random bytes | 30 days idle (`RIFTLAB_REFRESH_TTL_DAYS`, 1–90); a family ends 90 days after login | HMAC-SHA-256 digest |
| Invitation | `rli_` + 32 random bytes | Group setting, default 7 days (1 h – 30 days) | HMAC-SHA-256 digest |

Tokens are opaque: they carry no claims, are revocable at once and are useless without the database. A token is
shown exactly once, in the response that creates it.

**Lifecycle**

1. **Login** (`POST /v1/auth/login`) or **registration** (`POST /v1/auth/register`) creates a **device** and a
   session **family** with its first access/refresh pair.
   * The device has a public id, a client-supplied label (≤ 48 characters) and a platform (`windows`, `macos`,
     `linux`, `other`).
   * A desktop that already holds a device id may pass it to log in again on the same device. The id must belong to
     the same user and must not be revoked.
2. **Authenticated requests** send `Authorization: Bearer rla_…`. The server finds the session by digest. It checks
   that the access token has not expired and that the session, device and user are all active. It updates
   `last_seen_at` at most once a minute.
3. **Refresh** (`POST /v1/auth/refresh`) rotates the pair.
   * A single conditional `UPDATE … WHERE rotated_at IS NULL AND revoked_at IS NULL` claims the old row, and a new
     row in the same family is issued. The old access token stops working at once.
   * Presenting an already-rotated refresh token is **replay**. It revokes the whole family (the device's
     session), writes a `session.refresh_replay` audit event and returns the generic `invalid_token`.
   * Two concurrent refreshes with the same token therefore end the session. The M4 desktop must serialize refresh
     in its main process.
4. **Logout** revokes the current family.
5. **Revoking a device** revokes the device and all its families. **Revoke all** revokes every device of the user,
   except the current one if the caller asks to keep it.
6. **Password change** requires the current password. It revokes **every** session of the user, including the
   current one, and the client must log in again. An operator reset also revokes everything and sets
   `must_change_password`: such a session can only read `/v1/me`, change the password and log out.
7. **Suspension, removal and user disabling** are checked on every request, so existing tokens lose group access at
   once (§6). Disabling a user (operator) also revokes the user's sessions.

Expired and revoked session rows are pruned after 30 days (`riftlab-server auth prune`).

**Future Windows credential storage (M4, documented here, not built).**
* The desktop keeps the refresh token and device id only in the Electron main process, encrypted with
  `safeStorage`, which uses DPAPI under the user's Windows account. The access token lives only in memory.
* The renderer never sees a token. It calls the server through the existing IPC bridge.
* Logging out deletes the stored blob. Losing the device is handled by revoking it from another device or by the
  group admin.
* Windows Credential Manager (DPAPI-backed as well) is the fallback when `safeStorage` is unavailable.

## 5. Groups, roles and administration

* **Group roles:** `admin` and `member`. **Membership states:** `active`, `suspended` (keeps history and can be
  reinstated; no access) and `removed`.
* **Group admins** can:
  * issue, list and revoke invitations;
  * change members' roles and states;
  * edit group settings;
  * see the group's tracked accounts, request new ones and remove them;
  * verify ownership claims;
  * read the group's audit log and safe sync status.
* **App administration is not homelab administration.** No API role can run shell commands, query the database
  freely, touch files, read secrets, run backups, migrations or repairs, attach archive data or reach Riot. Those
  are operator actions in the local CLI, run through SSH on the homelab. There is no "server operator" flag in the
  database, so a group admin has nothing to escalate to.
* **No escalation by invitation.** An invitation always grants `member` in its own group. Promotion is a separate
  admin action, and admins act only inside groups where they are active admins.
* **Final admin protection.** The API refuses to demote, suspend or remove the last active admin of a group, and an
  admin cannot leave a group they are the last admin of. **Recovery:** the operator runs
  `riftlab-server auth recover-admin --group <id> --username <user>`, which promotes an existing member (or
  reactivates the account) and is audited.
* **Group creation** is an operator action (`auth bootstrap` for the first group, `auth create-group` for more).
  M3 has no self-service group creation.
* **Group settings:** `name` (1–48), `invitation_ttl_hours` (1–720, default 168), `max_members` (2–50, default 12).
  Redeeming an invitation fails cleanly once the group is full.

### Bootstrap

`riftlab-server auth bootstrap --group "<name>" --username <admin> [--display-name …] [--password-stdin]`

* No default credentials exist anywhere. With `--password-stdin`, the password is read from standard input and is
  never an argument, so it does not appear in shell history or `ps`. Otherwise a random 24-character password is
  generated and printed once, with `must_change_password` set.
* **Idempotent.** If the server is already bootstrapped with the same group name and username, the command reports
  `already bootstrapped` and changes nothing; in particular, it does not reset the password.
* **Refuses replacement.** If it was bootstrapped with a different administrator or group, it refuses with exit
  code 3. The command never edits an existing user. Changing administrators goes through the group admin API or the
  explicit, audited `recover-admin` and `reset-password` operator commands.
* The bootstrap marker lives in `server_settings` (`auth_bootstrap`) and is written in the same transaction as the
  user, group and membership. A concurrent second bootstrap fails on the unique constraints and rolls back.

### Password reset

There is no self-service reset, because there is no email. A user who forgot their password asks the group admin,
who asks the operator. The operator runs `riftlab-server auth reset-password --username <user>`, which:

* sets a new random temporary password, printed once (or read from stdin);
* sets `must_change_password`;
* revokes every session;
* writes `password.reset_by_operator` to the audit log.

The operator confirms the person's identity out of band (in person or on a known channel). Group admins cannot set
passwords. That prevents an admin from taking over a member's account.

## 6. Authorization

`Access` is resolved from the session on every request: the user, the user's active memberships, and the
`must_change_password` flag. Each service function takes it and checks access before it reads anything:

| Check | Rule |
| --- | --- |
| `access.group(public_id)` | The caller has an **active** membership in an **active** group. Otherwise `not_found`, the same response as a non-existent group, so ids cannot be probed. |
| `access.admin(public_id)` | The caller is an active **admin** of that group. Otherwise `forbidden` for members, `not_found` for non-members. |
| `access.account(group, account)` | The group check, and the account is `tracked` in that group and not withheld by its verified owner. Otherwise `not_found`. |
| Own resources (`/me/*`) | Filtered by `user_id` in the query itself. A device or claim id of another user is `not_found`. |

* Public ids are 128-bit random (`secrets.token_urlsafe(16)`). Defence in depth: they are not guessable, but the
  checks above, not unguessability, are the control.
* Repository queries always include the owning scope (`user_id`, `group_id`) in the `WHERE` clause, never as a
  filter applied after the read.
* `POST /v1/auth/*` and all reads are rate limited (§8). Every denial is a uniform JSON error.

### Visibility policy

| Data | Visibility |
| --- | --- |
| Credentials, sessions, devices, password state | The user only (group admins see neither devices nor sessions; operators use the CLI) |
| Personal settings, coaching preferences, replay notes, bookmarks, live diagnostics, overlay settings, desktop telemetry | Desktop only in M3. No server tables and nothing migrated. A future server copy must be private by default. |
| Membership list (username, display name, role, state) | Active members of the group |
| Invitations | Group admins (no token after issue) |
| Tracked League accounts (Riot ID, region, ownership state, main flag) | Active members of a group that tracks the account |
| Claims of other users | Group admins of the group the claim names; the claimant sees their own |
| Shared historical analytics, match history and details, Duo Lab, Team Lab, official rank observations | Active members of a group that tracks the account |
| Audit events | Group admins see events of their group with actor and target public ids, without client identifiers. Members see none. The full table is operator-only via the CLI. |
| Archive accounts not attached to any group | Nobody through the API |

**Matches involving several users or groups.** A match is shown in a group because a tracked account of *that*
group played it. It is always shown from that account's perspective.
* Other participants appear exactly as the desktop shows them: public Riot match data (Riot ID, champion, stats)
  with salted player keys, never PUUIDs. Players hidden by the game stay hidden.
* A group never learns that another group exists, which accounts other groups track, or that another group's
  account is in the same match. The server derives nothing across groups, and every cache entry is owned by one
  archive account (§7).
* If two groups track the same account, each sees the same shared analytics for it. Tracking is a per-group grant
  by the operator. The verified owner can withhold it from any group.
* Team Lab shows teammates by Riot ID only if they are tracked in the same group. Other teammates show their opaque
  member id. Official rank observations are shown only for accounts tracked in the group.
* Premade status is never inferred, and there are no unofficial ranks or MMR.

## 7. League account associations

| Concept | Meaning | Who sets it |
| --- | --- | --- |
| **Attached** (`league_accounts`) | An archive account (PUUID + region) known to the API registry | Operator CLI (`auth attach-account`) or the staging fixture |
| **Requested** | A group admin asks for a Riot ID to be tracked. The request holds no data and no PUUID. | Group admin (API) |
| **Tracked** | The account's shared analytics are visible to the group | Operator approves a request or attaches with `--group` |
| **Claimed** | A user says the account is theirs. It grants nothing beyond showing it in their profile. | Any member, for an account tracked in their group |
| **Verified** | A group admin confirmed the claim out of band. At most one verified owner per account (unique index). | Group admin (API) |

* **Typing a Riot ID proves nothing.** A claim never changes visibility. Several users may claim the same account,
  and the admin sees the ambiguity (`claims: 2`) and verifies at most one. Verifying a second owner fails with
  `conflict` until the first link is ended. Analytics for a claimed but unverified account are exactly the group's
  shared view.
* **Main account:** each user marks at most one claimed or verified account as main (unique index).
* **Renames:** the current Riot ID is shown. Each Riot ID the registry has seen is kept in `league_account_names`
  with first and last seen times. Attaching or refreshing from the archive records the archive's current Riot ID.
  The PUUID, not the Riot ID, identifies the account, so a rename never moves data between accounts.
* **History:** ending a claim or verification keeps the row (`status = ended`, `ended_at`, reason). Untracking keeps
  the group link with `status = removed`.
* **Eventual ownership verification** (documented, not built):
  * With a Production key, Riot Sign-On (RSO) can prove ownership. Personal keys cannot use RSO, and M3 implements
    no unofficial Riot authentication flow.
  * Until then, verification is an admin's out-of-band judgment, for example a temporary profile-icon change
    checked against an official Riot API read by the worker after approval.
  * Limitations: an admin can be deceived, and verification is only as strong as the group's trust. That is why a
    claim alone grants nothing, and verification grants only owner controls (withholding the account from a group,
    and in future "self" features).

**Existing M2 data.** s0003 attaches no archive account to anything. After migration every imported archive is
invisible to every authenticated user until the operator attaches it to a group explicitly.

## 8. Abuse protection and resource bounds

| Bucket | Limit | Key |
| --- | --- | --- |
| Login failures | 5 / 1 min and 20 / 1 h per username; 30 / 1 min per client | HMAC(pepper, username) / HMAC(pepper, client) |
| Registration attempts | 10 / 1 h per client | client |
| Refresh | 60 / 1 min per client | client |
| Authenticated API | 240 / 1 min per user | user id |
| Analytics computations (cache misses) | 30 / 1 min per user | user id |

* Exceeding a limit returns `429 rate_limited` with `Retry-After`. Failed logins are counted *before* hashing, so a
  locked username costs no Argon2 work. There is no permanent lockout: a friend can retry after the window, and an
  attacker gets 20 guesses an hour per username.
* **Client identity** is the socket peer address. `X-Forwarded-For` is honoured only from addresses listed in
  `RIFTLAB_TRUSTED_PROXIES`. The default is none, which is correct for a loopback bind or for `tailscale serve`
  forwarding from localhost (then list `127.0.0.1`).
* **Request size:** bodies over 16 KiB are rejected (`413`). JSON only.
* **Analytics:**
  * at most 2 concurrent computations (`RIFTLAB_ANALYTICS_CONCURRENCY`); waiters time out after 10 s with `503`;
  * list endpoints use `limit` ≤ 100 with an `offset` cursor ≤ 100 000;
  * filters are validated: queue id, role from a fixed list, champion ≤ 32 characters, patch format, date range ≤
    5 years;
  * raw archive payloads are never returned.

## 9. Authorization-safe caching

The M2 analytics cache (`derived_analytics_cache`) is keyed by `(owner_key, kind, params_hash)`. `owner_key` is the
salted key of one **archive account**, and an entry is valid only for that account's current generation. M3 keeps
that cache unchanged and adds two rules:

1. **Authorize first, then look up.** `protected.py` resolves `access.account(group, account)` before it computes
   any cache key. No code path reads the cache with an identifier taken from the request.
2. **Entries are viewer-independent.** A cached body depends only on the archive account and parameters, never on
   the viewer, the group or a session. Viewer-specific shaping happens after the cache read and is not cached:
   * Team Lab member masking;
   * removal of any field that is not shared.

HTTP responses carry `Cache-Control: no-store`. No shared HTTP cache, proxy cache or in-process cache holds bodies
across users.

## 10. Audit log

`auth_audit_events` is append-only through the application (no update or delete paths except operator pruning).

| Event family | Events |
| --- | --- |
| Authentication | `login.succeeded`, `login.failed` (reason internal), `login.rate_limited`, `register.succeeded`, `register.failed`, `logout` |
| Sessions | `session.refreshed` (not logged: too frequent; only the counter `last_seen_at`), `session.refresh_replay`, `device.revoked`, `devices.revoked_all` |
| Passwords | `password.changed`, `password.reset_by_operator` |
| Invitations | `invitation.created`, `invitation.redeemed`, `invitation.revoked`, `invitation.rejected` |
| Membership and permissions | `member.role_changed`, `member.suspended`, `member.reinstated`, `member.removed`, `member.left`, `admin.recovered`, `group.created`, `group.settings_changed`, `bootstrap.completed` |
| Accounts | `account.attached`, `account.requested`, `account.tracked`, `account.untracked`, `account.claimed`, `account.claim_ended`, `account.verified`, `account.main_set`, `account.withheld`, `account.shared` |
| Authorization | `access.denied` (admin-only routes refused for members) |

* **Fields:** time, event, outcome, actor user id, group id, target kind and public id, a client reference (first
  12 hex digits of HMAC(pepper, client address)), and a small details object.
* **Never logged:**
  * passwords, tokens or token digests, invitation codes;
  * authorization headers, request bodies, IP addresses in clear text, PUUIDs.
* A failed login records the normalized username only if it exists, as the user id; otherwise it records the
  username's HMAC prefix, so a typo or someone else's password never lands in the log.
* Application logs pass through the M2 sanitizer, which now also redacts `rla_`, `rlr_` and `rli_` tokens. Request
  logging never includes headers or bodies.
* **Retention:** 180 days (`auth prune --audit-days 180`), run manually by the operator in M3.
* **Access:** group admins read their group's events through the API without client references. Members cannot
  read audit events. The operator reads everything through the CLI.

## 11. Threat model

| Threat | Control |
| --- | --- |
| Password guessing online | Per-username and per-client windows checked before hashing; Argon2id; generic errors; constant-cost unknown-user path |
| Offline cracking after a database leak | Argon2id 64 MiB/3 passes; tokens are HMAC digests keyed by a secret that is not in the database or backups |
| Stolen access token | 15-minute life; revocable; never logged |
| Stolen refresh token | Rotation; replay revokes the family; device revocation; 90-day family cap |
| Invitation leak | 256-bit, single-use (atomic conditional update), expiry, revocation, member role only, max members, audited |
| IDOR or cross-group access | Scope inside queries; uniform `not_found`; random public ids; matrix tests with two groups |
| Privilege escalation | No operator role in the API; invitations grant `member`; admins limited to their group; last-admin protection; operator-only password reset |
| Removed or suspended member keeps a token | Membership checked on every request |
| Cache leakage | Authorize before cache key; viewer-independent entries; `no-store` |
| Log and backup leakage | Sanitizer patterns for tokens; no headers or bodies logged; backups contain only hashes and digests; pepper stays in the secrets directory and outside backups |
| Denial of service by hashing or analytics | Bounded pools with timeouts; per-user analytics limit; body size limit |
| Spoofed client address | `X-Forwarded-For` only from configured proxies |
| Transport sniffing | HTTPS through `tailscale serve` (tailnet certificate); the API binds loopback (staging) or the tailnet address (production); `RIFTLAB_REQUIRE_HTTPS=1` rejects requests that a trusted proxy reports as plain HTTP |
| Riot key misuse | Unchanged from M2: worker only; no proxy endpoint |

**Residual risks:**
* The operator, who has SSH and database access, can do anything.
* A malicious group admin can see everything their group may see and can verify a false ownership claim.
* Losing `token_pepper` invalidates all sessions and invitations, but not passwords.
* SQLite deployments (development only) serialize writers.

## 12. Migration `s0003_auth`

* Additive: it creates the M3 tables (`schema.M3_TABLES`) and their indexes on PostgreSQL and SQLite. It alters and
  deletes nothing, and no M2 row changes.
* No backfill: no users, groups or associations are created, so archives stay invisible (§7).
* Forward-only, like s0001 and s0002. Rollback restores the pre-migration backup into the 0.6.0 stack
  (`12-m3-operations.md`).
* **Before migrating**, the operator creates an encrypted backup with the staging or production public key and
  verifies it (`backup create`, `backup verify`). The upgrade procedure does not continue otherwise.

**Tables:** `auth_users`, `auth_groups`, `auth_memberships`, `auth_invitations`, `auth_devices`, `auth_sessions`,
`auth_rate_limits`, `auth_audit_events`, `league_accounts`, `league_account_names`, `group_league_accounts`,
`league_account_links`.

```
auth_users 1─* auth_memberships *─1 auth_groups 1─* auth_invitations
auth_users 1─* auth_devices 1─* auth_sessions (family_id groups one rotation chain)
auth_groups 1─* group_league_accounts *─1 league_accounts 1─* league_account_names
auth_users 1─* league_account_links *─1 league_accounts
league_accounts (puuid, region) ··· archive_accounts (logical link; no FK, so archive restores and imports stay independent)
```

## 13. Differences from `03-security-auth.md`

| Earlier design | M3 | Reason |
| --- | --- | --- |
| Argon2id with `token_pepper` | Argon2id without pepper; pepper keys token digests | The tools container must set passwords without the API secret |
| Passwordless invitation-only device enrolment | Not implemented | A password plus a revocable device is simpler to reason about; reconsider in M4 |
| `riftlab-server admin create` | `riftlab-server auth bootstrap` (idempotent) | Refuses replacement |
| Admin can run imports and backups | Operator CLI only | App administration is separated from homelab administration |
| Login 5/min per device and IP | §8 limits | Per-username and per-client windows checked before hashing |

## 14. Prepared for later milestones (interfaces only)

* **M4 desktop auth:** the token endpoints and device model above; `/v1/me` advertises `password_change_required`.
* **M5 automatic sync:** `Access.account()` is the authorization point the sync request will use. Sync is limited
  to tracked accounts, and job submission stays out of the API in M3.
* **Population analytics, draft recommendations, RCS, adaptive coaching, group performance review:** these go
  through the same `protected.py` facade with new kinds. Each must stay inside the group grant.
  * RCS stays retrospective and experimental.
  * No unofficial MMR, no skill rankings, no live scouting.
