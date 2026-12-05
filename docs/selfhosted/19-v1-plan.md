# Draftweaver private v1.0: living plan and requirements checklist

**Goal:** a complete, polished, reliable Draftweaver for one private group of 7–9 people. It should be something
the group wants to open before and after playing, to understand their performance, improve and play better together.
The master specification ("Autonomous Development to Private v1.0", December 2026) governs. Milestones are internal
checkpoints, not approval gates. This file is updated at every increment.

Status legend: ✅ done and verified · 🟡 partial · ⬜ not started · ⛔ blocked on the owner

## Owner approval required (never done autonomously)

Activating real Riot collection · new collection categories · production deployment · attaching real archives to
production · real friend invitations · production credentials or keys · Tailscale policy changes · unrelated homelab
services · destructive operations on real data · purchases · scope changes · features awaiting Riot compliance
confirmation (any rank- or MMR-like rating).

**Owner decisions, 2026-12-04:** there is no public production release. The group server on the homelab
(docs/selfhosted/21-group-server.md) is the only real deployment. Riot confirmed Draft Buddy is fine, so the live
champion-select gate can be lifted (live reading of champion select is still to be built). The owner asked for the
group server to be prepared; real collection, tracking members' accounts, invitations, Tailscale serve and backup
scheduling remain the owner's steps.

## Requirements checklist

| Ref | Requirement | Status | Notes / next action |
| --- | --- | --- | --- |
| A | Personal dashboard (trends, champions, roles, form, farming, survival, laning, efficiency, training, strengths and weaknesses, filters) | ✅ | Overview and Analytics (standalone and connected); recurring strengths and weaknesses from L on the Overview; resource efficiency (gold/min, damage per 1k gold, gold and damage share) against same-role players in the same matches, above/below only when the t interval excludes the baseline (≥30 baseline rows) |
| B | Automatic synchronization | 🟡 | Staging 0.9.0.dev1 (812cfe9): smoke 222/222 incl. M5 (429, network resets, corrupt payloads, 503, unpublished timelines, no duplicate downloads, privacy). Off-server encrypted restore drill passed (45/45 tables, 1,711 payloads, auth identical). Remaining: worker SIGKILL drill, real desktop via tunnel, stability observation, acceptance record |
| C | Match Explorer | ✅ | Overview, scoreboard, timeline, builds, laning, coaching, map, teammate contribution (F) and an objectives story: epic monsters and structures in order, who took them, first drake/tower and the user's participation (timeline data only) |
| D | Community page and group overview | ✅ | 3121ffb: group-scoped `/v1/groups/{g}/community`, members without League data, external players apart, deduplicated recent activity and totals. 10 tests on both engines; real-Electron screenshots |
| E | Member profiles and comparisons | ✅ | 3121ffb: member page with accounts, official dated rank only, links into analytics/Duo/Team; explicit scope notice (viewer vs viewed profile vs local League account) |
| F | Relative Contribution Score | ✅ | 781468e + review fixes: gating checks (enough data, weight sensitivity, outcome direction); passes on the real archive (319 matches; winners minus losers 6.6). docs/rcs §12 |
| G | Role Performance Profiles | ✅ | 1852ee3 + review fixes: baselines exclude the owner; shrinkage, intervals, sample labels; Analytics › Roles |
| H | Opponent-adjusted laning | ✅ | oa-2 (review fixes): split by match, leave-one-match-out, owner excluded. Real archive: gold@10 R² 0.035, CS@10 0.063 vs 0.000 held-out; shown next to raw values |
| I | Duo Lab improvements, link from profiles | ✅ | With/without-partner comparison and resource allocation (gold and damage share of both players; withheld when any teammate value is missing); opened from member profiles |
| J | Team Lab five-player planning | ✅ | b54dcc9, 3fbf564: choose who is available (5–9), every lineup and role assignment tested, bench shown; each slot shows the player's games and share in that role, lineups flag roles with fewer than 10 games |
| K | Draft Buddy integrating the recovered engine and the 25k dataset (with provenance) | ✅ | Manual planning (095865c, d45d3cf, reviewed). Riot cleared live use (2026-12-04): "Follow champion select" reads this PC's League client (lockfile, loopback, Riot CA verified), returns only phase, side, own role, picks and bans; enemy picks without a role are flex options, unknown champions are never guessed; nothing is uploaded. Real-client check pending a game on ThePC |
| L | Adaptive coaching | ✅ | 09fd7fe: recurring patterns with Wilson lower bound > 1/3 (≥10 games), changes with Welch t intervals (false-positive rate ≤7% in simulation), goals suggested from the player's own distribution |
| M | Post-game experience | ✅ | 17325b5: summary, above/below usual (n≥8), up to 3 next-game priorities from missed goals and repeated patterns, team shares |
| N | Live collector and overlay preserved | ✅ | Validated on the owner's real client 2026-12-05 (22-v1-acceptance §4): 261 samples at ~1 s, CS reported in steps of 10, disconnect handled; Python 3.13 certificate defect fixed (aa66c94). Overlay real-time gates stay off by design |
| O | Coherent UX under the Draftweaver identity | ✅ | 65dea47: Draftweaver identity across the desktop app; Launch Draftweaver.cmd |
| P | Production readiness (installer, releases, images, deployment, backups, monitoring, onboarding, administration docs) | ✅ | Member installer and zip; group package deployed and verified on a clean Linux Docker host (config, build, ready, HTTPS refusal, secrets isolation, encrypted backup and isolated restore, update in place, reboot recovery); prebuilt image archive verified (load, up --no-build). 22-v1-acceptance |

## Increment order

1. M5 staging acceptance (B).
2. Community directory and member profiles (D, E).
3. Post-game summary and coaching weaknesses (M, L).
4. Contribution dimensions, validation and role profiles (F, G), then opponent adjustment (H).
5. Duo Lab and Team Lab (I, J).
6. Draft Buddy, manual mode (K).
7. UX unification (O).
8. Packaging and operations (P).
9. Final audits, independent reviews and acceptance report.

## Audit log

| Date | Audit | Finding | Severity | Fix / evidence |
| --- | --- | --- | --- | --- |
| 2026-12-04 | QA (self) | Post-game watcher compared connection status with `"connected"`, but the connection manager reports `"online"`, so reporting never ran | High | Fixed in 52dae81; Node test `watcher reports once…` |
| 2026-12-04 | QA (self) | Renderer listened for `event.state`, but main-process events carry `kind` | Medium | Fixed in 52dae81 |
| 2026-12-04 | Correctness (self) | Restart test counted faulted requests as duplicate downloads | Low (test) | The mock now counts served responses separately; the assertion still requires at most one download |
