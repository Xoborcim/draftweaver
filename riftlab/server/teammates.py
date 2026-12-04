"""Server-side Duo Lab teammate index: regenerated from verified raw match details, never imported from a cache.

Reproduces ``riftlab.duo_store.discover_teammates`` and ``refresh_groups`` exactly, using explicit SQLAlchemy Core:

* Candidate matches: the owner's discovered matches with a stored detail, on maps 10/11/12, where the owner's team is
  100 or 200.
* A teammate is a player on the owner's team with a well-formed, visible PUUID that is not the owner's. Shared match
  appearances never imply premade status; confirmation comes only from explicit preferences.
* Aliases are the visible Riot IDs observed in those matches with first and last seen times.
* Recurring flex groups (queue 440) are rebuilt from appearances, excluding hidden and excluded partners.

Matches that already have appearances for the owner are skipped (incremental). Work is committed in bounded chunks,
so an interrupted run resumes where it stopped.
"""

from __future__ import annotations

from collections import defaultdict
import gzip
import json
from uuid import uuid4

from sqlalchemy import and_, case, delete, exists, func, select

from riftlab.duo_store import flex_groups
from riftlab.identity import PUUID, intentionally_hidden, visible_riot_id
from riftlab.server.db import schema as s


def _candidates(connection, owner, *, pending_only=True):
    d, m, p, r = s.discoveries, s.matches, s.participants, s.resources
    joins = (d.join(m, m.c.match_id == d.c.match_id)
             .join(p, and_(p.c.match_id == m.c.match_id, p.c.puuid == d.c.puuid))
             .join(r, and_(r.c.match_id == m.c.match_id, r.c.kind == "detail", r.c.status == "stored")))
    done = exists().where(s.teammate_appearances.c.match_id == m.c.match_id,
                          s.teammate_appearances.c.partner_id == s.teammate_accounts.c.partner_id,
                          s.teammate_accounts.c.owner_puuid == owner[0], s.teammate_accounts.c.region == owner[1])
    query = (select(m.c.match_id, m.c.started_ms, p.c.team_id).select_from(joins)
             .where(d.c.puuid == owner[0], d.c.region == owner[1], m.c.map_id.in_((10, 11, 12)),
                    p.c.team_id.in_((100, 200)), *((~done,) if pending_only else ()))
             .order_by(m.c.match_id))
    return connection.execute(query).mappings().all()


def _detail(connection, match_id):
    r, a = s.resources, s.raw_responses
    body = connection.execute(
        select(a.c.body_gzip).select_from(r.join(a, and_(a.c.match_id == r.c.match_id, a.c.kind == r.c.kind,
                                                         a.c.sha256 == r.c.sha256)))
        .where(r.c.match_id == match_id, r.c.kind == "detail", r.c.status == "stored")).scalar_one()
    return json.loads(gzip.decompress(bytes(body)))


def _earliest(left, right):
    return case((and_(left.is_not(None), right.is_not(None)), case((left <= right, left), else_=right)),
                else_=func.coalesce(left, right))


def _latest(left, right):
    return case((and_(left.is_not(None), right.is_not(None)), case((left >= right, left), else_=right)),
                else_=func.coalesce(left, right))


def eligible(owner, match, player):
    """The single teammate rule (identical to ``duo_store.remember_teammate``): same team as the owner, a well-formed
    visible PUUID that is not the owner's. Returns the teammate PUUID or ``None``."""
    puuid = player.get("puuid")
    if (player.get("teamId") != match["team_id"] or not isinstance(puuid, str) or puuid == owner[0]
            or not PUUID.fullmatch(puuid) or intentionally_hidden(player)):
        return None
    return puuid


def derive(owner, matches, detail_for):
    """Pure derivation over a match cohort. ``matches`` are candidate rows (match_id, started_ms, team_id);
    ``detail_for(match_id)`` returns the parsed detail. Returns appearances ``{(teammate_puuid, match_id,
    participant_id)}`` and aliases ``{(teammate_puuid, riot_id): (first_seen_ms, last_seen_ms)}``, keyed by PUUID so
    results from different databases (with different partner IDs) compare directly."""
    appearances, aliases = set(), {}
    for match in matches:
        for player in detail_for(match["match_id"])["info"]["participants"]:
            puuid = eligible(owner, match, player)
            if puuid is None:
                continue
            appearances.add((puuid, match["match_id"], player["participantId"]))
            alias = visible_riot_id(player)
            if alias is not None:
                started = match["started_ms"]
                first, last = aliases.get((puuid, alias), (started, started))
                aliases[(puuid, alias)] = (_min(first, started), _max(last, started))
    return appearances, aliases


def _min(left, right):
    return right if left is None else left if right is None else min(left, right)


def _max(left, right):
    return right if left is None else left if right is None else max(left, right)


def server_detail(connection):
    return lambda match_id: _detail(connection, match_id)


def server_candidates(connection, owner):
    """Every candidate match of ``owner`` on the server (not only unindexed ones)."""
    return _candidates(connection, owner, pending_only=False)


def _remember(database, connection, owner, match, player):
    puuid = eligible(owner, match, player)
    if puuid is None:
        return 0
    t = s.teammate_accounts
    database.insert_ignore(connection, t, [{"partner_id": f"partner-{uuid4().hex}", "owner_puuid": owner[0],
                                            "region": owner[1], "teammate_puuid": puuid}])
    partner = connection.execute(select(t.c.partner_id).where(t.c.owner_puuid == owner[0], t.c.region == owner[1],
                                                              t.c.teammate_puuid == puuid)).scalar_one()
    added = database.insert_ignore(connection, s.teammate_appearances, [
        {"partner_id": partner, "match_id": match["match_id"], "participant_id": player["participantId"]}])
    alias = visible_riot_id(player)
    if alias is not None:
        al = s.teammate_aliases
        statement = database._insert(al).values(partner_id=partner, riot_id=alias, first_seen_ms=match["started_ms"],
                                                last_seen_ms=match["started_ms"])
        connection.execute(statement.on_conflict_do_update(
            index_elements=["partner_id", "riot_id"],
            set_={"first_seen_ms": _earliest(al.c.first_seen_ms, statement.excluded.first_seen_ms),
                  "last_seen_ms": _latest(al.c.last_seen_ms, statement.excluded.last_seen_ms)}))
    return added


def refresh_groups(database, connection, owner):
    ap, t, m, pref = s.teammate_appearances, s.teammate_accounts, s.matches, s.teammate_preferences
    rows = connection.execute(
        select(ap.c.match_id, ap.c.partner_id, m.c.started_ms)
        .select_from(ap.join(t, t.c.partner_id == ap.c.partner_id).join(m, m.c.match_id == ap.c.match_id)
                     .outerjoin(pref, pref.c.partner_id == t.c.partner_id))
        .where(t.c.owner_puuid == owner[0], t.c.region == owner[1], m.c.queue_id == 440,
               func.coalesce(pref.c.hidden, 0) == 0, func.coalesce(pref.c.excluded, 0) == 0)).all()
    by_match, dates = defaultdict(set), {}
    for match_id, partner_id, started in rows:
        by_match[match_id].add(partner_id)
        dates[match_id] = started
    rg = s.recurring_groups
    connection.execute(delete(rg).where(rg.c.owner_puuid == owner[0], rg.c.region == owner[1]))
    groups = [{"owner_puuid": owner[0], "region": owner[1], "member_ids": json.dumps(group["member_ids"]),
               "games": group["games"], "last_seen_ms": group["last_seen_ms"]} for group in flex_groups(by_match, dates)]
    if groups:
        connection.execute(rg.insert(), groups)
    return len(groups)


def regenerate(database, owner, *, chunk=50, cancel=lambda: False):
    """Index new matches for ``owner`` = (puuid, region). Returns counts; safe to rerun and to interrupt."""
    with database.read() as connection:
        pending = _candidates(connection, owner)
    indexed = appearances = 0
    for start in range(0, len(pending), chunk):
        if cancel():
            break
        with database.transaction() as connection:
            for match in pending[start:start + chunk]:
                for player in _detail(connection, match["match_id"])["info"]["participants"]:
                    appearances += _remember(database, connection, owner, match, player)
                indexed += 1
    with database.transaction() as connection:
        groups = refresh_groups(database, connection, owner)
    return {"matches_indexed": indexed, "matches_pending": len(pending) - indexed, "appearances_added": appearances,
            "recurring_groups": groups}
