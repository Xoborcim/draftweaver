# Draftweaver (RiftLab)

Draftweaver is a private League of Legends archive and analytics app. The group server runs on **Linux** with Docker and PostgreSQL. Group members use the **Windows** desktop app and connect to the server over private HTTPS on Tailscale.

## Host the group server on Linux

1. Use a Linux host with Docker Engine 24 or later, the Docker Compose plugin 2.20 or later, and a non-root account that can run Docker.
2. Download and extract the server handoff ZIP on the host. Open `HOST-SETUP.md` inside for checksum verification, Docker startup, the public backup key, and private HTTPS setup. [Download the Linux server handoff](https://github.com/Xoborcim/draftweaver/releases/download/v1.0.0/Draftweaver-v1.0-server-handoff.zip)
3. Verify the server from another device on the group's Tailscale network, then give the group owner the HTTPS URL. The owner sets up the first admin account and member invitations. [Server operations guide](deploy/group/README.md)

The optional prebuilt Docker images are for **x86-64 Linux** when both the deployment user's UID and GID are `1000`. The handoff also includes instructions for building the images on the server. [v1.0.0 release files](https://github.com/Xoborcim/draftweaver/releases/tag/v1.0.0)

## Join the group on Windows

1. Install Python 3.11 or newer and Node.js 22 LTS or newer on Windows 10 or 11. Sign in to the group's Tailscale network.
2. Download and extract the desktop ZIP, then double-click `Install Draftweaver.cmd`. [Download the Windows desktop installer](https://github.com/Xoborcim/draftweaver/releases/download/v1.0.0/Draftweaver-desktop-ed1e94d.zip)
3. Launch Draftweaver from the desktop shortcut. Enter the HTTPS URL and one-time invitation code from the group owner. The group server handles Riot collection for members. [Member setup guide](docs/GETTING-STARTED.md)

## Develop the Windows desktop app from source

Set up the Windows Python environment and Node.js once. Run these from the project root in PowerShell.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
Set-Location .\riftlab
npm.cmd install
npm.cmd run build
npm.cmd start
```

After setup, double-click **Launch Draftweaver.cmd** inside the `riftlab` folder. Use **Application settings** to choose an existing archive if auto-detection does not find it. The app checks the standard local-data folder and a single matching Windows Store Python local-data folder. Enter the Riot key using **Set or replace Riot key**. The native dialog writes it to Windows Credential Manager. The older command-line `RIOT_API_KEY` path remains available for CLI users. [Desktop, analytics and Team Lab details](docs/phase2.md)

Phase 2.5 adds a match explorer with seven-tab match pages, champion and player profiles, a patch-accurate Summoner’s Rift death map and map timeline, official Data Dragon assets cached for offline use, global search (Ctrl K), bookmarks, notes, records, an activity calendar and persistent global filters. [Phase 2.5 details](docs/phase2_5.md)

Phase 3–4 adds an optional live collector for Riot's local Live Client Data API, per-game training milestones, post-game reports reconciled with Match-V5, and a separate transparent overlay window. Everything real-time is off by default behind feature gates. [Live collector and overlay](docs/phase3_4.md)

[Architecture, roadmap, and test strategy](docs/architecture.md) · [Database schema](docs/schema.md)

## Run the Python tests on Windows

Run these commands from the project folder in PowerShell. Python 3.11 or newer is required. Python 3.13 is the development interpreter.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m pytest -q
```

By default, Windows stores the database under `%LOCALAPPDATA%\RiftLab\riftlab.sqlite3`. Set a different path with the global `--database` option or a nonsecret `riftlab.toml`. Copy `riftlab.example.toml` if you want to edit the profile. Settings paths are resolved relative to that file. The default profile works without a TOML file.

## Collect your history

Use a development or personal Riot key from the Developer Portal. Use `--prompt-key` for a hidden prompt, or omit that option if `RIOT_API_KEY` is already set in the local process environment. Global options come before the subcommand.

```powershell
.\.venv\Scripts\python.exe -m riftlab --prompt-key resolve
.\.venv\Scripts\python.exe -m riftlab --prompt-key recent
.\.venv\Scripts\python.exe -m riftlab --prompt-key backfill
.\.venv\Scripts\python.exe -m riftlab status
.\.venv\Scripts\python.exe -m riftlab validate
```

`backfill` starts with up to 50 recent Solo/Duo and Flex matches, then downloads unfiltered history. Stored resources are reused. Combined selection verifies both queue IDs in match details, merges dated matches across the queues, and downloads timelines for the newest 50. It can fetch up to 50 qualifying detail records per queue to make that merge. [Riot API reference](https://developer.riotgames.com/apis#match-v5) · [Official queue IDs](https://static.developer.riotgames.com/docs/lol/queues.json)

```powershell
.\.venv\Scripts\python.exe -m riftlab --prompt-key recent --queue solo
.\.venv\Scripts\python.exe -m riftlab --prompt-key recent --queue flex
.\.venv\Scripts\python.exe -m riftlab --prompt-key recent --queue ranked
.\.venv\Scripts\python.exe -m riftlab --prompt-key recent --queue all
```

`ranked` is the default for `recent` and `validate-live`. `420` and `440` are aliases for `solo` and `flex`. Filtered selections can contain fewer than 50 matches when eligible details are unavailable or history runs out. Combined selection also needs a match date. `all` keeps Riot's unfiltered order, including queues such as 710, which also remain in the unfiltered backfill and career export.

To list IDs without downloading match bodies, run:

```powershell
.\.venv\Scripts\python.exe -m riftlab --prompt-key discover
```

You can pause a discovery pass with `discover --max-pages 1` or use Ctrl+C. Rerun the command to use its saved cursor. Use `discover --restart` or `backfill --restart-discovery` for a fresh unfiltered scan when you want to recheck gaps caused by changing upstream history. `recent --retry-gaps` and `backfill --retry-gaps` recheck unavailable or invalid resources. After a 401 or 403, check or renew the key and rerun. An API delay may span reruns because the Retry-After deadline is stored locally. [Riot authentication and rate-limit guidance](https://developer.riotgames.com/docs/portal)

For the optional read-only coverage API:

```powershell
.\.venv\Scripts\python.exe -m riftlab serve
Invoke-RestMethod http://127.0.0.1:8765/coverage
```

## Coverage and validation

Status reports the oldest and newest known match dates, queue counts, discovery checkpoints, and separate detail and timeline results. Unfiltered discovery paginates until Riot returns an empty page. A repeated page produces a visible stalled state. After fetching known IDs, older searches use dated upper boundaries from retrieved matches. Riot’s service can limit historical reach. A successful backfill records the reachable archive and gaps from this run. [Riot historical coverage discussion](https://github.com/RiotGames/developer-relations/issues/517)

Successful HTTP response bodies are stored as exact gzip-compressed JSON bytes. Structurally invalid responses are retained separately from normalized data, and 404s are counted as unavailable. Validation checks SQLite integrity, foreign keys, decompression, hashes, and whether stored payloads reproduce the normalized rows. To back up the data, close RiftLab processes and copy the database, or use the SQLite backup API while they are open. Keep the archive private because raw Riot responses can contain player identifiers.

## Phase 1.5 acceptance

Run the installed-dependency migration test and the live acceptance check from the project folder.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_phase1.py::test_alembic_upgrade_and_second_run
.\.venv\Scripts\python.exe -m riftlab --prompt-key validate-live
```

The migration test upgrades an empty SQLite database and verifies that a second upgrade preserves it. The live command uses Riot Account-V1 in both directions, compares to any stored PUUID, and checks that a repeated recent ranked sync preserves the first batch's resource states and row counts. It reports unique IDs, the 50-match target, both ranked queue counts, and missing or invalid payloads. A queue count can be zero if the account has no games of that type in the batch. The command also checkpoints up to two pages of historical discovery under a dedicated scope and checks SQLite and the raw archive. A new archive can take several minutes due to Riot rate limits. [Riot account and match API reference](https://developer.riotgames.com/apis)

Complete the regular backfill afterward to download the full reachable history. If a real backfill is interrupted, rerun it and check the saved history cursor and successful resources with `status`.

```powershell
.\.venv\Scripts\python.exe -m riftlab --prompt-key backfill
.\.venv\Scripts\python.exe -m riftlab status
.\.venv\Scripts\python.exe -m riftlab validate
```

The automated tests use mocked HTTP and local databases. They use no Riot credentials or quota.

## Export your archive

Run the export after any successful sync. A complete backfill gives the broadest coverage.

```powershell
.\.venv\Scripts\python.exe -m riftlab export --output-dir ".\exports"
.\.venv\Scripts\python.exe -m riftlab export --output-dir ".\exports" --timeline-csv
```

The output directory defaults to `exports` under the current directory. The export reads a consistent SQLite snapshot, verifies archive integrity, and uses no API key. It prints the absolute directory and filenames from this run. Rerunning export replaces the files listed for that run.

| File | Contents |
| --- | --- |
| `career_matches.csv` | One row per stored personal match. Includes champion, role, queue, patch, UTC date, duration, result and observed personal statistics. Additional columns expose available numeric and boolean match statistics, challenges, missions and rune selections. |
| `ranked_matches.csv` | All stored ranked queues, with Solo/Duo and Flex separately named and any recognized legacy ranked queues labeled. |
| `recent_ranked.csv` | Up to 50 Solo/Duo and Flex matches with archived dates, newest first. |
| `ranked_timeline.parquet` | One row per observed participant snapshot. Includes match-local participant ID, timestamp, self flag, gold, lane and jungle CS, XP, level, and available coordinates. |
| `ranked_events.parquet` | Champion kills and special kills, elite monster and building kills, turret plates, and item purchases, sales, destruction, and undo events. Stores available structured event fields. |
| `ranked_timeline.csv`, `ranked_events.csv` | Optional CSV equivalents with the same rows and columns as Parquet. Assist lists use JSON arrays in CSV cells. |
| `ranked_deaths.csv` | Observed personal deaths with elapsed milliseconds, location, phase, killer champion when identifiable, and match-local assists. |
| `ranked_checkpoints.csv` | Personal CS, total gold, XP, and level at 5, 10, 15, 20, 25, and 30 minutes, with opposing-role and team differences when identifiable. |
| `ranked_phase_metrics.csv` | Early (before 14 minutes), mid (14 to before 25 minutes), and late (25 minutes onward). CS and gold are changes between recorded snapshots. Each K/D/A metric is available when its timeline events reconcile with the match total. |
| `archive_report.json` | Date coverage, queue and champion counts, discovery checkpoints, missing and invalid resources, exported file counts, and integrity results. |
| `account_summary.md` | Descriptive career and recent ranked tables with sample sizes, early deaths and observed lane differences. |

CSV and Parquet files keep match IDs for joins. The Parquet files use participant IDs scoped to a match. Match CSVs include visible archived Riot IDs by default. Use `--anonymize` to omit them. No export includes PUUIDs or API keys. Blank CSV cells and Parquet nulls represent unavailable values. Keep raw archive files private because those retain the original Riot responses.

Checkpoints and phase boundaries use the latest snapshot at or before the target, within 75 seconds, and include the actual snapshot timestamp. Checkpoints after the known game duration are omitted. If duration is missing, the timeline must reach the checkpoint. When duration confirms a checkpoint and timeline data is missing, the observations are blank.

The summary uses internal game versions to infer seasons, with annual groupings through 2024 and Riot's published patch boundaries for 2025 and 2026. Missing dates exclude a match from the recent windows. Timeline observations only cover saved ranked timelines, and lane comparison requires matching, unambiguous team positions on opposing teams. API discovery, missing detail, missing timelines, and undated matches are reported separately. [Official queue IDs](https://static.developer.riotgames.com/docs/lol/queues.json) · [2025 Season 2](https://www.leagueoflegends.com/en-us/news/game-updates/patch-25-09-notes/) · [2025 Season 3](https://www.leagueoflegends.com/en-us/news/game-updates/patch-25-17-notes/) · [2026 Season 2](https://www.leagueoflegends.com/en-sg/news/game-updates/patch-26-8-notes/) · [2026 Season 3](https://www.leagueoflegends.com/en-us/news/game-updates/patch-26-15-notes/)

## Duo Lab

After the current backfill finishes, index the archive and analyze it. These commands use no Riot key or API calls. `discover` adds the Duo tables the first time and can be rerun as new matches arrive.

```powershell
.\.venv\Scripts\python.exe -m riftlab duo discover
.\.venv\Scripts\python.exe -m riftlab duo analyze --days 90 --queue 420 --min-games 5 --save
.\.venv\Scripts\python.exe -m riftlab duo rank --queue 440
.\.venv\Scripts\python.exe -m riftlab duo compare --queue 420
.\.venv\Scripts\python.exe -m riftlab duo export --queue 420 --view historical --output-dir "./exports/duo"
.\.venv\Scripts\python.exe -m riftlab duo export --queue 440 --view historical --output-dir "./exports/duo_flex"
```

`duo rank --last 20 --min-games 1` lists partners in that recent personal match window, including one-off teammates. Use the generated `partner-…` ID with `duo preference <partner-id> --confirmed --favorite --teamwork 4` or `duo compare --partner <partner-id>`. Preferences support `--friend`, `--hidden`, `--excluded`, `--communication`, `--enjoyment`, and `--notes`. Boolean flags can be cleared with `--no-...`. Subjective ratings use a 1–5 scale and stay separate from the statistical score.

The desktop and exports show available archived Riot IDs. Use `--anonymize` for pseudonymous exports. Hidden and excluded partners are omitted from analysis and exports. Use the same filters on each export command, or pass the ID returned by `analyze --save` to `duo export --snapshot <id>`. Each directory contains `duo_metadata.json` with its analysis scope and generation time. [Duo Lab methods and filters](docs/duo-lab.md)
