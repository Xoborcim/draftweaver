from collections import defaultdict
from itertools import combinations
import json
import time
from uuid import uuid4

from riftlab.exports import label, raw_payload
from riftlab.identity import PUUID, intentionally_hidden, visible_riot_id
from riftlab.report import LANES


PREFERENCES = ("confirmed", "friend", "favorite", "hidden", "excluded", "communication", "teamwork", "enjoyment", "notes")


def owner_key(archive):
    account = archive.account()
    if account is None:
        raise ValueError("Resolve your Riot account before using Duo Lab.")
    return account["puuid"], account["region"]


def candidate_matches(db, owner):
    return db.execute(
        "SELECT m.match_id,m.started_ms,p.team_id FROM discoveries d JOIN matches m USING(match_id) "
        "JOIN participants p ON p.match_id=m.match_id AND p.puuid=d.puuid "
        "JOIN resources r ON r.match_id=m.match_id AND r.kind='detail' AND r.status='stored' "
        "WHERE d.puuid=? AND d.region=? AND m.map_id IN (10,11,12) AND p.team_id IN (100,200) "
        "ORDER BY m.match_id", owner,
    )


def remember_teammate(db, owner, match, player):
    puuid = player.get("puuid")
    if (player.get("teamId") != match["team_id"] or not isinstance(puuid, str) or puuid == owner[0]
            or not PUUID.fullmatch(puuid) or intentionally_hidden(player)):
        return
    db.execute("INSERT OR IGNORE INTO teammate_accounts VALUES (?,?,?,?)",
               (f"partner-{uuid4().hex}", *owner, puuid))
    partner = db.execute(
        "SELECT partner_id FROM teammate_accounts WHERE owner_puuid=? AND region=? AND teammate_puuid=?",
        (*owner, puuid),
    ).fetchone()[0]
    db.execute("INSERT OR IGNORE INTO teammate_appearances VALUES (?,?,?)",
               (partner, match["match_id"], player["participantId"]))
    alias = visible_riot_id(player)
    if alias is not None:
        db.execute(
            "INSERT INTO teammate_aliases VALUES (?,?,?,?) ON CONFLICT(partner_id,riot_id) DO UPDATE SET "
            "first_seen_ms=coalesce(min(first_seen_ms,excluded.first_seen_ms),first_seen_ms,excluded.first_seen_ms), "
            "last_seen_ms=coalesce(max(last_seen_ms,excluded.last_seen_ms),last_seen_ms,excluded.last_seen_ms)",
            (partner, alias, match["started_ms"], match["started_ms"]),
        )


def discover_teammates(archive):
    db, owner = archive.db, owner_key(archive)
    with db:
        for match in candidate_matches(db, owner):
            if db.execute(
                "SELECT 1 FROM teammate_appearances a JOIN teammate_accounts t USING(partner_id) "
                "WHERE a.match_id=? AND t.owner_puuid=? AND t.region=? LIMIT 1", (match["match_id"], *owner),
            ).fetchone():
                continue
            payload = raw_payload(db, match["match_id"], "detail")
            for player in payload["info"]["participants"]:
                remember_teammate(db, owner, match, player)
        refresh_groups(db, owner)
    accounts = list(visible_partners(db, owner).values())
    return {"teammates": len(accounts), "recurring_teammates": sum(row["appearances"] >= 2 for row in accounts),
            "confirmed_partners": sum(row["confirmed"] for row in accounts),
            "favorite_partners": sum(row["favorite"] for row in accounts)}


def change_preferences(archive, partner, settings):
    db, owner = archive.db, owner_key(archive)
    if not db.execute("SELECT 1 FROM teammate_accounts WHERE owner_puuid=? AND region=? AND partner_id=?",
                      (*owner, partner)).fetchone():
        raise ValueError("Unknown partner ID for this account.")
    with db:
        db.execute("INSERT OR IGNORE INTO teammate_preferences(partner_id) VALUES (?)", (partner,))
        for key in PREFERENCES:
            if key in settings:
                db.execute(f"UPDATE teammate_preferences SET {key}=? WHERE partner_id=?", (settings[key], partner))
        if "hidden" in settings or "excluded" in settings:
            refresh_groups(db, owner)


def visible_partners(db, owner):
    query = """
        SELECT t.partner_id, count(a.match_id) AS appearances, max(m.started_ms) AS last_seen_ms,
               coalesce(p.confirmed,0) AS confirmed, coalesce(p.friend,0) AS friend, coalesce(p.favorite,0) AS favorite,
               p.communication,p.teamwork,p.enjoyment,
               (SELECT alias.riot_id FROM teammate_aliases alias WHERE alias.partner_id=t.partner_id
                ORDER BY alias.last_seen_ms DESC, alias.riot_id LIMIT 1) AS riot_id
        FROM teammate_accounts t JOIN teammate_appearances a USING(partner_id) JOIN matches m USING(match_id)
        LEFT JOIN teammate_preferences p USING(partner_id)
        WHERE t.owner_puuid=? AND t.region=? AND coalesce(p.hidden,0)=0 AND coalesce(p.excluded,0)=0
        GROUP BY t.partner_id
    """
    return {row["partner_id"]: dict(row) for row in db.execute(query, owner)}


def flex_groups(appearances, match_dates):
    counts = defaultdict(list)
    for match_id, partners in appearances.items():
        for size in range(2, len(partners) + 1):
            for group in combinations(sorted(partners), size):
                counts[group].append(match_id)
    groups = []
    for group, matches in counts.items():
        if len(matches) >= 2:
            dates = [match_dates[match_id] for match_id in matches if match_dates[match_id] is not None]
            groups.append({"member_ids": list(group), "games": len(matches), "last_seen_ms": max(dates, default=None)})
    return sorted(groups, key=lambda group: (-group["games"], group["member_ids"]))


def refresh_groups(db, owner):
    by_match = defaultdict(set)
    dates = {}
    for row in db.execute(
        "SELECT a.match_id,a.partner_id,m.started_ms FROM teammate_appearances a JOIN teammate_accounts t USING(partner_id) "
        "JOIN matches m USING(match_id) LEFT JOIN teammate_preferences p USING(partner_id) "
        "WHERE t.owner_puuid=? AND t.region=? AND m.queue_id=440 AND coalesce(p.hidden,0)=0 AND coalesce(p.excluded,0)=0",
        owner,
    ):
        by_match[row["match_id"]].add(row["partner_id"])
        dates[row["match_id"]] = row["started_ms"]
    db.execute("DELETE FROM recurring_groups WHERE owner_puuid=? AND region=?", owner)
    db.executemany("INSERT INTO recurring_groups VALUES (?,?,?,?,?)", (
        (*owner, json.dumps(group["member_ids"]), group["games"], group["last_seen_ms"])
        for group in flex_groups(by_match, dates)
    ))


def appearances(db, owner, match_ids):
    by_partner = defaultdict(dict)
    for row in db.execute(
        "SELECT a.partner_id,a.match_id,p.participant_id,p.team_position,p.champion_name "
        "FROM teammate_appearances a JOIN teammate_accounts t USING(partner_id) "
        "JOIN participants p ON p.match_id=a.match_id AND p.participant_id=a.participant_id "
        "LEFT JOIN teammate_preferences f ON f.partner_id=t.partner_id "
        "WHERE t.owner_puuid=? AND t.region=? AND coalesce(f.hidden,0)=0 AND coalesce(f.excluded,0)=0", owner,
    ):
        if row["match_id"] in match_ids:
            by_partner[row["partner_id"]][row["match_id"]] = {
                "partner_participant_id": row["participant_id"], "partner_champion": label(row["champion_name"]),
                "partner_role": row["team_position"] if row["team_position"] in LANES else None,
            }
    return by_partner


def matches_with_partner(db, owner, partner):
    # Consult the normalized roster so a match archived after discovery cannot enter the controls.
    return {row[0] for row in db.execute(
        "SELECT p.match_id FROM teammate_accounts t JOIN participants p ON p.puuid=t.teammate_puuid "
        "WHERE t.owner_puuid=? AND t.region=? AND t.partner_id=?",
        (*owner, partner),
    )}


def save_snapshot(archive, result):
    db, owner = archive.db, owner_key(archive)
    snapshot = uuid4().hex
    with db:
        db.execute("INSERT INTO duo_rating_snapshots VALUES (?,?,?,?,?,?)",
                   (snapshot, *owner, time.time(), result["model_version"], json.dumps(result["settings"])))
        for partner in result["partners"]:
            token = partner["partner_id"]
            db.executemany("INSERT INTO duo_metrics VALUES (?,?,?,?,?)", (
                (snapshot, token, partner["queue_id"], name, json.dumps(partner[name]))
                for name in ("results", "impact", "coordination", "consistency", "components", "rating")
            ))
            for table, key, columns in (
                ("champion_pair_metrics", "champion_pairs", ("personal_champion", "partner_champion")),
                ("role_pair_metrics", "role_pairs", ("personal_role", "partner_role")),
            ):
                pairing_fields = (*columns, "pairing_type") if key == "champion_pairs" else columns
                placeholders = ",".join("?" for _ in range(len(pairing_fields) + 4))
                db.executemany(f"INSERT INTO {table} VALUES ({placeholders})", (
                    (snapshot, token, row["queue_id"], *(row[column] for column in pairing_fields), json.dumps(row))
                    for row in partner[key]
                ))
    return snapshot
