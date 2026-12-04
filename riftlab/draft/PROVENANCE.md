# Draft Buddy engine and dataset — provenance

These files come from the recovered Draftweaver application (`C:\Users\sebsp\Projects\Draftweaver`, recovery
checkpoint `3560ca3`, report `RECOVERY-REPORT.md`, 2026-12-03). The preserved snapshot
`Draftweaver-recovered-snapshot-2026-11-23` was not touched. Nothing was rebuilt, recollected or edited.

| File | Source | SHA-256 |
| --- | --- | --- |
| `engine.js` | `dist/engine.js`, byte-identical | `6230834ff65979f73181db123be0d0457998b1815fd35f36144ae0684eec8777` |
| `catalog.js` | `dist/catalog.js`, byte-identical | `4f6a5d4d5f637bbb1853a3c00930d79996b69952f5625066a93ab597b908b919` |
| `composition.js` | `dist/composition.js`, byte-identical | `7c6465fa1b2efab46541871ef4da1249f1ea5cf84b4b6e6af852c4b11af6a20e` |
| `team_planning.js` | `dist/team_planning.js`, byte-identical | `1cd901c6d8ce7e8b9ba28658600ba23940ddef492635943fec07cdd29380ea8a` |
| `data.json.gz` | `dist/data.json`, gzip level 9 (mtime 0); decompresses to the original bytes | decompressed `bab18484a45c00a704f14dc442f85e9f5add4194f3a76aa596514ee761ff91f5` (20,696,769 bytes) |

`tests/test_draft.mjs` checks every hash above.

## Dataset

* 25,000 anonymous ranked matches (13,053 solo/duo, 11,947 flex), all patch 16.23, regions NA, EUW, KR and OCE,
  collected from Riot Match-V5 up to 2026-11-24 by the original Draftweaver collector.
* Match IDs are the first 24 hex characters of a SHA-256 of the Riot match ID; no player identities are stored.
* `cohort` is the ladder tier of the player whose history seeded the match. It is **not** the rank of the other nine
  players, and the app labels it "Sampled ladder tier".
* The data is from one past patch. The app says so on the page, with the age of the newest match.

## How the app uses it

* The main process (`desktop/draft.ts`) decompresses the bundled file and refuses it unless its SHA-256 matches.
  The renderer then runs the engine's own `validateDataset`.
* Manual planning only: picks and bans are entered by hand. Nothing is read from the League client; live champion
  select recommendations stay disabled until Riot's policy is confirmed (`docs/V1-GOAL.md`, K).
* Deviation from the original defaults: ban suggestions use the same rate-based minimum as picks (0.5% of the
  selected matches, at least 30 games) instead of a fixed 10 games, because 10-game off-role samples dominated
  the ban list.
