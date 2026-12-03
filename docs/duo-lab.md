# Duo Lab

Duo Lab describes how 134340#Mog performed alongside teammates in completed, archived matches. Scores are specific to this account, queue and personal match window. They measure observed compatibility under a provisional model. Do not use these outputs to infer player skill, MMR, trustworthiness, or who queued together. Riot's current policies prohibit alternate official skill rankings and analysis of deliberately hidden players. Any future distribution needs a review of the product against those policies and the applicable registration requirements. [Riot League of Legends developer policies](https://developer.riotgames.com/docs/lol#game-integrity)

## Storage and privacy

Migration `0002_duo` adds nine tables to the existing SQLite database. `teammate_accounts` links private stable PUUIDs to per-archive pseudonyms. `teammate_appearances` links each partner and match to an existing participant row. `teammate_aliases` records the first and last dated observation of visible Riot IDs in match details. `teammate_preferences` records private flags, ratings and notes. `duo_rating_snapshots`, `duo_metrics`, `champion_pair_metrics`, and `role_pair_metrics` store versioned analysis when requested via `duo analyze --save`. `recurring_groups` stores overlapping sets of teammates that were observed together in at least two Flex matches.

Discovery uses the account's normalized team and the two-team rosters of Summoner's Rift, Howling Abyss and Twisted Treeline. It skips opponents, records with no usable stable identifier, and explicitly hidden participants. It makes no API requests for names. Hidden or excluded preferences suppress the partner in subsequent outputs. Existing exported files are ordinary local files and need to be replaced if those preferences change. Subjective notes and ratings stay in local preferences. They are excluded from the statistical model and the exports. CSVs use available Riot IDs by default and protect strings against spreadsheet formula interpretation. Use `--anonymize` to use local pseudonyms and omit names.

The index adds no copies of timelines or match details. Writes use RiftLab's archive lock. If a backfill is running, wait until it finishes before indexing, changing preferences, or saving a snapshot. Read-only commands use a consistent SQLite snapshot. Refresh the teammate index after new matches arrive. A newer appearance can be missing from shared counts until indexing, but a match involving an already known partner is excluded from their comparison baseline as soon as its detail is stored.

## Filters and samples

Use `--days 30|90|180`, `--last 10|20|50|100`, `--current-season`, or omit the period for all time. Day windows use wall-clock UTC. The season option uses the season of the latest dated match with a recognizable patch as the local reference. Normal queue selection includes 400, 430, 480, and 490. The time and queue filters apply to personal matches first. Early-surrender and under-five-minute Rift matches are excluded. Each actual queue is analyzed independently, even with `--queue all` or `normal`.

Minimum games, `--role-pair BOTTOM UTILITY`, and `--champion-pair Jhin Lulu` apply to the shared games within each partner and queue. The personal role or champion goes first. Confirmed-only and favorites-only select partners. Pairing tables include both role directions and a count of ADC/support games. Recurring Flex groups use the personal cohort and visible teammate observations, independent of individual shared-game filters. One Flex match can support multiple groups. The archive does not show who entered the queue together.

## Model version 2

Comparable games exclude any appearance by the evaluated partner, including as an opponent. Within the same queue and personal role, the baseline tries the same champion and patch, then the same champion within 120 days, then the same role within 120 days. A metric needs three observable controls for a shared match to contribute to a comparison. Each shared match gets equal weight across its own controls. Baseline sample sizes count distinct matches, even where groups overlap or matches are reused across comparisons. Comparisons are associations and may reflect matchmaking, co-partners, play times, and other unobserved factors.

Shared outcomes use a beta-binomial model. The default prior strength is ten games and `--prior-strength` changes it. The prior is centered on the matched personal win rate with half-win and half-loss smoothing using the distinct control count. When no comparable outcomes exist, the descriptive posterior uses an explicitly labeled neutral prior and leaves the baseline difference blank. The whole-cohort posterior and its equal-tailed 95% interval describe all observed shared outcomes. The adjusted difference and its interval use only matched shared outcomes and condition on the baseline estimate. They do not propagate baseline uncertainty or account for dependence between games.

All score transforms clamp to 0–100. Unavailable components stay blank, and scores need at least one component with adequate evidence. The configurable weights below are provisional.

| Component | Weight | Transform |
| --- | --- | --- |
| Shared results | 35 | 50 plus 100 times the matched posterior win-rate difference. |
| Personal performance impact | 25 | 50 plus 25 times the mean signed, scaled difference across available families with at least three matched shared games. Scales are −1 deaths per 10 minutes, 2 CS/min, 750 gold difference at 15, 300 damage/min, 0.25 kill participation and 0.25 lead conversion. |
| Joint coordination | 20 | 50 plus 200 times the mean excess joint participation over the product of both players' participation rates. Requires at least three shared games with at least three explicitly attributable team kill events each. |
| Consistency | 15 | 50 plus 20 times the baseline minus shared standard deviation of deaths per 10 minutes after centering on each role-matched control mean. The high-death frequency is the share of matched shared matches exceeding that mean by more than one death per 10 minutes. |
| Role compatibility | 5 | 50 plus 100 times the evidence-weighted posterior win-rate difference across role pairings with at least three matched shared outcomes. |

Use `--weights path/to/weights.json` to supply the numeric keys `shared_results`, `performance_impact`, `coordination`, `consistency`, and `role_compatibility`. The Observed Compatibility Index is the weighted mean of available components and coverage is their share of configured weight. Rankings are within queue and identical component availability. The score sensitivity range varies the results component over its matched credible interval and the other included components over 0–100. It is a sensitivity bound, not a posterior interval for the composite.

Combat proxies use recorded kills and assist participant lists. Objective involvement only uses explicitly identified actors. Bot economy and lane advantage use observed 15-minute snapshots and unambiguous opposing positions. Shared lead conversion requires a positive observed team gold difference at 15 minutes. Session summaries split dated shared matches after a 90-minute gap from the preceding game end. Trend windows use the latest 5, 10, and 20 dated shared games and report their observed denominators. Missing timelines and ambiguous roles leave metrics blank.

## Exports and future tab

The export directory contains `duo_rankings.csv`, `duo_match_history.csv`, `duo_champion_pairs.csv`, `duo_role_pairs.csv`, `duo_performance_impact.csv`, `duo_rating_components.csv`, `duo_summary.md` and `duo_metadata.json`. Fraction fields use a 0–1 scale. Some structured fields, such as trends, sessions and coverage groups, are JSON values in CSV cells.

The desktop tab offers explicit recent and historical windows, a queue-specific compatibility table, archived Riot IDs, shared matches, champion pairings and recurring Flex groups. Additional private preferences and weight overrides remain available through the CLI. These views are for post-game review and stay outside champion select or the simulated overlay preview.
