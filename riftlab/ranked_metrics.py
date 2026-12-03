from bisect import bisect_right
from collections import Counter, defaultdict

from riftlab.report import all_cs, opposing_role


MINUTE = 60_000
FRAME_MAX_AGE = 75_000
CHECKPOINTS = (5, 10, 15, 20, 25, 30)
PHASES = (("early", 0, 14 * MINUTE), ("mid", 14 * MINUTE, 25 * MINUTE), ("late", 25 * MINUTE, None))
MATCH_FIELDS = ("match_id", "champion_name", "role", "queue_id", "ranked_queue")
DEATH_COLUMNS = (*MATCH_FIELDS, "frame_index", "event_index", "timestamp_ms", "x", "y", "game_phase",
                 "killer_id", "killer_champion", "assisting_participant_ids")
CHECKPOINT_COLUMNS = (*MATCH_FIELDS, "checkpoint_minute", "snapshot_timestamp_ms", "cs", "gold", "xp", "level",
                      "opponent_participant_id", "cs_difference", "gold_difference", "xp_difference",
                      "level_difference", "team_gold_difference")
PHASE_COLUMNS = (*MATCH_FIELDS, "game_phase", "phase_start_ms", "phase_end_ms", "start_snapshot_timestamp_ms",
                 "end_snapshot_timestamp_ms", "cs", "gold", "kills", "deaths", "assists")


def phase_at(timestamp):
    return next(name for name, _, end in PHASES if end is None or timestamp < end)


def snapshot_at(timestamps, target):
    index = bisect_right(timestamps, target) - 1
    if index >= 0 and target - timestamps[index] <= FRAME_MAX_AGE:
        return timestamps[index]
    return None


def timeline_snapshots(frames):
    snapshots = {}
    last_frame = None
    for frame in frames:
        timestamp = frame["timestamp_ms"]
        if last_frame != frame["frame_index"]:
            snapshots[timestamp] = {}
            last_frame = frame["frame_index"]
        snapshots[timestamp][frame["participant_id"]] = frame
    return snapshots


def participant_stats(player):
    if player is None:
        return dict.fromkeys(("cs", "gold", "xp", "level"))
    return {"cs": all_cs(player), "gold": player["total_gold"], "xp": player["xp"], "level": player["level"]}


def difference(left, right):
    return left - right if left is not None and right is not None else None


def team_gold_delta(match, roster, snapshot):
    team_id = match["team_id"]
    team_size = {11: 5, 10: 3}.get(match["map_id"])
    if team_id not in (100, 200) or not team_size or len(roster) != 2 * team_size:
        return None
    totals = defaultdict(list)
    for player in roster:
        frame = snapshot.get(player["participant_id"])
        gold = frame["total_gold"] if frame else None
        if gold is None:
            return None
        totals[player["team_id"]].append(gold)
    if len(totals[100]) == len(totals[200]) == team_size:
        return sum(totals[team_id]) - sum(totals[300 - team_id])
    return None


def checkpoint_rows(match, roster, snapshots, timestamps, duration, observed_until):
    reached = duration if duration is not None else observed_until
    if reached is None:
        return
    opponent_id = opposing_role(match, roster)
    for minute in CHECKPOINTS:
        if reached < minute * MINUTE:
            break
        timestamp = snapshot_at(timestamps, minute * MINUTE)
        snapshot = snapshots.get(timestamp, {})
        own = participant_stats(snapshot.get(match["participant_id"]))
        opponent = participant_stats(snapshot.get(opponent_id))
        yield {
            "checkpoint_minute": minute, "snapshot_timestamp_ms": timestamp,
            **own, "opponent_participant_id": opponent_id,
            **{f"{key}_difference": difference(value, opponent[key]) for key, value in own.items()},
            "team_gold_difference": team_gold_delta(match, roster, snapshot),
        }


def phase_rows(match, snapshots, timestamps, duration, observed_until, kills):
    reached = duration if duration is not None else observed_until
    if reached is None:
        return
    counts = defaultdict(Counter)
    totals = Counter()
    for event in kills:
        timestamp = event["timestamp_ms"]
        # Detail durations are reported in whole seconds for modern matches.
        if duration is not None and timestamp > duration + 999:
            continue
        own_id = match["participant_id"]
        phase = phase_at(min(timestamp, max(duration - 1, 0)) if duration is not None else timestamp)
        for key, observed in (
            ("kills", event["killer_id"] == own_id),
            ("deaths", event["victim_id"] == own_id),
            ("assists", own_id in (event["assisting_participant_ids"] or ())),
        ):
            counts[phase][key] += observed
            totals[key] += observed
    complete = duration is not None and observed_until is not None and observed_until >= duration - 999
    combat_keys = {key for key in ("kills", "deaths", "assists") if complete and totals[key] == match[key]}

    for phase, start, boundary in PHASES:
        if reached <= start:
            break
        end = boundary if boundary is not None and reached >= boundary else duration
        start_observation = snapshot_at(timestamps, start)
        end_observation = snapshot_at(timestamps, end) if end is not None else None
        start_stats = participant_stats(snapshots.get(start_observation, {}).get(match["participant_id"]))
        end_stats = participant_stats(snapshots.get(end_observation, {}).get(match["participant_id"]))
        gains = {key: difference(end_stats[key], start_stats[key]) for key in ("cs", "gold")}
        yield {
            "game_phase": phase, "phase_start_ms": start, "phase_end_ms": end,
            "start_snapshot_timestamp_ms": start_observation, "end_snapshot_timestamp_ms": end_observation,
            **{key: value if value is not None and value >= 0 and start_observation != end_observation else None
               for key, value in gains.items()},
            **{key: counts[phase][key] for key in combat_keys},
        }


def ranked_metrics(match, roster, frames, events, observed_until):
    match_data = {key: match[key] for key in MATCH_FIELDS}
    champions = {player["participant_id"]: player["champion_name"] for player in roster}
    kills = [event for event in events if event["type"] == "CHAMPION_KILL"]
    deaths = ({
        **event, "game_phase": phase_at(event["timestamp_ms"]),
        "killer_champion": champions.get(event["killer_id"]),
        "assisting_participant_ids": event["assisting_participant_ids"],
    } for event in kills if event["victim_id"] == match["participant_id"])
    snapshots = timeline_snapshots(frames)
    timestamps = sorted(snapshots)
    duration = match["duration_seconds"]
    duration_ms = round(duration * 1000) if duration is not None else None
    checkpoints = checkpoint_rows(match, roster, snapshots, timestamps, duration_ms, observed_until)
    phases = phase_rows(match, snapshots, timestamps, duration_ms, observed_until, kills)
    return tuple([{**row, **match_data} for row in table] for table in (deaths, checkpoints, phases))
