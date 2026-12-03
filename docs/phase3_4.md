# RiftLab Phase 3–4 — Live Client integration and training overlay

> **Status:** the collector, milestone engine, reconciliation, post-game report and overlay are implemented and tested against a scripted Live Client simulator and in real Electron windows. **No real League of Legends game session has been observed yet.** Everything real-time ships disabled. See [Validating with a real game](#validating-with-a-real-game).

## Modules

| Module | Responsibility |
| --- | --- |
| `live_client.py` | Live Client Data API access, TLS pinned to Riot's game CA, timeouts, schema validation. |
| `live_session.py` | Game detection, local account identification, session state machine, sampling, event capture, milestone evaluation, reconciliation scheduling. |
| `live_milestones.py` | Milestone definitions, presets and the decision rules. Pure functions. |
| `live_store.py` | `live.sqlite3`: settings and gates, sessions, samples, events, milestones, notes. |
| `live_reconcile.py` | Linking a session to its Match-V5 record and settling uncertain milestones from official data. |
| `live_report.py` | Post-game report. |
| `live_manager.py` | Background thread, feature gates and the overlay payload in the desktop backend. |
| `live_simulator.py` | Scripted stand-in for the Live Client API (tests and development only). |
| `overlay.tsx`, `overlay-preload.ts`, `overlay-geometry.ts`, `ui/overlay-view.tsx` | Overlay window renderer, its narrow bridge, DIP placement and shared layouts. |
| `ui/pages/live.tsx` | Status and gates, overlay customization, sessions and post-game reports. |

Live data lives in `%APPDATA%\riftlab-desktop\live.sqlite3`, separate from the archive. The production archive is only read (reconciliation opens it read-only; fetching new official matches uses the existing sync lock and writer).

## Live Client Data API

* Origin `https://127.0.0.1:2999/liveclientdata/`. Endpoints used: `gamestats`, `activeplayer`, `playerlist`, `eventdata?eventID=` (cursor). The scoreboard rows of other players are parsed only to find the local player and are discarded; only events in which the local player is the killer, victim or assister (plus `GameStart`, `MinionsSpawning`, `GameEnd`) are stored.
* **TLS:** a dedicated SSL context trusts only Riot's *LoL Game Engineering Certificate Authority* (`riftlab/certs/riotgames.pem`, from `static.developer.riotgames.com/docs/lol/riotgames.pem`), requires a valid chain and TLS 1.2+, and is used only for the fixed loopback origin. Hostname matching is disabled for that context alone because the game's leaf certificate is not guaranteed to name the `127.0.0.1` literal. Global TLS defaults are untouched (a test asserts this).
* No Riot API key is used or needed. `RIFTLAB_LIVE_SIMULATOR` can point the client at a plain-HTTP simulator, and only `http://127.0.0.1:<port>` is accepted.
* Timeouts: 1.5 s per request, 1.0 s to connect. Loading screens answer 404/503 and count as "not available".
* Polling: no game → one probe after 5, 5, 5, 10, then every 15 s (a probe of the closed port takes about 1 s on Windows). Active game → one tick per second (4 local requests). Disconnected → every 2 s.
* Unknown or malformed fields become `None`; a missing `gameTime` or local identity is a schema error.

## Live Diagnostics

**Live & overlay → Diagnostics** refreshes every 2 seconds and shows API connection status (source, last successful poll, latency, consecutive failures, last error), session state and reason, the detected personal account, champion, game mode, game time, the latest raw CS reading, CS reporting precision (session and across real games, with recent readings), K/D/A, sampling frequency (median wall and game-time intervals, maximum gap), missing fields, connection interruptions, game-clock resets, schema errors, milestone states, reconciliation status, the gates, and a sanitized lifecycle log (bounded to 200 entries).

**Export sanitized log** writes `riftlab-live-diagnostics-<time>.json` to a folder you choose. It contains lifecycle state, timings, your own samples and milestones, and events with every player name replaced by `self` or `other`. It contains no API key, PUUID or Riot ID; the configured account is replaced by `self`.

## Session lifecycle

`idle → connecting → active → ending → awaiting_result → reconciled`, with `disconnected` and `incomplete` as side states.

* A failed request moves an active session to **disconnected**, never to an end state. When the game answers again with the same identity, champion and mode, and a game clock that has not been rewound by more than 5 s, the same session resumes. After 10 minutes without an answer the session moves to **awaiting_result** (`connection_lost`) and final milestones are left for official data.
* **Application restart:** open sessions reload as `disconnected` (`app_restart`) with their samples, events and decided milestones, and resume under the rule above.
* **GameEnd** (`Result` Win/Lose) evaluates final milestones and moves to `awaiting_result`; the end screen is ignored afterwards.
* **Remake:** a game that ends before 5:00 game time voids every milestone.
* **Practice Tool:** recorded and evaluated, then marked `incomplete` (`practice_tool`) because there is no official match.
* **Unsupported modes** (for example Arena) and **spectating** create one `incomplete` marker and nothing else.
* **Identity mismatch** (the local player is not the configured Riot ID): one `incomplete` marker; nothing is recorded.

## Metrics, units and definitions

All gameplay times are **game-clock seconds** from `gamestats.gameTime`, never wall-clock time.

| Metric | Definition |
| --- | --- |
| CS | `scores.creepScore` from `playerlist`. Reporting precision is **unverified**: it is not assumed to be 1 or 10. Each session is classified from its own readings: `unit_observed` once a reading that is not a multiple of 10 appears; `coarse_observed` after 10+ increases with every reading a multiple of 10; otherwise `unverified`. Milestones use exact values only for `unit_observed`, and otherwise a conservative 10-CS band (a bound, not an assumption). Across games the status stays `unverified` until at least three **real** (non-simulator) sessions agree; simulator sessions never count. |
| CS/min | CS ÷ (game time ÷ 60), shown after 1:00. Final value uses the `GameEnd` time. |
| Checkpoint observation | The latest sample at or before the checkpoint and no more than **5 s** earlier. Otherwise "no observation"; nothing is interpolated. |
| Phase farming | CS gained between the boundary observations (early 0–14:00, mid 14:00–25:00, late 25:00–end) ÷ elapsed minutes, with the step-size uncertainty. |
| Death times | `ChampionKill` events where the local player is the victim. If the deaths count rises without an event, the death is recorded as approximate (at or before that sample). |
| Time dead | Sum of the gaps after samples with `isDead`, each capped at 3 s. Approximate. |
| Gold, level, items | `activeplayer.currentGold`, level, and item IDs from `playerlist`. |

Samples are buffered and written every 5 s (about 29 writes per minute in total including events and decisions), capped at 12,000 samples and 3,000 events per session.

## Milestone engine

Targets come from the role's active training block, else its latest saved goal version, else a built-in preset. The role comes from the game's assigned position, else the "role for milestones" setting; with no role, no milestones are applied.

* **Bot preset (ADC):** 25/60/100/135/165/195 CS at 5/10/15/20/25/30 min, 6.5 CS/min, deathless first 10:00, 6 or fewer deaths.
* **Support preset:** deathless first 10:00 and 6 or fewer deaths. No farming targets are applied to supports.
* Optional phase targets `early_cs_per_minute` and `mid_cs_per_minute` can be saved in a goal version.
* Personal-record milestones (CS/min in games of 15 minutes or longer, kills) use your best archived game in the same role when at least 10 exist.

Rules: a milestone is decided once and never reopened by later play. Checkpoints are achieved as soon as the reading reaches the target before the checkpoint, and missed only when even the top of the step range is below it. Otherwise they are **uncertain**. A death before 10:00 misses "deathless first 10:00" immediately; a death at 10:00 or later cannot affect it. Final milestones (CS/min, total deaths, mid-game death rate, records) are decided only after `GameEnd`. Achievements are announced once; the "notified" flag is persisted, so reconnections and restarts do not repeat them.

## Reconciliation

After a game, sessions in `awaiting_result` are checked when no game is running: after 2 minutes, then with backoff (5, 15, 30, 60 minutes, 3 h, 6 h), for up to 72 hours. If the match is not in the archive and a Riot key is stored, RiftLab downloads the newest five matches through the existing collector. Expired keys (`credentials_expired`), a missing key, a busy sync and offline errors keep the session waiting; live data is unaffected.

A session is linked only if exactly one archived match passes every check: same champion; start within 6 minutes of the start estimated from the live clock; official duration within 90 s of the observed end; official kills and deaths equal to the final live values; not already linked. Otherwise it stays unlinked (`ambiguous_match`, `identity_uncertain`). On linking, uncertain or pending milestones are settled from the official timeline and match (marked "official"), and the report shows live-versus-official values.

## Overlay

An independent transparent, frameless, always-on-top (`screen-saver` level) window that is never attached to the game. Tested configuration: **borderless windowed**. Exclusive fullscreen is not supported and no workaround is attempted.

* Layouts: **Minimal** (CS, CS/min, deaths), **Training** (next milestones with progress), **Expanded** (champion, time, level, K/D/A and up to six milestones), **Milestone only** (nothing until an achievement, then a 5-second note).
* Opacity 20–100%, scale 0.6–2.0, lock/unlock (unlocked: drag to move, focusable, not click-through), click-through when locked, auto-hide outside active games, a configurable global hotkey (default `Ctrl+Shift+O`), saved layouts and a preview window with simulated, labeled data.
* Position is a display ID plus a relative position in that display's work area in device-independent pixels, so it survives Windows scaling changes and monitor rearrangement; a missing display falls back to the primary display.
* The overlay window has its own preload with no backend access. The main process polls `/live/overlay` every second while visible and every 4 s otherwise, and pushes only the gated payload. No sounds; one short fade.

## Compliance and feature gates

All gates default to off, and **post-game-only mode** defaults to on:

| Gate | Effect |
| --- | --- |
| `collector_enabled` | Development gate. Without it RiftLab never contacts the game. |
| `post_game_only` | Records silently; everything appears after the game. Overrides the two real-time gates. |
| `realtime_overlay` | Shows your own live CS, CS/min and K/D/A in the overlay. |
| `realtime_milestones` | Shows predetermined milestones and achievement notes in the overlay. |

Assessment against Riot's published policy (developer.riotgames.com/docs/lol, reviewed December 2026): overlays that "provide static data that is available prior to the game" are an approved example; products may not provide "game-session-specific information that would be previously unknown to the player" or "dictate player decisions", and products that serve players must be registered. RiftLab's live values are the player's own, already shown by the client, and the milestones are targets the player set before the game, so they do not reveal hidden information or prescribe actions. Live derived metrics and target comparisons are nevertheless not explicitly listed as approved, so they stay behind the gates until the product is registered with Riot and the use is confirmed. RiftLab never reads game memory, injects code or DLLs, sends input, exposes hidden or enemy information (including cooldowns), scouts players, predicts movement, gives tactical instructions or computes skill ratings.

## Performance (measured on the development PC, Windows 11, 2 displays)

| Measurement | Result |
| --- | --- |
| Collector idle, collector on, no game | 0.03% of one core; 1 probe per ~9 s; 0 database writes |
| Collector active (simulator at real speed, 60 s) | 1.56% of one core; 58 ticks; 232 local requests; 29 database writes/min |
| Live request latency (simulator, local) | p50 3.6 ms, p95 27 ms; tick wall time avg ≈30 ms, max ≈64 ms |
| Collector Python heap | 3.2 MB peak (tracemalloc) |
| Desktop backend during an active game (real window run) | ≈1.3% of one core, ≈106 MB working set |
| Electron processes during an active game | Browser 0.07%, GPU 0.1%, renderers 0.14% CPU; renderers 206 MB combined, overlay included |
| Recovery after a disconnect | Resumes on the next successful tick (≤2 s); covered by tests |

Heavy work (summary cache, analytics, official sync, asset downloads) stays in other threads and never runs on the collector tick; the overlay renderer only receives a small JSON payload. Buffers are bounded (samples, events, tick timings).

## Testing

```powershell
.\.venv\Scripts\python.exe -m pytest -q
node --test tests\test_heatmap_projection.mjs tests\test_overlay_geometry.mjs
.\.venv\Scripts\python.exe -m riftlab.regression --database "C:\path\to\riftlab.sqlite3"
```

`tests/test_live_timing.py` covers precision classification, delayed polling, exact checkpoint boundaries (inclusive 5 s window; readings after a checkpoint are not credited), game-clock resets (new session) versus small backward jitter (same session), repeated restarts that resume or close correctly, diagnostics and the sanitized export, and default-off gates. `tests/test_live.py` uses the scripted `FakeGame`: normal lifecycle, API unavailable and backoff, reconnection without duplicates, duplicate events, application restart mid-game, identity mismatch, missing observations, coarse CS, early termination, milestone timing including a late death after the deathless milestone, unsupported modes and Practice Tool, final milestones waiting for the end, support presets, long disconnects, official reconciliation (link, duplicate link, wrong champion, wrong score, not yet available), credential expiry and offline deferral, overlay settings persistence and validation, and the desktop API gates and report. `tests/test_overlay_geometry.mjs` covers multi-monitor and DPI placement.

Real-window check with the simulator (isolated profile, never touches your settings):

```powershell
Start-Process .\.venv\Scripts\python.exe -ArgumentList "-m riftlab.live_simulator --port 2998 --speed 4 --end-at 660"
Set-Location .\riftlab
$env:RIFTLAB_LIVE_SIMULATOR = "http://127.0.0.1:2998"; $env:RIFTLAB_USER_DATA = "$env:TEMP\riftlab-sim-profile"
$env:RIFTLAB_SMOKE_DIR = (Resolve-Path ..\docs\screenshots\live).Path; $env:RIFTLAB_SMOKE_LIVE = "1"; $env:RIFTLAB_SMOKE_ROUTES = "/overview"
.\node_modules\electron\dist\electron.exe .
```

## Validating with a real game

1. Launch RiftLab normally, open **Live & overlay → Status & gates**, turn on **Live collector** and leave **post-game-only** on.
2. Start a **Practice Tool** game in borderless windowed mode, play past 10:00, end the game.
3. Check the session in **Live & overlay → Sessions**: state `incomplete` with reason `practice_tool`, samples and the deathless/CS milestones present, and whether CS readings were multiples of 10.
4. Only after registering RiftLab with Riot and confirming the features: turn off post-game-only and turn on the real-time gates, enable the overlay, repeat in Practice Tool, then a normal game. After a normal game, check that the session reconciles to the right match.

## Known limitations

* Not yet validated against a real game session; field names follow Riot's documentation and may need adjustment after the first Practice Tool run.
* Live CS reporting precision is unverified until real games are observed; while unverified, checkpoints near a target stay uncertain until the official timeline settles them, and Practice Tool sessions can stay uncertain.
* The live client exposes no game ID, so linking relies on the strict checks above; a session can stay unlinked rather than risk a wrong match.
* Time dead is approximate. Kill events give death times but not causes.
* Exclusive fullscreen is unsupported. A hotkey already taken by another application is reported as unavailable.
* The real-time features need your own policy confirmation and Riot product registration before competitive use.
