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
| B | Automatic synchronization | 🟡 | Implemented and tested locally (commits 541d828, 52dae81): 73 sync tests and the m5-check dry run (45/45) pass. **Next: staging 0.9.0.dev1 on the homelab**, interruption, rate-limit and network simulations, restore drill, stability observation, acceptance record |
| C | Match Explorer | 🟡 | Overview, scoreboard, timeline, builds, laning, coaching and map exist. Add an objectives panel and teammate contribution (depends on F) |
| D | Community page and group overview | ⬜ | Spec: doc 18 §5. Needs a group-scoped members listing endpoint and deduplicated group aggregates |
| E | Member profiles and comparisons | ⬜ | Reuse the M4 per-account views. Keep the authenticated user, the viewed profile and the local League account explicitly separate |
| F | Relative Contribution Score | 🟡 | Design in docs/rcs and feature interfaces in sync/features.py. A composite score ships only if it passes validation; otherwise individual dimensions are shown |
| G | Role Performance Profiles | ⬜ | Shrinkage toward the role baseline; intervals; sample sizes |
| H | Opponent-adjusted laning | ⬜ | Match and timeline variables only (no ranks). Held-out evaluation; fall back to raw metrics if it fails |
| I | Duo Lab improvements, link from profiles | 🟡 | Exists. Add with/without-teammate comparisons and resource-allocation patterns, and open it from a profile |
| J | Team Lab five-player planning | 🟡 | Role assignment exists. Add lineup selection from the registered group, with explanations and confidence |
| K | Draft Buddy integrating the recovered engine and the 25k dataset (with provenance) | ⬜ | Manual planning only. Dataset labelled patch 16.23 / stale. Live integration gated on compliance |
| L | Adaptive coaching | 🟡 | Goals and training blocks exist. Add weakness detection with significance (no small-sample claims) and suggested goals |
| M | Post-game experience | 🟡 | Notification, review route and local goals done. Add a concise summary, priorities for the next game and teammate contributions |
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
