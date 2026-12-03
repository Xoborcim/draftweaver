from collections import defaultdict
from statistics import mean


LANES = {"TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"}
WINDOWS = (10, 20, 50)
SEASON_START_PATCHES = {15: (9, 17), 16: (9, 15)}


def role(match):
    return match["role"] if match["role"] in LANES else "Unknown"


def eligible(match):
    duration = match["duration_seconds"]
    return match["early_surrender"] != 1 and not (
        match["map_id"] == 11 and duration is not None and duration < 300
    )


def season(match):
    # Match-V5 includes the game version and date, but no historical ranked season.
    version = match["patch"]
    if not version:
        return "Unknown"
    major, minor = map(int, version.split(".")[:2])
    if major in SEASON_START_PATCHES:
        number = 1 + sum(minor >= start for start in SEASON_START_PATCHES[major])
        return f"{2010 + major} Season {number}"
    if 3 <= major <= 14:
        return f"{2010 + major} (annual)"
    return "Unknown"


def all_cs(row):
    return row["lane_cs"] + row["jungle_cs"] if None not in (row["lane_cs"], row["jungle_cs"]) else None


def cs_rate(match):
    cs = all_cs(match)
    duration = match["duration_seconds"]
    return cs * 60 / duration if cs is not None and duration and duration > 0 else None


def opposing_role(match, roster):
    own_role = role(match)
    if match["map_id"] != 11 or own_role == "Unknown" or match["team_id"] not in (100, 200):
        return None
    positions = [player for player in roster if player["team_position"] == own_role]
    if len(positions) == 2 and {player["team_id"] for player in positions} == {100, 200}:
        return next(player["participant_id"] for player in positions if player["team_id"] != match["team_id"])
    return None


def timeline_metrics(db, match, frames):
    if not eligible(match):
        return {}
    own_id = match["participant_id"]
    own = [frame for frame in frames if frame["participant_id"] == own_id]
    if not own:
        return {}
    metrics = {}
    timestamp = max(frame["timestamp_ms"] for frame in own)
    if timestamp >= 600_000:
        metrics["early_death"] = bool(db.execute(
            "SELECT 1 FROM timeline_deaths WHERE match_id=? AND victim_id=? AND timestamp_ms < 600000",
            (match["match_id"], own_id),
        ).fetchone())
    if match["queue_id"] not in (420, 440) or role(match) == "JUNGLE":
        return metrics
    roster = db.execute("SELECT team_id,participant_id,team_position FROM participants WHERE match_id=?",
                        (match["match_id"],))
    opponent_id = opposing_role(match, roster)
    if opponent_id is None:
        return metrics
    opposing = {frame["frame_index"]: frame for frame in frames if frame["participant_id"] == opponent_id}
    paired = [(frame, opposing[frame["frame_index"]]) for frame in own if frame["frame_index"] in opposing]
    if not paired:
        return metrics
    for minute in (10, 15):
        target = minute * 60_000
        if paired[-1][0]["timestamp_ms"] < target:
            continue
        latest = next((pair for pair in reversed(paired) if target - 75_000 <= pair[0]["timestamp_ms"] <= target), None)
        if latest is None:
            continue
        player, opponent = latest
        for key, getter in (("CS", all_cs), ("Gold", lambda row: row["total_gold"]), ("XP", lambda row: row["xp"])):
            left, right = getter(player), getter(opponent)
            if left is not None and right is not None:
                metrics[f"{key} diff at {minute}m"] = left - right
    return metrics


def average(values):
    observed = [value for value in values if value is not None]
    return f"{mean(observed):.2f} (n={len(observed)})" if observed else "— (n=0)"


def fraction(values):
    observed = [value for value in values if value is not None]
    return f"{100 * mean(observed):.1f}% (n={len(observed)})" if observed else "— (n=0)"


def record(matches):
    wins = [match["won"] for match in matches]
    return [len(matches), fraction(wins), *(average(match[key] for match in matches)
                                           for key in ("kills", "deaths", "assists")),
            average(cs_rate(match) for match in matches)]


def table(columns, rows):
    yield "| " + " | ".join(columns) + " |"
    yield "| " + " | ".join("---" for _ in columns) + " |"
    for row in rows:
        yield "| " + " | ".join(str(value) for value in row) + " |"


def grouped(matches, classify):
    groups = defaultdict(list)
    for match in matches:
        groups[classify(match)].append(match)
    return ([key, *record(group)] for key, group in sorted(groups.items()))


def account_summary(matches, ranked, coverage):
    eligible_matches = [match for match in matches if eligible(match)]
    eligible_ranked = [match for match in ranked if eligible(match)]
    dated_ranked = [match for match in eligible_ranked if match["started_ms"] is not None]
    oldest, newest = (coverage[key] or "Unavailable" for key in ("oldest_match", "newest_match"))
    lines = [
        "# RiftLab account summary", "", "## Historical coverage", "",
        f"{len(matches)} personal matches archived across all queues, including {len(ranked)} ranked matches.",
        f"Oldest dated match **{oldest}**. Newest dated match **{newest}**.",
        f"Match detail has been saved for {coverage['resources']['detail']['stored']} of "
        f"{coverage['discovered']} discovered IDs. "
        f"Timelines have been saved for {coverage['resources']['timeline']['stored']} of those IDs.",
        f"Analytics exclude {len(matches) - len(eligible_matches)} early-surrender or under-five-minute "
        "Summoner’s Rift matches. Missing results, stats, and dates are excluded from their individual denominators.",
        "Career groupings combine queues. Recent performance and timeline metrics use ranked matches.",
        "Seasons are inferred from game versions. The 2025 and 2026 seasons use patch bands and earlier years use "
        "annual groupings. Historical season membership, splits, ranks, and LP are not available from this archive.",
    ]
    stats = ["Games", "Win rate", "Avg K", "Avg D", "Avg A", "Avg CS/min"]
    for heading, name, key in (
        ("Performance by season", "Season", season),
        ("Performance by champion", "Champion", lambda match: match["champion_name"] or "Unknown"),
        ("Performance by role", "Role", role),
    ):
        lines += ["", f"## {heading}", "", *table([name, *stats], grouped(eligible_matches, key))]
    lines += [
        "", "## Recent ranked performance", "",
        *table(["Window", *stats], ([f"Last {size}", *record(dated_ranked[:size])] for size in WINDOWS)),
        "", "## Ranked timeline observations", "",
        "Early death frequency is the share of games with at least one death before 10 minutes among games "
        "with timeline observations through minute 10.",
        "Lane differences compare unique opposing team positions on Summoner’s Rift in Solo/Duo and Flex. "
        "They use the latest shared frame at or before the target minute, within 75 seconds. "
        "CS includes lane and jungle minions.",
        "", *table(["Metric", "Value"], [
            ["Games with an early death", fraction(match.get("early_death") for match in eligible_ranked)],
            *([f"{stat} difference at {minute} min",
               average(match.get(f"{stat} diff at {minute}m") for match in eligible_ranked)]
              for minute in (10, 15) for stat in ("CS", "Gold", "XP")),
        ]),
        "", "Counts in parentheses are the observed sample for each metric. Small samples can vary substantially.", "",
    ]
    return "\n".join(lines)
