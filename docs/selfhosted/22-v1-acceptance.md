# 22. Draftweaver private v1.0: acceptance report

Date: 2026-12-05. Branch `feature/m5-match-sync` (not pushed, not merged). Goal: `docs/V1-GOAL.md`; living plan:
`docs/selfhosted/19-v1-plan.md`. Every result below was run and observed; nothing is projected.

## 1. Verdict

All required functionality (A–P) is implemented and verified, with the limitations in section 5. Since then (3bf704a):
fresh-server onboarding with zero tracked accounts is fixed, and members can link their own League account; both
verified in the real Electron window against a new database (`tests/e2e/run_fresh_onboarding.py`); full suite 448
passed, 8 skipped. What remains are
the owner's go-live steps (section 6), which by design are never done autonomously.

## 2. Evidence

| Area | Evidence |
| --- | --- |
| Automated tests | Python **450 passed**, 2 skipped (full suite, d254c78); Node **50 passed**; 83 affected tests re-run after aa66c94 |
| Real desktop app | Electron end-to-end (`tests/e2e/run_m4_electron.py --only v1`): every step passes, no console errors, no secrets in the app's data. Screenshots in `tests/e2e/out/v1/` (community, member, overview, review, roles, sync, training at 1440×900 and 1100×720; contribution, efficiency, draft) |
| Independent review | Subagent review of the v1 features: 8 defects (2 high: efficiency fields never present on real data, Team Lab tooltip fields), all fixed with tests (d254c78) |
| Group server package | Deployed exactly per `deploy/group/README.md` on a clean Linux Docker host (Ubuntu 24.04, Docker 29.1, Compose 2.40, WSL2): checksums, non-root secrets (mode 600), `config` valid, build, migrations exit 0, `/v1/ready` ready. Plain HTTP refused (`https_required`); containers run as UID 1000; only the worker holds the Riot key; collection `disabled`; Riot ID resolution refused while disabled |
| Backups | Encrypted recovery point with restore check (identical), `verify` ok, no plaintext secret in backup storage; off-server-style restore with the private key into a **new** database: decrypted, identical to manifest, dropped afterwards; live database untouched |
| Prebuilt images | `save-images.sh` archive (266 MB): images deleted, archive verified and loaded, `up --no-build` → ready with data intact |
| Restart / power loss | Host reboot: both stacks came back by themselves (restart policy + systemd), ready |
| Update path | New package unpacked over the installed folder (secrets, config, backups kept), rebuilt, restarted |
| Sync (staging stack, mock Riot) | Smoke test on the same host — see section 3 |
| Real League client (owner-authorized, local only) | Section 4 |

## 3. Staging acceptance on the Linux Docker host

Staging stack (with the synthetic Riot service) on the same Linux Docker host, commit 152ce0d:

* Full smoke test: **220 of 221** checks passed on each run, including every M5 synchronization check (429, network
  resets, corrupt payloads, Riot 503, unpublished timelines, nothing downloaded twice, no key or PUUID in responses).
* The single failure in each run was traced to test isolation, not the product: (1) placeholder accounts reused a
  fixture Riot ID, making it ambiguous from the second run on (fixed, 152ce0d); (2) the kill drill tracked fixture
  accounts in the staging group, so a cross-group check correctly allowed access (fixed: the drill uses its own group,
  ed1e94d).
* A subsequent standalone M5 run passed **45 of 45** checks, including opening the shared match from the friend's
  account. This was a targeted rerun of the synchronization checks.
* Worker SIGKILL drill (2026-12-05, 3bf704a plus the drill fixes, fresh staging database, 300 synthetic matches):
  **7 of 7**. The worker was killed with SIGKILL while a 150-match backfill was importing (5 matches in); on restart
  it logged one interrupted job recovered, that job finished on its second attempt, the backfill continued to 82
  matches and stopped at its limit, no synchronization job failed, the API stayed ready, and the database holds no
  duplicate participants and no incomplete match. An earlier run showed the one download in flight at the kill being
  fetched again (expected: it was never stored). Fixes to the drill itself: it now uses the synthetic owner (in every
  match) and a depth beyond earlier runs, and checks storage instead of assuming no re-download.

## 4. Real League client validation (2026-12-05)

Custom game against a bot on the owner's PC, read through the real desktop backend with a throwaway state folder, no
archive and no Riot key. Nothing left the PC.

* **Draft Buddy, champion select:** phases PLANNING → BAN_PICK → FINALIZATION, blue side, own role BOTTOM, the Annie
  ban as soon as it completed, Tristana into the own bottom slot, the bot's Sejuani as a role-less enemy (treated as a
  flex option, not guessed). No names, PUUIDs or client password in the output.
* **Live collector:** account matched (own Riot ID), Tristana, bottom, Summoner's Rift; 261 samples at ~1 s (max gap
  1.09 s), 4–15 ms latency, items, gold, level and events parsed; the game reports **CS in steps of 10** (0, 10, 20,
  30), consistent with the collector's 10-unit granularity; "25 CS by 5:00" achieved at 4:04 (30 is a lower bound).
  A Vanguard error ended the game at 4:38: the session went to `disconnected` (one interruption), nothing lost or
  invented.
* **Defect found and fixed:** Python 3.13's strict X.509 profile rejected Riot's local certificates, so neither
  reader could connect to a real client (aa66c94). Only that profile check is relaxed; the chain must still lead to
  Riot's root certificate.

## 5. Limitations (documented)

* Checkpoints after 5:00 (10:00 CS, deathless 10:00) were not reached in a real game because of the Vanguard error;
  they are covered by the simulator tests. Real-time overlay gates stay off (post-game only) as before.
* The worker-kill, restart and stability checks ran on a Linux Docker host on ThePC (WSL2), not on the homelab, which
  was offline. The group server's final host is a friend's server; run README steps 3–4 there.
* Prebuilt images are built for UID 1000; another host UID builds locally (documented).
* Draft Buddy's dataset is one historical patch, labelled as such; it is never shown as current.

## 6. Remaining owner actions (approval required, never autonomous)

1. Choose the host and HTTPS option; the host follows `deploy/group/README.md`.
2. Done 2026-12-05: group backup key pair on ThePC (passphrase-protected, fingerprint B51F98CF…EB0E9ACE, round-trip
   verified); send only `release/group/backup-public-key.asc` to the host.
3. First admin; then real Riot collection with the owner's key (two locks).
4. Track each member's Riot account with their agreement; invitations; backup schedule.
5. Send members `release/desktop/Draftweaver-desktop-<commit>.zip` and `docs/GETTING-STARTED.md`.

The host handoff ZIP contains the verified server package, its checksum, the public backup key, and private HTTPS
setup instructions. The local deployment preview reported ready and returned the expected HTTP 400
`invalid_request` for an empty login with the HTTPS forwarding header. The friend's host is pending installation
and an HTTPS check from a device on the group's tailnet.
