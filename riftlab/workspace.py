"""Personal desktop workspace state: bookmarks, favorites, timestamped match notes and preferences.

Stored in ``workspace.sqlite3`` in the desktop state directory, separate from the archive and training data.
"""

from __future__ import annotations

import json
from math import isfinite
from pathlib import Path
import re
import sqlite3
import time


SCHEMA = """
CREATE TABLE IF NOT EXISTS bookmarks (match_id TEXT PRIMARY KEY, created_ms INTEGER NOT NULL, label TEXT);
CREATE TABLE IF NOT EXISTS favorites (
 kind TEXT NOT NULL CHECK(kind IN ('champion','player')), key TEXT NOT NULL, label TEXT, created_ms INTEGER NOT NULL,
 PRIMARY KEY(kind, key)
);
CREATE TABLE IF NOT EXISTS match_notes (
 id INTEGER PRIMARY KEY, match_id TEXT NOT NULL, timestamp_ms INTEGER, body TEXT NOT NULL,
 created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS match_note_lookup ON match_notes(match_id, timestamp_ms);
CREATE TABLE IF NOT EXISTS preferences (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
MATCH_ID = re.compile(r"[A-Z0-9]{2,5}_\d{1,15}\Z")
PREFERENCE_KEYS = {"global_filters", "density", "sidebar_collapsed", "history_mode", "heatmap"}


def connect_workspace(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def now_ms():
    return int(time.time() * 1000)


def check_match(match_id):
    if not isinstance(match_id, str) or not MATCH_ID.fullmatch(match_id):
        raise ValueError("Invalid match ID.")


def bookmarks(db):
    return [dict(row) for row in db.execute("SELECT * FROM bookmarks ORDER BY created_ms DESC")]


def set_bookmark(db, match_id, on, label=None):
    check_match(match_id)
    if label is not None and len(label) > 120:
        raise ValueError("Bookmark labels are limited to 120 characters.")
    with db:
        if on:
            db.execute("INSERT INTO bookmarks VALUES (?,?,?) ON CONFLICT(match_id) DO UPDATE SET label=excluded.label",
                       (match_id, now_ms(), label))
        else:
            db.execute("DELETE FROM bookmarks WHERE match_id=?", (match_id,))
    return bookmarks(db)


def favorites(db):
    return [dict(row) for row in db.execute("SELECT * FROM favorites ORDER BY kind, created_ms DESC")]


def set_favorite(db, kind, key, on, label=None):
    if kind not in ("champion", "player") or not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", key):
        raise ValueError("Invalid favorite.")
    with db:
        if on:
            db.execute("INSERT INTO favorites VALUES (?,?,?,?) ON CONFLICT(kind,key) DO UPDATE SET label=excluded.label",
                       (kind, key, (label or "")[:80] or None, now_ms()))
        else:
            db.execute("DELETE FROM favorites WHERE kind=? AND key=?", (kind, key))
    return favorites(db)


def notes(db, match_id=None):
    if match_id is None:
        rows = db.execute("SELECT * FROM match_notes ORDER BY updated_ms DESC LIMIT 200")
    else:
        check_match(match_id)
        rows = db.execute("SELECT * FROM match_notes WHERE match_id=? ORDER BY coalesce(timestamp_ms, -1), id",
                          (match_id,))
    return [dict(row) for row in rows]


def _check_note(body, timestamp_ms):
    if not isinstance(body, str) or not body.strip() or len(body) > 4000:
        raise ValueError("Notes need 1 to 4,000 characters.")
    if timestamp_ms is not None and (type(timestamp_ms) is not int or not 0 <= timestamp_ms <= 6 * 3600_000):
        raise ValueError("Note timestamps must be a game time in milliseconds.")


def add_note(db, match_id, body, timestamp_ms=None):
    check_match(match_id)
    _check_note(body, timestamp_ms)
    stamp = now_ms()
    with db:
        db.execute("INSERT INTO match_notes(match_id,timestamp_ms,body,created_ms,updated_ms) VALUES (?,?,?,?,?)",
                   (match_id, timestamp_ms, body.strip(), stamp, stamp))
    return notes(db, match_id)


def update_note(db, note_id, body, timestamp_ms=None):
    _check_note(body, timestamp_ms)
    row = db.execute("SELECT match_id FROM match_notes WHERE id=?", (note_id,)).fetchone()
    if row is None:
        raise ValueError("Unknown note.")
    with db:
        db.execute("UPDATE match_notes SET body=?, timestamp_ms=?, updated_ms=? WHERE id=?",
                   (body.strip(), timestamp_ms, now_ms(), note_id))
    return notes(db, row[0])


def delete_note(db, note_id):
    row = db.execute("SELECT match_id FROM match_notes WHERE id=?", (note_id,)).fetchone()
    if row is None:
        raise ValueError("Unknown note.")
    with db:
        db.execute("DELETE FROM match_notes WHERE id=?", (note_id,))
    return notes(db, row[0])


def preferences(db):
    return {row[0]: json.loads(row[1]) for row in db.execute("SELECT key, value FROM preferences")}


def _valid_json(value, depth=0):
    if depth > 4:
        return False
    if value is None or type(value) in (bool, int, str):
        return not isinstance(value, str) or len(value) <= 200
    if type(value) is float:
        return isfinite(value)
    if isinstance(value, list):
        return len(value) <= 50 and all(_valid_json(item, depth + 1) for item in value)
    if isinstance(value, dict):
        return len(value) <= 50 and all(isinstance(key, str) and len(key) <= 60 and _valid_json(item, depth + 1)
                                        for key, item in value.items())
    return False


def set_preference(db, key, value):
    if key not in PREFERENCE_KEYS or not _valid_json(value):
        raise ValueError("Unknown or invalid preference.")
    with db:
        db.execute("INSERT INTO preferences VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, json.dumps(value)))
    return preferences(db)
