from datetime import datetime, timezone

from riftlab.exports import label, ranked_events, raw_payload
from riftlab.ranked_metrics import checkpoint_rows, difference, snapshot_at, team_gold_delta, timeline_snapshots
from riftlab.report import LANES, cs_rate, eligible, season


NORMAL_QUEUES = (400, 430, 480, 490)


def personal_games(db, owner, *, queue=None, days=None, last=None, current_season=False,
                   since_ms=None, until_ms=None, as_of_ms=None):
    games = []
    for row in db.execute(
        "SELECT m.*,p.participant_id,p.team_id,p.team_position,p.champion_name,p.won,p.kills,p.deaths,p.assists,"
        "p.lane_cs,p.jungle_cs,p.damage_to_champions "
        "FROM discoveries d JOIN matches m USING(match_id) JOIN participants p ON p.match_id=m.match_id AND p.puuid=d.puuid "
        "JOIN resources r ON r.match_id=m.match_id AND r.kind='detail' AND r.status='stored' "
        "WHERE d.puuid=? AND d.region=? ORDER BY m.started_ms DESC,m.match_id DESC", owner,
    ):
        game = dict(row)
        game["role"] = game["team_position"] if game["team_position"] in LANES else None
        game["champion_name"] = label(game["champion_name"])
        game["patch"] = label(game["patch"], r"[0-9]+\.[0-9]+")
        if eligible(game):
            games.append(game)
    if current_season:
        latest = next((season(game) for game in games if game["started_ms"] is not None and season(game) != "Unknown"),
                      None)
        games = [game for game in games if season(game) == latest]
    if queue is not None:
        queues = NORMAL_QUEUES if queue == "normal" else (int(queue),)
        games = [game for game in games if game["queue_id"] in queues]
    if days is not None:
        cutoff = as_of_ms if as_of_ms is not None else datetime.now(timezone.utc).timestamp() * 1000
        since_ms = cutoff - days * 86_400_000
        until_ms = cutoff + 1
    if since_ms is not None or until_ms is not None:
        games = [game for game in games if game["started_ms"] is not None
                 and (since_ms is None or game["started_ms"] >= since_ms)
                 and (until_ms is None or game["started_ms"] < until_ms)]
    return games if last is None else [game for game in games if game["started_ms"] is not None][:last]


def observations(db, game):
    match_id = game["match_id"]
    roster = [dict(row) for row in db.execute(
        "SELECT participant_id,team_id,team_position,kills FROM participants WHERE match_id=?", (match_id,),
    )]
    own_team = [row for row in roster if row["team_id"] == game["team_id"]]
    team_size = {11: 5, 10: 3, 12: 5}.get(game["map_id"])
    team_kills = sum(row["kills"] for row in own_team) if (
        game["team_id"] in (100, 200) and team_size and len(own_team) == team_size
        and all(row["kills"] is not None for row in own_team)
    ) else None
    duration = game["duration_seconds"]
    own_id = game["participant_id"]
    metrics = {
        "deaths_per_game": game["deaths"],
        "deaths_per_10m": game["deaths"] * 600 / duration if game["deaths"] is not None and duration else None,
        "cs_per_minute": cs_rate(game),
        "damage_per_minute": game["damage_to_champions"] * 60 / duration
        if game["damage_to_champions"] is not None and duration else None,
        "kill_participation": (game["kills"] + game["assists"]) / team_kills
        if team_kills and game["kills"] is not None and game["assists"] is not None else None,
    }
    detail = raw_payload(db, match_id, "detail")
    raw_player = next(player for player in detail["info"]["participants"] if player["participantId"] == own_id)
    metrics.update(team_shares(detail, game["team_id"], own_id))
    dead_time = raw_player.get("totalTimeSpentDead")
    metrics["time_dead_seconds"] = dead_time if type(dead_time) is int and 0 <= dead_time <= (duration or 0) else None
    timeline = raw_payload(db, match_id, "timeline")
    if timeline is None:
        return metrics, None

    snapshots = timeline_snapshots(db.execute(
        "SELECT * FROM timeline_frames WHERE match_id=? ORDER BY frame_index", (match_id,),
    ))
    stamps = sorted(snapshots)
    events = list(ranked_events(timeline, match_id))
    kills = [event for event in events if event["type"] == "CHAMPION_KILL"]
    observed_until = timeline["info"]["frames"][-1]["timestamp"]
    duration_ms = round(duration * 1000) if duration is not None else None
    if observed_until >= 600_000 and (duration_ms is None or duration_ms >= 600_000):
        early = sum(event["victim_id"] == own_id and event["timestamp_ms"] < 600_000 for event in kills)
        metrics.update(early_deaths=early, deathless_first_10m=int(early == 0))
    for checkpoint in checkpoint_rows(game, roster, snapshots, stamps, duration_ms, observed_until):
        minute = checkpoint["checkpoint_minute"]
        if minute in (10, 15):
            for key, field in (("cs", "cs"), ("gold_difference", "gold_diff"), ("xp_difference", "xp_diff")):
                metrics[f"{field}_at_{minute}m"] = checkpoint[key]
            if minute == 15 and checkpoint["team_gold_difference"] is not None and game["won"] is not None:
                if checkpoint["team_gold_difference"] > 0:
                    metrics["lead_conversion"] = game["won"]
    return metrics, (roster, own_team, team_kills, snapshots, stamps, events, observed_until)


def team_shares(detail, team_id, participant_id, prefix=""):
    """Share of the team's gold and champion damage (resource allocation). Unknown if any teammate's value is
    missing or the team total is zero (never treated as zero)."""
    team = [p for p in detail["info"]["participants"] if p.get("teamId") == team_id]
    out = {}
    for key, field in (("gold_share", "goldEarned"), ("damage_share", "totalDamageDealtToChampions")):
        values = [p.get(field) for p in team]
        own = next((p.get(field) for p in team if p.get("participantId") == participant_id), None)
        ok = team and all(type(v) is int and v >= 0 for v in values) and type(own) is int and sum(values) > 0
        out[prefix + key] = own / sum(values) if ok else None
    return out


def coordination(game, partner, timeline):
    if timeline is None:
        return {}
    roster, own_team, team_kills, snapshots, stamps, events, observed_until = timeline
    own_id, partner_id = game["participant_id"], partner["partner_participant_id"]
    allies = {row["participant_id"] for row in own_team}
    pair = {own_id, partner_id}
    team_events = [event for event in events if event["type"] == "CHAMPION_KILL" and event["killer_id"] in allies]
    observable = [event for event in team_events if event["assisting_participant_ids"] is not None]
    groups = [{event["killer_id"], *event["assisting_participant_ids"]} for event in observable]
    shared = sum(pair <= group for group in groups)
    metrics = {}
    if observable:
        count = len(observable)
        to_partner = sum(event["killer_id"] == partner_id and own_id in group
                         for event, group in zip(observable, groups))
        from_partner = sum(event["killer_id"] == own_id and partner_id in group
                           for event, group in zip(observable, groups))
        expected = sum(own_id in group for group in groups) * sum(partner_id in group for group in groups) / count
        metrics.update(shared_kill_participation=shared / count, shared_engagements=shared,
                       reciprocal_assists=to_partner + from_partner, assisted_partner_kills=to_partner,
                       partner_assisted_kills=from_partner, observable_team_kills=count,
                       excess_joint_participation=(shared - expected) / count if count >= 3 else None,
                       team_kill_assist_coverage=count / team_kills if team_kills and count <= team_kills else None)
    objectives = [event for event in events if event["type"] in ("ELITE_MONSTER_KILL", "BUILDING_KILL")
                  and (event["killer_id"] in allies or event["killer_team_id"] == game["team_id"])]
    explicit = [event for event in objectives if event["assisting_participant_ids"] is not None]
    if explicit:
        metrics["recorded_joint_objectives"] = sum(
            pair <= {event["killer_id"], *event["assisting_participant_ids"]} for event in explicit
        )
        metrics["objectives_with_observed_participants"] = len(explicit)
    if observed_until >= 900_000 and game["duration_seconds"] and game["duration_seconds"] >= 900:
        frame = snapshots.get(snapshot_at(stamps, 900_000), {})
        lead = team_gold_delta(game, roster, frame)
        if lead is not None and lead > 0 and game["won"] is not None:
            metrics["shared_lead_conversion"] = game["won"]
        if game["map_id"] == 11 and {game["role"], partner["partner_role"]} == {"BOTTOM", "UTILITY"}:
            bot = [row for row in roster if row["team_position"] in ("BOTTOM", "UTILITY")]
            opposing_bot = [row for row in bot if row["team_id"] == 300 - game["team_id"]]
            left, right = (list(map(lambda pid: frame.get(pid), ids)) for ids in
                           ((own_id, partner_id), [row["participant_id"] for row in opposing_bot]))
            def total_gold(players):
                if players and all(row is not None and row["total_gold"] is not None for row in players):
                    return sum(row["total_gold"] for row in players)
                return None
            economy = total_gold(left)
            metrics["combined_bot_gold_at_15m"] = economy
            if (len(bot) == 4 and len(opposing_bot) == 2
                    and {row["team_position"] for row in opposing_bot} == {"BOTTOM", "UTILITY"}):
                metrics["combined_bot_gold_advantage_at_15m"] = difference(economy, total_gold(right))
    return metrics
