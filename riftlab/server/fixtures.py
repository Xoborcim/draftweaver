"""Synthetic archive generator for staging and tests. No real players, matches or Riot responses.

Every identity is fabricated (PUUIDs are 78 repeated characters, Riot IDs end in ``#TEST``, match IDs use the
``ST1_`` platform prefix that Riot never issues), and nothing contacts the network. The payloads follow the shape the
archive's Match-V5 parsers accept, so the full import and validation path can be exercised end to end.
"""

from __future__ import annotations

from contextlib import closing
import gzip
import json
from pathlib import Path
import random

from riftlab.archive import Archive
from riftlab.config import Settings
from riftlab.db import connect, migrate
from riftlab.models import Account

OWNER_RIOT_ID = "Staging Owner#TEST"
OWNER_PUUID = "S" * 78
START_MS = 1_790_000_000_000
ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
# Recurring synthetic friends (``social=True``): fabricated PUUIDs and Riot IDs, never real players.
FRIENDS = tuple((f"Synthetic Friend{index}", ("F" + str(index)) * 39) for index in range(1, 7))
# Riot's real champion IDs: the client resolves portraits and splash art by ``championId`` (the champion identity), so a
# made-up ID shows another champion's art next to this name.
CHAMPION_IDS = {"Jhin": 202, "Ashe": 22, "Lulu": 117, "Ahri": 103, "Garen": 86, "Leona": 89, "Vi": 254, "Caitlyn": 51,
                "Orianna": 61, "Darius": 122, "Nami": 267, "Kaisa": 145, "LeeSin": 64, "Thresh": 412, "Ezreal": 81,
                "Sylas": 517, "Sett": 875, "Lux": 99, "Graves": 104, "Morgana": 25}
CHAMPIONS = tuple(CHAMPION_IDS)


def settings_for(path: Path):
    return Settings(riot_id=OWNER_RIOT_ID, database=path)


def _detail(match_id, number, rng, owner_role, queue, social=False):
    players = []
    picks = rng.sample(CHAMPIONS, 10)
    owner_won = rng.random() < 0.55
    duration = rng.randint(1350, 2300)
    for index in range(10):
        team = 100 if index < 5 else 200
        role = ROLES[index % 5]
        is_owner = index == ROLES.index(owner_role)
        puuid = OWNER_PUUID if is_owner else f"{number:06d}{index:02d}".ljust(78, "x")
        name = "Staging Owner" if is_owner else f"Synthetic{index}"
        if social and team == 100 and not is_owner and rng.random() < 0.55:
            name, puuid = FRIENDS[(number + index) % len(FRIENDS)]
        won = owner_won if team == 100 else not owner_won
        players.append({
            "participantId": index + 1, "puuid": puuid, "teamId": team, "teamPosition": role, "individualPosition": role,
            "championName": picks[index], "championId": CHAMPION_IDS[picks[index]], "win": won,
            "kills": rng.randint(0, 12), "deaths": rng.randint(0, 9), "assists": rng.randint(0, 15),
            "totalMinionsKilled": rng.randint(20, 260) if role != "UTILITY" else rng.randint(5, 40),
            "neutralMinionsKilled": rng.randint(0, 20), "goldEarned": rng.randint(6000, 16000),
            "totalDamageDealtToChampions": rng.randint(4000, 40000),
            "riotIdGameName": name, "riotIdTagline": "TEST", "visionScore": rng.randint(5, 70),
            "totalDamageTaken": rng.randint(8000, 40000), "damageDealtToObjectives": rng.randint(500, 15000),
            "totalTimeSpentDead": rng.randint(0, 200),
        })
    info = {"queueId": queue, "mapId": 11, "gameMode": "CLASSIC", "gameVersion": "16.23.800.1000",
            "gameDuration": duration, "gameStartTimestamp": START_MS + number * 3_600_000,
            "gameCreation": START_MS + number * 3_600_000 - 60_000, "participants": players,
            "teams": _teams(number, players, picks)}
    return {"metadata": {"matchId": match_id, "participants": [p["puuid"] for p in players]}, "info": info}


def _teams(number, players, picks):
    """Riot's ``info.teams`` block (win, bans, objectives). Derived from the match number without drawing from the
    shared random generator, so every other synthetic value stays exactly as before."""
    teams = []
    for team_id in (100, 200):
        won = next(p["win"] for p in players if p["teamId"] == team_id)
        seed = number * 7 + team_id
        kills = sum(p["kills"] for p in players if p["teamId"] == team_id)
        bans = [{"championId": CHAMPION_IDS[c], "pickTurn": i + 1}
                for i, c in enumerate(c for c in CHAMPIONS if c not in picks) if i < 5]
        teams.append({"teamId": team_id, "win": won, "bans": bans if team_id == 100 else bans[::-1], "objectives": {
            "champion": {"first": team_id == 100, "kills": kills},
            "tower": {"first": won, "kills": (7 + seed % 4) if won else seed % 5},
            "dragon": {"first": won, "kills": (2 + seed % 3) if won else seed % 3},
            "baron": {"first": won and seed % 2 == 0, "kills": 1 if won and seed % 2 == 0 else 0},
            "riftHerald": {"first": not won, "kills": 1 if not won else 0},
            "horde": {"first": won, "kills": 3 + seed % 4 if won else 6 - (3 + seed % 4)},
            "inhibitor": {"first": won, "kills": 1 + seed % 2 if won else 0}}})
    return teams


def _timeline(detail, rng):
    players = detail["info"]["participants"]
    frames = []
    for minute in range(0, detail["info"]["gameDuration"] // 60 + 1):
        frames.append({"timestamp": minute * 60_000, "events": [], "participantFrames": {
            str(p["participantId"]): {"participantId": p["participantId"], "minionsKilled": minute * 6,
                                      "jungleMinionsKilled": 0, "xp": minute * 300, "totalGold": 500 + minute * 340,
                                      "level": min(18, 1 + minute // 2),
                                      "position": {"x": rng.randint(500, 14000), "y": rng.randint(500, 14000)}}
            for p in players}})
    victim = next(p for p in players if p["puuid"] == OWNER_PUUID)["participantId"]
    for count in range(min(3, len(frames) - 2)):
        frames[2 + count * 4 if 2 + count * 4 < len(frames) else -1]["events"].append({
            "type": "CHAMPION_KILL", "timestamp": (2 + count * 4) * 60_000 - 5_000, "victimId": victim,
            "killerId": 6 if victim <= 5 else 1, "assistingParticipantIds": [],
            "position": {"x": rng.randint(1000, 13000), "y": rng.randint(1000, 13000)}})
    # A few objectives, deterministic (no rng draws, so every other synthetic value stays the same).
    winner = 100 if next(p for p in players if p["participantId"] == 1)["win"] else 200
    loser = 300 - winner
    first_of = {100: 1, 200: 6}
    for minute, event in ((6, {"type": "ELITE_MONSTER_KILL", "monsterType": "DRAGON", "monsterSubType": "FIRE_DRAGON",
                               "killerTeamId": winner, "killerId": first_of[winner] + 1, "assistingParticipantIds": [first_of[winner]]}),
                          (11, {"type": "BUILDING_KILL", "buildingType": "TOWER_BUILDING", "towerType": "OUTER_TURRET",
                                "laneType": "MID_LANE", "teamId": loser, "killerId": first_of[winner] + 2, "assistingParticipantIds": []}),
                          (14, {"type": "ELITE_MONSTER_KILL", "monsterType": "HORDE", "killerTeamId": loser,
                                "killerId": first_of[loser] + 1, "assistingParticipantIds": []})):
        if minute < len(frames):
            frames[minute]["events"].append({**event, "timestamp": minute * 60_000 - 20_000,
                                             "position": {"x": 7400, "y": 7400}})
    return {"metadata": detail["metadata"], "info": {"frameInterval": 60_000, "frames": frames}}


def generate(*, matches=24, seed=7, social=False, rng=None):
    """Yield ``(number, match_id, detail, timeline_or_None)`` exactly as ``build`` stores them, so the synthetic Riot
    service (``riftlab.server.sync.mock_riot``) serves the same bytes for matches a staging archive already holds."""
    rng = rng or random.Random(seed)
    for number in range(1, matches + 1):
        match_id = f"ST1_{number:010d}"
        detail = _detail(match_id, number, rng, "BOTTOM" if number % 3 else "UTILITY", 420 if number % 4 else 440,
                         social=social)
        timeline = _timeline(detail, rng) if number % 6 else None  # some matches deliberately have no timeline
        yield number, match_id, detail, timeline


def build(path: Path, *, matches=24, seed=7, social=False, first=1):
    """Create a synthetic SQLite archive at ``path`` (which must not exist). Returns a summary.

    ``first`` keeps only matches ``first..matches``. Every match is still generated in order, so a match has the same
    raw bytes in every snapshot built with the same seed: snapshots model older, newer and overlapping desktop
    archives of the same account.

    ``social=True`` adds recurring synthetic friends, Duo Lab teammate tables and preferences (including a private
    free-text note that must never leave the desktop), Team Lab members with role settings, official rank
    observations and synchronization cursors, so every migrated table has rows."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"{path} already exists; fixtures never overwrite files.")
    rng = random.Random(seed)
    migrate(path)
    settings = settings_for(path)
    with closing(connect(path)) as db:
        archive = Archive(db, settings)
        archive.remember_account(Account(puuid=OWNER_PUUID, gameName="Staging Owner", tagLine="TEST"))
        for number, match_id, detail, timeline in generate(matches=matches, rng=rng, social=social):
            if number < first:
                continue
            archive.enqueue(OWNER_PUUID, [match_id])
            archive.save(OWNER_PUUID, match_id, "detail", json.dumps(detail).encode())
            if timeline is not None:
                archive.save(OWNER_PUUID, match_id, "timeline", json.dumps(timeline).encode())
        if social:
            _social(db, archive, settings)
        tables = ("matches", "participants", "raw_responses", "timeline_frames", "timeline_deaths")
        if social:
            tables += ("teammate_accounts", "teammate_appearances", "teammate_aliases", "teammate_preferences",
                       "recurring_groups", "team_members", "official_rank_observations", "scans", "scan_pages")
        counts = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in tables}
        validation = archive.validate()
    return {"path": str(path), "owner": OWNER_RIOT_ID, "counts": counts, "valid": validation["valid"]}


def _social(db, archive, settings):
    from riftlab.duo_store import change_preferences, discover_teammates
    from riftlab.team import set_roles
    discover_teammates(archive)
    partners = dict(db.execute("SELECT t.teammate_puuid, t.partner_id FROM teammate_accounts t"))
    first, second, third = (partners[puuid] for _, puuid in FRIENDS[:3])
    change_preferences(archive, first, {"confirmed": 1, "friend": 1, "favorite": 1, "communication": 5,
                                        "notes": "PRIVATE-DESKTOP-NOTE must stay local"})
    change_preferences(archive, second, {"confirmed": 1, "teamwork": 4})
    change_preferences(archive, third, {"hidden": 1})
    owner_region = settings.region
    with db:
        for index, (name, puuid) in enumerate(FRIENDS[:2]):
            friend = Archive(db, settings.model_copy(update={"riot_id": f"{name}#TEST"}))
            friend.remember_account(Account(puuid=puuid, gameName=name, tagLine="TEST"))
            member = f"friend-synthetic{index}"
            db.execute("INSERT INTO team_members(member_id,owner_puuid,owner_region,member_puuid,member_region) "
                       "VALUES (?,?,?,?,?)", (member, OWNER_PUUID, owner_region, puuid, owner_region))
            stored = [row[0] for row in db.execute(
                "SELECT p.match_id FROM participants p JOIN resources r USING(match_id) "
                "WHERE p.puuid=? AND r.kind='detail' AND r.status='stored' ORDER BY p.match_id", (puuid,))]
            friend._enqueue(puuid, stored)
            db.executemany("INSERT INTO official_rank_observations VALUES (?,?,?,?,?)",
                           [(member, 420, "GOLD", "II", START_MS + 86_400_000),
                            (member, 420, "GOLD", "I", START_MS + 9 * 86_400_000),
                            (member, 440, "SILVER", "I", START_MS + 2 * 86_400_000)])
        db.execute("INSERT INTO scans(puuid,region,scope,offset,state) VALUES (?,?,'all',24,'exhausted')",
                   (OWNER_PUUID, owner_region))
        db.execute("INSERT INTO scan_pages VALUES (?,?,'all',?)", (OWNER_PUUID, owner_region, "0" * 64))
    set_roles(archive, "self", ["BOTTOM"], ["JUNGLE"], ["UTILITY"])
    set_roles(archive, "friend-synthetic0", ["UTILITY"], [], ["MIDDLE"])


def friend_view(source: Path, path: Path, friend_index=0):
    """A second desktop archive owned by synthetic friend ``friend_index``, holding the **same raw responses** as
    ``source`` for every match the friend played in, with the friend's own discoveries and Duo Lab index. Models two
    friends importing overlapping archives: shared matches must stay one canonical record on the server."""
    from riftlab.duo_store import discover_teammates
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"{path} already exists; fixtures never overwrite files.")
    name, puuid = FRIENDS[friend_index]
    migrate(path)
    settings = Settings(riot_id=f"{name}#TEST", database=path)
    with closing(connect(source, read_only=True)) as src:
        matches = [row[0] for row in src.execute(
            "SELECT DISTINCT p.match_id FROM participants p JOIN resources r USING(match_id) "
            "WHERE p.puuid=? AND r.kind='detail' AND r.status='stored' ORDER BY p.match_id", (puuid,))]
        raw = {}
        for match_id in matches:
            for kind, body in src.execute(
                    "SELECT a.kind, a.body_gzip FROM resources r JOIN raw_responses a ON a.match_id=r.match_id "
                    "AND a.kind=r.kind AND a.sha256=r.sha256 WHERE r.match_id=? AND r.status='stored'", (match_id,)):
                raw[(match_id, kind)] = gzip.decompress(body)
    with closing(connect(path)) as db:
        archive = Archive(db, settings)
        archive.remember_account(Account(puuid=puuid, gameName=name, tagLine="TEST"))
        for match_id in matches:
            archive.enqueue(puuid, [match_id])
            for kind in ("detail", "timeline"):
                if (match_id, kind) in raw:
                    archive.save(puuid, match_id, kind, raw[(match_id, kind)])
        discover_teammates(archive)
        validation = archive.validate()
    return {"path": str(path), "owner": settings.riot_id, "matches": len(matches), "valid": validation["valid"]}
