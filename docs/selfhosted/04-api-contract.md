# API contract (server v1)

Base: `https://<host>/v1`. JSON over HTTPS. All endpoints except `/health`, `/auth/enroll` and `/auth/login` require `Authorization: Bearer <access token>`. Errors use `{"error": {"code": "...", "message": "..."}}` with conventional status codes. Every list endpoint supports `limit` and `cursor`. Responses include `ETag` and support `If-None-Match` so the desktop cache can revalidate cheaply. Timestamps are epoch milliseconds.

There is **no generic Riot proxy**: no endpoint accepts a Riot path, host, header or query to forward.

## Auth and devices

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Liveness, DB reachability, server version, data freshness (no auth, no data) |
| POST | `/auth/enroll` | `{invitation, device_name, username?, password?}` → `{access_token, refresh_token, user}` |
| POST | `/auth/login` | `{username, password, device_name}` → tokens |
| POST | `/auth/refresh` | Rotating refresh |
| POST | `/auth/logout` | Revokes the current device session |
| GET | `/me` | User, roles, linked Riot accounts, groups, sharing preferences |
| GET/DELETE | `/me/devices[/{id}]` | List or revoke own devices |

## Riot accounts and sync

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/riot-accounts` | Claim a Riot ID and platform; the worker resolves it via Account-V1 (scheduled job) |
| GET | `/riot-accounts/{key}` | Status: resolved, confirmed, last sync, coverage |
| POST | `/riot-accounts/{key}/sync` | `{mode: "recent"|"post_game"|"backfill"}` → job id. Allowed only for accounts the user may sync |
| GET | `/jobs?mine=1` · `/jobs/{id}` · POST `/jobs/{id}/cancel` | Progress, retry state, cancellation |

`{key}` is a server-salted account key, never a PUUID.

## Personal analytics (existing desktop routes, scoped by subject)

The current desktop routes are kept with an added `subject` (account key) parameter, so the existing views work unchanged:

`/analytics`, `/matches`, `/matches/{match_id}`, `/champions/{name}`, `/players/{player_key}`, `/records`, `/sessions`, `/activity`, `/search`, `/duo`, `/team/*`, `/training` (shared goal versions), `/assets/meta`, `/assets/img/...` (Data Dragon only).

Authorization: `subject` must belong to the caller or to a group the caller belongs to. Responses carry `X-Data-Freshness: <newest stored match ms>` for stale-data indicators.

## Groups

| Method | Path | Purpose |
| --- | --- | --- |
| GET/POST | `/groups` | List own groups; admins create |
| GET/PATCH | `/groups/{id}` | Details and settings |
| POST/DELETE | `/groups/{id}/members[/{user}]` | Admin membership management |
| GET | `/groups/{id}/activity` · `/groups/{id}/matches` · `/groups/{id}/records` · `/groups/{id}/roles` · `/groups/{id}/compatibility` | Shared, descriptive group views with sample sizes |
| GET/POST | `/groups/{id}/notes` | Group notes (shared by design) |

## Sharing

| Method | Path | Purpose |
| --- | --- | --- |
| PUT | `/me/sharing` | Defaults: goals, live summaries, notes (private by default) |
| POST | `/shares` | Share one item (goal version, live session summary, note) with a group |
| DELETE | `/shares/{id}` | Unshare |
| POST | `/live-summaries` | Opt-in upload of a finished local live session summary (own data only, no other players' names) |

## Cache sync for offline use

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/cache/manifest?subject=…` | Versions and hashes of cacheable datasets (summaries, champion pool, records, recent match details) |
| GET | `/cache/bundle/{name}?since=…` | Incremental, gzip JSON bundles for the desktop's SQLite cache |

## Administration

`/admin/invitations`, `/admin/users`, `/admin/devices`, `/admin/access-log`, `/admin/imports` (archive import jobs and reports), `/admin/backups` (list, trigger, verify), `/admin/jobs` (all jobs, priorities, pause or resume of workloads), `/admin/meta/datasets` (future Draftweaver provenance).

## Versioning

Breaking changes go to `/v2`. The desktop sends `X-RiftLab-Client: <version>`, and the server answers `426` with a message when a client is too old.
