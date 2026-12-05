import json
from uuid import uuid4

from riftlab.duo_statistics import COMPONENT_WEIGHTS, IMPACT_METRICS
from riftlab.exports import write_csv
from riftlab.archive import utc_date
from riftlab.identity import spreadsheet_text


FILES = ("duo_rankings.csv", "duo_match_history.csv", "duo_champion_pairs.csv", "duo_role_pairs.csv",
         "duo_performance_impact.csv", "duo_rating_components.csv", "duo_summary.md", "duo_metadata.json")
RESULT_COLUMNS = (
    "games", "wins", "losses", "result_n", "raw_win_rate", "adjusted_win_rate", "credible_low", "credible_high",
    "personal_baseline", "baseline_n", "matched_shared_results_n", "matched_adjusted_win_rate",
    "adjusted_win_rate_difference", "difference_credible_low", "difference_credible_high",
    "matched_raw_win_rate_difference", "prior_source",
)
RATING_COLUMNS = ("observed_compatibility_index", "coverage", "components", "sensitivity_low", "sensitivity_high",
                  "rank_within_coverage_group")
PAIR_COLUMNS = ("pairing_type", "deathless_first_10m", "cs_per_minute_impact", "gold_diff_at_15m_impact", "deaths_per_10m_impact",
                "bot_lane_games")
IMPACT_COLUMNS = ("shared_observed_n", "shared_matched_n", "baseline_n", "shared_mean", "without_mean", "difference",
                  "control_tiers")
COORDINATION_COLUMNS = (
    "shared_kill_participation", "shared_engagements", "reciprocal_assists", "assisted_partner_kills",
    "partner_assisted_kills", "observable_team_kills", "excess_joint_participation", "team_kill_assist_coverage",
    "recorded_joint_objectives", "objectives_with_observed_participants", "shared_lead_conversion",
    "combined_bot_gold_at_15m", "combined_bot_gold_advantage_at_15m", "partner_gold_share", "partner_damage_share",
    "pair_gold_share", "pair_damage_share",
)


def csv_row(row, fields):
    values = ((key, row.get(key)) for key in fields)
    return {key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
            for key, value in values}


def display_partner(partner, anonymize):
    return partner["partner_id"] if anonymize or not partner["riot_id"] else partner["riot_id"]


def duo_summary(result, anonymize):
    lines = [
        "# Duo Lab summary", "",
        f"Model version {result['model_version']}. Personal cohort contains {result['personal_matches']} matches.",
        "The tables describe archived performances with this account. Each queue and set of available score "
        "components has its own ranking. A blank score means evidence was insufficient.", "",
        "| Partner | Queue | Shared games | Adjusted win rate | 95% credible interval | Observed Compatibility Index | Weight covered |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for partner in result["partners"]:
        shared, rating = partner["results"], partner["rating"]
        adjusted = f"{shared['adjusted_win_rate']:.1%}" if shared["adjusted_win_rate"] is not None else "Unavailable"
        interval = (f"{shared['credible_low']:.1%} to {shared['credible_high']:.1%}"
                    if shared["credible_low"] is not None else "Unavailable")
        index = rating["observed_compatibility_index"]
        score = f"{index:.1f}" if index is not None else "Unavailable"
        name = display_partner(partner, anonymize).replace("|", "\\|").replace("<", "&lt;")
        lines.append(f"| {name} | {partner['queue_id']} | {shared['games']} | {adjusted} | "
                     f"{interval} | {score} | {rating['coverage']:.0%} |")
    lines += ["", "## Recurring Flex groups", "",
              "Repeated team appearances can overlap and carry no evidence of how the players queued.", ""]
    for group in result["recurring_flex_groups"]:
        roster = [token if anonymize or not alias else alias.replace("<", "&lt;")
                  for token, alias in zip(group["member_ids"], group["riot_ids"])]
        lines.append(f"- {', '.join(roster)} appeared together in {group['games']} matches.")
    return "\n".join(lines) + "\n"


def export_duo(result, output_dir, *, anonymize=False):
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    staging = output_dir / f".riftlab-duo-{uuid4().hex}"
    staging.mkdir()
    identity_columns = ("partner", "queue_id") if anonymize else ("partner", "queue_id", "riot_id")
    history_identity = () if anonymize else ("archived_riot_id",)
    columns = (
        (*identity_columns, "confirmed", "friend", "favorite", "last_shared_ms", *RESULT_COLUMNS, *RATING_COLUMNS,
         "control_tiers", "trends", "sessions", "coordination", "consistency"),
        (*identity_columns, *history_identity, "match_id", "started_ms", "patch", "won", "personal_champion",
         "personal_role", "partner_champion", "partner_role", *IMPACT_METRICS, *COORDINATION_COLUMNS),
        (*identity_columns, "personal_champion", "partner_champion", *RESULT_COLUMNS, *PAIR_COLUMNS),
        (*identity_columns, "personal_role", "partner_role", *RESULT_COLUMNS, *PAIR_COLUMNS),
        (*identity_columns, "metric", *IMPACT_COLUMNS),
        (*identity_columns, "model_version", "component", "configured_weight", "available", "component_score",
         "rating_coverage", "score_sensitivity_low", "score_sensitivity_high"),
    )
    rankings, history, champions, roles, impact, components = ([] for _ in columns)
    for partner in result["partners"]:
        identity = {"partner": spreadsheet_text(display_partner(partner, anonymize)), "queue_id": partner["queue_id"]}
        if not anonymize:
            identity["riot_id"] = spreadsheet_text(partner["riot_id"])
        rating = partner["rating"]
        rankings.append({**partner, **partner["results"], **rating, **identity})
        history.extend({**row, **identity, "archived_riot_id": spreadsheet_text(row["archived_riot_id"])}
                       for row in partner["history"])
        champions.extend({**row, **identity} for row in partner["champion_pairs"])
        roles.extend({**row, **identity} for row in partner["role_pairs"])
        impact.extend({**row, **identity, "metric": metric} for metric, row in partner["impact"].items())
        components.extend({
            **identity, "model_version": result["model_version"], "component": key,
            "configured_weight": result["settings"]["weights"][key], "available": partner["components"][key] is not None,
            "component_score": partner["components"][key], "rating_coverage": rating["coverage"],
            "score_sensitivity_low": rating["sensitivity_low"], "score_sensitivity_high": rating["sensitivity_high"],
        } for key in COMPONENT_WEIGHTS)
    try:
        for filename, table, fields in zip(FILES, (rankings, history, champions, roles, impact, components), columns):
            write_csv(staging / filename, (csv_row(row, fields) for row in table), fields)
        (staging / "duo_summary.md").write_text(duo_summary(result, anonymize), encoding="utf-8")
        settings = result["settings"]
        metadata = {"queue_filter": settings["queue"] or "all", "date_filter": {
            key: settings[key] for key in ("days", "last", "current_season", "since_ms", "until_ms", "as_of_ms")
        }, "minimum_shared_games": settings["min_games"], "personal_cohort_size": result["personal_matches"],
            "eligible_partner_count": result["eligible_partner_count"], "analysis_version": result["model_version"],
            "generated_at_utc": utc_date(result["generated_at_ms"]), "anonymized": anonymize, "filters": settings}
        (staging / "duo_metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        for filename in FILES:
            (staging / filename).replace(output_dir / filename)
    finally:
        for filename in FILES:
            (staging / filename).unlink(missing_ok=True)
        staging.rmdir()
    return {"output_directory": str(output_dir), "files": list(FILES), "partner_queue_rows": len(rankings)}
