from collections import defaultdict
from dataclasses import dataclass
from math import sqrt
from statistics import mean, median, stdev

from riftlab.archive import utc_date
from riftlab.duo_statistics import beta_quantile, control_matches, matched_values
from riftlab.exports import label, matches_for, ranked_events, raw_payload
from riftlab.identity import intentionally_hidden, visible_riot_id
from riftlab.ranked_metrics import PHASES, ranked_metrics, timeline_snapshots
from riftlab.report import eligible, season


WINDOWS = (5, 10, 20, 50, 100)
MAP_BOUNDS = (-120, -120, 14870, 14980)


@dataclass(frozen=True)
class Filters:
    queue: int | None = None
    role: str | None = None
    champion: str | None = None
    patch: str | None = None
    since_ms: int | None = None
    until_ms: int | None = None

    def accepts(self, game):
        return (
            (self.queue is None or self.queue == game["queue_id"])
            and (not self.role or self.role.upper() == game["role"])
            and (not self.champion or self.champion.casefold() == (game["champion_name"] or "").casefold())
            and (not self.patch or self.patch == game["patch"])
            and (self.since_ms is None or game["started_ms"] is not None and game["started_ms"] >= self.since_ms)
            and (self.until_ms is None or game["started_ms"] is not None and game["started_ms"] < self.until_ms)
        )


def metric(values):
    values = [value for value in values if value is not None]
    if not values:
        return {"value": None, "n": 0, "low": None, "high": None}
    center = mean(values)
    radius = 1.96 * stdev(values) / sqrt(len(values)) if len(values) >= 5 else None
    return {"value": center, "n": len(values),
            "low": center - radius if radius is not None else None,
            "high": center + radius if radius is not None else None}


def rate(values):
    summary = metric(values)
    n = summary["n"]
    if n:
        p, z = summary["value"], 1.96
        factor = 1 + z*z/n
        center = (p + z*z/(2*n))/factor
        margin = z*sqrt((p*(1-p) + z*z/(4*n))/n)/factor
        summary.update(low=max(0, center-margin), high=min(1, center+margin))
    return summary


def per_minute(value, duration):
    return value * 60 / duration if value is not None and duration and duration > 0 else None


def read_games(archive):
    account = archive.account()
    if account is None:
        return []
    # Reuse the archive's safe normalized match projection without flattening export-only statistics.
    return list(matches_for(archive, account, include_stats=False))


_TIMELINE_CACHE = {}
_TIMELINE_CACHE_LIMIT = 4096


def attach_timeline(db, game):
    """Attach timeline-derived rows to a game. Results are memoized per stored resource fingerprint."""
    match_id = game["match_id"]
    stamps = tuple(row[0] for row in db.execute(
        "SELECT kind || ':' || status || ':' || coalesce(sha256, '') FROM resources WHERE match_id=? ORDER BY kind",
        (match_id,)))
    key = (match_id, stamps, game["participant_id"], game["duration_seconds"], game["deaths"], game["team_id"],
           game["map_id"], game["role"])
    cached = _TIMELINE_CACHE.get(key)
    if cached is None:
        cached = _derive_timeline(db, game)
        if len(_TIMELINE_CACHE) >= _TIMELINE_CACHE_LIMIT:
            _TIMELINE_CACHE.clear()
        _TIMELINE_CACHE[key] = cached
    return {**game, **cached}


def _derive_timeline(db, game):
    match_id = game["match_id"]
    timeline = raw_payload(db, match_id, "timeline")
    participants = [dict(row) for row in db.execute(
        "SELECT participant_id,team_id,team_position,champion_name FROM participants WHERE match_id=?", (match_id,),
    )]
    frames = list(db.execute("SELECT * FROM timeline_frames WHERE match_id=? ORDER BY frame_index", (match_id,)))
    events = list(ranked_events(timeline, match_id)) if timeline else []
    until = timeline["info"]["frames"][-1]["timestamp"] if timeline else None
    deaths, checkpoints, phases = ranked_metrics(game, participants, frames, events, until)
    snapshots = timeline_snapshots(frames)
    personal = game["participant_id"]
    for row in checkpoints:
        frame = snapshots.get(row["snapshot_timestamp_ms"], {}).get(personal)
        row["lane_cs"] = frame["lane_cs"] if frame else None
    for row in phases:
        start, end = (snapshots.get(row[field], {}).get(personal) for field in
                      ("start_snapshot_timestamp_ms", "end_snapshot_timestamp_ms"))
        row["lane_cs"] = (end["lane_cs"] - start["lane_cs"] if start and end
                          and None not in (start["lane_cs"], end["lane_cs"]) and row["cs"] is not None else None)
    duration = game["duration_seconds"]
    complete = bool(timeline and game["deaths"] is not None and len(deaths) == game["deaths"])
    early = (sum(row["timestamp_ms"] < 600_000 for row in deaths)
             if duration is not None and duration >= 600 and (complete or until is not None and until >= 600_000)
             else None)
    return {"death_rows": deaths, "checkpoints": checkpoints, "phases": phases,
            "death_timeline_complete": complete, "early_deaths": early, "timeline_available": timeline is not None,
            "first_death_ms": min((death["timestamp_ms"] for death in deaths), default=None) if complete else None}


def basic(games):
    wins = [game["won"] for game in games]
    early = [game.get("early_deaths") for game in games]
    return {
        "games": len(games), "wins": sum(win == 1 for win in wins), "win_rate": rate(wins),
        "deaths": metric(game["deaths"] for game in games), "kills": metric(game["kills"] for game in games),
        "assists": metric(game["assists"] for game in games),
        "cs_min": metric(per_minute(game["lane_cs"] + game["jungle_cs"], game["duration_seconds"])
                         if None not in (game["lane_cs"], game["jungle_cs"]) else None for game in games),
        "lane_cs_min": metric(per_minute(game["lane_cs"], game["duration_seconds"]) for game in games),
        "deathless_10": rate(None if value is None else int(value == 0) for value in early),
        "games_with_early_death": sum(value is not None and value > 0 for value in early),
        "unique_champions": len({game["champion_name"] for game in games if game["champion_name"]}),
    }


def grouped(games, key):
    groups = defaultdict(list)
    for game in games:
        groups[key(game)].append(game)
    return groups


def champ_summary(games):
    records = []
    for (queue, role, champion), subset in grouped(
        games, lambda game: (game["queue_id"], game["role"], game["champion_name"]),
    ).items():
        if not champion:
            continue
        entry = basic(subset)
        background = [game["won"] for game in games if game["queue_id"] == queue and game["role"] == role
                      and game["champion_name"] != champion and game["won"] is not None]
        prior = (sum(background) + 0.5) / (len(background) + 1) if background else 0.5
        n, wins = entry["win_rate"]["n"], entry["wins"]
        posterior = None
        if n:
            a, b = wins + 10 * prior, n - wins + 10 * (1 - prior)
            posterior = {"value": a / (a+b), "low": beta_quantile(.025, a, b),
                         "high": beta_quantile(.975, a, b), "n": n, "prior_n": len(background)}
        count = sum(game["queue_id"] == queue and game["role"] == role for game in games)
        records.append({"champion": champion, "role": role, "queue": queue, **entry,
                        "familiarity_share": len(subset) / count, "bayesian_win_rate": posterior})
    return sorted(records, key=lambda row: (-row["games"], row["champion"]))


def phases_summary(games):
    rows = []
    for phase, start, end in PHASES:
        exposed, deaths, samples = 0.0, 0, 0
        phase_rows = []
        for game in games:
            duration = game["duration_seconds"]
            if duration and game.get("death_timeline_complete") and duration*1000 > start:
                exposed += (min(end or duration*1000, duration*1000) - start) / 60_000
                deaths += sum(row["game_phase"] == phase for row in game["death_rows"])
                samples += 1
            phase_rows.extend(row for row in game["phases"] if row["game_phase"] == phase)
        def farming(field):
            return metric((row[field] * 60_000 / (row["end_snapshot_timestamp_ms"] - row["start_snapshot_timestamp_ms"])
                           if row.get(field) is not None and row["end_snapshot_timestamp_ms"] >
                           row["start_snapshot_timestamp_ms"] else None) for row in phase_rows)
        death_rate = deaths*10/exposed if exposed else None
        spread = 1.96*sqrt(deaths)*10/exposed if exposed and deaths >= 5 else None
        rows.append({"phase": phase, "minutes_exposed": exposed, "deaths": deaths, "games": samples,
                     "deaths_per_10": death_rate,
                     "interval_low": max(0, death_rate-spread) if spread is not None else None,
                     "interval_high": death_rate+spread if spread is not None else None,
                     "total_cs_per_minute": farming("cs"), "lane_cs_per_minute": farming("lane_cs"),
                     "gold_per_minute": farming("gold")})
    return rows


def checkpoints_summary(games):
    by_time = grouped((row for game in games for row in game["checkpoints"]), lambda row: row["checkpoint_minute"])
    return [{"minute": minute, "games_reached": len(rows),
             **{key: metric(row.get(key) for row in rows) for key in
                ("cs", "lane_cs", "gold", "xp", "level", "cs_difference", "gold_difference",
                 "xp_difference", "team_gold_difference")}} for minute, rows in sorted(by_time.items())]


def lead_conversion(games):
    result = []
    for minute in (10, 15, 20):
        for key in ("gold_difference", "team_gold_difference"):
            exposed = [(game["won"], row[key]) for game in games for row in game["checkpoints"]
                       if row["checkpoint_minute"] == minute and row[key] is not None and game["won"] is not None]
            result.append({"minute": minute, "basis": key, "observed": len(exposed),
                           "ahead_win_rate": rate(win for win, gold in exposed if gold > 0),
                           "behind_win_rate": rate(win for win, gold in exposed if gold < 0)})
    return result


def session_summaries(games):
    groups, previous_end = [], None
    for game in reversed([game for game in games if game["started_ms"] is not None]):
        start = game["started_ms"]
        if previous_end is None or start - previous_end > 90 * 60_000:
            groups.append([])
        groups[-1].append(game)
        previous_end = start + (game["duration_seconds"] or 0)*1000
    return [{"started_at": utc_date(session[0]["started_ms"]), **basic(session)}
            for session in reversed(groups)]


def personal_records(games):
    candidates = {
        "most_kills": [(game["kills"], game) for game in games],
        "most_assists": [(game["assists"], game) for game in games],
        "highest_lane_cs_per_minute": [(per_minute(game["lane_cs"], game["duration_seconds"]), game)
                                       for game in games],
        "latest_first_death": [(game["first_death_ms"], game) for game in games if game["first_death_ms"] is not None],
    }
    records = {}
    for key, rows in candidates.items():
        observed = [(value, game) for value, game in rows if value is not None]
        if observed:
            value, game = max(observed, key=lambda row: row[0])
            records[key] = {"value": value, "match_id": game["match_id"], "champion": game["champion_name"],
                            "n": len(observed)}
    return records


def comparable_cohort(games, role, champion):
    subset = [game for game in games if (not role or role == game["role"])
              and champion.casefold() == (game["champion_name"] or "").casefold()]
    alternatives = [game for game in games if champion.casefold() != (game["champion_name"] or "").casefold()]
    if not subset:
        return {}
    # Champion comparisons match queue, role and date while allowing alternative champions.
    controls = control_matches(subset, alternatives)
    pairs, distinct, tiers = matched_values(subset, controls, lambda game: game["won"])
    return {"champion": champion, "shared_n": len(pairs), "baseline_n": len(distinct),
            "win_rate_difference": metric(left - right for left, right in pairs), "tiers": tiers}


def summarize(games):
    first = [game["first_death_ms"] for game in games if game["first_death_ms"] is not None]
    points = [{"x": death["x"], "y": death["y"], "phase": death["game_phase"], "match_id": game["match_id"],
               "timestamp_ms": death["timestamp_ms"], "side": {100: "blue", 200: "red"}.get(game["team_id"]),
               "champion": game["champion_name"], "role": game["role"], "queue": game["queue_id"],
               "killer_champion": death.get("killer_champion"), "game_version": game["game_version"]}
              for game in games if game["map_id"] == 11 for death in game["death_rows"]
              if death["x"] is not None and death["y"] is not None]
    roles = [{"role": role, "queue": queue, **basic(group)} for (queue, role), group in grouped(
        games, lambda game: (game["queue_id"], game["role"] or "Unknown"),
    ).items()]
    dated = [game for game in games if game["started_ms"] is not None]
    return {
        "summary": basic(games), "rolling": [{"window": window, **basic(dated[:window])} for window in WINDOWS],
        "roles": sorted(roles, key=lambda row: -row["games"]), "champions": champ_summary(games),
        "seasons": [{"season": key, **basic(group)} for key, group in sorted(grouped(games, season).items())],
        "checkpoints": checkpoints_summary(games), "phases": phases_summary(games),
        "first_death": {"median_ms": median(first) if first else None, "n": len(first),
                        "verified_deaths": sum(len(game["death_rows"]) for game in games),
                        "games_with_timeline": sum(game["timeline_available"] for game in games)},
        "heatmap": {"bounds": MAP_BOUNDS, "points": points}, "leads": lead_conversion(games),
        "sessions": session_summaries(games), "records": personal_records(games),
        "deathless_comparison": {
            "deathless": basic([game for game in games if game["early_deaths"] == 0]),
            "early_death": basic([game for game in games if (game["early_deaths"] or 0) > 0]),
        },
    }


def analytics(archive, filters):
    base = read_games(archive)
    selected = [attach_timeline(archive.db, game) for game in base if eligible(game) and filters.accepts(game)]
    result = summarize(selected)
    if filters.champion:
        result["comparison"] = comparable_cohort(
            [game for game in base if eligible(game) and Filters(queue=filters.queue, role=filters.role,
             patch=filters.patch, since_ms=filters.since_ms, until_ms=filters.until_ms).accepts(game)],
            filters.role, filters.champion,
        )
    return result


def match_history(archive, filters):
    fields = ("match_id", "started_at_utc", "champion_name", "role", "won", "kills", "deaths", "assists",
              "duration_seconds", "queue_id", "patch")
    return [{key: game[key] for key in fields} for game in read_games(archive) if filters.accepts(game)]


def match_roster(archive, match_id):
    account = archive.account()
    if account is None or archive.db.execute(
        "SELECT 1 FROM discoveries WHERE puuid=? AND region=? AND match_id=?",
        (account["puuid"], account["region"], match_id),
    ).fetchone() is None:
        return None
    payload = raw_payload(archive.db, match_id, "detail")
    if payload is None:
        return None
    return [{"champion": label(player.get("championName")), "riot_id": visible_riot_id(player),
             "role": label(player.get("teamPosition")), "team": player.get("teamId"),
             "kills": player.get("kills"), "deaths": player.get("deaths"), "assists": player.get("assists"),
             "is_self": player.get("puuid") == account["puuid"]}
            for player in payload["info"]["participants"] if not intentionally_hidden(player)]
