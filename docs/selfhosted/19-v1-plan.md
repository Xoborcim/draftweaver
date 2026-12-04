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
confirmation (live champion-select recommendations, any rank- or MMR-like rating).

## Requirements checklist

| Ref | Requirement | Status | Notes / next action |
| --- | --- | --- | --- |
| A | Personal dashboard (trends, champions, roles, form, farming, survival, laning, efficiency, training, strengths and weaknesses, filters) | 🟡 | Overview and Analytics exist (standalone and connected). Add a resource-efficiency section and recurring strengths and weaknesses (depends on L) |
| B | Automatic synchronization | 🟡 | Staging 0.9.0.dev1 (812cfe9): smoke 222/222 incl. M5 (429, network resets, corrupt payloads, 503, unpublished timelines, no duplicate downloads, privacy). Off-server encrypted restore drill passed (45/45 tables, 1,711 payloads, auth identical). Remaining: worker SIGKILL drill, real desktop via tunnel, stability observation, acceptance record |
| C | Match Explorer | 🟡 | Overview, scoreboard, timeline, builds, laning, coaching and map exist. Add an objectives panel and teammate contribution (depends on F) |
| D | Community page and group overview | ✅ | 3121ffb: group-scoped `/v1/groups/{g}/community`, members without League data, external players apart, deduplicated recent activity and totals. 10 tests on both engines; real-Electron screenshots |
| E | Member profiles and comparisons | ✅ | 3121ffb: member page with accounts, official dated rank only, links into analytics/Duo/Team; explicit scope notice (viewer vs viewed profile vs local League account) |
| F | Relative Contribution Score | 🟡 | Design in docs/rcs and feature interfaces in sync/features.py. A composite score ships only if it passes validation; otherwise individual dimensions are shown |
| G | Role Performance Profiles | ⬜ | Shrinkage toward the role baseline; intervals; sample sizes |
| H | Opponent-adjusted laning | ⬜ | Match and timeline variables only (no ranks). Held-out evaluation; fall back to raw metrics if it fails |
| I | Duo Lab improvements, link from profiles | 🟡 | Exists. Add with/without-teammate comparisons and resource-allocation patterns, and open it from a profile |
| J | Team Lab five-player planning | 🟡 | Role assignment exists. Add lineup selection from the registered group, with explanations and confidence |
| K | Draft Buddy integrating the recovered engine and the 25k dataset (with provenance) | 🟡 | Engine vendored byte-identical, dataset bundled with pinned SHA-256 (draft/PROVENANCE.md); manual planning page with stale-patch notice and live gate; tests/test_draft.mjs; real-Electron check. Remaining: team (five-role) planning view, independent review |
| L | Adaptive coaching | ✅ | 09fd7fe: recurring patterns with Wilson lower bound > 1/3 (≥10 games), changes with Welch t intervals (false-positive rate ≤7% in simulation), goals suggested from the player's own distribution |
| M | Post-game experience | ✅ | 17325b5: summary, above/below usual (n≥8), up to 3 next-game priorities from missed goals and repeated patterns, team shares |
| N | Live collector and overlay preserved | 🟡 | Real-game validation awaits authorization |
| O | Coherent UX under the Draftweaver identity | ⬜ | Rename user-facing "RiftLab", remove development wording, check window sizes |
| P | Production readiness (installer, releases, images, deployment, backups, monitoring, onboarding, administration docs) | 🟡 | Locks and backups done. Installer (M6 plan), prebuilt images, runbooks still to do |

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
