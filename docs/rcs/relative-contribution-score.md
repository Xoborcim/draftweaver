# Relative Contribution Score (RCS) — design and v1 implementation (`riftlab/contribution.py`, method `rcs-1`)

Status: design only, methodology `rcs-0.1-draft`. Scheduled after M3 (authorization) and after central analytics and
population-data interfaces exist. Nothing here expands M2; M2 only guarantees that the data RCS needs is preserved.

> **Roadmap:** RCS is delivered in M5.1 as part of Role Performance Profiles (friend suggestion FS-1). See
> `docs/selfhosted/18-m5.1-m5.2-plan.md` for opponent adjustment, rank-history limits and the data audit.

## 1. What RCS is and is not

RCS is a **retrospective, per-match, descriptive** estimate of how much each of the ten players contributed to their
team's play *relative to comparable players in comparable situations*, decomposed into components with stated
coverage and uncertainty.

It is **not**: a probability of winning, a causal effect, a skill rating, MMR, Elo, a rank, a live or pre-game
scouting tool, or a ladder. It is never computed during a game, never shown for players before or during champion
select, never aggregated into a persistent ranking of people, and never published outside the owner's private view
(and, after M3, the friend groups the owner chooses to share a match with). Match outcome is context, not ground truth.

## 2. Metric availability audit

### 2.1 RiftLab archive (isolated copy of the 546-match production archive, read-only)

Raw Match-V5 responses are stored byte-identical locally and, from M2, centrally (`archive_raw_responses`), so every
field Riot returned stays available without recollection.

* 546 match details and 546 timelines; 6,338 participant rows (Arena matches have 16 players). 35 patches. Queues:
  Solo/Duo 145, Normal Draft 128, Arena 105, Flex 48, ARAM 44, queue 1750 26, other queues 50. **RCS v1 targets Summoner's Rift
  (420, 440, 400)**: 321 matches, about 3,200 player rows, roughly 640 per role across all patches.
* Detail fields present on 100% of participant rows: kills, deaths, assists, gold earned and spent, lane and jungle
  CS, damage to champions (physical/magic/true), damage taken and self-mitigated, healing and teammate heal/shield,
  CC time, vision score, wards placed/killed, control wards bought, damage to objectives/buildings/turrets, turret
  and inhibitor takedowns, dragon and baron kills, objectives stolen, time spent dead, longest life, experience,
  level, team/individual position, time played, first blood/tower.
* `challenges` on 98.6% of rows: kill participation, team damage share, damage-taken share, gold/damage/vision per
  minute, lane CS at 10, jungle CS before 10, effective heal and shielding, enemy immobilizations, saves, control
  wards, ward takedowns, solo kills, plates, dragon/baron/herald takedowns, steals, outnumbered kills, skillshots.
  Lane-opponent comparisons (`maxCsAdvantageOnLaneOpponent`, `laningPhaseGoldExpAdvantage`,
  `visionScoreAdvantageLaneOpponent`) exist on about 54% of rows (only where Riot defines a lane opponent: Summoner's
  Rift with valid positions).
* Timelines: per-minute participant frames with total/current gold, XP, level, lane and jungle CS, position and
  `damageStats`; events `CHAMPION_KILL` (killer, assisters, position, victim damage received), `ELITE_MONSTER_KILL`
  (killer, assisters, monster), `BUILDING_KILL`, `TURRET_PLATE_DESTROYED`, `WARD_PLACED`/`WARD_KILL`, item events,
  `CHAMPION_SPECIAL_KILL`, `DRAGON_SOUL_GIVEN`, objective bounties.
* Rank: official dated rank observations exist only for tracked Team Lab members; the other players' ranks are unknown.

### 2.2 Recovered Draftweaver dataset (25,000 matches, patch 16.23, read-only)

Per match: hashed ID, patch, platform, seed-ladder cohort (tier at discovery), queue (solo/flex), timestamp, bans and,
per player, champion name, team, role and win. **No per-player statistics and no timelines.** It can supply champion
and role base rates, team-composition context and archetype mapping. It **cannot** supply population distributions of
damage, gold, vision or laning differentials. A population reference for RCS would need new Match-V5 collection, which
requires explicit approval and has not been started.

### 2.3 Consequence

RCS v1 uses **personal-archive reference cohorts**: every archived match contributes all ten players, so cohorts are
built from the owner's games and those of tracked friends (about 640 Summoner's Rift rows per role today). That is
enough for role-level percentiles, thin for champion-level ones (hence the fallback in section 4), and biased toward
the owner's own Elo band and play times — the UI must say so.

## 3. Proposed model

Six components, each a 0–100 percentile-type score within a reference cohort. Weights are provisional, configurable
and versioned:

| Component | Weight | Measures (each raw stat belongs to exactly one component) |
| --- | --- | --- |
| Combat | 20% | Champion damage share of team, kill participation, enemy immobilizations, solo and outnumbered kills |
| Resource efficiency | 20% | Conversion: (damage share + objective-damage share + heal/shield share + CC share) ÷ gold share, against the cohort's conversion distribution |
| Laning | 15% | Gold, XP and CS differential to the lane opponent at 10 and 14 minutes (timeline), plates; jungle: CS and takedowns before 14 versus the opposing jungler; support: duo differential with the lane partner |
| Survival | 15% | Deaths per 10 minutes, share of game time dead, deaths without meaningful damage traded (victim damage received vs damage dealt in the preceding window) |
| Objectives | 15% | Participation in dragon/herald/baron/atakhan/horde takes (event assisters), turret and inhibitor takedowns, building damage share |
| Role execution | 15% | Role-specific: support — vision per minute, control wards, ward takedowns, saves; jungle — objective setup vision and early lane presence (positions); top — damage absorbed and mitigated share; mid/ADC — damage per minute and per gold in fights |

**Resource acquisition vs conversion.** Acquisition (gold, CS and XP share) is shown but not scored by itself, so
taking resources from teammates is not rewarded. Conversion is scored: what a player produced per unit of team
resources they consumed. A low-resource support with high impact therefore scores well; a high-resource carry must
produce correspondingly more.

**Combination.** RCS = weighted mean of the *available* components with weights renormalized over them. There is no
forced team sum; each player's score is independent. The UI also shows **contribution shares** (a player's share of
team damage, objectives, vision, etc.) next to **resource shares**.

**Avoiding double counting.** Every raw field is assigned to one component; derived ratios use different numerators
(e.g. kills appear only in Combat; objective takedowns only in Objectives). Before each methodology release, the
pairwise correlation of component scores in the reference data is reviewed; pairs above 0.7 are merged or re-weighted.

## 4. Reference cohorts and normalization

Hierarchy (first level with enough data wins; the chosen level is shown):

1. queue group × role × champion × patch window (current and previous two patches) × duration band;
2. queue group × role × champion archetype (Riot class tags, or Draftweaver mapping) × duration band;
3. queue group × role × duration band.

* Rank is used only when an official dated observation exists within 30 days of the match; otherwise it is not used
  and never inferred.
* Duration: per-minute rates plus three bands (<25, 25–32, >32 minutes).
* Outcome and team context: percentiles are computed against the cohort **with the same match outcome**, and shares
  are within-team, so winning or losing teams' inflated or deflated totals do not decide the score.
* Robust normalization: winsorize at the 2nd/98th percentiles, then mid-rank percentile. Champion-level cohorts are
  shrunk toward their parent level with weight n / (n + 50).
* Minimum sizes: 200 rows for a level to be used directly; 50 for shrinkage; below that the next level is used.
* Uncertainty: bootstrap over the cohort (200 resamples) gives an interval per component and for RCS; the interval
  is shown, and the score is labelled **provisional** when the interval is wider than 30 points.

## 5. Missing data

* A missing component is **excluded**, never zero. Coverage = sum of the weights of available components.
* No timeline: Laning and parts of Survival and Role execution fall back to challenge fields where present, otherwise
  they are unavailable.
* RCS is **unavailable** below 60% coverage or with fewer than four components, and **provisional** below 85%.
* Remakes, games under 15 minutes, non-Summoner's Rift queues and players with invalid positions get no RCS.

## 6. Validation methodology

Outcome correlation alone does not validate RCS. Required before any release (results stored with the methodology
version):

* **Bias tests** (mean RCS by group, matched on cohort): ADC vs mid vs support vs jungle vs top; high-kill vs
  low-kill players at equal damage share; winners vs losers; long vs short games; high-farm vs low-farm at equal
  output; damage-heavy vs utility profiles; low-death low-participation players (must not score highly).
* **Constructed cases**: a support or tank with strong objective, vision and engage contribution must be able to
  outscore a carry with high raw damage but poor conversion; a farm-heavy, low-impact carry must not top the team.
* **Weight sensitivity**: perturb each weight ±5 points; player ordering within a match must stay stable (Kendall
  τ ≥ 0.8 on the reference set).
* **Held-out evaluation**: cohorts built on one time window, scores evaluated on later matches; stability of
  component distributions across patches.
* **Face validity**: a sample of matches reviewed against replays and timelines by the owner.
* Methodology versions are immutable; every stored score records its version, cohort level, cohort size and coverage.

## 7. Example UI (post-game, Match Explorer → "Team Contribution" tab)

* Ten rows grouped by team: portrait, role, Riot ID (visible names only), RCS with interval and a coverage badge,
  six component bars, raw stats (KDA, CS, gold, damage, vision), resource share vs contribution share.
* The owner's row is highlighted; a toggle compares the owner with the average of the other four teammates.
* Each component expands to explain its inputs, the reference cohort used ("Support · Lulu archetype · 25–32 min ·
  n = 214"), and why anything is missing.
* Header: "Experimental, retrospective. Not a rank, rating or prediction." No team totals, no sorting of friends into a
  leaderboard.
* Historical view: the owner's own RCS and components over time as descriptive trends with intervals; no comparison
  ladder of friends and no public ranking.

## 8. Data requirements and what M2 preserves

| Requirement | Preserved in M2 |
| --- | --- |
| Full Match-V5 detail per participant incl. `challenges` | Yes: raw bytes and SHA-256 in `archive_raw_responses`; normalized core fields in `archive_participants` |
| Timeline frames and events | Yes: raw bytes; normalized frames and deaths |
| Queue, patch, duration, map, start time | Yes: `archive_matches` |
| Role per player | Yes: `team_position` |
| Visible Riot IDs per match | Yes: participants and teammate aliases |
| Official rank observations with dates | Yes: `archive_official_rank_observations` (tracked members only) |
| Champion identity for joins with population data | Yes: champion ID and name; `riftlab/definitions.py` |
| Population distributions of per-player statistics | **No**: Draftweaver data has no statistics; new collection needs approval |
| Methodology-versioned score storage | Later: a derived table `derived_rcs(owner_key, match_id, participant_id, methodology_version, cohort_level, cohort_n, coverage, components, interval)`, regenerable from source like the other derived caches |

## 9. Compliance

* Retrospective and post-game only; no live, in-champion-select or pre-game use; no scouting of other players.
* Not an alternative ranking: no persistent ladder, no public or friend-group leaderboard, no MMR/Elo estimate.
* Uses only data already collected through the Riot API for the owner's and tracked friends' matches; no new
  population collection without approval.
* To be described in the Riot product registration as an experimental, private, post-game reflection feature, with
  this document's limitations.


## 10. Implementation `rcs-1` (2026-12-04) and validation record

Implemented in `riftlab/contribution.py`; raw metrics for all ten players are stored in each match summary
(`derived.DERIVATION_VERSION` 4) and scored on request against every *other* stored match of the viewed account.
Shown in Match Explorer → Overview → "Team contribution" (desktop standalone and connected:
`GET /v1/groups/{g}/accounts/{a}/views/matches/{id}/contribution`). Tests: `tests/test_contribution.py`.

Simplifications against sections 3–4, stated so they are not mistaken for the full design:

* Cohorts are role × match outcome (falling back to role) within the account's stored matches; no champion,
  archetype, patch-window or duration-band levels yet. Minimum 50 rows; under 200 rows a component is marked "~".
* "Role execution" is implemented as **Vision and map control** (vision score, wards cleared, control wards per
  minute) for every role; role-specific execution metrics are not yet separated.
* No bootstrap intervals: each figure shows its cohort size, and small cohorts are labelled provisional.
* Survival uses deaths per 10 minutes and share of time dead (no "death without trade" measure yet).

The composite is computed only with at least four components covering at least 60% of the weight, and **shown only
when `validate()` passes on the same account's data**; otherwise the UI shows the components alone and names the
failed checks.

### Validation on the owner's archive (isolated read-only copy, 2026-12-04)

546 matches, 319 eligible (Summoner's Rift, at least 15 minutes, ten known roles), 3,190 player rows; every row had
at least 85% weight coverage.

| Check | Rule | Result |
| --- | --- | --- |
| Weight sensitivity | mean Kendall τ ≥ 0.8 under ±5-point changes of each weight | **0.951** — pass |
| Constructed cases | impactful support > farm-heavy low-impact carry; low-death, low-participation player ≤ 50 | support 65.6 vs carry 27.1; passive 38.0 — pass |
| Role bias | five role means within 8 points | 0.41 — pass *by construction* (within-role percentiles) |
| Outcome bias | winners vs losers within 8 points | 0.01 — pass *by construction* (within-outcome percentiles) |

The role and outcome checks confirm the implementation, not the model. **Not yet done:** held-out evaluation over
time (section 6) and the owner's face-validity review against replays. Until both are recorded, the composite is
labelled provisional in this document and the UI says what it is not (rating, rank, prediction, causal impact).

## 11. Opponent- and context-adjusted laning `oa-1` (v1.0 H, 2026-12-04)

`riftlab/opponent_adjust.py`. Inputs are match and timeline data only (no rank of anyone): the champion matchup
(each champion's shrunk average lane difference in that role, learned from training games only) and jungle
involvement before 10:00 (takedowns on the lane opponent with the player's jungler involved, and on the player with
the enemy jungler involved). A linear model with role intercepts is fitted on the earliest 70% of games and
evaluated on the latest 30%. A target is adjusted only if it beats the role average out of sample by at least 0.02 R²
with at least 100 held-out rows; otherwise the raw value is shown with the reason. Tests: `tests/test_opponent_adjust.py`
(planted effects recovered; noise and small samples rejected).

Result on the owner's isolated archive copy (2,552 lane rows; 1,786 train / 766 held out):

| Target | Held-out R² model | Role average | Decision |
| --- | --- | --- | --- |
| Gold difference at 10:00 | −0.053 | 0.000 | **Not used** (raw shown): kill gold makes it too noisy for this model |
| CS difference at 10:00 | 0.050 | 0.000 | **Used**: jungle takedown ≈ ±0.7 CS, matchup term positive |

The models are refitted per account on that account's stored matches, so the decision can differ between members
and is shown in the Team contribution panel.

## 12. Statistical review revision (2026-12-04): validation gates and `oa-2`

An independent statistical review found that two of the original rcs-1 checks (role and outcome balance) pass by
construction, because percentiles are computed within role and result. They are kept as non-gating sanity checks.
Sections 10–11 above describe the earlier state; this section supersedes them where they differ.

**Gating checks (all must pass for the overall figure to be shown):**

* `enough_data`: at least `MIN_REFERENCE_MATCHES` eligible matches.
* `weight_sensitivity`: rank agreement (Kendall tau-a over untied pairs) between the composite and composites with
  perturbed weights; perturbations that leave a row without a composite are skipped rather than failing.
* `outcome_direction`: with a role-only reference (result ignored), winners' composites exceed losers' by at least
  3 points, with at least 50 rows on each side. Components unrelated to winning fail this check (tested on noise).

**Other fixes:** missing values are excluded, never treated as zero (team totals become unknown if any member's value
is missing); the lane-opponent jungler fields require one unique jungler per team; role baselines and cohorts in role
profiles exclude the owner's own rows; validation and the adjustment model are cached by the set of matches rather
than recomputed on each request; provisional figures are not coloured.

**`oa-2`:** the train/test split is by match (70/30 by start time), champion effects exclude the owner's rows and
are computed leave-one-match-out, and a target is used only with at least 30 held-out matches and an R² gain of at
least 0.02 over the role average.

**Result on an isolated copy of the real archive** (copy deleted afterwards; aggregates only): 546 summaries, 319
eligible matches. Validation passed: weight sensitivity 0.95, winners minus losers 6.6 points; role balance 0.41,
outcome balance 0.01. Adjustment: 223 training and 96 held-out matches (768 held-out rows). Gold @10 held-out
R² 0.035 vs 0.000 (usable); CS @10 0.063 vs 0.000 (usable). Both explain only a small share of lane differences,
so the adjusted values are shown next to the raw ones, never instead of them. The jungle coefficients are equal and
opposite by construction (each lane row has a mirrored opponent row).
