"""Match a finished live session to its official Match-V5 record and resolve uncertain milestones.

A session is linked only when exactly one archived match satisfies every check:

* the configured account played it with the same champion;
* its start time is within 6 minutes of the start estimated from the live game clock;
* when the live game end was observed, the official duration is within 90 seconds of it;
* when final live scores were observed, official kills and deaths equal them;
* no other session is already linked to it.

Anything else stays unlinked (``pending`` while the match may still appear, ``failed`` when ambiguous). Fetching
new matches uses the stored Riot key only if one exists; the live collector itself never needs it.
"""

from __future__ import annotations

from contextlib import closing
import re

from riftlab.archive import Archive
from riftlab.exports import raw_payload
from riftlab.live_milestones import PHASES, REMAKE_BEFORE_S

START_WINDOW_MS = 6 * 60_000
DURATION_TOLERANCE_S = 90


def norm(value):
    return re.sub(r"[^a-z0-9]", "", value.casefold()) if isinstance(value, str) else None


def candidates(archive, session):
    account = archive.account()
    if account is None or session.get("start_wall_ms") is None:
        return []
    rows = archive.db.execute(
        "SELECT m.match_id, m.started_ms, m.duration_seconds, m.early_surrender, m.queue_id, m.map_id, "
        "p.participant_id, p.champion_name, p.kills, p.deaths, p.assists, p.lane_cs, p.jungle_cs, p.won "
        "FROM discoveries d JOIN matches m USING(match_id) JOIN participants p ON p.match_id=m.match_id AND p.puuid=d.puuid "
        "WHERE d.puuid=? AND d.region=? AND m.started_ms BETWEEN ? AND ?",
        (account["puuid"], account["region"], session["start_wall_ms"] - START_WINDOW_MS,
         session["start_wall_ms"] + START_WINDOW_MS)).fetchall()
    return [dict(row) for row in rows]


def verify(session, row):
    problems = []
    if norm(row["champion_name"]) != norm(session.get("champion")):
        problems.append("champion differs")
    if session.get("end_game_time") is not None and row["duration_seconds"] is not None \
            and abs(row["duration_seconds"] - session["end_game_time"]) > DURATION_TOLERANCE_S:
        problems.append("duration differs")
    final = session.get("final") or {}
    if session.get("end_game_time") is not None:
        for key in ("kills", "deaths"):
            if final.get(key) is not None and row[key] is not None and final[key] != row[key]:
                problems.append(f"{key} differ")
    return problems


def official_cs_at(archive, match_id, participant_id, minute):
    row = archive.db.execute(
        "SELECT timestamp_ms, lane_cs, jungle_cs FROM timeline_frames WHERE match_id=? AND participant_id=? "
        "AND timestamp_ms<=? ORDER BY timestamp_ms DESC LIMIT 1", (match_id, participant_id, minute * 60_000)).fetchone()
    if row is None or minute * 60_000 - row["timestamp_ms"] > 75_000 or None in (row["lane_cs"], row["jungle_cs"]):
        return None
    return row["lane_cs"] + row["jungle_cs"], row["timestamp_ms"]


def official_decisions(archive, session, row, milestones):
    """Decide pending/uncertain milestones from official data."""
    match_id, pid = row["match_id"], row["participant_id"]
    duration = row["duration_seconds"]
    has_timeline = raw_payload(archive.db, match_id, "timeline") is not None
    deaths = [r[0] / 1000 for r in archive.db.execute(
        "SELECT timestamp_ms FROM timeline_deaths WHERE match_id=? AND victim_id=?", (match_id, pid))]
    deaths_complete = has_timeline and row["deaths"] is not None and len(deaths) == row["deaths"]
    remake = row["early_surrender"] == 1 or (duration is not None and duration < REMAKE_BEFORE_S)
    cs_total = row["lane_cs"] + row["jungle_cs"] if None not in (row["lane_cs"], row["jungle_cs"]) else None
    changes = {}
    for milestone in milestones:
        if milestone["state"] not in ("pending", "uncertain"):
            continue
        key, target = milestone["key"], milestone["target"]
        if remake:
            changes[key] = ("void", None, {"reason": "remake (official)"})
        elif key.startswith("cs_") and key[3:].isdigit():
            minute = int(key[3:])
            if duration is not None and duration < minute * 60:
                changes[key] = ("void", None, {"reason": "game ended before the checkpoint (official)"})
            elif has_timeline and (observed := official_cs_at(archive, match_id, pid, minute)):
                changes[key] = ("achieved" if observed[0] >= target else "missed", observed[0],
                                {"source": "official timeline", "snapshot_ms": observed[1]})
        elif key == "deathless_10" and deaths_complete:
            early = [t for t in deaths if t < 600]
            if duration is not None and duration < 600:
                changes[key] = ("void", None, {"reason": "game ended before 10:00"})
            else:
                changes[key] = ("missed" if early else "achieved", len(early), {"source": "official timeline"})
        elif key in ("cs_per_minute", "record_cs_per_minute") and cs_total is not None and duration:
            value = cs_total * 60 / duration
            achieved = value > target if key.startswith("record") else value >= target
            changes[key] = ("achieved" if achieved else "missed", round(value, 2), {"source": "official match"})
        elif key == "deaths_per_game" and row["deaths"] is not None:
            changes[key] = ("achieved" if row["deaths"] <= target else "missed", row["deaths"], {"source": "official match"})
        elif key == "record_kills" and row["kills"] is not None:
            changes[key] = ("achieved" if row["kills"] > target else "missed", row["kills"], {"source": "official match"})
        elif key == "mid_deaths_per_10" and deaths_complete and duration:
            start, finish = PHASES["mid"]
            exposure = (min(duration, finish) - start) / 60
            if exposure > 0:
                rate = sum(start <= t < finish for t in deaths) * 10 / exposure
                changes[key] = ("achieved" if rate < target else "missed", round(rate, 2), {"source": "official timeline"})
    return changes


def comparison(archive, session, row, samples):
    """Live versus official values for the report. Live CS checkpoints are compared to official frames."""
    final = session.get("final") or {}
    official_cs = row["lane_cs"] + row["jungle_cs"] if None not in (row["lane_cs"], row["jungle_cs"]) else None
    checkpoints = []
    for minute in (5, 10, 15, 20, 25, 30):
        official = official_cs_at(archive, row["match_id"], row["participant_id"], minute)
        live = next((s for s in reversed(samples) if s["t"] <= minute * 60 and minute * 60 - s["t"] <= 5), None)
        if official or live:
            checkpoints.append({"minute": minute, "official": official[0] if official else None,
                                "live": live["cs"] if live else None})
    return {
        "match_id": row["match_id"], "queue_id": row["queue_id"], "official": {
            "kills": row["kills"], "deaths": row["deaths"], "assists": row["assists"], "cs": official_cs,
            "duration_s": row["duration_seconds"], "won": None if row["won"] is None else bool(row["won"])},
        "live": {key: final.get(key) for key in ("kills", "deaths", "assists", "cs")} | {
            "end_game_time": session.get("end_game_time"), "result": session.get("result")},
        "checkpoints": checkpoints,
        "result_consistent": None if session.get("result") is None or row["won"] is None
        else (session["result"] == "Win") == bool(row["won"]),
    }


def make_reconciler(*, settings, store, connect, fetch_recent=None, on_linked=None):
    """``connect()`` opens the archive read-only; ``fetch_recent()`` downloads the newest matches and may raise."""

    def find(session):
        with closing(connect()) as db:
            archive = Archive(db, settings)
            linked = {s["match_id"] for s in store.sessions(("reconciled",), limit=500) if s["match_id"]}
            rows = [row for row in candidates(archive, session) if row["match_id"] not in linked]
            verified = [row for row in rows if not verify(session, row)]
            return rows, verified

    def reconcile(session):
        if not settings.database.is_file():
            return {"status": "pending", "reason": "archive_unavailable"}
        rows, verified = find(session)
        if not verified and fetch_recent is not None:
            try:
                fetch_recent()
            except PermissionError:
                return {"status": "pending", "reason": "credentials_expired", "retry_s": 1800}
            except LookupError:
                return {"status": "pending", "reason": "no_api_key", "retry_s": 3600}
            except RuntimeError as error:
                return {"status": "pending", "reason": "sync_busy" if "Another" in str(error) else "fetch_failed", "retry_s": 300}
            except OSError:
                return {"status": "pending", "reason": "offline"}
            rows, verified = find(session)
        if len(verified) > 1:
            return {"status": "failed", "reason": "ambiguous_match"}
        if not verified:
            if rows:
                return {"status": "failed", "reason": "identity_uncertain: " + "; ".join(verify(session, rows[0]))}
            return {"status": "pending", "reason": "official_match_not_yet_available"}
        row = verified[0]
        with closing(connect()) as db:
            archive = Archive(db, settings)
            changes = official_decisions(archive, session, row, store.milestones(session["id"]))
            store.decide(session["id"], changes, at=session.get("end_game_time"), by="official", reopen_uncertain=True)
            report = comparison(archive, session, row, store.samples(session["id"]))
        if on_linked is not None:
            on_linked(session, row)
        return {"status": "matched", "match_id": row["match_id"], "report": report}

    return reconcile
