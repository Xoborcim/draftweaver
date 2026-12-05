from collections import defaultdict
from itertools import combinations, permutations
import json
from statistics import mean
import time
from uuid import uuid4

from riftlab.analytics import Filters, attach_timeline, basic, champ_summary, metric, per_minute, read_games
from riftlab.archive import Archive, utc_date
from riftlab.duo_statistics import beta_quantile, control_matches, matched_values
from riftlab.duo_store import flex_groups, owner_key
from riftlab.exports import raw_payload
from riftlab.identity import intentionally_hidden
from riftlab.report import eligible
from riftlab.identity import spreadsheet_text
from riftlab.role_profiles import MIN_GAMES as ROLE_PROFILE_MIN_GAMES


ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
ROLE_MIN_GAMES = ROLE_PROFILE_MIN_GAMES  # a role with fewer games is shown as limited evidence
WEIGHTS = {"role_performance": 35, "champion_proficiency": 25, "observed_teammate_compatibility": 20,
           "consistency": 10, "role_preference": 10}


def members(archive, *, private=False):
    owner = owner_key(archive)
    account = archive.account()
    result = {"self": {"member_id": "self", "riot_id": account["riot_id"], "region": owner[1],
                       "platform": account["platform"], "role_locks": [], "excluded_roles": [],
                       "preferred_roles": ["BOTTOM", "UTILITY"],
                       "official_ranks": []}}
    if private:
        result["self"]["puuid"] = owner[0]
    if not archive.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='team_members'").fetchone():
        return result
    prefs = archive.db.execute("SELECT role_locks,excluded_roles,preferred_roles FROM team_owner_preferences "
                               "WHERE owner_puuid=? AND owner_region=?", owner).fetchone()
    if prefs:
        result["self"].update({key: json.loads(prefs[key]) for key in prefs.keys()})
    for row in archive.db.execute(
        "SELECT t.*,a.riot_id,a.platform FROM team_members t JOIN accounts a "
        "ON a.puuid=t.member_puuid AND a.region=t.member_region WHERE owner_puuid=? AND owner_region=?", owner,
    ):
        token = row["member_id"]
        entries = archive.db.execute(
            "SELECT queue_id,tier,division,observed_at_ms FROM official_rank_observations "
            "WHERE member_id=? ORDER BY observed_at_ms DESC", (token,),
        )
        queue_ranks = {}
        for rank in entries:
            queue_ranks.setdefault(rank["queue_id"], dict(rank))
        record = {"member_id": token, "riot_id": row["riot_id"], "region": row["member_region"],
                  "platform": row["platform"], "role_locks": json.loads(row["role_locks"]),
                  "excluded_roles": json.loads(row["excluded_roles"]), "preferred_roles": json.loads(row["preferred_roles"]),
                  "official_ranks": list(queue_ranks.values())}
        if private:
            record["puuid"] = row["member_puuid"]
        result[token] = record
    return result


def register(archive, friend_archive, account):
    owner = owner_key(archive)
    if f"{account.gameName}#{account.tagLine}".casefold() != friend_archive.settings.riot_id.casefold():
        raise ValueError("Riot returned an account that does not match the requested Riot ID.")
    if account.puuid == owner[0]:
        raise ValueError("This is the owner account. It is already tracked.")
    friend_archive.remember_account(account)
    with archive.db:
        archive.db.execute(
            "INSERT OR IGNORE INTO team_members(member_id,owner_puuid,owner_region,member_puuid,member_region) "
            "VALUES (?,?,?,?,?)", ("friend-" + uuid4().hex, *owner, account.puuid, friend_archive.settings.region),
        )
        already_stored = [row[0] for row in archive.db.execute(
            "SELECT p.match_id FROM participants p JOIN resources r USING(match_id) "
            "WHERE p.puuid=? AND r.kind='detail' AND r.status='stored'", (account.puuid,),
        )]
        friend_archive._enqueue(account.puuid, already_stored)
    return next(member for member in members(archive).values() if member["riot_id"].casefold()
                == friend_archive.settings.riot_id.casefold())


def set_roles(archive, member_id, locks, excluded, preferred=()):
    if not set((*locks, *excluded, *preferred)) <= set(ROLES) or set((*locks,*preferred)) & set(excluded):
        raise ValueError("Locked and excluded roles must be valid and disjoint.")
    serialized = tuple(json.dumps(values) for values in (locks, excluded, preferred))
    with archive.db:
        if member_id == "self":
            archive.db.execute("INSERT INTO team_owner_preferences VALUES (?,?,?,?,?) ON CONFLICT(owner_puuid,owner_region) "
                               "DO UPDATE SET role_locks=excluded.role_locks,excluded_roles=excluded.excluded_roles,"
                               "preferred_roles=excluded.preferred_roles", (*owner_key(archive), *serialized))
            return
        cursor = archive.db.execute(
            "UPDATE team_members SET role_locks=?,excluded_roles=?,preferred_roles=? "
            "WHERE owner_puuid=? AND owner_region=? AND member_id=?",
            (*serialized, *owner_key(archive), member_id),
        )
        if not cursor.rowcount:
            raise ValueError("Unknown tracked friend.")


def member_archive(archive, member):
    return Archive(archive.db, archive.settings.model_copy(update={
        "riot_id": member["riot_id"], "region": member["region"], "platform": member["platform"],
    }))


def refresh_ranks(archive, member_id, riot):
    member = members(archive, private=True).get(member_id)
    if member is None or member_id == "self":
        raise ValueError("Select a registered friend.")
    entries = riot.rank_entries(member["platform"], member["puuid"])
    queues = {"RANKED_SOLO_5x5": 420, "RANKED_FLEX_SR": 440}
    tiers = {"IRON","BRONZE","SILVER","GOLD","PLATINUM","EMERALD","DIAMOND","MASTER","GRANDMASTER","CHALLENGER"}
    stamp = int(time.time()*1000)
    observations = [(member_id, queues[row["queueType"]], row["tier"], row["rank"], stamp) for row in entries
                    if isinstance(row.get("queueType"), str) and row["queueType"] in queues
                    and isinstance(row.get("tier"), str) and row["tier"] in tiers
                    and row.get("rank") in ("I","II","III","IV")]
    with archive.db:
        archive.db.executemany("INSERT OR IGNORE INTO official_rank_observations VALUES (?,?,?,?,?)", observations)
    return members(archive)[member_id]["official_ranks"]


def write_team_export(archive, path, *, queue=440, days=None, anonymize=False):
    from riftlab.exports import write_csv

    path = path.resolve()
    path.mkdir(parents=True, exist_ok=True)
    rows = []
    for member in members(archive).values():
        identity = member["member_id"] if anonymize else spreadsheet_text(member["riot_id"])
        result = profile(archive, member["member_id"], queue=queue, days=days)
        for role in result["role_columns"]:
            rows.append({"account": identity, "role": role["role"], "queue_id": queue, "days": days,
                         "games": role["games"], "raw_win_rate": role["win_rate"]["value"],
                         "adjusted_win_rate": (role["adjusted_win_rate"] or {}).get("value"),
                         "details": json.dumps({key: role[key] for key in ("checkpoints", "role_metric", "consistency")}),
                         "official_ranks": json.dumps(member["official_ranks"])})
    columns = ("account","role","queue_id","days","games","raw_win_rate","adjusted_win_rate","details","official_ranks")
    write_csv(path / "team_roles.csv", rows, columns)
    groups = group_analysis(archive, queue, days, anonymize=anonymize)
    write_csv(path / "team_groups.csv", ({**row,"members":json.dumps(row["members"], ensure_ascii=False)}
              for row in groups), ("members","games","last_seen_ms"))
    return {"directory": str(path), "files": ["team_roles.csv","team_groups.csv"]}


def observations(archive, member, cohort, days=None, queue=None, filter_mode="all"):
    cutoff = int(time.time()*1000) - days*86_400_000 if days is not None else None
    filters = Filters(queue=queue, since_ms=cutoff)
    games = []
    for game in read_games(member_archive(archive, member)):
        if not eligible(game) or not filters.accepts(game) or game["role"] not in ROLES:
            continue
        payload = raw_payload(archive.db, game["match_id"], "detail")
        player = next(item for item in payload["info"]["participants"] if item["participantId"] == game["participant_id"])
        if intentionally_hidden(player):
            continue
        allies = [other for other in payload["info"]["participants"]
                  if other.get("teamId") == game["team_id"] and other.get("teamId") in (100, 200)]
        present = {other.get("puuid") for other in allies if not intentionally_hidden(other)}
        hidden = {other.get("puuid") for other in allies if intentionally_hidden(other)}
        count = sum(person["puuid"] in present for person in cohort)
        presence = ("unknown" if any(person["puuid"] in hidden for person in cohort)
                    else "with" if cohort and count == len(cohort) else "without" if not count else "partial")
        if filter_mode == "all" or filter_mode == presence:
            role_metrics = {key: per_minute(player.get(field), game["duration_seconds"])
                            for key, field in (("vision_per_minute", "visionScore"),
                                               ("objective_damage_per_minute", "damageDealtToObjectives"),
                                               ("champion_damage_per_minute", "totalDamageDealtToChampions"))
                            if type(player.get(field)) in (int, float)}
            games.append({**attach_timeline(archive.db, game), **role_metrics, "presence": presence})
    return games


def adjusted(games, baseline):
    wins = [game["won"] for game in games if game["won"] is not None]
    if not wins:
        return None
    controls = [game["won"] for game in baseline if game["won"] is not None]
    prior = (sum(controls) + .5) / (len(controls) + 1) if controls else .5
    a, b = sum(wins) + 10*prior, len(wins) - sum(wins) + 10*(1-prior)
    return {"value": a/(a+b), "low": beta_quantile(.025, a, b), "high": beta_quantile(.975, a, b),
            "n": len(wins), "prior_n": len(controls)}


def role_profile(games, role, *, include_champions=True):
    selected = [game for game in games if game["role"] == role]
    row = {**basic(selected), "role": role, "adjusted_win_rate": adjusted(
        selected, [game for game in games if game["role"] != role]
    )}
    row["checkpoints"] = [
        {"minute": minute, **{field: metric(cp[field] for game in selected for cp in game["checkpoints"]
                                          if cp["checkpoint_minute"] == minute)
                              for field in ("cs_difference", "gold_difference", "xp_difference")}}
        for minute in (10, 15)
    ]
    per10 = [game["deaths"]*600/game["duration_seconds"] for game in selected
             if game["deaths"] is not None and game["duration_seconds"]]
    from statistics import stdev
    row["consistency"] = {"deaths_per_10m_sd": stdev(per10) if len(per10) >= 3 else None, "n": len(per10)}
    specific = {
        "UTILITY": "vision_per_minute", "JUNGLE": "objective_damage_per_minute",
        "TOP": "champion_damage_per_minute", "MIDDLE": "champion_damage_per_minute", "BOTTOM": "champion_damage_per_minute",
    }[role]
    row["role_metric"] = {"name": specific, **metric(game.get(specific) for game in selected)}
    if include_champions:
        row["champions"] = champ_summary(selected)
    return row


def compare(games):
    result = []
    for role in ROLES:
        with_group = [game for game in games if game["role"] == role and game["presence"] == "with"]
        without_group = [game for game in games if game["role"] == role and game["presence"] == "without"]
        controls = control_matches(with_group, without_group)
        contrasts = {}
        for name, accessor in (
            ("win_rate", lambda game: game["won"]), ("deaths", lambda game: game["deaths"]),
            ("early_deaths", lambda game: game["early_deaths"]),
            ("damage_per_minute", lambda game: game["damage_to_champions"]*60/game["duration_seconds"]
             if game["damage_to_champions"] is not None and game["duration_seconds"] else None),
            *((f"{field}_at_{minute}", lambda game, minute=minute, field=field:
               next((row[field] for row in game["checkpoints"] if row["checkpoint_minute"] == minute), None))
              for minute in (10, 15) for field in ("gold_difference", "cs_difference", "xp_difference")),
        ):
            pairs, distinct, tiers = matched_values(with_group, controls, accessor)
            contrasts[name] = {"difference": metric(left-right for left, right in pairs),
                               "without_n": len(distinct), "tiers": tiers}
        result.append({"role": role, "with_games": len(with_group), "without_games": len(without_group),
                       "partial_excluded": sum(game["role"] == role and game["presence"] == "partial" for game in games),
                       "unknown_excluded": sum(game["role"] == role and game["presence"] == "unknown" for game in games),
                       "contrasts": contrasts})
    return result


def profile(archive, member_id, *, with_ids=("self",), queue=420, days=None, mode="all"):
    if queue not in (420, 440):
        raise ValueError("Choose Solo/Duo (420) or Flex (440).")
    catalog = members(archive, private=True)
    if member_id not in catalog or any(token not in catalog for token in with_ids):
        raise ValueError("Unknown tracked friend.")
    member = catalog[member_id]
    cohort = [catalog[token] for token in set(with_ids) if token != member_id]
    games = observations(archive, member, cohort, days, queue)
    selected = [game for game in games if mode == "all" or game["presence"] == mode]
    return {"friend": {key: value for key, value in member.items() if key != "puuid"}, "queue": queue, "days": days,
            "role_columns": [role_profile(selected, role) for role in ROLES],
            "comparisons": compare(games) if cohort else []}


def shared_pair(left, right, roles, minimum):
    l = {game["match_id"]: game for game in left if game["role"] == roles[0] and game["won"] is not None}
    r = {game["match_id"]: game for game in right if game["role"] == roles[1]}
    ids = [match_id for match_id in l.keys() & r.keys()
           if l[match_id]["team_id"] == r[match_id]["team_id"] and l[match_id]["team_id"] in (100, 200)]
    pairs = defaultdict(list)
    for match_id in ids:
        pairs[l[match_id]["champion_name"], r[match_id]["champion_name"]].append(l[match_id]["won"])
    estimate = adjusted([l[match_id] for match_id in ids], []) if len(ids) >= minimum else None
    combinations = [{"champions": [first, second], "games": len(outcomes),
                     "raw_win_rate": mean(outcomes), "adjusted_win_rate": adjusted(
                         [{"won": won} for won in outcomes], [{"won": l[key]["won"]} for key in ids
                                                              if (l[key]["champion_name"], r[key]["champion_name"])
                                                              != (first, second)])}
                    for (first, second), outcomes in pairs.items() if first and second]
    return {"n": len(ids), "estimate": estimate, "pairs": sorted(combinations, key=lambda item: -item["games"])}


def group_analysis(archive, queue=440, days=None, *, anonymize=False):
    catalog = members(archive, private=True)
    by_puuid = {person["puuid"]: token for token, person in catalog.items()}
    cutoff = time.time()*1000 - days*86_400_000 if days else 0
    combined = defaultdict(set)
    dates = {}
    # Archive IDs are shared. Query each ranked match once regardless of who downloaded it.
    for row in archive.db.execute(
        "SELECT m.match_id,m.started_ms FROM matches m JOIN resources r USING(match_id) WHERE m.queue_id=? "
        "AND r.kind='detail' AND r.status='stored' AND (m.started_ms>=? OR ?=0)", (queue,cutoff,cutoff),
    ):
        detail = raw_payload(archive.db, row["match_id"], "detail")
        implicit = defaultdict(set)
        for player in detail["info"]["participants"]:
            if player.get("puuid") in by_puuid and player.get("teamId") in (100,200) and not intentionally_hidden(player):
                implicit[player["teamId"]].add(by_puuid[player["puuid"]])
        for side, side_members in implicit.items():
            if len(side_members) > 1:
                key = (row["match_id"], side)
                combined[key].update(side_members)
                dates[key] = row["started_ms"]
    result = []
    for group in flex_groups(combined, dates):
        names = group.pop("member_ids")
        result.append({"members": [token if anonymize else catalog[token]["riot_id"] for token in names], **group})
    return result


def pair_profile(archive, left, right, *, queue=440, days=None):
    catalog = members(archive, private=True)
    if left == right or left not in catalog or right not in catalog:
        raise ValueError("Choose two different tracked friends.")
    players = [observations(archive, catalog[token], [], days, queue) for token in (left,right)]
    pairings = []
    for first, second in (("BOTTOM","UTILITY"), ("UTILITY","BOTTOM"), ("MIDDLE","JUNGLE"), ("JUNGLE","MIDDLE")):
        pairings.append({"roles": [first,second], **shared_pair(*players, (first,second), 3)})
    return {"players": [catalog[left]["riot_id"], catalog[right]["riot_id"]], "pairings": pairings}


def explore(archive, member_ids, *, queue=440, days=None, weights=None):
    from math import isfinite
    weights = WEIGHTS if weights is None else weights
    if (not isinstance(weights, dict) or set(weights) != set(WEIGHTS)
            or any(type(value) not in (float, int) or not isfinite(value) or value < 0 for value in weights.values())
            or not isfinite(sum(weights.values())) or sum(weights.values()) <= 0):
        raise ValueError("Provide all five finite nonnegative weights with a positive sum.")
    catalog = members(archive, private=True)
    if not 5 <= len(member_ids) <= 9 or len(set(member_ids)) != len(member_ids) or "self" not in member_ids             or not set(member_ids) <= catalog.keys():
        raise ValueError("Select five to nine different tracked accounts, including yourself.")
    games = {token: observations(archive, catalog[token], [], days, queue) for token in member_ids}
    profiles = {token: {role: role_profile(data, role) for role in ROLES} for token, data in games.items()}
    candidates = []
    tested = 0
    eligible_assignments = 0
    # With more than five people, every five-person lineup that includes the requester is evaluated; the people left
    # out of a configuration are listed with it, so the choice is explicit rather than implied.
    others = [token for token in member_ids if token != "self"]
    lineups = [("self", *rest) for rest in combinations(others, 4)]
    for lineup, assignment in ((lineup, assignment) for lineup in lineups for assignment in permutations(ROLES)):
        tested += 1
        pairing = dict(zip(lineup, assignment))
        if any(role in catalog[token]["excluded_roles"] or
               catalog[token]["role_locks"] and role not in catalog[token]["role_locks"] for token, role in pairing.items()):
            continue
        eligible_assignments += 1
        chosen = [profiles[token][role] for token, role in pairing.items()]
        if any(row["games"] < 3 or row["adjusted_win_rate"] is None for row in chosen):
            continue
        def fully_observed(values):
            return mean(values) if all(value is not None for value in values) else None
        champion = [max((row["bayesian_win_rate"]["value"]*100 for row in entry["champions"]
                         if row["games"] >= 3 and row["bayesian_win_rate"] is not None), default=None) for entry in chosen]
        consistency = [max(0, 100 - 30 * row["consistency"]["deaths_per_10m_sd"])
                       if row["consistency"]["deaths_per_10m_sd"] is not None else None for row in chosen]
        pairing_details = []
        for first, second in (("BOTTOM", "UTILITY"), ("MIDDLE", "JUNGLE")):
            a = next(token for token, role in pairing.items() if role == first)
            b = next(token for token, role in pairing.items() if role == second)
            pairing_details.append({"roles": [first, second], **shared_pair(games[a], games[b], (first, second), 3)})
        parts = {
            "role_performance": mean(row["adjusted_win_rate"]["value"]*100 for row in chosen),
            "champion_proficiency": fully_observed(champion),
            "observed_teammate_compatibility": fully_observed([
                detail["estimate"]["value"]*100 if detail["estimate"] is not None else None for detail in pairing_details]),
            "consistency": fully_observed(consistency),
            "role_preference": fully_observed([100 if pairing[token] in catalog[token]["preferred_roles"] else
                                               0 if catalog[token]["preferred_roles"] else None for token in lineup]),
        }
        active = [key for key in weights if parts[key] is not None and weights[key] > 0]
        available = sum(weights[key] for key in active)
        if not available:
            continue
        role_weight = weights["role_performance"] if "role_performance" in active else 0
        role_low = mean(row["adjusted_win_rate"]["low"] for row in chosen)*100
        role_high = mean(row["adjusted_win_rate"]["high"] for row in chosen)*100
        slots = [{"riot_id": catalog[token]["riot_id"], "role": role, "games": profiles[token][role]["games"],
                  "win_rate": profiles[token][role]["adjusted_win_rate"],
                  # Role-profile evidence (same thresholds as Analytics > Roles): established roles have at least
                  # MIN_GAMES games; share is how much of this player's observed play the role is.
                  "established": profiles[token][role]["games"] >= ROLE_MIN_GAMES,
                  "role_share": profiles[token][role]["games"] / len(games[token]) if games[token] else None,
                  "deaths": profiles[token][role]["deaths"], "cs_min": profiles[token][role]["cs_min"]}
                 for token, role in pairing.items()]
        weakest = min(slots, key=lambda slot: (slot["games"], slot["role"]))
        candidates.append({"assignment": slots,
                           "least_evidence": {"riot_id": weakest["riot_id"], "role": weakest["role"],
                                              "games": weakest["games"], "established": weakest["established"]},
                           "limited_roles": sum(not slot["established"] for slot in slots),
                           "score": sum(parts[key]*weights[key] for key in active)/available, "components": parts,
                           "coverage": available/sum(weights.values()), "coverage_group": sorted(active),
                           "sensitivity": {"low": role_low*role_weight/available,
                                           "high": (role_high*role_weight + (available-role_weight)*100)/available},
                           "role_pair_evidence": pairing_details,
                           "bench": [catalog[token]["riot_id"] for token in member_ids if token not in lineup]})
    candidates.sort(key=lambda result: (-result["coverage"], result["coverage_group"], -result["score"]))
    best = candidates[0]["coverage_group"] if candidates else None
    return {"pool_size": len(member_ids), "lineups_tested": len(lineups),
            "assignments_tested": tested, "allowed_by_role_preferences": eligible_assignments,
            "supported_assignments": len(candidates), "generated_at": utc_date(int(time.time()*1000)),
            "displayed_coverage_group": best, "configurations": [row for row in candidates
                                                               if row["coverage_group"] == best][:5]}
