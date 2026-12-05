"""Persistent live-session storage in ``live.sqlite3`` (desktop state directory), separate from the archive."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import threading
import time
import uuid

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
 id TEXT PRIMARY KEY, state TEXT NOT NULL, reason TEXT, created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL,
 riot_id TEXT, champion TEXT, champion_display TEXT, position TEXT, role TEXT, team TEXT, game_mode TEXT,
 map_number INTEGER, practice INTEGER NOT NULL DEFAULT 0, start_wall_ms INTEGER, last_game_time REAL,
 last_seen_ms INTEGER, result TEXT, end_game_time REAL, final TEXT, match_id TEXT UNIQUE,
 attempts INTEGER NOT NULL DEFAULT 0, next_attempt_ms INTEGER, reconciliation TEXT, goals TEXT, goals_source TEXT,
 block_id INTEGER, granularity INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS session_state ON sessions(state, updated_ms);
CREATE TABLE IF NOT EXISTS samples (
 session_id TEXT NOT NULL REFERENCES sessions ON DELETE CASCADE, t REAL NOT NULL, wall_ms INTEGER NOT NULL,
 cs INTEGER, kills INTEGER, deaths INTEGER, assists INTEGER, gold REAL, level INTEGER, is_dead INTEGER,
 respawn REAL, items TEXT, PRIMARY KEY(session_id, t)
);
CREATE TABLE IF NOT EXISTS events (
 session_id TEXT NOT NULL REFERENCES sessions ON DELETE CASCADE, event_id INTEGER NOT NULL, name TEXT NOT NULL,
 t REAL NOT NULL, data TEXT NOT NULL, PRIMARY KEY(session_id, event_id)
);
CREATE TABLE IF NOT EXISTS milestones (
 session_id TEXT NOT NULL REFERENCES sessions ON DELETE CASCADE, key TEXT NOT NULL, label TEXT NOT NULL,
 kind TEXT NOT NULL, target REAL, state TEXT NOT NULL, observed REAL, detail TEXT, decided_t REAL,
 decided_by TEXT, notified INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(session_id, key)
);
CREATE TABLE IF NOT EXISTS session_notes (
 id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions ON DELETE CASCADE, t REAL, body TEXT NOT NULL,
 created_ms INTEGER NOT NULL
);
"""
OPEN_STATES = ("connecting", "active", "disconnected", "ending")
STATES = ("idle", "connecting", "active", "disconnected", "ending", "awaiting_result", "reconciled", "incomplete")
MAX_SAMPLES = 12_000   # ~3.3 h at one sample per second
MAX_EVENTS = 3_000
DEFAULT_SETTINGS = {
    # Your own live CS, CS/min and deaths in the overlay are on by default, as in other League companion apps; the
    # collector only reads the game's local Live Client Data API. Milestones and target comparisons stay opt-in.
    "collector_enabled": True,           # read the local Live Client Data API while a game runs
    "realtime_overlay": True,            # in-game display of your own live statistics
    "realtime_milestones": False,        # in-game milestone notifications and target comparisons (opt-in)
    "post_game_only": False,             # True: collect silently, show results only after the game
    "default_role": "",                  # role used when the game does not report an assigned position
    "overlay": {"enabled": True, "layout": "minimal", "opacity": 0.9, "scale": 1.0, "click_through": True,
                "locked": True, "hotkey": "CommandOrControl+Shift+O", "auto_hide": True, "anchor": None,
                "saved_layouts": {}},
}


def now_ms():
    return int(time.time() * 1000)


class LiveStore:
    def __init__(self, path: Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(sessions)")}
        for name, ddl in (("cs_precision", "TEXT"), ("interruptions", "INTEGER NOT NULL DEFAULT 0"),
                          ("simulated", "INTEGER NOT NULL DEFAULT 0")):
            if name not in columns:  # additive upgrade of an existing live.sqlite3
                self.db.execute(f"ALTER TABLE sessions ADD COLUMN {name} {ddl}")
        self.db.commit()
        self.lock = threading.RLock()
        self.writes = 0

    def close(self):
        with self.lock:
            self.db.close()

    def _commit(self, sql, params=()):
        with self.lock, self.db:
            self.writes += 1
            return self.db.execute(sql, params)

    # settings ----------------------------------------------------------------------------------------------
    def settings(self):
        with self.lock:
            stored = {row[0]: json.loads(row[1]) for row in self.db.execute("SELECT key, value FROM settings")}
        merged = {**DEFAULT_SETTINGS, **stored}
        merged["overlay"] = {**DEFAULT_SETTINGS["overlay"], **(stored.get("overlay") or {})}
        return merged

    def update_settings(self, changes: dict):
        allowed = set(DEFAULT_SETTINGS)
        if not set(changes) <= allowed:
            raise ValueError("Unknown live setting.")
        for key, value in changes.items():
            default = DEFAULT_SETTINGS[key]
            if isinstance(default, bool) and not isinstance(value, bool):
                raise ValueError(f"{key} must be true or false.")
            if key == "default_role" and value not in ("", "TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"):
                raise ValueError("Unknown role.")
            if key == "overlay":
                value = validate_overlay({**self.settings()["overlay"], **value})
            self._commit("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (key, json.dumps(value)))
        return self.settings()

    # sessions ----------------------------------------------------------------------------------------------
    def create_session(self, **fields):
        session_id = "live-" + uuid.uuid4().hex[:16]
        stamp = now_ms()
        fields = {"state": "connecting", **fields, "id": session_id, "created_ms": stamp, "updated_ms": stamp}
        for key in ("goals", "final", "reconciliation"):
            if key in fields and not isinstance(fields[key], (str, type(None))):
                fields[key] = json.dumps(fields[key])
        columns = ",".join(fields)
        self._commit(f"INSERT INTO sessions({columns}) VALUES ({','.join('?' * len(fields))})", tuple(fields.values()))
        return self.session(session_id)

    def update_session(self, session_id, **fields):
        if "state" in fields and fields["state"] not in STATES:
            raise ValueError("Unknown session state.")
        for key in ("goals", "final", "reconciliation"):
            if key in fields and not isinstance(fields[key], (str, type(None))):
                fields[key] = json.dumps(fields[key])
        fields["updated_ms"] = now_ms()
        assignments = ",".join(f"{key}=?" for key in fields)
        self._commit(f"UPDATE sessions SET {assignments} WHERE id=?", (*fields.values(), session_id))

    def session(self, session_id):
        with self.lock:
            row = self.db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        for key in ("goals", "final", "reconciliation"):
            result[key] = json.loads(result[key]) if result[key] else None
        return result

    def sessions(self, states=None, limit=200):
        with self.lock:
            if states:
                rows = self.db.execute(f"SELECT id FROM sessions WHERE state IN ({','.join('?' * len(states))}) "
                                       "ORDER BY created_ms DESC LIMIT ?", (*states, limit)).fetchall()
            else:
                rows = self.db.execute("SELECT id FROM sessions ORDER BY created_ms DESC LIMIT ?", (limit,)).fetchall()
        return [self.session(row[0]) for row in rows]

    # observations ------------------------------------------------------------------------------------------
    def add_samples(self, session_id, rows):
        if not rows:
            return 0
        with self.lock:
            count = self.db.execute("SELECT count(*) FROM samples WHERE session_id=?", (session_id,)).fetchone()[0]
            rows = rows[: max(0, MAX_SAMPLES - count)]
            if not rows:
                return 0
            with self.db:
                self.writes += 1
                self.db.executemany("INSERT OR IGNORE INTO samples VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [
                    (session_id, r["t"], r["wall_ms"], r.get("cs"), r.get("kills"), r.get("deaths"), r.get("assists"),
                     r.get("gold"), r.get("level"), None if r.get("is_dead") is None else int(r["is_dead"]),
                     r.get("respawn"), json.dumps(r.get("items")) if r.get("items") is not None else None) for r in rows])
        return len(rows)

    def samples(self, session_id):
        with self.lock:
            rows = self.db.execute("SELECT * FROM samples WHERE session_id=? ORDER BY t", (session_id,)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["items"] = json.loads(item["items"]) if item["items"] else None
            item["is_dead"] = None if item["is_dead"] is None else bool(item["is_dead"])
            result.append(item)
        return result

    def add_events(self, session_id, events):
        """Insert events by EventID; duplicates from overlapping polls are ignored. Returns newly stored events."""
        if not events:
            return []
        with self.lock:
            count = self.db.execute("SELECT count(*) FROM events WHERE session_id=?", (session_id,)).fetchone()[0]
            fresh = []
            with self.db:
                self.writes += 1
                for event in events[: max(0, MAX_EVENTS - count)]:
                    cursor = self.db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?)",
                                             (session_id, event.event_id, event.name, event.time, json.dumps(event.data)))
                    if cursor.rowcount:
                        fresh.append(event)
        return fresh

    def events(self, session_id):
        with self.lock:
            rows = self.db.execute("SELECT * FROM events WHERE session_id=? ORDER BY event_id", (session_id,)).fetchall()
        return [{**dict(row), "data": json.loads(row["data"])} for row in rows]

    def last_event_id(self, session_id):
        with self.lock:
            row = self.db.execute("SELECT max(event_id) FROM events WHERE session_id=?", (session_id,)).fetchone()
        return row[0]

    # milestones --------------------------------------------------------------------------------------------
    def init_milestones(self, session_id, definitions):
        with self.lock, self.db:
            self.writes += 1
            self.db.executemany("INSERT OR IGNORE INTO milestones(session_id,key,label,kind,target,state) VALUES (?,?,?,?,?,?)",
                                [(session_id, d.key, d.label, d.kind, d.target, "pending") for d in definitions])

    def milestones(self, session_id):
        with self.lock:
            rows = self.db.execute("SELECT * FROM milestones WHERE session_id=? ORDER BY rowid", (session_id,)).fetchall()
        return [{**dict(row), "detail": json.loads(row["detail"]) if row["detail"] else None} for row in rows]

    def decide(self, session_id, changes, *, at, by="live", reopen_uncertain=False):
        """Persist decisions. Only pending (or uncertain, during reconciliation) milestones can change."""
        if not changes:
            return
        allowed = ("pending", "uncertain") if reopen_uncertain else ("pending",)
        with self.lock, self.db:
            self.writes += 1
            for key, (state, observed, detail) in changes.items():
                self.db.execute(
                    f"UPDATE milestones SET state=?, observed=?, detail=?, decided_t=?, decided_by=? "
                    f"WHERE session_id=? AND key=? AND state IN ({','.join('?' * len(allowed))})",
                    (state, observed, json.dumps(detail), at, by, session_id, key, *allowed))

    def take_notifications(self, session_id):
        """Achieved milestones not yet shown. Marked notified atomically so each is announced once."""
        with self.lock, self.db:
            rows = self.db.execute("SELECT key, label, decided_t FROM milestones WHERE session_id=? AND state='achieved' "
                                   "AND notified=0", (session_id,)).fetchall()
            if rows:
                self.writes += 1
                self.db.execute("UPDATE milestones SET notified=1 WHERE session_id=? AND state='achieved'", (session_id,))
        return [dict(row) for row in rows]

    # notes -------------------------------------------------------------------------------------------------
    def add_note(self, session_id, body, t=None):
        if not isinstance(body, str) or not body.strip() or len(body) > 4000:
            raise ValueError("Notes need 1 to 4,000 characters.")
        if t is not None and not (isinstance(t, (int, float)) and 0 <= t <= 6 * 3600):
            raise ValueError("Note time must be a game time in seconds.")
        self._commit("INSERT INTO session_notes(session_id,t,body,created_ms) VALUES (?,?,?,?)",
                     (session_id, t, body.strip(), now_ms()))
        return self.notes(session_id)

    def notes(self, session_id):
        with self.lock:
            return [dict(row) for row in self.db.execute(
                "SELECT * FROM session_notes WHERE session_id=? ORDER BY coalesce(t,-1), id", (session_id,))]


LAYOUTS = ("minimal", "training", "expanded", "milestones")


def validate_overlay(value):
    if value.get("layout") not in LAYOUTS:
        raise ValueError("Unknown overlay layout.")
    for key, low, high in (("opacity", 0.2, 1.0), ("scale", 0.6, 2.0)):
        if not isinstance(value.get(key), (int, float)) or not low <= value[key] <= high:
            raise ValueError(f"Overlay {key} must be between {low} and {high}.")
    for key in ("enabled", "click_through", "locked", "auto_hide"):
        if not isinstance(value.get(key), bool):
            raise ValueError(f"Overlay {key} must be true or false.")
    hotkey = value.get("hotkey")
    if not isinstance(hotkey, str) or not 3 <= len(hotkey) <= 60 or not all(part for part in hotkey.split("+")):
        raise ValueError("Invalid hotkey.")
    anchor = value.get("anchor")
    if anchor is not None:
        if not (isinstance(anchor, dict) and isinstance(anchor.get("display"), (int, str))
                and all(isinstance(anchor.get(k), (int, float)) and 0 <= anchor[k] <= 1 for k in ("x", "y"))):
            raise ValueError("Overlay anchor must be a display ID with relative x and y between 0 and 1.")
    layouts = value.get("saved_layouts")
    if not isinstance(layouts, dict) or len(layouts) > 12:
        raise ValueError("Up to 12 saved layouts.")
    for name, layout in layouts.items():
        if not isinstance(name, str) or not 1 <= len(name) <= 40 or not isinstance(layout, dict):
            raise ValueError("Invalid saved layout.")
        validate_overlay({**{k: v for k, v in value.items() if k != "saved_layouts"}, **layout, "saved_layouts": {}})
    return value
