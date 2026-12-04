"""Synthetic archive generator for staging and tests. No real players, matches or Riot responses.

Every identity is fabricated (PUUIDs are 78 repeated characters, Riot IDs end in ``#TEST``, match IDs use the
``ST1_`` platform prefix that Riot never issues), and nothing contacts the network. The payloads follow the shape the
archive's Match-V5 parsers accept, so the full import and validation path can be exercised end to end.
"""

from __future__ import annotations

from contextlib import closing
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
CHAMPIONS = ("Jhin", "Ashe", "Lulu", "Ahri", "Garen", "Leona", "Vi", "Caitlyn", "Orianna", "Darius", "Nami", "Kaisa",
             "LeeSin", "Thresh", "Ezreal", "Sylas", "Sett", "Lux", "Graves", "Morgana")


def settings_for(path: Path):
    return Settings(riot_id=OWNER_RIOT_ID, database=path)


def _detail(match_id, number, rng, owner_role, queue):
    players = []
    picks = rng.sample(CHAMPIONS, 10)
    owner_won = rng.random() < 0.55
    duration = rng.randint(1350, 2300)
    for index in range(10):
        team = 100 if index < 5 else 200
        role = ROLES[index % 5]
        is_owner = index == ROLES.index(owner_role)
        puuid = OWNER_PUUID if is_owner else f"{number:06d}{index:02d}".ljust(78, "x")
        won = owner_won if team == 100 else not owner_won
        players.append({
            "participantId": index + 1, "puuid": puuid, "teamId": team, "teamPosition": role, "individualPosition": role,
            "championName": picks[index], "championId": 100 + CHAMPIONS.index(picks[index]), "win": won,
            "kills": rng.randint(0, 12), "deaths": rng.randint(0, 9), "assists": rng.randint(0, 15),
            "totalMinionsKilled": rng.randint(20, 260) if role != "UTILITY" else rng.randint(5, 40),
            "neutralMinionsKilled": rng.randint(0, 20), "goldEarned": rng.randint(6000, 16000),
            "totalDamageDealtToChampions": rng.randint(4000, 40000),
            "riotIdGameName": "Staging Owner" if is_owner else f"Synthetic{index}", "riotIdTagline": "TEST",
        })
    info = {"queueId": queue, "mapId": 11, "gameMode": "CLASSIC", "gameVersion": "16.23.800.1000",
            "gameDuration": duration, "gameStartTimestamp": START_MS + number * 3_600_000,
            "gameCreation": START_MS + number * 3_600_000 - 60_000, "participants": players}
    return {"metadata": {"matchId": match_id, "participants": [p["puuid"] for p in players]}, "info": info}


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
    return {"metadata": detail["metadata"], "info": {"frameInterval": 60_000, "frames": frames}}


def build(path: Path, *, matches=24, seed=7):
    """Create a synthetic SQLite archive at ``path`` (which must not exist). Returns a summary."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"{path} already exists; fixtures never overwrite files.")
    rng = random.Random(seed)
    migrate(path)
    settings = settings_for(path)
    with closing(connect(path)) as db:
        archive = Archive(db, settings)
        archive.remember_account(Account(puuid=OWNER_PUUID, gameName="Staging Owner", tagLine="TEST"))
        for number in range(1, matches + 1):
            match_id = f"ST1_{number:010d}"
            archive.enqueue(OWNER_PUUID, [match_id])
            detail = _detail(match_id, number, rng, "BOTTOM" if number % 3 else "UTILITY", 420 if number % 4 else 440)
            archive.save(OWNER_PUUID, match_id, "detail", json.dumps(detail).encode())
            if number % 6:  # some matches deliberately have no timeline
                archive.save(OWNER_PUUID, match_id, "timeline", json.dumps(_timeline(detail, rng)).encode())
        counts = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                  for table in ("matches", "participants", "raw_responses", "timeline_frames", "timeline_deaths")}
        validation = archive.validate()
    return {"path": str(path), "owner": OWNER_RIOT_ID, "counts": counts, "valid": validation["valid"]}
