"""Derived-data cache for the desktop: per-match summaries and an archived-player index.

The cache lives in its own SQLite file in the desktop state directory, never in the production archive. Each row
stores the SHA-256 fingerprints of the raw detail and timeline it was derived from plus ``DERIVATION_VERSION``,
so a re-synced or newly stored resource is rebuilt and the archive itself is only ever read.

Player keys are salted hashes of PUUIDs. The salt is random per installation and the PUUID mapping stays in this
local file. The renderer only ever receives player keys and visible Riot IDs.
"""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3
import threading
import time

from riftlab.match_detail import match_detail, player_key


DERIVATION_VERSION = 6  # 4: per-player contribution metrics; 5: champion and jungle involvement per row; 6: gold/min, damage per 1k gold
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS match_summary (
 owner TEXT NOT NULL, match_id TEXT NOT NULL, fingerprint TEXT NOT NULL, started_ms INTEGER, body TEXT NOT NULL,
 PRIMARY KEY(owner, match_id)
);
CREATE INDEX IF NOT EXISTS summary_date ON match_summary(owner, started_ms);
CREATE TABLE IF NOT EXISTS player_rows (
 owner TEXT NOT NULL, player_key TEXT NOT NULL, match_id TEXT NOT NULL, participant_id INTEGER NOT NULL,
 riot_id TEXT, champion_id INTEGER, champion_name TEXT, role TEXT, same_team INTEGER NOT NULL, won INTEGER,
 kills INTEGER, deaths INTEGER, assists INTEGER, cs INTEGER, started_ms INTEGER, queue_id INTEGER,
 PRIMARY KEY(owner, player_key, match_id)
);
CREATE INDEX IF NOT EXISTS player_match ON player_rows(owner, match_id);
CREATE INDEX IF NOT EXISTS player_name ON player_rows(owner, riot_id);
CREATE TABLE IF NOT EXISTS player_accounts (player_key TEXT PRIMARY KEY, puuid TEXT NOT NULL);
"""


def connect_cache(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    with db:
        if db.execute("SELECT 1 FROM meta WHERE key='salt'").fetchone() is None:
            db.execute("INSERT INTO meta VALUES ('salt', ?)", (secrets.token_hex(16),))
    return db


def salt(cache):
    return cache.execute("SELECT value FROM meta WHERE key='salt'").fetchone()[0]


def owner_fingerprints(archive):
    account = archive.account()
    if account is None:
        return None, {}
    rows = archive.db.execute(
        "SELECT d.match_id, rd.sha256 AS detail, rt.sha256 AS timeline FROM discoveries d "
        "JOIN resources rd ON rd.match_id=d.match_id AND rd.kind='detail' AND rd.status='stored' "
        "JOIN participants p ON p.match_id=d.match_id AND p.puuid=d.puuid "
        "LEFT JOIN resources rt ON rt.match_id=d.match_id AND rt.kind='timeline' AND rt.status='stored' "
        "WHERE d.puuid=? AND d.region=?", (account["puuid"], account["region"]),
    )
    return account, {row["match_id"]: f"v{DERIVATION_VERSION}:{row['detail']}:{row['timeline'] or '-'}" for row in rows}


from riftlab.contribution import match_rows  # noqa: E402


def _facts(view):
    own = next((player for player in view["participants"] if player["is_self"]), None)
    timeline = view["timeline"]
    duration = view["match"]["duration_s"]
    facts = {"timeline": timeline["available"], "cs_at": {}, "gold_at": {}}
    if own is None:
        return facts
    for row in (view["laning"].get("checkpoints") or {}).get("solo", []):
        facts["cs_at"][str(row["minute"])] = row["cs"]
        facts["gold_at"][str(row["minute"])] = row["gold"]
        if row["minute"] in (10, 15):
            for key in ("cs", "gold", "xp"):
                facts[f"{key}_diff_at_{row['minute']}"] = row[f"{key}_diff"]
    if timeline["available"]:
        deaths = [event["t"] for event in timeline["events"] if event["type"] == "CHAMPION_KILL"
                  and event.get("victim_id") == own["participant_id"] and event["t"] is not None]
        complete = own["deaths"] is not None and len(deaths) == own["deaths"]
        last = timeline["frames"][-1]["t"] if timeline["frames"] else None
        facts["death_timeline_complete"] = complete
        facts["first_death_ms"] = min(deaths) if complete and deaths else None
        reached10 = duration is not None and duration >= 600 and (complete or (last or 0) >= 600_000)
        facts["early_deaths"] = sum(t < 600_000 for t in deaths) if reached10 else None
        if complete and duration and duration * 1000 > 14 * 60_000:
            facts["mid_deaths"] = sum(14 * 60_000 <= t < 25 * 60_000 for t in deaths)
            facts["mid_minutes"] = (min(duration * 1000, 25 * 60_000) - 14 * 60_000) / 60_000
        team_gold = {row["t"]: row["diff"] for row in timeline["team_gold"]}
        sign = 1 if own["team_id"] == 100 else -1
        ten = [t for t in team_gold if t is not None and t <= 600_000 and 600_000 - t <= 75_000]
        if ten and duration and duration >= 600:
            facts["team_gold_diff_at_10"] = sign * team_gold[max(ten)]
    return facts


def summarize_view(view, tracked_keys=frozenset()):
    match, participants = view["match"], view["participants"]
    own = next((player for player in participants if player["is_self"]), None)
    opponent_id = view["laning"]["opponent"]["participant_id"]
    opponent = next((player for player in participants if player["participant_id"] == opponent_id), None)
    compact = lambda player: {key: player[key] for key in ("player_key", "riot_id", "champion_id", "champion_name",
                                                            "role", "participant_id")}
    partner = None
    if own and own["role"] in ("BOTTOM", "UTILITY"):
        wanted = "UTILITY" if own["role"] == "BOTTOM" else "BOTTOM"
        allies = [player for player in participants if player["team_id"] == own["team_id"] and player["role"] == wanted]
        partner = compact(allies[0]) if len(allies) == 1 else None
    summary = {**match, "won": own["won"] if own else None, "lane_partner": partner,
               "opponent": {**compact(opponent), "certain": view["laning"]["opponent"]["certain"]} if opponent else None,
               "teammates": [compact(player) for player in participants if own and not player["is_self"]
                             and player["team_id"] == own["team_id"]],
               "enemies": [compact(player) for player in participants if own and player["team_id"] != own["team_id"]],
               "facts": _facts(view), "contribution": match_rows(view)}
    if own:
        for key in ("participant_id", "team_id", "side", "champion_id", "champion_name", "role", "kills", "deaths",
                    "assists", "kda", "cs", "lane_cs", "jungle_cs", "cs_min", "level", "gold", "damage_to_champions",
                    "damage_taken", "damage_share", "gold_share", "kill_participation", "vision_score", "items",
                    "trinket", "spells", "time_dead_s", "largest_multikill", "profile_icon", "wards_placed",
                    "control_wards", "healing_teammates", "shielding_teammates"):
            summary[key] = own[key]
        summary["keystone"] = own["runes"]["keystone"]
        summary["primary_style"] = own["runes"]["primary_style"]
        summary["sub_style"] = own["runes"]["sub_style"]
    return summary


class DerivedCache:
    """Thread-safe facade over the derived cache. Builds stale rows lazily from a read-only archive."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.db = connect_cache(self.path)
        self.salt = salt(self.db)
        self.lock = threading.RLock()
        self.state = {"building": False, "built": 0, "pending": 0, "updated_at": None}
        self._fingerprint = None

    def close(self):
        self.db.close()

    def tracked_keys(self, archive):
        if not archive.db.execute("SELECT 1 FROM sqlite_master WHERE name='team_members'").fetchone():
            return {}
        return {player_key(self.salt, row[0]): row[1] for row in archive.db.execute(
            "SELECT member_puuid, member_id FROM team_members")}

    def refresh(self, archive, *, limit=None):
        """Bring summaries in line with the archive. Returns the owner key, or None with no resolved account."""
        with self.lock:
            account, expected = owner_fingerprints(archive)
            if account is None:
                return None
            owner = player_key(self.salt, account["puuid"])
            signature = (owner, len(expected), hash(frozenset(expected.values())))
            if signature == self._fingerprint:
                return owner
            cached = {row[0]: row[1] for row in self.db.execute(
                "SELECT match_id, fingerprint FROM match_summary WHERE owner=?", (owner,))}
            stale = [match_id for match_id, fingerprint in expected.items() if cached.get(match_id) != fingerprint]
            removed = set(cached) - set(expected)
            self.state.update(building=True, pending=len(stale))
            tracked = self.tracked_keys(archive)
            try:
                for index, match_id in enumerate(stale[:limit] if limit else stale):
                    view = match_detail(archive, match_id, salt=self.salt, tracked=tracked)
                    if view is None:
                        continue
                    self._store(owner, match_id, expected[match_id], view, archive)
                    self.state.update(built=self.state["built"] + 1, pending=len(stale) - index - 1)
                with self.db:
                    for match_id in removed:
                        self.db.execute("DELETE FROM match_summary WHERE owner=? AND match_id=?", (owner, match_id))
                        self.db.execute("DELETE FROM player_rows WHERE owner=? AND match_id=?", (owner, match_id))
            finally:
                self.state.update(building=False, updated_at=time.time())
            if not limit or len(stale) <= limit:
                self._fingerprint = signature
            return owner

    def _store(self, owner, match_id, fingerprint, view, archive):
        summary = summarize_view(view)
        account_rows = []
        detail_players = {}
        own = next((player for player in view["participants"] if player["is_self"]), None)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO match_summary VALUES (?,?,?,?,?)",
                            (owner, match_id, fingerprint, summary["started_ms"], json.dumps(summary)))
            self.db.execute("DELETE FROM player_rows WHERE owner=? AND match_id=?", (owner, match_id))
            for player in view["participants"]:
                if player["is_self"] or not player["player_key"] or own is None:
                    continue
                self.db.execute(
                    "INSERT OR REPLACE INTO player_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (owner, player["player_key"], match_id, player["participant_id"], player["riot_id"],
                     player["champion_id"], player["champion_name"], player["role"],
                     int(player["team_id"] == own["team_id"]), None if player["won"] is None else int(player["won"]),
                     player["kills"], player["deaths"], player["assists"], player["cs"], summary["started_ms"],
                     summary["queue_id"]))
                detail_players[player["participant_id"]] = player["player_key"]
            for pid, puuid in archive.db.execute("SELECT participant_id, puuid FROM participants WHERE match_id=?",
                                                 (match_id,)):
                key = detail_players.get(pid)
                if key and puuid:
                    account_rows.append((key, puuid))
            self.db.executemany("INSERT OR IGNORE INTO player_accounts VALUES (?,?)", account_rows)

    def summaries(self, owner):
        return [json.loads(row[0]) for row in self.db.execute(
            "SELECT body FROM match_summary WHERE owner=? ORDER BY started_ms DESC, match_id DESC", (owner,))]

    def summary(self, owner, match_id):
        row = self.db.execute("SELECT body FROM match_summary WHERE owner=? AND match_id=?", (owner, match_id)).fetchone()
        return json.loads(row[0]) if row else None

    def appearances(self, owner):
        """Same-team appearance counts per archived player, used to flag recurring teammates."""
        return {row[0]: row[1] for row in self.db.execute(
            "SELECT player_key, count(*) FROM player_rows WHERE owner=? AND same_team=1 GROUP BY player_key", (owner,))}

    def player_rows(self, owner, key):
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM player_rows WHERE owner=? AND player_key=? ORDER BY started_ms DESC", (owner, key))]

    def puuid(self, key):
        row = self.db.execute("SELECT puuid FROM player_accounts WHERE player_key=?", (key,)).fetchone()
        return row[0] if row else None

    def search_players(self, owner, text, limit=8):
        pattern = "%" + text.replace("%", "").replace("_", "") + "%"
        return [dict(row) for row in self.db.execute(
            "SELECT player_key, riot_id, count(*) AS games, sum(same_team) AS with_games, max(started_ms) AS last_ms "
            "FROM player_rows WHERE owner=? AND riot_id LIKE ? GROUP BY player_key ORDER BY games DESC LIMIT ?",
            (owner, pattern, limit))]
