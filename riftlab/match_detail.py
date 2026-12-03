"""Match detail derivation from archived Match-V5 detail and timeline payloads.

Everything here is computed from stored raw responses. Missing fields stay ``None``. Item histories, skill orders
and positions are only reported when the timeline recorded them, and nothing is interpolated or inferred.
"""

from __future__ import annotations

from collections import defaultdict
import hashlib

from riftlab.exports import integer, label, raw_payload
from riftlab.identity import intentionally_hidden, visible_riot_id
from riftlab.ranked_metrics import CHECKPOINTS, PHASES, phase_at
from riftlab.report import LANES, eligible


SLOTS = {1: "Q", 2: "W", 3: "E", 4: "R"}
TEAMS = {100: "blue", 200: "red"}
TRACKED_EVENTS = {
    "CHAMPION_KILL", "CHAMPION_SPECIAL_KILL", "ELITE_MONSTER_KILL", "BUILDING_KILL", "TURRET_PLATE_DESTROYED",
    "DRAGON_SOUL_GIVEN", "ITEM_PURCHASED", "ITEM_SOLD", "ITEM_DESTROYED", "ITEM_UNDO", "LEVEL_UP", "SKILL_LEVEL_UP",
    "WARD_PLACED", "WARD_KILL", "GAME_END", "CHAMPION_TRANSFORM",
}
OBJECTIVES = ("champion", "tower", "inhibitor", "dragon", "baron", "riftHerald", "horde", "atakhan")
EARLY_MS = 14 * 60_000
PLATFORMS = {"NA1": "americas", "BR1": "americas", "LA1": "americas", "LA2": "americas", "EUW1": "europe",
             "EUN1": "europe", "TR1": "europe", "RU": "europe", "ME1": "europe", "KR": "asia", "JP1": "asia",
             "OC1": "sea", "SG2": "sea", "TW2": "sea", "VN2": "sea", "PH2": "sea", "TH2": "sea"}

# Approximate Summoner's Rift region classification. World units, origin bottom-left (blue fountain).
# Bases are the corner triangles inside the inhibitor turrets, lanes are strips along the map edges and the
# mid diagonal, and the river is a band around the anti-diagonal. Points within 450 units of a boundary are
# labeled uncertain. See docs/phase2_5.md.
RIFT_SPAN = 14_800
BOUNDARY_MARGIN = 450


def player_key(salt: str, puuid: str | None):
    if not isinstance(puuid, str) or not puuid:
        return None
    return "pl-" + hashlib.sha256((salt + ":" + puuid).encode()).hexdigest()[:24]


def number(value):
    return value if type(value) in (int, float) else None


def ratio(left, right):
    return left / right if left is not None and right else None


def rift_region(x, y):
    if x is None or y is None:
        return {"region": None, "certain": False}
    candidates = []
    if x + y < 5_400:
        candidates.append(("Blue base", 5_400 - (x + y)))
    if (RIFT_SPAN - x) + (RIFT_SPAN - y) < 5_400:
        candidates.append(("Red base", 5_400 - ((RIFT_SPAN - x) + (RIFT_SPAN - y))))
    if not candidates:
        if x < 2_200 or y > RIFT_SPAN - 2_200:
            candidates.append(("Top lane", min(2_200 - x if x < 2_200 else 99_999,
                                               y - (RIFT_SPAN - 2_200) if y > RIFT_SPAN - 2_200 else 99_999)))
        if y < 2_200 or x > RIFT_SPAN - 2_200:
            candidates.append(("Bottom lane", min(2_200 - y if y < 2_200 else 99_999,
                                                  x - (RIFT_SPAN - 2_200) if x > RIFT_SPAN - 2_200 else 99_999)))
        if abs(x - y) < 1_300:
            candidates.append(("Mid lane", 1_300 - abs(x - y)))
        if abs(x + y - RIFT_SPAN) < 1_100:
            candidates.append(("River", 1_100 - abs(x + y - RIFT_SPAN)))
    if not candidates:
        side = "Blue" if x + y < RIFT_SPAN else "Red"
        upper = y > x
        candidates.append((f"{side} {'top' if upper else 'bottom'}-side jungle",
                           min(abs(x + y - RIFT_SPAN) - 1_100, abs(x - y) - 1_300)))
    region, margin = max(candidates, key=lambda item: item[1])
    certain = len(candidates) == 1 and margin >= BOUNDARY_MARGIN
    return {"region": region, "certain": certain}


def _participant(player, *, own_puuid, salt, team_totals):
    team = player.get("teamId")
    totals = team_totals.get(team, {})
    kills, deaths, assists = (integer(player.get(key)) for key in ("kills", "deaths", "assists"))
    lane_cs, jungle_cs = integer(player.get("totalMinionsKilled")), integer(player.get("neutralMinionsKilled"))
    cs = lane_cs + jungle_cs if None not in (lane_cs, jungle_cs) else None
    duration = player.get("_duration")
    perks = player.get("perks") if isinstance(player.get("perks"), dict) else {}
    styles = perks.get("styles") if isinstance(perks.get("styles"), list) else []
    primary = next((style for style in styles if isinstance(style, dict) and style.get("description") == "primaryStyle"),
                   styles[0] if styles else None)
    secondary = next((style for style in styles if isinstance(style, dict) and style.get("description") == "subStyle"),
                     styles[1] if len(styles) > 1 else None)
    selections = lambda style: [integer(selection.get("perk")) for selection in (style or {}).get("selections") or ()
                                if isinstance(selection, dict)]
    shards = perks.get("statPerks") if isinstance(perks.get("statPerks"), dict) else {}
    hidden = intentionally_hidden(player)
    damage = integer(player.get("totalDamageDealtToChampions"))
    gold = integer(player.get("goldEarned"))
    return {
        "participant_id": integer(player.get("participantId")), "team_id": team, "side": TEAMS.get(team),
        "is_self": player.get("puuid") == own_puuid, "hidden": hidden,
        "player_key": None if hidden else player_key(salt, player.get("puuid")),
        "riot_id": visible_riot_id(player),
        "champion_id": integer(player.get("championId")), "champion_name": label(player.get("championName")),
        "role": label(player.get("teamPosition")) or None,
        "individual_position": label(player.get("individualPosition")) or None,
        "level": integer(player.get("champLevel")), "won": player.get("win") if type(player.get("win")) is bool else None,
        "kills": kills, "deaths": deaths, "assists": assists,
        "kda": ratio((kills or 0) + (assists or 0), max(deaths or 0, 1)) if None not in (kills, deaths, assists) else None,
        "cs": cs, "lane_cs": lane_cs, "jungle_cs": jungle_cs, "cs_min": ratio(cs * 60 if cs is not None else None, duration),
        "gold": gold, "gold_spent": integer(player.get("goldSpent")),
        "damage_to_champions": damage, "damage_taken": integer(player.get("totalDamageTaken")),
        "damage_mitigated": integer(player.get("damageSelfMitigated")),
        "physical_damage": integer(player.get("physicalDamageDealtToChampions")),
        "magic_damage": integer(player.get("magicDamageDealtToChampions")),
        "true_damage": integer(player.get("trueDamageDealtToChampions")),
        "healing_teammates": integer(player.get("totalHealsOnTeammates")),
        "shielding_teammates": integer(player.get("totalDamageShieldedOnTeammates")),
        "total_heal": integer(player.get("totalHeal")),
        "damage_to_buildings": integer(player.get("damageDealtToBuildings")),
        "damage_to_objectives": integer(player.get("damageDealtToObjectives")),
        "vision_score": integer(player.get("visionScore")), "wards_placed": integer(player.get("wardsPlaced")),
        "wards_killed": integer(player.get("wardsKilled")),
        "control_wards": integer(player.get("visionWardsBoughtInGame")),
        "time_dead_s": integer(player.get("totalTimeSpentDead")),
        "time_ccing_s": integer(player.get("timeCCingOthers")),
        "largest_multikill": integer(player.get("largestMultiKill")),
        "first_blood": bool(player.get("firstBloodKill")) if type(player.get("firstBloodKill")) is bool else None,
        "items": [integer(player.get(f"item{slot}")) or 0 for slot in range(6)],
        "trinket": integer(player.get("item6")) or 0,
        "spells": [integer(player.get("summoner1Id")), integer(player.get("summoner2Id"))],
        "runes": {
            "primary_style": integer((primary or {}).get("style")), "sub_style": integer((secondary or {}).get("style")),
            "primary": selections(primary), "secondary": selections(secondary),
            "keystone": (selections(primary) or [None])[0],
            "shards": [integer(shards.get(key)) for key in ("offense", "flex", "defense")],
        },
        "profile_icon": integer(player.get("profileIcon")),
        "kill_participation": ratio((kills or 0) + (assists or 0), totals.get("kills"))
        if None not in (kills, assists) else None,
        "damage_share": ratio(damage, totals.get("damage")),
        "gold_share": ratio(gold, totals.get("gold")),
    }


def roster(detail, own_puuid, salt):
    info = detail["info"]
    duration = number(info.get("gameDuration"))
    if duration and duration > 20_000:  # Pre-11.20 matches reported milliseconds.
        duration = duration / 1000
    players = [player for player in info.get("participants") or () if isinstance(player, dict)]
    totals = defaultdict(lambda: {"kills": 0, "damage": 0, "gold": 0})
    for player in players:
        bucket = totals[player.get("teamId")]
        for key, source in (("kills", "kills"), ("damage", "totalDamageDealtToChampions"), ("gold", "goldEarned")):
            bucket[key] += integer(player.get(source)) or 0
    return [_participant({**player, "_duration": duration}, own_puuid=own_puuid, salt=salt, team_totals=totals)
            for player in players], duration


def team_summaries(detail, participants):
    teams = []
    for team in detail["info"].get("teams") or ():
        if not isinstance(team, dict):
            continue
        team_id = team.get("teamId")
        members = [player for player in participants if player["team_id"] == team_id]
        objectives = team.get("objectives") if isinstance(team.get("objectives"), dict) else {}
        teams.append({
            "team_id": team_id, "side": TEAMS.get(team_id),
            "won": team.get("win") if type(team.get("win")) is bool else None,
            "bans": [integer(ban.get("championId")) for ban in team.get("bans") or () if isinstance(ban, dict)
                     and integer(ban.get("championId")) not in (None, -1)],
            "objectives": {key: {"kills": integer((objectives.get(key) or {}).get("kills")),
                                 "first": (objectives.get(key) or {}).get("first")} for key in OBJECTIVES
                           if key in objectives},
            "kills": sum(player["kills"] or 0 for player in members),
            "gold": sum(player["gold"] or 0 for player in members),
            "damage": sum(player["damage_to_champions"] or 0 for player in members),
        })
    return teams


def lane_opponent(own, participants, map_id):
    """Return the opposing participant in the same assigned position, with an explicit certainty reason."""
    if map_id != 11:
        return {"participant_id": None, "certain": False, "reason": "Lane roles exist only on Summoner's Rift."}
    if own is None or own["role"] not in LANES:
        return {"participant_id": None, "certain": False, "reason": "Your assigned position is unavailable."}
    same = [player for player in participants if player["role"] == own["role"]]
    enemies = [player for player in same if player["team_id"] != own["team_id"]]
    if len(same) == 2 and len(enemies) == 1:
        return {"participant_id": enemies[0]["participant_id"], "certain": True,
                "reason": "Unique opposing assigned position."}
    if len(enemies) == 1:
        return {"participant_id": enemies[0]["participant_id"], "certain": False,
                "reason": "Your team reports more than one player in this position."}
    if not enemies:
        return {"participant_id": None, "certain": False, "reason": "No opponent was assigned this position."}
    return {"participant_id": None, "certain": False, "reason": "Several opponents share this position."}


def _event(event, frame_index, event_index):
    position = event.get("position") if isinstance(event.get("position"), dict) else {}
    result = {
        "frame_index": frame_index, "event_index": event_index, "type": event.get("type"),
        "t": integer(event.get("timestamp")), "x": integer(position.get("x")), "y": integer(position.get("y")),
    }
    for key, source in (("participant_id", "participantId"), ("killer_id", "killerId"), ("victim_id", "victimId"),
                        ("team_id", "teamId"), ("killer_team_id", "killerTeamId"), ("item_id", "itemId"),
                        ("before_id", "beforeId"), ("after_id", "afterId"), ("gold_gain", "goldGain"),
                        ("bounty", "bounty"), ("shutdown_bounty", "shutdownBounty"), ("level", "level"),
                        ("skill_slot", "skillSlot"), ("creator_id", "creatorId"),
                        ("multi_kill_length", "multiKillLength"), ("winning_team", "winningTeam")):
        value = integer(event.get(source))
        if value is not None:
            result[key] = value
    for key, source in (("monster_type", "monsterType"), ("monster_sub_type", "monsterSubType"),
                        ("building_type", "buildingType"), ("tower_type", "towerType"), ("lane_type", "laneType"),
                        ("kill_type", "killType"), ("ward_type", "wardType"), ("level_up_type", "levelUpType"),
                        ("transform_type", "transformType")):
        value = label(event.get(source), r"[A-Z][A-Z0-9_]{0,63}")
        if value is not None:
            result[key] = value
    assists = event.get("assistingParticipantIds")
    if isinstance(assists, list) and all(integer(value) is not None for value in assists):
        result["assists"] = assists
    return result


def timeline_view(timeline, participants):
    if timeline is None:
        return {"available": False, "frames": [], "events": [], "team_gold": [], "frame_interval_ms": None}
    frames, events = [], []
    for frame_index, frame in enumerate(timeline["info"].get("frames") or ()):
        snapshot = {}
        for key, observed in (frame.get("participantFrames") or {}).items():
            if not isinstance(observed, dict):
                continue
            position = observed.get("position") if isinstance(observed.get("position"), dict) else {}
            lane, jungle = integer(observed.get("minionsKilled")), integer(observed.get("jungleMinionsKilled"))
            snapshot[str(integer(observed.get("participantId")) or key)] = {
                "gold": integer(observed.get("totalGold")), "current_gold": integer(observed.get("currentGold")),
                "cs": lane + jungle if None not in (lane, jungle) else None, "xp": integer(observed.get("xp")),
                "level": integer(observed.get("level")), "x": integer(position.get("x")), "y": integer(position.get("y")),
            }
        frames.append({"frame_index": frame_index, "t": integer(frame.get("timestamp")), "participants": snapshot})
        for event_index, event in enumerate(frame.get("events") or ()):
            if isinstance(event, dict) and event.get("type") in TRACKED_EVENTS:
                events.append(_event(event, frame_index, event_index))
    teams = {player["participant_id"]: player["team_id"] for player in participants}
    team_gold = []
    for frame in frames:
        totals = defaultdict(int)
        complete = True
        for pid, team in teams.items():
            gold = frame["participants"].get(str(pid), {}).get("gold")
            if gold is None:
                complete = False
                break
            totals[team] += gold
        if complete and set(totals) == {100, 200}:
            team_gold.append({"t": frame["t"], "blue": totals[100], "red": totals[200], "diff": totals[100] - totals[200]})
    return {"available": True, "frames": frames, "events": events, "team_gold": team_gold,
            "frame_interval_ms": integer(timeline["info"].get("frameInterval"))}


def item_history(events, participant_id):
    """Purchases, sales and destructions with Riot's ITEM_UNDO events applied.

    An undo with ``beforeId`` reverts the latest live purchase of that item. An undo with only ``afterId`` reverts
    the latest live sale. Component destructions recorded at the same timestamp as an undone purchase are undone
    as well, since the client restores those components.
    """
    actions = []
    for event in events:
        if event.get("participant_id") != participant_id:
            continue
        kind = event["type"]
        if kind in ("ITEM_PURCHASED", "ITEM_SOLD", "ITEM_DESTROYED"):
            actions.append({"t": event["t"], "item_id": event.get("item_id"),
                            "action": {"ITEM_PURCHASED": "purchase", "ITEM_SOLD": "sale",
                                       "ITEM_DESTROYED": "destroyed"}[kind], "undone": False})
        elif kind == "ITEM_UNDO":
            before, after = event.get("before_id") or 0, event.get("after_id") or 0
            target_action, target_item = ("purchase", before) if before else ("sale", after)
            target = next((action for action in reversed(actions) if not action["undone"]
                           and action["action"] == target_action and action["item_id"] == target_item), None)
            undo = {"t": event["t"], "item_id": target_item, "action": "undo", "undone": False,
                    "reverts": target_action if target else None, "gold_gain": event.get("gold_gain")}
            if target is not None:
                target["undone"] = True
                if target_action == "purchase":
                    for action in actions:
                        if action["action"] == "destroyed" and action["t"] == target["t"] and not action["undone"]:
                            action["undone"] = True
            actions.append(undo)
    return actions


def purchase_groups(actions, gap_ms=25_000):
    live = [action for action in actions if action["action"] == "purchase" and not action["undone"]]
    groups = []
    for action in live:
        if groups and action["t"] - groups[-1]["end"] <= gap_ms:
            groups[-1]["items"].append(action["item_id"])
            groups[-1]["end"] = action["t"]
        else:
            groups.append({"t": action["t"], "end": action["t"], "items": [action["item_id"]]})
    return groups


def skill_order(events, participant_id):
    return [{"t": event["t"], "slot": SLOTS.get(event.get("skill_slot")), "type": event.get("level_up_type")}
            for event in events if event["type"] == "SKILL_LEVEL_UP" and event.get("participant_id") == participant_id
            and event.get("skill_slot") in SLOTS]


def snapshot_series(frames, participant_id):
    series = []
    for frame in frames:
        observed = frame["participants"].get(str(participant_id))
        if observed:
            series.append({"t": frame["t"], **{key: observed[key] for key in ("gold", "cs", "xp", "level")}})
    return series


def checkpoint_differences(frames, own_ids, opponent_ids, duration_s):
    rows = []
    limit = duration_s * 1000 if duration_s else None
    timestamps = [frame["t"] for frame in frames]
    for minute in CHECKPOINTS:
        target = minute * 60_000
        if limit is not None and target > limit:
            break
        index = max((i for i, stamp in enumerate(timestamps) if stamp is not None and stamp <= target), default=None)
        if index is None or target - timestamps[index] > 75_000:
            continue
        frame = frames[index]

        def total(ids, key):
            values = [frame["participants"].get(str(pid), {}).get(key) for pid in ids]
            return sum(values) if values and None not in values else None

        row = {"minute": minute, "snapshot_t": frame["t"]}
        for key in ("cs", "gold", "xp", "level"):
            own, other = total(own_ids, key), total(opponent_ids, key) if opponent_ids else None
            row[key] = own
            row["opponent_" + key] = other
            row[key + "_diff"] = own - other if None not in (own, other) else None
        rows.append(row)
    return rows


def laning_view(detail_view, timeline):
    participants = detail_view["participants"]
    own = next((player for player in participants if player["is_self"]), None)
    opponent = lane_opponent(own, participants, detail_view["match"]["map_id"])
    result = {"opponent": opponent, "available": timeline["available"] and opponent["participant_id"] is not None}
    if own is None:
        return result
    frames, events = timeline["frames"], timeline["events"]
    pairs = [("solo", [own["participant_id"]], [opponent["participant_id"]] if opponent["participant_id"] else [])]
    if own["role"] in ("BOTTOM", "UTILITY") and detail_view["match"]["map_id"] == 11:
        partner_role = "UTILITY" if own["role"] == "BOTTOM" else "BOTTOM"
        allies = [player for player in participants if player["team_id"] == own["team_id"] and player["role"] == partner_role]
        foes = [player for player in participants if player["team_id"] != own["team_id"]
                and player["role"] in ("BOTTOM", "UTILITY")]
        duo_certain = len(allies) == 1 and len(foes) == 2 and len({player["role"] for player in foes}) == 2
        result["duo"] = {"certain": duo_certain,
                         "ally_ids": [own["participant_id"], *(player["participant_id"] for player in allies[:1])],
                         "opponent_ids": [player["participant_id"] for player in foes] if duo_certain else [],
                         "reason": "Unique bottom-lane positions on both teams." if duo_certain
                         else "Bottom-lane positions are missing or duplicated."}
        if duo_certain:
            pairs.append(("duo", result["duo"]["ally_ids"], result["duo"]["opponent_ids"]))
    duration = detail_view["match"]["duration_s"]
    result["checkpoints"] = {name: checkpoint_differences(frames, own_ids, opp_ids, duration)
                             for name, own_ids, opp_ids in pairs}
    result["series"] = {"self": snapshot_series(frames, own["participant_id"]),
                        "opponent": snapshot_series(frames, opponent["participant_id"]) if opponent["participant_id"] else []}
    early = lambda pid: [{"t": event["t"], "killer_id": event.get("killer_id"), "x": event.get("x"), "y": event.get("y")}
                         for event in events if event["type"] == "CHAMPION_KILL" and event.get("victim_id") == pid
                         and event["t"] is not None and event["t"] < EARLY_MS]
    result["early_deaths"] = {"self": early(own["participant_id"]),
                              "opponent": early(opponent["participant_id"]) if opponent["participant_id"] else None}
    result["purchases"] = {
        "self": purchase_groups(item_history(events, own["participant_id"]))[:6],
        "opponent": purchase_groups(item_history(events, opponent["participant_id"]))[:6]
        if opponent["participant_id"] else [],
    }
    return result


def match_detail(archive, match_id, *, salt, tracked=None):
    """Full detail for one archived match the configured account played. Returns None if unavailable."""
    account = archive.account()
    if account is None:
        return None
    owned = archive.db.execute("SELECT 1 FROM participants WHERE match_id=? AND puuid=?",
                               (match_id, account["puuid"])).fetchone()
    detail = raw_payload(archive.db, match_id, "detail") if owned else None
    if detail is None:
        return None
    timeline = raw_payload(archive.db, match_id, "timeline")
    row = archive.db.execute("SELECT * FROM matches WHERE match_id=?", (match_id,)).fetchone()
    participants, duration = roster(detail, account["puuid"], salt)
    tracked = tracked or {}
    for player in participants:
        player["tracked_member_id"] = tracked.get(player["player_key"]) if player["player_key"] else None
    info = detail["info"]
    match = {
        "match_id": match_id, "queue_id": row["queue_id"], "map_id": row["map_id"], "mode": row["mode"],
        "patch": row["patch"], "game_version": row["game_version"], "started_ms": row["started_ms"],
        "duration_s": row["duration_seconds"] if row["duration_seconds"] is not None else duration,
        "early_surrender": row["early_surrender"], "platform": label(info.get("platformId")) or match_id.split("_")[0],
        "eligible": eligible({"early_surrender": row["early_surrender"], "map_id": row["map_id"],
                              "duration_seconds": row["duration_seconds"]}),
    }
    match["region"] = PLATFORMS.get((match["platform"] or "").upper())
    view = {"match": match, "participants": participants, "teams": team_summaries(detail, participants),
            "self_participant_id": next((player["participant_id"] for player in participants if player["is_self"]), None)}
    tl = timeline_view(timeline, participants)
    view["timeline"] = tl
    own_id = view["self_participant_id"]
    view["build"] = {
        "available": tl["available"],
        "items": {str(player["participant_id"]): item_history(tl["events"], player["participant_id"])
                  for player in participants},
        "skills": {str(player["participant_id"]): skill_order(tl["events"], player["participant_id"])
                   for player in participants},
    }
    view["laning"] = laning_view(view, tl)
    for event in tl["events"]:
        if event["type"] == "CHAMPION_KILL" and match["map_id"] == 11:
            event["region"] = rift_region(event.get("x"), event.get("y"))
    view["deaths"] = [event for event in tl["events"] if event["type"] == "CHAMPION_KILL"
                      and event.get("victim_id") == own_id]
    return view
