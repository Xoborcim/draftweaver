from contextlib import closing
import json
from math import isfinite
from pathlib import Path
import sqlite3
import time

from riftlab.analytics import Filters, attach_timeline, metric, per_minute, phases_summary, rate, read_games
from riftlab.live_milestones import LANE_TARGETS
from riftlab.report import eligible, LANES


TARGETS = LANE_TARGETS["BOTTOM"]  # the full set of goal keys
# Optional targets used by the live milestone engine. They are not part of the default ADC goal version.
EXTRA_TARGETS = {"early_cs_per_minute", "mid_cs_per_minute"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS goal_versions (
 id INTEGER PRIMARY KEY, role TEXT NOT NULL, created_ms INTEGER NOT NULL, goals TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS training_blocks (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, version_id INTEGER NOT NULL REFERENCES goal_versions,
 start_ms INTEGER NOT NULL, queue INTEGER NOT NULL, target_games INTEGER NOT NULL, closed_ms INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS role_active_block ON training_blocks(role) WHERE closed_ms IS NULL;
CREATE TABLE IF NOT EXISTS training_notes (
 id INTEGER PRIMARY KEY, block_id INTEGER NOT NULL REFERENCES training_blocks, match_id TEXT,
 kind TEXT NOT NULL, body TEXT NOT NULL, created_ms INTEGER NOT NULL
);
"""


def connect_training(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    with db:
        db.execute("BEGIN IMMEDIATE")
        initialized = db.execute("SELECT 1 FROM goal_versions LIMIT 1").fetchone()
        if not initialized:
            now = int(time.time()*1000)
            version = db.execute("INSERT INTO goal_versions(role,created_ms,goals) VALUES (?,?,?)",
                                 ("BOTTOM", now, json.dumps(TARGETS))).lastrowid
            db.execute("INSERT INTO training_blocks(name,role,version_id,start_ms,queue,target_games) VALUES (?,?,?,?,?,?)",
                       ("Laning consistency", "BOTTOM", version, now, 420, 8))
        # Every lane gets its default goals once; an empty saved version (older installs) counts as not set.
        for role, goals in LANE_TARGETS.items():
            latest = db.execute("SELECT goals FROM goal_versions WHERE role=? ORDER BY id DESC LIMIT 1", (role,)).fetchone()
            if latest is None or not json.loads(latest["goals"]):
                db.execute("INSERT INTO goal_versions(role,created_ms,goals) VALUES (?,?,?)",
                           (role, int(time.time()*1000), json.dumps(goals)))
    return db


def save_goals(db, role, targets):
    if role not in LANES or not isinstance(targets, dict) or set(targets) - TARGETS.keys() - EXTRA_TARGETS:
        raise ValueError("Unknown role or training target.")
    if any(type(value) not in (int, float) or not isfinite(value) or value < 0 for value in targets.values()):
        raise ValueError("Targets must be finite nonnegative numbers.")
    if targets.get("deathless_before_10_rate", 0) > 1:
        raise ValueError("Deathless rate must be between 0 and 1.")
    with db:
        return db.execute("INSERT INTO goal_versions(role,created_ms,goals) VALUES (?,?,?)",
                          (role, int(time.time()*1000), json.dumps(targets))).lastrowid


def start_block(db, role, name, games, queue=420):
    if role not in LANES or not name.strip() or len(name) > 100 or type(games) is not int or not 5 <= games <= 10:
        raise ValueError("Choose a role, a block name and 5 to 10 games.")
    if queue not in (420, 440):
        raise ValueError("Choose Solo/Duo or Flex for a ranked training block.")
    with db:
        now = int(time.time()*1000)
        version = db.execute("SELECT id FROM goal_versions WHERE role=? ORDER BY id DESC", (role,)).fetchone()
        if not version:
            raise ValueError("Save the role's goals before starting a block.")
        db.execute("UPDATE training_blocks SET closed_ms=? WHERE role=? AND closed_ms IS NULL", (now, role))
        return db.execute(
            "INSERT INTO training_blocks(name,role,version_id,start_ms,queue,target_games) VALUES (?,?,?,?,?,?)",
            (name.strip(), role, version[0], now, queue, games),
        ).lastrowid


def add_note(db, block_id, body, *, match_id=None, kind="replay"):
    if not body.strip() or len(body) > 4000 or kind not in ("replay", "feedback"):
        raise ValueError("Provide a replay note or feedback of up to 4,000 characters.")
    if db.execute("SELECT 1 FROM training_blocks WHERE id=?", (block_id,)).fetchone() is None:
        raise ValueError("Unknown training block.")
    with db:
        db.execute("INSERT INTO training_notes(block_id,match_id,kind,body,created_ms) VALUES (?,?,?,?,?)",
                   (block_id, match_id, kind, body.strip(), int(time.time()*1000)))


def evaluate(archive, block, targets):
    scope = Filters(queue=block["queue"], role=block["role"], since_ms=block["start_ms"], until_ms=block["closed_ms"])
    games = [game for game in reversed(read_games(archive)) if eligible(game) and scope.accepts(game)]
    games = [attach_timeline(archive.db, game) for game in games[:block["target_games"]]]
    values = {
        "deaths_per_game": metric(game["deaths"] for game in games),
        "deathless_before_10_rate": rate(int(game["early_deaths"] == 0) for game in games
                                       if game["early_deaths"] is not None),
        "cs_per_minute": metric(per_minute(game["lane_cs"] + game["jungle_cs"], game["duration_seconds"])
                               for game in games if None not in (game["lane_cs"], game["jungle_cs"])),
    }
    for minute in (5, 10, 15, 20, 25, 30):
        values[f"cs_{minute}"] = metric(cp["cs"] for game in games for cp in game["checkpoints"]
                                       if cp["checkpoint_minute"] == minute)
    mid = next(row for row in phases_summary(games) if row["phase"] == "mid")
    values["mid_deaths_per_10"] = {"value": mid["deaths_per_10"], "n": mid["games"],
                                   "minutes_exposed": mid["minutes_exposed"], "low": mid["interval_low"],
                                   "high": mid["interval_high"]}
    complete = len(games) >= block["target_games"]
    outcomes = []
    for key, target in targets.items():
        if key not in values:
            continue  # live-only targets (phase farming) are evaluated per game by the milestone engine
        row = values[key]
        current = row["value"]
        lower = key in ("mid_deaths_per_10", "deaths_per_game")
        passed = None
        if complete and row["n"] >= 3 and current is not None:
            passed = current < target if key == "mid_deaths_per_10" else current <= target if lower else current >= target
        outcomes.append({"goal": key, "target": target, "direction": "below" if lower else "above",
                         "passed": passed, **row})
    return {"completed_games": len(games), "complete": complete, "metrics": outcomes,
            "matches": [{"match_id": game["match_id"], "started_at": game["started_at_utc"],
                         "champion": game["champion_name"], "deaths": game["deaths"],
                         "early_deaths": game["early_deaths"]} for game in games]}


def status(path, archive=None):
    with closing(connect_training(path)) as db:
        versions = [{**dict(row), "goals": json.loads(row["goals"])}
                    for row in db.execute("SELECT * FROM goal_versions ORDER BY id DESC")]
        blocks = []
        for row in db.execute("SELECT b.*,v.goals FROM training_blocks b JOIN goal_versions v ON v.id=b.version_id "
                              "ORDER BY b.id DESC"):
            block = dict(row)
            block["goals"] = json.loads(block["goals"])
            block["progress"] = evaluate(archive, block, block["goals"]) if archive is not None else None
            block["notes"] = [dict(note) for note in db.execute(
                "SELECT * FROM training_notes WHERE block_id=? ORDER BY id DESC", (block["id"],)
            )]
            blocks.append(block)
    return {"goal_versions": versions, "blocks": blocks}
