# RiftLab desktop and analytical modules

## Archive access and regression

The desktop reads the archive through one authenticated FastAPI process on an ephemeral IPv4 loopback port. Electron keeps the session secret in the main process, disables renderer Node access and exposes narrow preload methods. Riot keys stay in Windows Credential Manager and are read only by the Python collection process. The native password prompt runs independently of the renderer. The user-visible data folder contains training and archive-selection settings. Sync uses the existing archive lock, rate limits, transactional writes and Riot error handling. Pause stops background work between requests and interrupts rate-limit waits. An in-flight HTTP call can take up to its timeout to finish. A new sync resumes committed discoveries and resources.

The baseline command is read-only and reports observed values, expected values and pass/fail independently of the dashboard.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m riftlab.regression --database "C:\path\to\riftlab.sqlite3"
```

The Windows Store Python installation on the development machine placed the archive under `%LOCALAPPDATA%\Packages\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\LocalCache\Local\RiftLab\riftlab.sqlite3`. A different installation can use another folder. Use the desktop file picker if necessary.

## Personal analytics and training

Analytics use date, queue, role, champion and patch filters. The latest 5, 10, 20, 50 and 100 dated matches are measured separately. A session splits after a 90-minute gap from the previous match end. Win rates show Wilson intervals. Continuous means show approximate normal intervals when at least five observations exist. Champion posterior intervals use a ten-game beta prior centered on the observed record on other champions in the same queue and role, or a neutral prior when that comparison is unavailable. Familiarity is the share of matches played on that champion within the selected queue and role.

CS totals combine lane and jungle CS. Lane-only columns use lane CS. Checkpoints use the nearest prior observed snapshot within 75 seconds and never extend beyond the known match duration. Phase farming uses observed endpoint differences and elapsed time between those snapshots. Early, mid and late phases start at 0, 14 and 25 minutes. Phase death exposures use known game durations from matches whose archived personal deaths reconcile with match detail. Phase rates report approximate count-based intervals when there are at least five events. The death map uses archived Summoner’s Rift coordinates in a north-up projection. Gold-lead conversion separates a same-role opponent from complete-team gold and reports observed win rates among ahead and behind cases. These comparisons are descriptive.

Training uses a separate SQLite file under Electron's local user-data directory. It starts an eight-game Solo/Duo ADC block called **Laning consistency** with the requested Level 1 goals. Support starts with an editable target template. Saving goals creates a version. A new block adopts that version, while prior blocks retain theirs. Use a fraction such as `0.45` for the deathless-rate target. Evaluation is provisional until the block is complete and a goal has at least three observations. The maximum deaths goal is evaluated using mean deaths per game. Replay notes and feedback stay in the training database. Overlay settings remember the preview layout, role, position, scale and opacity. Game values in that preview are labeled simulated.

### Death map alignment

The app bundles a north-up PNG of Riot’s base Map11 minimap. The PNG was decoded from the installed static texture `assets/maps/info/map11/2dlevelminimap_base_baron1.tex`. It loads from the app at runtime and was prepared without changing the game files. It represents the base terrain across matches. Individual terrain and skin variants can differ.

The analytics plot keeps the existing bounds `[west, south, east, north] = [-120, -120, 14870, 14980]`. For a plot of width `W` and height `H`, a timeline event at Riot’s `(x, y)` is drawn at `((x - west) / (east - west) × W, (north - y) / (north - south) × H)`. The event’s `y` is the north–south world coordinate, so it flips once when mapped to downward-increasing screen rows. Higher world X goes right. Higher world Y goes up.

The image is placed by projecting its authored rectangle, `(0, 0)…(14850, 14850)`, into the same plot. The full image fits that rectangle without cropping. Measurements of the client’s fallback bounds differ from the authored texture extent by less than 0.3% per axis. Debug anchors use the reported Blue and Red Nexus turret world positions, rounded to whole units. They should land in the lower-left and upper-right bases, respectively. [Map11 texture, measured extents, and anchor positions](https://github.com/LeagueToolkit/ltk-manager/issues/638) · [Riot minimap asset documentation](https://developer.riotgames.com/docs/lol#data-dragon)

The phase selector applies to the map’s points and density layer. Heatmap and map opacity are independent. Point-only, heatmap-only and combined views share the same projection. Debug markers stay visible in all three modes when enabled. The analytical counts and exposure tables continue to use the dashboard filters.

## Team Lab

Migration `0003_team` adds tracked accounts, role preferences and timestamped official rank observations. Add a friend by visible Riot ID and select their platform. The collector resolves their PUUID through Account-V1, privately links matches already in the global archive, and uses per-account discovery and resource state to resume. A shared match retains one detail and one timeline in the archive. Team and owner sync use the same lock. The role matrix measures each real queue separately. Select one or more comparison accounts for with-versus-without analysis. A match with some, but not all, selected accounts is partial and stays outside both comparison groups. Explicitly hidden observations are unavailable.

Matched comparisons use the same queue and role, then the same champion and patch, same champion and approximate date, or same role and approximate date as samples allow. They describe associations. Solo/Duo and Flex remain separate. Official rank refresh records the queue, rank and observation timestamp from Riot League-V4. It supplies no rank for a historical match.

The explorer enumerates all 120 role permutations for five distinct tracked accounts including yourself. Locks and exclusions remove assignments, and a role needs at least three observed games. It shows the best five supported rows in the best-covered comparable component group. Role performance and champion proficiency use personal Bayesian win rates, consistency uses duration-adjusted death variability, teammate evidence comes from recorded ADC/support and mid/jungle role pairings, and preference comes from user settings. Component weights are provisional and editable. Sensitivity varies unmeasured components over their possible ranges and includes the conditional role win-rate intervals. Shared Flex groups and champion pairings can overlap. Shared matches show observed teammate participation only. [Riot developer policies](https://developer.riotgames.com/docs/lol#game-integrity) · [Official API reference](https://developer.riotgames.com/apis)

Team Lab has CLI equivalents for ordinary workflows. The desktop makes the same operations available without PowerShell after installation.

```powershell
$riftlabPython = ".\.venv\Scripts\python.exe"
& $riftlabPython -m riftlab --prompt-key team register "Friend Name#NA1"
& $riftlabPython -m riftlab team list
& $riftlabPython -m riftlab --prompt-key team sync "<friend-id>"
& $riftlabPython -m riftlab team profile "<friend-id>" --with self --queue 420 --days 90
& $riftlabPython -m riftlab team groups --queue 440
& $riftlabPython -m riftlab team pairs self "<friend-id>" --queue 440
& $riftlabPython -m riftlab team export --queue 440 --output-dir "./exports/team"
```
