# Draftweaver private v1.0: goal and acceptance criteria

Source: the owner's master specification "Draftweaver — Autonomous Development to Private v1.0" (December 2026),
condensed here without changing any requirement. Progress is tracked in `docs/selfhosted/19-v1-plan.md`.

## 1. Objective and mode

Deliver a complete, polished, reliable and usable Draftweaver for one private group of about 7–9 people. Develop
autonomously: plan, implement, test, audit, correct and continue. Milestones are internal checkpoints, not approval
gates. Preserve all completed work.

## 2. Product vision

A personal League analytics platform, a private friend-group statistics platform, a comprehensive match explorer,
retrospective performance analysis, personalized coaching, an intelligent draft planning assistant, and a team
composition and role assignment analyzer. Something the group wants to open before and after playing, to understand
their performance, improve individually and play better together. Not commercial: no optimizing for scale, public
distribution or enterprise needs.

## 3. Deployment constraints

7–9 users; invitation-only; the existing homelab as central server; Windows desktop app; private Tailscale; central
PostgreSQL; standalone SQLite fallback; Riot key only on the server worker; no public registration, profiles or
monetization; no unnecessary infrastructure. Keep homelab resource limits unless measurements justify a change. Prefer
simple, maintainable solutions.

## 4. Required functionality

* **A. Personal dashboard:** recent matches, current official rank observations, win-rate trends, champion and role
  performance, recent form, farming, survival, laning, resource efficiency, training progress, recurring strengths
  and weaknesses, actionable post-game coaching; queue, champion, role and date filters.
* **B. Automatic synchronization:** new-game detection, automatic sync, manual refresh, backfill, periodic refresh,
  missing-timeline recovery, shared-match dedupe, central rate limiting, resource-aware scheduling, reliable
  retries and recovery, accurate status. Archive integrity guarantees preserved.
* **C. Match Explorer:** overview, scoreboard, timeline, item builds, laning checkpoints, gold and XP progression,
  death analysis, map visualization, objectives, resource distribution, coaching observations, teammate contribution
  analysis. Important statistics are explainable and easy to inspect.
* **D. Community:** a page listing every registered member of the authorized group, including members who never
  played with the viewer or have no synced matches. Shows display name, Riot accounts, profile artwork, primary roles,
  most-played champions, official rank observations, recent performance, recent activity and sync status. Clicking
  opens the profile. Group activity feed, shared-match history, champion pools, group analytics. No social-network
  features.
* **E. Member profiles:** overview, champions, roles, match history, laning, contribution, resource efficiency,
  records, trends, synergy with other members. Reuse verified analytics. Comparisons between authorized members.
  Explicit distinction between the authenticated user, the selected profile and the locally signed-in League account.
* **F. Relative Contribution Score:** retrospective, relative to teammates, accounting for role, champion, resources
  and context. Dimensions: combat, resource acquisition and conversion, laning, survival, objectives, role
  responsibilities, utility, vision, consistency. Not overly reliant on KDA, damage or victory. Fair to tanks and
  supports. Component explanations, sample sizes, uncertainty and benchmark provenance. Teammates' scores are not
  forced to a fixed sum. Never presented as causal impact, predicted rank or MMR. Validate before enabling a
  composite; otherwise show the dimensions only.
* **G. Role Performance Profiles:** for all five roles: champion pool, experience, laning, resource efficiency,
  contribution, consistency, trends, sample size and uncertainty. Observed performance, not general skill.
  Integrated with Community and Team Lab.
* **H. Opponent-adjusted performance:** from existing match and timeline data only (matchup, role, queue, patch,
  conditions, observable jungle involvement), with defensible models and held-out evaluation. No historical rank
  retrieval, third-party rank APIs, scraping, self-reported ranks or extra opponent rank collection. Existing
  official dated observations may be shown as context. If validation fails, show transparent raw metrics.
* **I. Duo Lab:** shared matches, observed compatibility, win rates, performance with and without teammates,
  champion and role combinations, laning partnerships, resource allocation, trends, sample-size awareness. No
  causal claims. Opens directly from a friend's profile.
* **J. Team Lab:** a five-player planning tool covering role assignment exploration, individual role performance,
  champion pools, historical combinations, duo compatibility, champion synergy, composition strengths and
  weaknesses, and confidence. Suggested assignments are evaluated and explained; the lineup is chosen from the
  registered group; no guarantee claims.
* **K. Draft Buddy:** integrate the recovered meta and drafting engine; preserve the verified 25,000-match dataset
  and its provenance. Recommendations weigh enemy and allied picks, bans, availability, patch population statistics,
  matchups, synergies, composition balance, personal proficiency and history, role familiarity, and group
  preferences. Manual draft planning with explainable recommendations. Stale statistics are separated from current
  ones and the recovered dataset is never presented as current. Live champion-select recommendations stay behind a
  compliance gate. No automated picks and no hidden information.
* **L. Adaptive coaching:** detect recurring weaknesses (early deaths, poor farming, mid-game CS decline, weak
  resource conversion, repeated lane disadvantages, inconsistency, phase-specific survival). Suggest measurable,
  realistic goals; track improvement; personalized training blocks; evaluate completed games against goals;
  separate real improvement from small-sample noise; no unsupported generic advice.
* **M. Post-game:** after a verified match, notify the player and show a concise summary, local goal evaluation,
  historical benchmarks, teammate contributions, strengths and weaknesses, a few priorities for the next game, and a
  link to the Match Explorer. Never interrupt an active game. Coaching and training stay private by default.
* **N. Live collector and overlay:** preserved; real-game validation when authorized. The historical account and
  the local player stay separate. No upload of client credentials. No unreviewed real-time recommendations,
  hidden-information features or tactical automation. Retrospective features work without live features.
* **O. User experience:** one coherent product under the Draftweaver identity, with consistent navigation,
  typography, spacing, colors, charts, champion art, and loading, empty, error and filter behavior. Community,
  analytics, Match Explorer, Duo Lab, Team Lab, Draft Buddy and coaching are easy to reach. No redundant interfaces or
  development terminology on normal screens. Advanced diagnostics are available without clutter. Tested in the real
  Electron app at representative window sizes.
* **P. Production readiness:** reliable Windows installer, versioned releases, reproducible locks, verified
  artifacts, preferably prebuilt server images, secure deployment instructions, backup and restore, protected
  migration backups, monitoring, update and rollback, friend onboarding, administrator documentation. Standalone mode
  works during homelab outages.

## 5–8. Process

Each increment: inspect, implement the smallest coherent piece, add meaningful tests, run regressions, test real
user-facing behavior, self-audit, fix, re-verify, commit, document, continue. Internal tags when useful; preserve
accepted checkpoints; no merge, publish or production data without authorization.

Recurring audits: correctness, security, statistical, user experience (real screenshots), performance (API, DB,
worker, desktop, cache, homelab memory, CPU, temperature, impact on other services), compliance (Riot requirements;
private distribution is not authorization) and integration (account creation → sync → review → profiles → team
planning → coaching with a synthetic group of 7–9). Major features get skeptical independent reviews (architecture,
security, statistics, QA, UI/UX, performance), using subagents where available; findings, severity, fixes and
evidence are recorded; no invented reviews or results.

Tests: preserve regressions; add tests for real failure modes; never weaken assertions or skip checks to pass;
fix root causes; synthetic fixtures; real Electron and real homelab integration tests; full acceptance suites at
checkpoints; verified archive data unchanged.

## 9. Approval required

Activating real Riot collection; new collection categories; production deployment; attaching real archives to
production; real friend invitations; production credentials or keys; Tailscale policy changes; unrelated homelab
services; destructive operations on real data; purchases; material scope changes; features awaiting Riot compliance
confirmation. Continue independent work while a decision is pending.

## 10–11. Homelab and communication

Use staging responsibly; Grobert owns the physical infrastructure, the gateway and unrelated services. Strict TLS and
checksums; no networking or hardware changes to work around deployment problems. Concise reports at meaningful
checkpoints (completed work, defects fixed, audit findings, evidence, remaining work, real blockers). If execution
or context limits are reached, leave a durable handoff. Never claim asynchronous progress that is not happening.

## 12. Definition of done

All required functionality implemented, or limitations documented and accepted. Coherent and polished. Accurate
personal analytics. Working Community and profiles. Useful Duo Lab and Team Lab. Draft Buddy integrated. Defensible
contribution analysis. Personalized, evidence-based coaching. Reliable sync. Verified authentication and
permissions. Private data stays private. Backups demonstrably recoverable. Production deployment and rollback
documented. Reliable Windows installation. Acceptable homelab performance. Real Electron integration tests pass.
Compliance reviews complete. No unresolved critical or high-severity defects. A final comprehensive self-audit and
an acceptance report with evidence, limitations, screenshots, installation instructions and remaining operator
actions.
