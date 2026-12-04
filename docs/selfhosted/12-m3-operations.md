# M3 operations: endpoints, permissions, operator tasks, upgrade and rollback

Version `0.7.0.dev1` (schema `s0003_auth`). Design and threat model: `11-m3-design.md`. Acceptance:
`13-m3-acceptance.md`. All staging identities are synthetic. Do not enable real friend access until the operator
approves it (§8).

## 1. Endpoint inventory

All bodies are JSON and limited to 16 KiB.
* Errors have the form `{"error": {"code", "message"}}`. Status codes:
  * `400` invalid request;
  * `401` unauthenticated or invalid token;
  * `403` forbidden or `password_change_required`;
  * `404` not found or not visible;
  * `409` conflict;
  * `413` body too large;
  * `429` rate limited (with `Retry-After`);
  * `503` busy (with `Retry-After`).
* Lists take `limit` (1–100) and `offset` (0–100 000).
* Responses carry `Cache-Control: no-store`.

| Method and path | Who | Purpose |
| --- | --- | --- |
| `GET /v1/health` | anyone | `{"status":"ok"}` only |
| `GET /v1/ready` | anyone | status plus `database`/`migrations`/`worker` = ok, pending, stale, absent or unreachable; no version |
| `POST /v1/auth/register` | holder of an invitation | `{invitation, username, display_name, password, device}` → tokens; joins the invitation's group as member |
| `POST /v1/auth/login` | anyone | `{username, password, device, device_id?}` → `access_token`, `refresh_token`, `expires_in`, `refresh_expires_in`, `device_id` |
| `POST /v1/auth/refresh` | refresh-token holder | `{refresh_token}` → a new pair (rotation; replay ends the session) |
| `POST /v1/auth/logout` | session | ends the current session |
| `GET /v1/me` | session (also while a password change is pending) | profile, `password_change_required`, current device |
| `PATCH /v1/me` | session | `{display_name}` |
| `POST /v1/me/password` | session (also while pending) | `{current_password, new_password}`; ends **every** session |
| `GET /v1/me/devices` | session | own devices |
| `DELETE /v1/me/devices/{device}` | session | revoke one own device |
| `POST /v1/me/devices/revoke-all` | session | `{keep_current}` |
| `GET /v1/me/accounts` | session | own claims and verifications, with history |
| `POST /v1/me/accounts` | member | `{group, account}`: claim a tracked account (grants nothing) |
| `DELETE /v1/me/accounts/{claim}` | claimant | end own claim |
| `PUT /v1/me/accounts/{claim}/main` | claimant | mark main account |
| `PUT /v1/me/accounts/{claim}/sharing` | verified owner | `{shared}`: withhold the account from or share it with the link's group |
| `GET /v1/groups` | session | own active groups and role |
| `GET /v1/groups/{g}` | member | name, role, active members (settings for admins) |
| `PATCH /v1/groups/{g}` | admin | `{name, invitation_ttl_hours, max_members}` |
| `GET /v1/groups/{g}/members` | member | members (admins also see suspended ones) |
| `PATCH /v1/groups/{g}/members/{user}` | admin | `{role, status}` (`active` or `suspended`); last-admin protected |
| `DELETE /v1/groups/{g}/members/{user}` | admin, or the member themself (leave) | remove; last-admin protected |
| `GET/POST /v1/groups/{g}/invitations` | admin | list; create (the token is returned once) |
| `DELETE /v1/groups/{g}/invitations/{inv}` | admin | revoke |
| `GET /v1/groups/{g}/accounts` | member | tracked accounts with ownership state (admins also see requests, withheld state, claim counts) |
| `POST /v1/groups/{g}/accounts` | admin | `{riot_id, region, platform}`: request tracking (needs operator approval) |
| `DELETE /v1/groups/{g}/accounts/{acc}` | admin | stop tracking in this group |
| `GET /v1/groups/{g}/claims` | admin | open claims in this group |
| `POST /v1/groups/{g}/claims/{claim}/verify` | admin | mark the verified owner (at most one per account) |
| `DELETE /v1/groups/{g}/claims/{claim}` | admin | end a claim or verification |
| `GET /v1/groups/{g}/audit` | admin | group events (`limit`, `before`); no client references |
| `GET /v1/groups/{g}/sync-status` | admin | per tracked account: archived matches, last change; worker last seen; queued jobs; collection disabled |
| `GET /v1/groups/{g}/accounts/{acc}/overview` | member | summary, seasons, lead conversion, deathless comparison |
| `…/champions` | member | champion table (and the comparable cohort when `champion` is given) |
| `…/roles` · `…/rolling` · `…/sessions` · `…/records` | member | role performance, rolling windows, session summaries (`queue=420` for ranked sessions), personal records |
| `…/laning` | member | checkpoints (CS, gold, XP and differences at 10/15/20…) and lead conversion |
| `…/economy` | member | per-phase CS and gold per minute, checkpoints |
| `…/deaths` | member | first death, per-phase death rates, map points (≤ 2 000, `truncated` flag), deathless comparison |
| `…/matches` | member | match history, paginated |
| `…/matches/{match_id}` | member | match detail as on the desktop (salted player keys, no PUUIDs) |
| `…/matchups?champion=` | member | lane-opponent and pairing results for one champion |
| `…/duo` | member | Duo Lab (`queue` 420/440, `last` ≤ 2 000, `days` ≤ 3 650, `min_games` 1–100) |
| `…/team` | member | Team Lab members and recurring groups (`queue` 420/440, `days`, `member`); teammates not tracked in the group are hidden |
| `…/ranks` | member | official dated rank observations of this account |

Analytics filters: `queue`, `role` (TOP, JUNGLE, MIDDLE, BOTTOM, UTILITY), `champion`, `patch` (`14.23`),
`since_ms`, `until_ms` (positive range ≤ 5 years). Every analytics response is
`{account, group, filters, cache: hit|miss, data}`.

There are no endpoints for imports, backups, migrations, repairs, shell or SQL access, files, secrets, jobs or Riot.

## 2. Permission matrix

Every row is covered by `tests/test_server_m3.py` (both engines) and by `m3-check` on the homelab.

* "Outsider" is an active member or admin of a *different* group.
* Legend: ✓ allowed; 401 unauthenticated; 403 forbidden; 404 not visible (same response as a non-existent id).

| Action | Anonymous | Member | Admin (same group) | Outsider |
| --- | --- | --- | --- | --- |
| Health, readiness | ✓ | ✓ | ✓ | ✓ |
| Register with a valid invitation; log in; refresh | ✓ | ✓ | ✓ | ✓ |
| Own profile, devices, password, claims | 401 | ✓ | ✓ | ✓ (own) |
| Another user's device or claim | 401 | 404 | 404 | 404 |
| View group, members, tracked accounts | 401 | ✓ | ✓ | 404 |
| All analytics surfaces of a tracked account | 401 | ✓ | ✓ | 404 |
| Analytics of an account tracked only by another group | 401 | 404 | 404 | ✓ in their own group only |
| Account withheld by its verified owner | 401 | 404 | 404 (listed as withheld) | 404 |
| Claim a tracked account | 401 | ✓ | ✓ | 404 |
| Create, list, revoke invitations | 401 | 403 | ✓ | 404 |
| Change roles or suspend members | 401 | 403 | ✓ (not the last admin) | 404 |
| Remove a member | 401 | 403 (self: leave ✓) | ✓ (not the last admin) | 404 |
| Group settings | 401 | 403 | ✓ | 404 |
| Request, untrack accounts; verify claims | 401 | 403 | ✓ | 404 |
| Group audit log, sync status | 401 | 403 | ✓ | 404 |
| Attach archives, approve requests, reset passwords, disable users, recover admins, backups, migrations | — | — | — | — (operator CLI only) |

**Session state applies to every request:**
* A suspended or removed member's existing token gets 404 for that group.
* A disabled user's token gets 401.
* A pending password change gets 403 everywhere except `/v1/me`, `/v1/me/password` and logout.

## 3. Operator tasks (homelab, tools container)

Run each command from the deployment directory as the deployment user. Staging example:

```
docker compose -p draftweaver-staging -f compose.staging.yml --env-file staging.env --env-file staging.ids.env \
  run --rm -T tools "riftlab-server auth <command> …"
```

The tools container has the database password but neither the token pepper nor the Riot key.

| Command | Effect |
| --- | --- |
| `auth bootstrap --group NAME --username USER [--display-name D] [--password-stdin]` | First group and admin, once. Without `--password-stdin` it prints a one-time password, and the first login must change it. Rerunning with the same arguments reports `already_bootstrapped`. Different arguments exit with code 3. |
| `auth create-group --name NAME --admin USER` | Additional isolated group |
| `auth reset-password --username USER [--password-stdin]` | Operator-authorized reset. Confirm the person's identity out of band first. Revokes every session and forces a change. |
| `auth set-user-status --username USER --status disabled\|active` | Disable (revokes sessions) or re-enable |
| `auth recover-admin --group G --username USER` | Final-admin recovery: promotes a current or former member to active admin |
| `auth attach-account --group G --riot-id NAME#TAG [--puuid P] [--region R] [--platform P]` | Make one archive account visible to one group. Reads local data only. `--puuid` resolves Riot ID collisions. |
| `auth approve-request --group G --account A [--puuid P]` | Approve a group admin's request against the local archive |
| `auth refresh-names` | Record Riot ID renames from the archive (after imports) |
| `auth prune [--audit-days 180] [--session-days 30]` | Retention: old sessions, audit events, rate-limit windows |
| `auth users` · `auth audit [--limit N]` | Inspection: no secrets. The audit view shows client references, not addresses. |

When you pipe a password, use `printf '%s\n' "$PW" | … --password-stdin` from a variable that was read with
`read -rs`. A password must never appear as a command-line argument.

## 4. Staging upgrade: 0.6.0.dev3 (M2 accepted) → 0.7.0.dev1

Prerequisites:
* The accepted M2 staging is running.
* The staging **public** key is at `staging-config/backup-public-key.asc`.
* `token_pepper` already exists: `init-staging-secrets.sh` created it in M1 and mounts it into the API only.

Procedure:
1. **Back up and verify before migrating:**
   ```
   docker compose … exec -T worker riftlab-server backup create --protect "pre-migration s0002 to s0003"
   docker compose … exec -T worker riftlab-server backup verify <recovery point>
   ```
   Record the recovery point name and its manifest counts. Do not continue unless `ok` is `true`. (`--protect` exists
   from 0.8.0; with 0.6.0/0.7.0 code, protect the point after upgrading: `backup protect <name> --reason …`.)
2. Check `sha256sum -c` against the package checksum, then extract the package into a **new** directory
   (`staging-0.7.0.dev1`). Copy `staging-secrets/`, `staging.ids.env`, `staging-config/` and `staging-imports/`
   from the current directory, keeping their modes and owners (`cp -a`).
3. `docker compose … down` in the old directory. Volumes and the database are kept.
4. Run `./smoke-test.sh` in the new directory. It builds 0.7.0.dev1, runs `migrate` (s0002 → s0003, additive) and
   repeats every M2 check plus the M3 section.
5. Verify the migration:
   * schema `s0003_auth`;
   * every M2 table count unchanged from the step 1 manifest;
   * `archive-check` clean;
   * no account visible before `attach-account`. `m3-check` attaches the synthetic staging accounts itself.

## 5. Rollback

The migration is additive and forward-only.

* **0.6.0.dev3 cannot start on an s0003 database.** Its `migrate` service does not know revision `s0003_auth` and
  fails, so the API never starts.
* **Rollback A (staging, schema only).** s0003 only added tables, so removing them returns the database to exactly
  the s0002 state. Only identity data is lost.
  1. Create and verify a backup first.
  2. Run, with `psql` in the postgres container:
     `BEGIN; DROP TABLE league_account_links, group_league_accounts, league_account_names, league_accounts,
     auth_audit_events, auth_rate_limits, auth_sessions, auth_devices, auth_invitations, auth_memberships,
     auth_groups, auth_users; DELETE FROM server_settings WHERE key = 'auth_bootstrap';
     UPDATE server_alembic_version SET version_num = 's0002_central_archive'; COMMIT;`
  3. Start the 0.6.0.dev3 directory and run its smoke suite.
* **Rollback B (full restore).**
  1. Stop the stack.
  2. Restore the step 1 recovery point on ThePC with `backup restore` and the off-server key, into a new database.
     Verify it there (`identical_to_manifest`).
  3. Load that verified database into a new staging database. The private key never goes to the homelab.
  4. Switch the 0.6.0.dev3 configuration to the restored database.
  5. Run the 0.6.0.dev3 smoke suite.
  * Sessions, users and audit events created after the backup are lost by design.

## 6. Backups and restore with the auth schema

* Recovery points include every M3 table. The manifest counts include all M3 tables except rate-limit windows.
* **Secrets in the dump.** Password hashes are Argon2id, token and invitation values are HMAC digests, and audit
  rows hold no secrets. The `token_pepper` is not in the dump.
* **After a restore**, every session and open invitation is unusable unless the same `token_pepper` file is
  deployed. Passwords keep working.
* **Restoring to a new environment:** generate a new pepper there. All users must log in again, and open invitations
  must be reissued. This is the safe default after a suspected secret leak as well.

## 7. Production transport (documented; not deployed in M3)

* `tailscale serve --https=443 http://127.0.0.1:8443` terminates TLS with the tailnet certificate.
* Set `RIFTLAB_TRUSTED_PROXIES=127.0.0.1` and `RIFTLAB_REQUIRE_HTTPS=1`.
* The API binds loopback. Production compose then publishes `127.0.0.1:8443` instead of the tailnet address.
* That change needs operator approval: no production or Tailscale changes in M3.
* The desktop (M4) refuses `http://` server URLs other than loopback.

## 8. Decisions requiring operator approval

1. Enabling real friend access: production bootstrap, real invitations and Tailscale ACL entries. **Not done.**
2. Attaching the real archive accounts (`attach-account`) after the real archive is imported into production.
   **Not done;** the real archive is not on the homelab.
3. The production transport layout in §7: loopback bind plus `tailscale serve`.
4. Argon2id cost on the homelab (§3 of the design; measured in `13-m3-acceptance.md`), and whether the API stays at
   0.5 CPU.
5. Audit retention (180 days) and whether `auth prune` becomes a scheduled job (not scheduled in M3).
6. The ownership verification procedure for claims (§7 of the design): an out-of-band admin judgment until RSO is
   available.
