# Phase 1 SQLite schema

| Table | Responsibility |
|---|---|
| accounts | Observed PUUID and Riot ID for a configured platform and route. |
| discoveries | Account, route and match ID with insert order for queued work. |
| scans and scan_pages | Checkpoint offsets, upper boundary and fingerprints. |
| resources and raw_responses | Per-resource status and original gzip-compressed response bytes keyed by SHA-256. |
| matches and participants | Queue, game version, date evidence, duration, remake flags and observed participant fields. |
| timeline_frames and timeline_deaths | Participant snapshot values and observed champion-kill events. |
| api_requests and api_limits | Local usage windows and Retry-After deadlines. |

Discovery rows and cursor changes commit together. An HTTP 200 response, its normalized rows and endpoint state commit together. Details and timelines have independent coverage. Unknown queues and missing fields are preserved. Historical rank and LP are outside the ingestion contract. A match creation fallback remains distinguishable from its reported start. Riot’s historical duration convention changed. Raw bytes preserve the original representation. [Riot duration guidance](https://github.com/RiotGames/developer-relations/issues/559)
