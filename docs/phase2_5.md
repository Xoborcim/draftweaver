# RiftLab Phase 2.5 — Match explorer, visual overhaul and UX

This phase rebuilt the desktop renderer on top of the existing archive, analytics, Duo Lab, Team Lab and training modules. The production archive is only ever opened read-only by the new views. All new state lives in separate files in Electron's user-data folder (`%APPDATA%\riftlab-desktop`):

| File | Contents |
| --- | --- |
| `derived-cache.sqlite3` | Per-match summaries and the archived-player index, rebuilt automatically when a stored detail or timeline changes (keyed by the raw responses' SHA-256 and a derivation version). Safe to delete; it is rebuilt on the next launch (about 15 s for 550 matches). |
| `workspace.sqlite3` | Bookmarks, favorites, timestamped match notes and interface preferences (global filters, density, sidebar, list mode). |
| `ddragon/` | Data Dragon JSON and images. Versioned files are immutable and kept; the version list and queue metadata refresh at most twice a day. |
| `training.sqlite3` | Unchanged from Phase 2. |

## Backend modules

* `assets.py` — Data Dragon service. Resolves `gameVersion` (for example `16.8.766.8562`) to the newest Data Dragon release with the same major.minor (`16.8.1`); otherwise the closest earlier patch, or the latest for a match newer than the cached list. Downloads are deduplicated per asset, bounded to six concurrent requests, written atomically and remembered as missing for the session on 404. Requests use a dedicated HTTPX client with no custom headers, no redirects and an allow-list of `ddragon.leagueoflegends.com` and `static.developer.riotgames.com`. The Riot API key is never read by this module. Splash art and rune icons are unversioned and stored once.
* `match_detail.py` — full match view from the archived raw detail and timeline: all ten participants (KDA, CS, gold, damage dealt and taken, healing and shielding on teammates, vision, items, spells, runes, shares), team objectives and bans, per-minute frames, events, team gold, item history with `ITEM_UNDO` applied, skill order, laning comparison (solo and bottom duo) and death regions.
* `derived.py` — summary cache and salted player keys (`pl-…`). PUUIDs never reach the renderer.
* `profiles.py` — match browser filters and pagination, per-match goal evaluation, coaching, champion and player profiles, records, sessions, activity and search.
* `workspace.py` — bookmarks, favorites, notes, preferences with validation.

Analytics results are memoized per filter and archive fingerprint, and timeline-derived rows per stored resource, so repeated views avoid re-reading timelines (Solo/Duo analytics: 2.2 s cold, 0.05 s warm).

## Item history

Timeline item events are replayed per participant. `ITEM_UNDO` with `beforeId` reverts the latest live purchase of that item; with only `afterId` it reverts the latest live sale. Component `ITEM_DESTROYED` events at the same timestamp as an undone purchase are restored too. Undone actions stay visible but struck through. Nothing is inferred when the timeline is missing; the Build tab then says so.

## Map coordinate transform

A world point `(x, y)` from Match-V5 is drawn at `((x − west)/(east − west)·W, (north − y)/(north − south)·H)` for an image of size `W×H` covering `[west, south, east, north]`. Match-V5's `y` is the north–south world axis, so it flips once to downward screen rows.

| Asset | Bounds `[west, south, east, north]` | Source |
| --- | --- | --- |
| Bundled Map11 base texture | `[0, 0, 14850, 14850]` | Authored texture extent (see `phase2.md`). |
| Data Dragon `map11.png` (match patch) | `[-120, -120, 14870, 14980]` | Riot's published Summoner's Rift bounds for the minimap image. |
| Data Dragon `map12.png` (match patch) | `[-28, -19, 12849, 12858]` | Riot's published Howling Abyss bounds. |

Validation used the archive itself. Mean frame-0 (fountain spawn) positions were blue `(464, 400)` and red `(14386, 14349)` on map 11 and `(1048, 984)` / `(11970, 11505)` on map 12. With the table's bounds every spawn projects into the correct base corner, and 180,000 recorded per-minute positions trace the lanes, river and jungle paths on all three images. `tests/test_heatmap_projection.mjs` keeps those anchors as regression checks. Other maps (for example Arena, map 30) have no validated transform, so the map timeline and death markers are disabled for them.

The red-side perspective rotates both the image and the points 180° about the image centre. The death map can filter blue- or red-side games and show them in a shared “own base bottom-left” orientation.

### Named regions

Death locations on Summoner's Rift are labeled approximately: bases are the corner triangles where `x + y < 5400` (blue) or the mirrored condition (red); top lane is `x < 2200` or `y > 12600`; bottom lane is `y < 2200` or `x > 12600`; mid lane is `|x − y| < 1300`; the river is `|x + y − 14800| < 1100`; everything else is blue- or red-side jungle split by the anti-diagonal. A point that matches several regions, or lies within 450 units of a boundary, is reported as uncertain and shown as “approximate”.

## Map timeline (historical reconstruction)

Markers sit at each champion's last recorded per-minute position. Event markers use recorded event coordinates and fade over a configurable trail. Optional interpolation draws straight-line estimates between two snapshots with dashed, translucent markers. Vision, wards, movement and intent are not recorded and are never drawn. The readout shows team gold difference and your CS, gold, XP and level at the selected snapshot.

## Coaching

The coaching tab separates three kinds of content: goals evaluated for this single game (block targets when the match counted toward a training block, otherwise the role's current goal version), directly observed facts (percentiles against comparable games, records, events within 60 s after each death) and rule-based hypotheses, which are labeled as such. Death causes are never asserted.

## Privacy and network use

* Opening profiles, hovering or browsing makes no Riot API requests. The only new Riot request is the explicit **Track as friend** button, which resolves one Riot ID with Account-V1 exactly like Team Lab registration. Collecting a friend's matches still needs an explicit sync.
* Images reach the renderer through the `rlasset:` protocol. Electron's main process validates the path and forwards it to the authenticated local backend.
* API responses expose salted player keys and visible Riot IDs only.

## Keyboard shortcuts

`Ctrl K` or `/` search · `Alt ←/→` or mouse buttons 4/5 back and forward · `Ctrl B` collapse the sidebar · `G` then `O M A C P D T R` jump to Overview, Matches, Analytics, Champions, Players, Duo, Team, Records · `1–7` match tabs · `[` `]` newer/older match · `?` help.

## Verification

```powershell
.\.venv\Scripts\python.exe -m pytest -q
node --test tests\test_heatmap_projection.mjs
.\.venv\Scripts\python.exe -m riftlab.regression --database "C:\path\to\riftlab.sqlite3"
```

A window smoke test drives the real Electron window through routes and saves screenshots plus console errors:

```powershell
Set-Location .\riftlab
$env:RIFTLAB_SMOKE_DIR = (Resolve-Path ..\docs\screenshots).Path
$env:RIFTLAB_SMOKE_ROUTES = "/overview,/matches,/analytics/deaths"
.\node_modules\electron\dist\electron.exe .
Remove-Item Env:RIFTLAB_SMOKE_DIR, Env:RIFTLAB_SMOKE_ROUTES
```

## Known limitations

* Data Dragon has no historical LP, ranks or ward images; ranks are official observations only.
* Stat shards have no Data Dragon icons and are shown as labels.
* The bundled base texture is a single Map11 variant; the Data Dragon minimap is used per patch when online and falls back to the bundled texture when unavailable.
* Lane opponents and bottom-lane duos are identified only from unique assigned positions; otherwise the views explain why the comparison is unavailable.
* The match list paginates 40 matches per page rather than virtualizing an endless list.
* The live overlay remains a simulated preview.
