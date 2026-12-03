from collections import Counter
from contextlib import ExitStack, contextmanager
import csv
import gzip
import json
import math
import re
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq

from riftlab.archive import utc_date
from riftlab.identity import intentionally_hidden, spreadsheet_text, visible_riot_id
from riftlab.ranked_metrics import CHECKPOINT_COLUMNS, DEATH_COLUMNS, PHASE_COLUMNS, ranked_metrics
from riftlab.report import account_summary, timeline_metrics


DERIVED_CSV = {
    "ranked_deaths.csv": DEATH_COLUMNS,
    "ranked_checkpoints.csv": CHECKPOINT_COLUMNS,
    "ranked_phase_metrics.csv": PHASE_COLUMNS,
}
RANKED = {
    4: "Solo/Duo (legacy)", 6: "Premade (legacy)", 9: "3v3 Ranked Flex (legacy)",
    41: "3v3 Ranked Team (legacy)", 42: "5v5 Ranked Team (legacy)",
    410: "Ranked Dynamic (legacy)", 420: "Solo/Duo", 440: "Flex", 470: "3v3 Flex (legacy)",
}
FILES = (
    "career_matches.csv", "ranked_matches.csv", "recent_ranked.csv",
    "ranked_timeline.parquet", "ranked_events.parquet", "archive_report.json", "account_summary.md",
    *DERIVED_CSV,
)
TIMELINE_CSV = ("ranked_timeline.csv", "ranked_events.csv")
MATCH_COLUMNS = (
    "match_id", "champion_id", "champion_name", "role", "individual_position",
    "queue_id", "ranked_queue", "map_id", "mode", "patch", "game_version", "started_at_utc",
    "start_source", "duration_seconds", "duration_source", "result", "early_surrender",
    "kills", "deaths", "assists", "lane_cs", "jungle_cs", "gold_earned", "damage_to_champions", "placement",
)
TYPES = {
    "CHAMPION_KILL", "CHAMPION_SPECIAL_KILL", "ELITE_MONSTER_KILL", "BUILDING_KILL",
    "TURRET_PLATE_DESTROYED", "DRAGON_SOUL_GIVEN", "OBJECTIVE_BOUNTY_PRESTART", "OBJECTIVE_BOUNTY_FINISH",
    "ITEM_PURCHASED", "ITEM_SOLD", "ITEM_DESTROYED", "ITEM_UNDO",
}
EVENT_INTS = {
    "participant_id": "participantId", "killer_id": "killerId", "victim_id": "victimId", "team_id": "teamId",
    "killer_team_id": "killerTeamId", "item_id": "itemId", "before_item_id": "beforeId",
    "after_item_id": "afterId", "gold_gain": "goldGain", "bounty": "bounty", "shutdown_bounty": "shutdownBounty",
    "multi_kill_length": "multiKillLength",
}
EVENT_LABELS = {
    "monster_type": "monsterType", "monster_subtype": "monsterSubType", "building_type": "buildingType",
    "tower_type": "towerType", "lane_type": "laneType", "kill_type": "killType",
}
FRAME_INTS = ("frame_index", "timestamp_ms", "participant_id", "lane_cs", "jungle_cs", "total_gold",
              "current_gold", "gold_per_second", "xp", "level", "x", "y")
FRAME_SCHEMA = pa.schema([("match_id", pa.string()), ("is_self", pa.bool_()), ("minute", pa.float64())]
                         + [(key, pa.int64()) for key in FRAME_INTS])
EVENT_SCHEMA = pa.schema([("match_id", pa.string()), ("type", pa.string()),
                          ("assisting_participant_ids", pa.list_(pa.int64()))]
                         + [(key, pa.int64()) for key in
                            ("frame_index", "event_index", "timestamp_ms", "x", "y", *EVENT_INTS)]
                         + [(key, pa.string()) for key in EVENT_LABELS])
SAFE_STAT = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{0,95}\Z")
PRIVATE = re.compile(r"puuid|summoner|riot.?id|player.?id|token|credential|password|secret|api.?key|profile.?icon",
                     re.IGNORECASE)
SPELL_FIELDS = {"summoner1Casts", "summoner2Casts", "summoner1Id", "summoner2Id"}


def label(value, pattern=r"[A-Za-z][A-Za-z0-9_]{0,63}"):
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else None


def integer(value):
    return value if type(value) is int and -(2**63) <= value < 2**63 else None


def raw_payload(db, match_id, kind):
    row = db.execute(
        "SELECT a.body_gzip FROM resources r JOIN raw_responses a USING(match_id,kind,sha256) "
        "WHERE r.match_id=? AND r.kind=? AND r.status='stored'", (match_id, kind)
    ).fetchone()
    return json.loads(gzip.decompress(row[0])) if row else None


def personal_stats(player):
    for prefix, stats in (("stat", player), ("challenge", player.get("challenges")),
                          ("mission", player.get("missions"))):
        if not isinstance(stats, dict):
            continue
        for field, value in stats.items():
            if SAFE_STAT.fullmatch(field) and (not PRIVATE.search(field) or field in SPELL_FIELDS) and (
                type(value) in (int, bool) or (type(value) is float and math.isfinite(value))
            ):
                yield f"{prefix}_{field}", value
    perks = player.get("perks")
    if isinstance(perks, dict):
        stats = perks.get("statPerks")
        if isinstance(stats, dict):
            for field in ("offense", "defense", "flex"):
                if integer(stats.get(field)) is not None:
                    yield f"perk_shard_{field}", stats[field]
        styles = perks.get("styles")
        for index, style in enumerate(styles if isinstance(styles, list) else ()):
            if isinstance(style, dict) and integer(style.get("style")) is not None:
                yield f"perk_style_{index + 1}", style["style"]
                selections = style.get("selections")
                for slot, selection in enumerate(selections if isinstance(selections, list) else ()):
                    if isinstance(selection, dict):
                        for field in ("perk", "var1", "var2", "var3"):
                            if integer(selection.get(field)) is not None:
                                yield f"perk_{index + 1}_{slot + 1}_{field}", selection[field]


def matches_for(archive, account, *, include_stats=True, include_identity=False):
    query = (
        "SELECT m.*, p.participant_id, p.team_id, p.champion_id, p.champion_name, p.team_position, "
        "p.individual_position, p.won, p.kills, p.deaths, p.assists, p.lane_cs, p.jungle_cs, "
        "p.gold_earned, p.damage_to_champions, p.placement "
        "FROM discoveries d JOIN resources r ON r.match_id=d.match_id AND r.kind='detail' AND r.status='stored' "
        "JOIN matches m ON m.match_id=d.match_id "
        "JOIN participants p ON p.match_id=m.match_id AND p.puuid=d.puuid "
        "WHERE d.puuid=? AND d.region=? ORDER BY m.started_ms DESC, m.match_id DESC"
    )
    for row in archive.db.execute(query, (account["puuid"], account["region"])):
        match = dict(row)
        match.update(
            champion_name=label(match["champion_name"]), role=label(match["team_position"]),
            individual_position=label(match["individual_position"]), mode=label(match["mode"]),
            patch=label(match["patch"], r"[0-9]+(?:\.[0-9]+){1,3}"),
            game_version=label(match["game_version"], r"[0-9]+(?:\.[0-9]+){1,4}"),
            ranked_queue=RANKED.get(match["queue_id"]), started_at_utc=utc_date(match["started_ms"]),
            result={0: "loss", 1: "win"}.get(match["won"]),
        )
        if include_stats:
            players = raw_payload(archive.db, match["match_id"], "detail")["info"]["participants"]
            player = next(player for player in players if player.get("puuid") == account["puuid"])
            match.update(personal_stats(player))
            if include_identity:
                match["riot_id"] = spreadsheet_text(visible_riot_id(player) or (
                    None if intentionally_hidden(player) else account["riot_id"]
                ))
                for field, same in (("teammate_riot_ids", True), ("opponent_riot_ids", False)):
                    identity = [name for other in players if other.get("puuid") != account["puuid"]
                                and other.get("teamId") in (100,200) and player.get("teamId") in (100,200)
                                and (other["teamId"] == player["teamId"]) == same
                                and (name := visible_riot_id(other))]
                    match[field] = json.dumps(identity, ensure_ascii=False)
        yield match


def ranked_events(payload, match_id):
    for frame_index, frame in enumerate(payload["info"]["frames"]):
        for event_index, event in enumerate(frame.get("events") or ()):
            if event.get("type") not in TYPES:
                continue
            position = event.get("position")
            position = position if isinstance(position, dict) else {}
            assists = event.get("assistingParticipantIds")
            yield {
                "match_id": match_id, "frame_index": frame_index, "event_index": event_index,
                "type": event["type"], "timestamp_ms": integer(event.get("timestamp")),
                "x": integer(position.get("x")), "y": integer(position.get("y")),
                "assisting_participant_ids": (
                    assists if isinstance(assists, list) and all(integer(value) is not None and value > 0
                                                                for value in assists) else None
                ),
                **{key: integer(event.get(source)) for key, source in EVENT_INTS.items()},
                **{key: label(event.get(source), r"[A-Z][A-Z0-9_]{0,63}") for key, source in EVENT_LABELS.items()},
            }


def export_timelines(db, ranked, directory, timeline_csv):
    frame_count = event_count = 0
    derived_counts = dict.fromkeys(DERIVED_CSV, 0)
    with ExitStack() as stack:
        frames_writer = stack.enter_context(pq.ParquetWriter(directory / FILES[3], FRAME_SCHEMA, compression="zstd"))
        events_writer = stack.enter_context(pq.ParquetWriter(directory / FILES[4], EVENT_SCHEMA, compression="zstd"))
        derived_writers = {
            name: stack.enter_context(csv_writer(directory / name, columns))
            for name, columns in DERIVED_CSV.items()
        }
        if timeline_csv:
            frame_csv = stack.enter_context(csv_writer(directory / TIMELINE_CSV[0], FRAME_SCHEMA.names))
            event_csv = stack.enter_context(csv_writer(directory / TIMELINE_CSV[1], EVENT_SCHEMA.names))
        for match in ranked:
            match_id = match["match_id"]
            payload = raw_payload(db, match_id, "timeline")
            frames = [dict(row) for row in db.execute(
                "SELECT * FROM timeline_frames WHERE match_id=? ORDER BY frame_index,participant_id", (match_id,)
            )] if payload is not None else []
            for frame in frames:
                frame["minute"] = frame["timestamp_ms"] / 60_000
                frame["is_self"] = frame["participant_id"] == match["participant_id"]
                observed = payload["info"]["frames"][frame["frame_index"]]["participantFrames"][str(frame["participant_id"])]
                frame["current_gold"] = integer(observed.get("currentGold"))
                frame["gold_per_second"] = integer(observed.get("goldPerSecond"))
            events = list(ranked_events(payload, match_id)) if payload is not None else []
            frame_count += len(frames)
            event_count += len(events)
            if frames:
                frames_writer.write_table(pa.Table.from_pylist(frames, schema=FRAME_SCHEMA))
            if events:
                events_writer.write_table(pa.Table.from_pylist(events, schema=EVENT_SCHEMA))
            if timeline_csv:
                frame_csv.writerows(frames)
                event_csv.writerows(csv_event(row) for row in events)
            roster = [dict(row) for row in db.execute(
                "SELECT participant_id,team_id,team_position,champion_name FROM participants WHERE match_id=?",
                (match_id,),
            )]
            for player in roster:
                player["champion_name"] = label(player["champion_name"])
            observed_until = payload["info"]["frames"][-1]["timestamp"] if payload is not None else None
            derived_rows = ranked_metrics(match, roster, frames, events, observed_until)
            for (name, writer), rows in zip(derived_writers.items(), derived_rows):
                derived_counts[name] += len(rows)
                writer.writerows(csv_event(row) for row in rows) if name == "ranked_deaths.csv" else writer.writerows(rows)
            match.update(timeline_metrics(db, match, frames))
    return frame_count, event_count, derived_counts


def csv_event(event):
    assists = event["assisting_participant_ids"]
    return {**event, "assisting_participant_ids": json.dumps(assists) if assists is not None else None}


@contextmanager
def csv_writer(path, columns):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        yield writer


def write_csv(path, rows, columns):
    with csv_writer(path, columns) as writer:
        writer.writerows(rows)


def write_exports(archive, output_dir, *, timeline_csv=False, anonymize=False):
    account = archive.account()
    if account is None:
        raise ValueError("The configured account has not been resolved in this archive.")
    validation = archive.validate()
    if not validation["valid"]:
        raise ValueError("Archive validation failed. Run riftlab validate for details before exporting.")
    matches = list(matches_for(archive, account, include_identity=not anonymize))
    ranked = [match for match in matches if match["ranked_queue"]]
    recent = [match for match in ranked if match["queue_id"] in (420, 440) and match["started_ms"] is not None][:50]
    stats = sorted({key for match in matches for key in match if key.startswith(("stat_", "challenge_", "mission_", "perk_"))})
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    staging = output_dir / f".riftlab-export-{uuid4().hex}"
    staging.mkdir()
    filenames = (*FILES, *TIMELINE_CSV) if timeline_csv else FILES
    try:
        identity = () if anonymize else ("riot_id", "teammate_riot_ids", "opponent_riot_ids")
        for filename, rows in zip(FILES[:3], (matches, ranked, recent)):
            write_csv(staging / filename, rows, (*MATCH_COLUMNS, *identity, *stats))
        frame_count, event_count, derived_counts = export_timelines(archive.db, ranked, staging, timeline_csv)
        coverage = archive.coverage()
        if anonymize:
            coverage["account"] = "local-account"
        resources = coverage["resources"]
        history = next((scan for scan in coverage["scans"] if scan["scope"] == "history"), None)
        coverage.update(
            total_matches=len(matches), ranked_matches=len(ranked), recent_ranked_matches=len(recent),
            ranked_queues=dict(Counter(match["ranked_queue"] for match in ranked)),
            champions=dict(Counter(match["champion_name"] or "Unknown" for match in matches)),
            missing_timelines={state: resources["timeline"][state] for state in ("pending", "unavailable", "invalid")},
            ranked_missing_timelines=dict(Counter(
                row["status"] for match in ranked
                for row in archive.db.execute(
                    "SELECT status FROM resources WHERE match_id=? AND kind='timeline' AND status!='stored'",
                    (match["match_id"],),
                )
            )),
            invalid_records={kind: states["invalid"] for kind, states in resources.items()},
            completeness={
                "history_scan_state": history["state"] if history else "not_started",
                "all_started_scans_exhausted": bool(history) and all(
                    scan["state"] == "exhausted" for scan in coverage["scans"] if scan["scope"] != "live-validation"
                ),
                "discovered_matches_with_detail": resources["detail"]["stored"],
                "discovered_matches_with_timeline": resources["timeline"]["stored"],
                "discovered_matches": coverage["discovered"],
                "undated_matches": sum(match["started_ms"] is None for match in matches),
                "undated_ranked_matches": sum(match["started_ms"] is None for match in ranked),
                "lifetime_coverage_verified": False,
            },
            parquet_rows={"timeline": frame_count, "events": event_count},
            csv_rows={
                **derived_counts, **({TIMELINE_CSV[0]: frame_count, TIMELINE_CSV[1]: event_count} if timeline_csv else {}),
                "career_matches.csv": len(matches), "ranked_matches.csv": len(ranked), "recent_ranked.csv": len(recent),
            },
            archive_validation=validation,
        )
        (staging / FILES[5]).write_text(json.dumps(coverage, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        (staging / FILES[6]).write_text(account_summary(matches, ranked, coverage), encoding="utf-8")
        for filename in filenames:
            (staging / filename).replace(output_dir / filename)
    finally:
        for filename in filenames:
            (staging / filename).unlink(missing_ok=True)
        staging.rmdir()
    return {"output_directory": str(output_dir), "files": list(filenames), "matches": len(matches),
            "ranked_matches": len(ranked), "recent_ranked_matches": len(recent)}
