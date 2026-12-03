"""Desktop read models built on the derived match summaries: match browser, coaching, profiles and search."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from statistics import mean, median

from riftlab.analytics import rate
from riftlab.duo_statistics import beta_quantile
from riftlab.match_detail import PLATFORMS


RANKED = (420, 440)
SESSION_GAP_MS = 90 * 60_000
GOAL_LABELS = {
    "cs_5": "CS at 5:00", "cs_10": "CS at 10:00", "cs_15": "CS at 15:00", "cs_20": "CS at 20:00",
    "cs_25": "CS at 25:00", "cs_30": "CS at 30:00", "cs_per_minute": "CS per minute",
    "deaths_per_game": "Deaths", "deathless_before_10_rate": "No deaths before 10:00",
    "mid_deaths_per_10": "Mid-game deaths per 10 minutes",
}
BENCHMARKS = (
    ("cs_min", "CS per minute", True), ("kda", "KDA", True), ("deaths", "Deaths", False),
    ("kill_participation", "Kill participation", True), ("damage_share", "Team damage share", True),
    ("vision_per_min", "Vision score per minute", True), ("cs_at_10", "CS at 10:00", True),
    ("gold_diff_at_10", "Gold difference at 10:00 vs lane opponent", True),
)
RECORDS = (
    ("kills", "Most kills", True), ("kda", "Highest KDA", True), ("cs_min", "Highest CS per minute", True),
    ("damage_to_champions", "Most champion damage", True), ("vision_score", "Highest vision score", True),
    ("cs_at_10", "Most CS at 10:00", True), ("gold_diff_at_10", "Largest gold lead at 10:00", True),
    ("first_death_ms", "Latest first death", True), ("kill_participation", "Highest kill participation", True),
)


def value(summary, key):
    facts = summary.get("facts") or {}
    if key == "vision_per_min":
        return (summary["vision_score"] * 60 / summary["duration_s"]
                if summary.get("vision_score") is not None and summary.get("duration_s") else None)
    if key == "cs_at_10":
        return facts.get("cs_at", {}).get("10")
    if key == "gold_diff_at_10":
        return facts.get("gold_diff_at_10")
    if key == "first_death_ms":
        return facts.get("first_death_ms")
    return summary.get(key)


@dataclass(frozen=True)
class MatchQuery:
    queue: int | None = None
    role: str | None = None
    champion: str | None = None
    patch: str | None = None
    result: str | None = None
    since_ms: int | None = None
    until_ms: int | None = None
    teammate: str | None = None
    teammate_champion: str | None = None
    opponent_champion: str | None = None
    block_id: int | None = None
    bookmarked: bool = False
    text: str | None = None

    def accepts(self, row, *, block_ids=None, bookmarks=frozenset()):
        if self.queue is not None and row["queue_id"] != self.queue:
            return False
        if self.role and (row.get("role") or "") != self.role.upper():
            return False
        if self.champion and (row.get("champion_name") or "").casefold() != self.champion.casefold():
            return False
        if self.patch and row.get("patch") != self.patch:
            return False
        if self.result in ("win", "loss") and row.get("won") is not (self.result == "win"):
            return False
        if self.result == "remake" and row.get("eligible"):
            return False
        if self.since_ms is not None and (row["started_ms"] is None or row["started_ms"] < self.since_ms):
            return False
        if self.until_ms is not None and (row["started_ms"] is None or row["started_ms"] >= self.until_ms):
            return False
        if self.teammate:
            mate = next((player for player in row["teammates"] if player["player_key"] == self.teammate), None)
            if mate is None:
                return False
            if self.teammate_champion and (mate["champion_name"] or "").casefold() != self.teammate_champion.casefold():
                return False
        if self.opponent_champion and ((row.get("opponent") or {}).get("champion_name") or "").casefold() \
                != self.opponent_champion.casefold():
            return False
        if block_ids is not None and row["match_id"] not in block_ids:
            return False
        if self.bookmarked and row["match_id"] not in bookmarks:
            return False
        if self.text:
            needle = self.text.casefold()
            haystack = [row["match_id"], row.get("champion_name"), *(p.get("riot_id") for p in row["teammates"]),
                        *(p.get("riot_id") for p in row["enemies"]), *(p.get("champion_name") for p in row["enemies"])]
            if not any(needle in (item or "").casefold() for item in haystack):
                return False
        return True


def goal_versions_for(training):
    latest = {}
    for version in training.get("goal_versions") or ():
        latest.setdefault(version["role"], version)  # status() lists newest first
    return latest


def block_matches(training):
    result = {}
    for block in training.get("blocks") or ():
        progress = block.get("progress") or {}
        result[block["id"]] = {"block": block, "match_ids": {row["match_id"] for row in progress.get("matches") or ()}}
    return result


def evaluate_goals(summary, goals):
    facts = summary.get("facts") or {}
    rows = []
    for key, target in goals.items():
        observed, passed = None, None
        if key.startswith("cs_") and key[3:].isdigit():
            observed = facts.get("cs_at", {}).get(key[3:])
            passed = None if observed is None else observed >= target
        elif key == "cs_per_minute":
            observed = summary.get("cs_min")
            passed = None if observed is None else observed >= target
        elif key == "deaths_per_game":
            observed = summary.get("deaths")
            passed = None if observed is None else observed <= target
        elif key == "deathless_before_10_rate":
            early = facts.get("early_deaths")
            observed = None if early is None else int(early == 0)
            passed = None if early is None else early == 0
        elif key == "mid_deaths_per_10":
            minutes = facts.get("mid_minutes")
            observed = facts.get("mid_deaths") * 10 / minutes if minutes and facts.get("mid_deaths") is not None else None
            passed = None if observed is None else observed < target
        rows.append({"goal": key, "label": GOAL_LABELS.get(key, key), "target": target, "observed": observed,
                     "passed": passed, "per_game": key != "deathless_before_10_rate" or True})
    return rows


def milestone_digest(summary, goal_versions, blocks_by_match):
    block = blocks_by_match.get(summary["match_id"])
    goals = (block["goals"] if block else (goal_versions.get(summary.get("role")) or {}).get("goals")) or {}
    if not goals or not summary.get("eligible"):
        return None
    rows = evaluate_goals(summary, goals)
    return {"achieved": sum(row["passed"] is True for row in rows), "missed": sum(row["passed"] is False for row in rows),
            "unavailable": sum(row["passed"] is None for row in rows),
            "labels": [row["label"] for row in rows if row["passed"]],
            "block": {"id": block["id"], "name": block["name"]} if block else None}


def recurring_threshold(appearances, key, tracked):
    return key in tracked or appearances.get(key, 0) >= 3


def browse(summaries, query: MatchQuery, *, offset=0, limit=50, training=None, appearances=None, tracked=None,
           bookmarks=frozenset(), favorites=frozenset()):
    training = training or {}
    appearances = appearances or {}
    tracked = tracked or {}
    blocks = block_matches(training)
    block_ids = blocks.get(query.block_id, {}).get("match_ids", set()) if query.block_id is not None else None
    blocks_by_match = {match_id: entry["block"] for entry in blocks.values() for match_id in entry["match_ids"]}
    versions = goal_versions_for(training)
    selected = [row for row in summaries if query.accepts(row, block_ids=block_ids, bookmarks=bookmarks)]
    page = []
    for row in selected[offset:offset + limit]:
        friends = [{**mate, "tracked": mate["player_key"] in tracked, "favorite": mate["player_key"] in favorites,
                    "games_together": appearances.get(mate["player_key"], 0)}
                   for mate in row["teammates"] if mate["player_key"]
                   and (recurring_threshold(appearances, mate["player_key"], tracked) or mate["player_key"] in favorites)]
        page.append({**row, "friends": friends, "bookmarked": row["match_id"] in bookmarks,
                     "milestones": milestone_digest(row, versions, blocks_by_match)})
    results = [row["won"] for row in selected if row.get("eligible") and row.get("won") is not None]
    return {"total": len(selected), "offset": offset, "limit": limit, "matches": page,
            "summary": {"games": len(results), "wins": sum(results), "win_rate": rate(int(w) for w in results)},
            "facets": {
                "champions": sorted({row["champion_name"] for row in summaries if row.get("champion_name")}),
                "patches": sorted({row["patch"] for row in summaries if row.get("patch")},
                                  key=lambda value: tuple(int(part) for part in value.split(".")), reverse=True),
                "queues": sorted({row["queue_id"] for row in summaries}),
                "blocks": [{"id": entry["block"]["id"], "name": entry["block"]["name"], "role": entry["block"]["role"],
                            "games": len(entry["match_ids"])} for entry in blocks.values()],
            }}


def distribution(values, current):
    values = sorted(item for item in values if item is not None)
    if not values:
        return {"n": 0, "median": None, "p25": None, "p75": None, "percentile": None, "value": current}
    quarter = lambda q: values[min(len(values) - 1, int(q * (len(values) - 1) + .5))]
    percentile = (sum(item < current for item in values) + .5 * sum(item == current for item in values)) / len(values) \
        if current is not None else None
    return {"n": len(values), "median": median(values), "p25": quarter(.25), "p75": quarter(.75),
            "percentile": percentile, "value": current}


def comparable(summaries, summary):
    same = [row for row in summaries if row["match_id"] != summary["match_id"] and row.get("eligible")
            and row["queue_id"] == summary["queue_id"] and row.get("role") == summary.get("role")]
    champion = [row for row in same if row.get("champion_name") == summary.get("champion_name")]
    return (champion, "same champion, role and queue") if len(champion) >= 8 else (same, "same role and queue")


def coaching(summary, summaries, view, *, training, notes):
    cohort, basis = comparable(summaries, summary)
    versions = goal_versions_for(training)
    blocks = block_matches(training)
    block = next((entry["block"] for entry in blocks.values() if summary["match_id"] in entry["match_ids"]), None)
    goals = (block["goals"] if block else (versions.get(summary.get("role")) or {}).get("goals")) or {}
    evaluations = evaluate_goals(summary, goals) if summary.get("eligible") else []
    benchmarks = [{"metric": key, "label": text, "higher_is_better": better,
                   **distribution([value(row, key) for row in cohort], value(summary, key))}
                  for key, text, better in BENCHMARKS]
    eligible = [row for row in summaries if row.get("eligible")]
    records = []
    for key, text, _ in RECORDS:
        observed = [(value(row, key), row) for row in eligible if value(row, key) is not None]
        current = value(summary, key)
        if current is None or not observed:
            continue
        better = sum(item > current for item, _ in observed)
        if better < 3:
            records.append({"metric": key, "label": text, "value": current, "rank": better + 1, "n": len(observed)})
    strengths = []
    for row in benchmarks:
        if row["percentile"] is None or row["n"] < 8:
            continue
        good = row["percentile"] if row["higher_is_better"] else 1 - row["percentile"]
        if good >= .8:
            strengths.append({"metric": row["metric"], "label": row["label"], "percentile": good, "n": row["n"],
                              "text": f"{row['label']} ranked in your top {round((1 - good) * 100) or 1}% of {row['n']} "
                                      f"comparable games ({basis})."})
    hypotheses = []
    facts = summary.get("facts") or {}
    if facts.get("early_deaths") and (facts.get("cs_diff_at_10") or 0) < 0:
        hypotheses.append("You died before 10:00 and were behind your lane opponent in CS at 10:00. Review whether the "
                          "death preceded the CS deficit; the timeline cannot show what happened between snapshots.")
    if (facts.get("gold_diff_at_10") or 0) > 500 and summary.get("won") is False:
        hypotheses.append("You led your lane opponent in gold at 10:00 and lost. Review mid-game objective setups "
                          "and deaths after 14:00 to check whether the lead was converted.")
    if facts.get("mid_deaths") and facts.get("mid_minutes") and facts["mid_deaths"] * 10 / facts["mid_minutes"] >= 3:
        hypotheses.append("Mid-game death rate was high. Each listed death is a replay candidate; the archive does not "
                          "record vision, cooldowns or positioning intent.")
    candidates = []
    own_team = summary.get("team_id")
    events = view["timeline"]["events"]
    players = {player["participant_id"]: player for player in view["participants"]}
    gold = {row["t"]: row["diff"] for row in view["timeline"]["team_gold"]}
    for death in view["deaths"]:
        after = [event for event in events if event["t"] is not None and death["t"] is not None
                 and death["t"] < event["t"] <= death["t"] + 60_000 and (
                     (event["type"] == "ELITE_MONSTER_KILL" and event.get("killer_team_id") not in (own_team, None))
                     or (event["type"] == "BUILDING_KILL" and event.get("team_id") == own_team))]
        prior = [t for t in gold if t is not None and t <= death["t"]]
        team_diff = gold[max(prior)] * (1 if own_team == 100 else -1) if prior else None
        killer = players.get(death.get("killer_id"))
        candidates.append({
            "t": death["t"], "x": death.get("x"), "y": death.get("y"), "region": death.get("region"),
            "killer_champion": killer["champion_name"] if killer else None,
            "assisting_champions": [players[pid]["champion_name"] for pid in death.get("assists") or () if pid in players],
            "phase": "early" if death["t"] < 14 * 60_000 else "mid" if death["t"] < 25 * 60_000 else "late",
            "team_gold_diff_before": team_diff,
            "followed_by": [{"t": event["t"], "type": event["type"], "monster_type": event.get("monster_type"),
                             "building_type": event.get("building_type")} for event in after],
        })
    return {"basis": basis, "cohort_n": len(cohort), "block": {"id": block["id"], "name": block["name"]} if block else None,
            "goals_source": "training block" if block else "current role targets" if goals else None,
            "goals": evaluations, "benchmarks": benchmarks, "records": records, "strengths": strengths,
            "hypotheses": hypotheses, "replay_candidates": candidates, "notes": notes}


def records(summaries, *, role=None, queue=None, top=5):
    rows = [row for row in summaries if row.get("eligible") and (not role or row.get("role") == role)
            and (queue is None or row["queue_id"] == queue)]
    result = []
    for key, text, _ in RECORDS:
        observed = sorted(((value(row, key), row) for row in rows if value(row, key) is not None
                           and (key != "cs_min" or (row.get("duration_s") or 0) >= 900)),
                          key=lambda item: -item[0])[:top]
        result.append({"metric": key, "label": text, "n": sum(value(row, key) is not None for row in rows),
                       "entries": [{"value": item, "match_id": row["match_id"], "champion_name": row.get("champion_name"),
                                    "champion_id": row.get("champion_id"), "started_ms": row["started_ms"],
                                    "won": row.get("won"), "queue_id": row["queue_id"], "role": row.get("role"),
                                    "game_version": row.get("game_version")} for item, row in observed]})
    streak, best, current = 0, 0, None
    for row in reversed([row for row in rows if row.get("won") is not None]):
        streak = streak + 1 if row["won"] else 0
        best = max(best, streak)
    return {"records": result, "games": len(rows), "longest_win_streak": best}


def activity(summaries):
    return [[row["started_ms"], None if row.get("won") is None else int(row["won"]), row["queue_id"],
             row.get("champion_name"), row["match_id"]] for row in summaries if row["started_ms"] is not None]


def sessions(summaries, *, ranked_only=True, limit=40):
    rows = [row for row in reversed(summaries) if row["started_ms"] is not None and row.get("eligible")
            and (not ranked_only or row["queue_id"] in RANKED)]
    groups, previous = [], None
    for row in rows:
        if previous is None or row["started_ms"] - previous > SESSION_GAP_MS:
            groups.append([])
        groups[-1].append(row)
        previous = row["started_ms"] + (row.get("duration_s") or 0) * 1000
    result = []
    for group in reversed(groups[-limit:]):
        outcomes = [row["won"] for row in group if row.get("won") is not None]
        deaths = [row["deaths"] for row in group if row.get("deaths") is not None]
        cs = [row["cs_min"] for row in group if row.get("cs_min") is not None]
        result.append({"started_ms": group[0]["started_ms"],
                       "ended_ms": group[-1]["started_ms"] + (group[-1].get("duration_s") or 0) * 1000,
                       "games": len(group), "wins": sum(outcomes), "losses": len(outcomes) - sum(outcomes),
                       "queues": sorted({row["queue_id"] for row in group}),
                       "deaths_per_game": mean(deaths) if deaths else None, "cs_min": mean(cs) if cs else None,
                       "matches": [{"match_id": row["match_id"], "won": row.get("won"), "champion_name": row.get("champion_name"),
                                    "champion_id": row.get("champion_id"), "kills": row.get("kills"),
                                    "deaths": row.get("deaths"), "assists": row.get("assists"),
                                    "game_version": row.get("game_version")} for row in group]})
    return result


def form(rows, size=10):
    return [{"match_id": row["match_id"], "won": row.get("won")} for row in rows if row.get("eligible")
            and row.get("won") is not None][:size]


def adjusted(wins, games, prior, strength=10):
    if not games:
        return None
    a, b = wins + strength * prior, games - wins + strength * (1 - prior)
    return {"value": a / (a + b), "low": beta_quantile(.025, a, b), "high": beta_quantile(.975, a, b), "n": games}


def grouped_results(rows, key, *, minimum=1, prior=.5):
    groups = defaultdict(list)
    for row in rows:
        name = key(row)
        if name:
            groups[name].append(row)
    result = []
    for name, group in groups.items():
        outcomes = [int(row["won"]) for row in group if row.get("won") is not None]
        if len(group) < minimum:
            continue
        diffs = [row["facts"].get("gold_diff_at_10") for row in group if (row.get("facts") or {}).get("gold_diff_at_10") is not None]
        result.append({"key": name, "games": len(group), "wins": sum(outcomes), "win_rate": rate(outcomes),
                       "adjusted_win_rate": adjusted(sum(outcomes), len(outcomes), prior),
                       "gold_diff_at_10": {"value": mean(diffs) if diffs else None, "n": len(diffs)},
                       "match_ids": [row["match_id"] for row in group[:200]],
                       "sample": {k: group[0].get(k) for k in ("champion_id", "game_version")}})
    return sorted(result, key=lambda row: (-row["games"], str(row["key"])))


def champion_profile(summaries, champion, *, role=None, queue=None, patch=None, since_ms=None, until_ms=None,
                     analytics_result=None, appearances=None):
    mine = [row for row in summaries if (row.get("champion_name") or "").casefold() == champion.casefold()
            and row.get("eligible") and (queue is None or row["queue_id"] == queue) and (not patch or row.get("patch") == patch)
            and (since_ms is None or (row["started_ms"] or 0) >= since_ms)
            and (until_ms is None or (row["started_ms"] or 0) < until_ms)]
    roles = Counter(row.get("role") or "UNKNOWN" for row in mine)
    selected_role = role or (roles.most_common(1)[0][0] if roles else None)
    games = [row for row in mine if (row.get("role") or "UNKNOWN") == selected_role]
    background = [row for row in summaries if row.get("eligible") and row.get("role") == selected_role
                  and (queue is None or row["queue_id"] == queue) and row.get("won") is not None
                  and (row.get("champion_name") or "").casefold() != champion.casefold()]
    prior = (sum(row["won"] for row in background) + .5) / (len(background) + 1) if background else .5
    outcomes = [int(row["won"]) for row in games if row.get("won") is not None]
    appearances = appearances or {}
    item_counts = Counter(item for row in games for item in set(row.get("items") or ()) if item)
    return {
        "champion": champion, "champion_id": next((row.get("champion_id") for row in mine), None),
        "game_version": next((row.get("game_version") for row in mine), None),
        "roles": [{"role": name, "games": count, "wins": sum(int(row["won"]) for row in mine
                   if (row.get("role") or "UNKNOWN") == name and row.get("won") is not None)}
                  for name, count in roles.most_common()],
        "selected_role": selected_role, "games": len(games), "wins": sum(outcomes), "win_rate": rate(outcomes),
        "adjusted_win_rate": adjusted(sum(outcomes), len(outcomes), prior), "prior": {"value": prior, "n": len(background)},
        "form": form(games),
        "averages": {key: {"value": mean(vals) if vals else None, "n": len(vals)} for key, vals in (
            (key, [value(row, key) for row in games if value(row, key) is not None])
            for key in ("kills", "deaths", "assists", "kda", "cs_min", "kill_participation", "damage_share",
                        "vision_per_min", "cs_at_10", "gold_diff_at_10"))},
        "early_death_rate": rate(int(row["facts"]["early_deaths"] > 0) for row in games
                                 if (row.get("facts") or {}).get("early_deaths") is not None),
        "matchups": grouped_results(games, lambda row: (row.get("opponent") or {}).get("champion_name")),
        "keystones": grouped_results(games, lambda row: row.get("keystone")),
        "rune_trees": grouped_results(games, lambda row: f"{row.get('primary_style')}-{row.get('sub_style')}"
                                      if row.get("primary_style") else None),
        "items": [{"item_id": item, "games": count, "share": count / len(games),
                   "win_rate": rate(int(row["won"]) for row in games if item in (row.get("items") or ())
                                    and row.get("won") is not None)} for item, count in item_counts.most_common(14)],
        "pairings": grouped_results(games, lambda row: (row.get("lane_partner") or {}).get("champion_name")),
        "teammates": [entry for entry in grouped_results(
            [dict(row, _mate=mate) for row in games for mate in row["teammates"]
             if mate["player_key"] and appearances.get(mate["player_key"], 0) >= 3],
            lambda row: row["_mate"]["player_key"], minimum=2)],
        "teammate_names": {mate["player_key"]: mate["riot_id"] for row in games for mate in row["teammates"]
                           if mate["player_key"]},
        "records": records(games, top=1)["records"],
        "matches": [{key: row.get(key) for key in ("match_id", "started_ms", "won", "kills", "deaths", "assists",
                                                     "cs_min", "queue_id", "game_version", "opponent", "items")}
                    for row in games[:30]],
        "analytics": analytics_result,
    }


def player_profile(summaries, rows, key, *, tracked_member=None, member_games=None, ranks=None, favorite=False):
    shared = {row["match_id"]: row for row in summaries}
    entries = []
    for row in rows:
        summary = shared.get(row["match_id"])
        if summary is None:
            continue
        entries.append({**row, "my_champion": summary.get("champion_name"), "my_champion_id": summary.get("champion_id"),
                        "my_won": summary.get("won"), "game_version": summary.get("game_version"),
                        "eligible": summary.get("eligible"), "platform": summary.get("platform")})
    riot_id = next((row["riot_id"] for row in entries if row["riot_id"]), None)
    platform = next((row["platform"] for row in entries if row.get("platform")), None)

    def side(same):
        subset = [row for row in entries if row["same_team"] == same and row["eligible"]]
        outcomes = [int(row["my_won"]) for row in subset if row["my_won"] is not None]
        return {"games": len(subset), "wins": sum(outcomes), "win_rate": rate(outcomes)}

    champions = Counter(row["champion_name"] for row in entries if row["champion_name"])
    role_counts = Counter(row["role"] for row in entries if row["role"])
    profile = {
        "player_key": key, "riot_id": riot_id, "platform": platform, "region": PLATFORMS.get((platform or "").upper()),
        "favorite": favorite, "tracked_member_id": tracked_member, "shared_games": len(entries),
        "with": side(1), "against": side(0),
        "champions": [{"champion_name": name, "games": count,
                       "champion_id": next(row["champion_id"] for row in entries if row["champion_name"] == name)}
                      for name, count in champions.most_common(12)],
        "roles": [{"role": name, "games": count} for name, count in role_counts.most_common()],
        "averages": {key_: mean(vals) if vals else None for key_, vals in (
            (field, [row[field] for row in entries if row[field] is not None]) for field in ("kills", "deaths", "assists"))},
        "matches": entries[:60],
        "first_seen_ms": min((row["started_ms"] for row in entries if row["started_ms"]), default=None),
        "last_seen_ms": max((row["started_ms"] for row in entries if row["started_ms"]), default=None),
    }
    if tracked_member is not None:
        games = member_games or []
        outcomes = [int(row["won"]) for row in games if row["won"] is not None]
        by_role = defaultdict(list)
        for row in games:
            by_role[row["role"] or "UNKNOWN"].append(row)
        pool = Counter(row["champion_name"] for row in games if row["champion_name"])
        profile["independent"] = {
            "games": len(games), "wins": sum(outcomes), "win_rate": rate(outcomes), "form": form(games),
            "roles": [{"role": name, "games": len(group), "win_rate": rate(int(r["won"]) for r in group if r["won"] is not None),
                       "deaths": mean([r["deaths"] for r in group if r["deaths"] is not None] or [0]) if group else None}
                      for name, group in sorted(by_role.items(), key=lambda item: -len(item[1]))],
            "champions": [{"champion_name": name, "games": count,
                           "win_rate": rate(int(r["won"]) for r in games if r["champion_name"] == name and r["won"] is not None)}
                          for name, count in pool.most_common(15)],
            "matches": games[:40], "ranks": ranks or [],
        }
    return profile


def member_history(archive, puuid, region):
    rows = archive.db.execute(
        "SELECT m.match_id, m.queue_id, m.started_ms, m.duration_seconds, m.game_version, m.early_surrender, m.map_id, "
        "p.champion_name, p.champion_id, p.team_position AS role, p.won, p.kills, p.deaths, p.assists, "
        "p.lane_cs, p.jungle_cs FROM discoveries d JOIN matches m USING(match_id) "
        "JOIN participants p ON p.match_id=m.match_id AND p.puuid=d.puuid WHERE d.puuid=? AND d.region=? "
        "ORDER BY m.started_ms DESC", (puuid, region))
    result = []
    for row in rows:
        item = dict(row)
        item["eligible"] = item["early_surrender"] != 1 and not (item["map_id"] == 11 and (item["duration_seconds"] or 999) < 300)
        if item["eligible"]:
            result.append(item)
    return result


def search(summaries, players, text, champion_names, limit=8):
    needle = text.casefold().strip()
    if not needle:
        return {"champions": [], "players": [], "matches": []}
    played = Counter(row.get("champion_name") for row in summaries if row.get("champion_name"))
    champions = sorted({name for name in [*champion_names, *played] if name and needle in name.casefold()},
                       key=lambda name: (not name.casefold().startswith(needle), -played.get(name, 0), name))[:limit]
    matches = [row for row in summaries if needle in row["match_id"].casefold()
               or needle == (row.get("champion_name") or "").casefold()][:limit]
    return {"champions": [{"champion_name": name, "games": played.get(name, 0)} for name in champions],
            "players": players,
            "matches": [{key: row.get(key) for key in ("match_id", "champion_name", "champion_id", "started_ms", "won",
                                                        "kills", "deaths", "assists", "queue_id", "game_version")}
                        for row in matches]}
