# Security and authentication model

## Riot policy basis (reviewed December 2026)

From developer.riotgames.com (`/docs/portal`, `/policies/general`, `/docs/lol`):

* A **Personal** API key is for products serving "just the developer or a small private community". It can be registered without verification, is limited to 20 requests per second and 100 per 2 minutes per region, and cannot be used for anything public (including open alphas or betas). Development keys expire every 24 hours and cannot run a maintained product. Production keys are for large communities and need review.
* "If your product serves players, you must register it with us." All products are registered in, and audited through, the Developer Portal, and changes are audited too.
* "Do not include your API key in your code, especially if you plan on distributing a binary." Share keys only within the product's team. No "data broker" between the API and third parties. One product per key.
* Respect 429 responses and `Retry-After`; violations can disable access.
* No de-anonymizing players who cannot be identified from visible information, and no analysis of players hidden by the game. Display Riot IDs; use PUUIDs internally.
* The League Client API is unsupported; register the endpoints you use. Live Client and overlay rules are covered in `docs/phase3_4.md`.

**Required action (owner):** update the registered product in the Developer Portal to describe the self-hosted private group service. Cover the server collecting match history for consenting group members, Data Dragon use, the desktop's local Live Client and LCU use, and the small fixed member list. Keep the Personal key. Do not open the service to anyone outside the group.

## Threat model

| Asset | Threats | Controls |
| --- | --- | --- |
| Riot API key | Theft from a client, logs or backups; misuse as a proxy | Lives only in the worker container's secret file; never in the DB, images, logs, exports or API responses; no endpoint accepts arbitrary Riot paths; outbound requests are built from an allowlist of endpoint templates |
| Archive and personal data | Access by non-members; one member reading another's private data | Tailnet ACL plus application authentication; per-user and per-group authorization on every query; private notes never leave the desktop unless shared |
| Database | Exposure, tampering | Internal Docker network only; no published port; least-privilege roles (`riftlab_api` read and write on app tables, read-only on archive; `riftlab_worker` writes archive) |
| Desktop device | Stolen token | Device tokens are revocable, scoped and stored with Electron `safeStorage` (DPAPI on Windows); never visible to the renderer |
| Backups | Leakage | Separate volume, mode 700, optional age/GPG encryption; never include secret files |

## Network layer

* The API binds only to the host's Tailscale address. A tailnet ACL allows only the group's devices to reach `tag:riftlab:443`.
* HTTPS via `tailscale serve` or a tailnet certificate. The desktop refuses `http://` server URLs except `127.0.0.1` (development).
* The network is defence in depth, not authentication: every request is still authenticated at the application layer.

## Application authentication

* **Administrator** is created on the server CLI (`riftlab-server admin create`). It can create invitations, manage groups and permissions, revoke devices and sessions, read the access log, run imports and backups.
* **Invitations:** single-use, 7-day expiry, 128-bit random codes stored hashed. Each is bound to an intended display name and default group. Redeemed in the desktop wizard.
* **Credentials:** a username plus password (Argon2id, server-side pepper from `token_pepper`), or invitation-only device enrolment with no password for friends who prefer it (re-enrolment through a new invitation).
* **Devices and sessions:** each desktop enrolment creates a `device` (name, created, last seen, last IP on the tailnet). The device receives a refresh token (30 days, rotating, hashed at rest) and short-lived access tokens (15 minutes, opaque random, hashed). Revoking a device or user invalidates both immediately.
* **Authorization:** roles `admin` and `member`. Permissions are checked per resource:
  * a member reads their own Riot accounts' data, data of groups they belong to, and shared items;
  * a member requests sync only for Riot accounts linked to them or to their groups (rate-limited per user);
  * group data is visible to members of that group only;
  * private notes are never stored server-side unless the user shares them; shared training goals and live session summaries are per-item opt-in.
* **Riot account linking:** a user claims a Riot ID during onboarding. Without RSO (Production keys only), ownership cannot be proven cryptographically, so an administrator confirms claims. Until confirmed, the account can be viewed but not marked "self" for training features.
* **Access log:** append-only table of authentication events, permission denials, sync requests, exports, administrative actions and device changes (user, device, action, target, result, time). Retention 180 days. Contains no tokens or secrets.
* **Rate limits:** login 5 per minute per device and IP; sync requests 6 per hour per user; exports 10 per day per user.

## Desktop client security (changes from today)

* The main process stores the server URL and device token (`safeStorage`); the renderer still talks only through the existing IPC bridge, which gains the server transport and keeps the route allowlist.
* No Riot key exists on friends' machines. In server mode the onboarding hides the key screen. Standalone mode keeps Credential Manager.
* The local Live Client collector and overlay are unchanged and stay local. The server never contacts a desktop's localhost.
* What a desktop may send: sync requests for linked accounts, opt-in training goal versions, opt-in post-game summaries (no other players' names), and shared notes. Nothing else from local League endpoints is uploaded.

## Compliance gates

All Phase 3–4 gates stay client-side and default off: `collector_enabled`, `post_game_only` (on), `realtime_overlay`, `realtime_milestones`. The server cannot enable them. No memory reading, injection, automated input, hidden information, scouting or unofficial ranking anywhere in the system.
