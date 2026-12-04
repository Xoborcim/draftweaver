"""Verified, atomic storage of synchronized Riot responses in the existing central archive.

Uses exactly the archive's own structures and rules (``archive_import``): raw responses are content-addressed and
kept byte-identical (gzip with ``mtime=0``, SHA-256 of the uncompressed bytes), ``archive_resources`` names the one
canonical version per match and kind, and normalized rows are always re-derived from that canonical version by
``rederive_canonical`` inside the same transaction. So:

* a payload is parsed and checked (match identity, participant consistency, membership of every tracked account that
  discovered the match) **before** anything is written; an invalid payload writes nothing;
* the first verified version becomes canonical; an identical refetch changes nothing but ``checked_at``;
* a different, newer verified version becomes canonical, the previous raw version is kept, and the match's
  normalized rows, Duo Lab index entries and the affected owners' cache generations change in one commit
  (never a mix of versions);
* a 404 never erases a stored or invalid verdict (Match-V5 may simply not have the match yet).
"""

from __future__ import annotations

import gzip
import hashlib
import time

from sqlalchemy import and_, func, select, update

from riftlab.models import detail_from, timeline_from
from riftlab.server.archive_import import _generation_in, rederive_canonical
from riftlab.server.db import schema, utcnow
from riftlab.server.sync.riot_api import IntegrityFailure

KINDS = ("detail", "timeline")


def archive_owner(database, connection, account):
    """Make sure the tracked account exists in ``archive_accounts`` (owner identity for analytics)."""
    a = schema.accounts
    row = connection.execute(select(a.c.riot_id, a.c.platform).where(a.c.puuid == account["puuid"],
                                                                      a.c.region == account["region"])).first()
    if row is None:
        database.insert_ignore(connection, a, [{"puuid": account["puuid"], "region": account["region"],
                                                "riot_id": account["riot_id"], "platform": account["platform"],
                                                "resolved_at": time.time()}])
    return account["puuid"], account["region"]


def known_ids(connection, owner, match_ids):
    d = schema.discoveries
    if not match_ids:
        return set()
    return set(connection.execute(select(d.c.match_id).where(d.c.puuid == owner[0], d.c.region == owner[1],
                                                              d.c.match_id.in_(list(match_ids)))).scalars())


def discover(database, connection, owner, match_ids):
    """Associate ``match_ids`` with ``owner`` (new ones only) and create pending resource rows for unknown matches.
    Returns the newly associated IDs. Already stored matches (for example fetched for a friend) are not refetched;
    the owner's cache generation is bumped so the new association shows up in analytics."""
    new = [match_id for match_id in match_ids if match_id not in known_ids(connection, owner, match_ids)]
    if not new:
        return []
    d = schema.discoveries
    top = connection.execute(select(func.max(d.c.ordinal)).where(d.c.puuid == owner[0], d.c.region == owner[1])).scalar()
    base = (top or 0) + 1
    database.insert_ignore(connection, d, [{"ordinal": base + index, "puuid": owner[0], "region": owner[1],
                                            "match_id": match_id} for index, match_id in enumerate(reversed(new))])
    database.insert_ignore(connection, schema.resources, [{"match_id": match_id, "kind": kind, "status": "pending"}
                                                          for match_id in new for kind in KINDS])
    _generation_in(database, connection, owner)
    return new


def outstanding(connection, owner, *, limit=100):
    """The owner's discovered matches whose detail is still pending (newest discovery first)."""
    d, r = schema.discoveries, schema.resources
    return list(connection.execute(
        select(d.c.match_id).select_from(d.join(r, and_(r.c.match_id == d.c.match_id, r.c.kind == "detail")))
        .where(d.c.puuid == owner[0], d.c.region == owner[1], r.c.status == "pending")
        .order_by(d.c.ordinal.desc()).limit(limit)).scalars())


def resource(connection, match_id, kind):
    r = schema.resources
    return connection.execute(select(r.c.status, r.c.sha256).where(r.c.match_id == match_id, r.c.kind == kind)).first()


def needs_fetch(connection, match_id, kind):
    row = resource(connection, match_id, kind)
    return row is None or row.status != "stored"


def owners_of(connection, match_id):
    d = schema.discoveries
    return {tuple(row) for row in connection.execute(select(d.c.puuid, d.c.region).where(d.c.match_id == match_id))}


def verify(raw, match_id, kind, owners):
    """Parse and check a payload; raise ``IntegrityFailure`` before anything is stored."""
    try:
        if kind == "detail":
            parsed = detail_from(raw, match_id)
            puuids = [player.puuid for player in parsed.info.participants]
            if any(puuids.count(puuid) != 1 for puuid, _ in owners):
                raise ValueError("a tracked account is missing from the match or appears twice")
            return parsed
        parsed = timeline_from(raw, match_id)
        if any(puuid not in parsed[0].metadata.participants for puuid, _ in owners):
            raise ValueError("a tracked account is missing from the timeline")
        return parsed
    except ValueError as error:  # pydantic ValidationError is a ValueError
        raise IntegrityFailure(f"{kind}: payload failed verification ({type(error).__name__}).") from None


def store(database, match_id, kind, raw, *, owner):
    """Store one verified response for ``owner``'s match. Returns ``(outcome, affected_owners)`` with outcome
    ``stored`` (first version), ``unchanged`` (identical bytes) or ``replaced`` (newer version is now canonical)."""
    digest = hashlib.sha256(raw).hexdigest()
    with database.transaction() as connection:
        owners = owners_of(connection, match_id) | {owner}
        verify(raw, match_id, kind, owners)
        checked = time.time()
        database.insert_ignore(connection, schema.raw_responses, [{
            "match_id": match_id, "kind": kind, "sha256": digest, "body_gzip": gzip.compress(raw, mtime=0),
            "fetched_at": checked, "import_batch_id": None}])
        current = resource(connection, match_id, kind)
        r = schema.resources
        if current is not None and current.status == "stored" and current.sha256 == digest:
            connection.execute(update(r).where(r.c.match_id == match_id, r.c.kind == kind).values(checked_at=checked))
            outcome, affected = "unchanged", set()
        else:
            values = {"status": "stored", "sha256": digest, "checked_at": checked, "reason": None}
            if current is None:
                database.insert_ignore(connection, r, [{"match_id": match_id, "kind": kind, **values}])
            else:
                connection.execute(update(r).where(r.c.match_id == match_id, r.c.kind == kind).values(**values))
            outcome = "replaced" if current is not None and current.status == "stored" else "stored"
            affected = rederive_canonical(database, connection, {(match_id, kind)})
        _clear_retry(connection, match_id, kind)
    return outcome, affected


def mark_missing(database, match_id, kind, reason="http_404"):
    """Riot has no such resource right now. Never downgrades stored or invalid evidence."""
    r = schema.resources
    with database.transaction() as connection:
        connection.execute(update(r).where(r.c.match_id == match_id, r.c.kind == kind,
                                           r.c.status.not_in(("stored", "invalid")))
                           .values(status="unavailable", sha256=None, reason=reason, checked_at=time.time()))


def schedule_retry(database, match_id, kind, account_id, reason, *, delays):
    """Remember a resource Riot has not served yet. Returns the attempt number and next time, or None when the
    bounded retry schedule is exhausted (the resource stays ``unavailable``; an administrator can retry later)."""
    from datetime import timedelta
    t = schema.sync_resource_retries
    now = utcnow()
    with database.transaction() as connection:
        row = connection.execute(select(t.c.attempts).where(t.c.match_id == match_id, t.c.kind == kind)).first()
        attempts = (row.attempts if row else 0) + 1
        if attempts > len(delays):
            connection.execute(update(t).where(t.c.match_id == match_id, t.c.kind == kind)
                               .values(attempts=attempts, last_reason="exhausted", next_at=now + timedelta(days=3650)))
            return None
        next_at = now + timedelta(seconds=delays[attempts - 1])
        if row is None:
            database.insert_ignore(connection, t, [{"match_id": match_id, "kind": kind, "account_id": account_id,
                                                    "attempts": attempts, "next_at": next_at, "first_seen_at": now,
                                                    "last_reason": reason}])
        else:
            connection.execute(update(t).where(t.c.match_id == match_id, t.c.kind == kind)
                               .values(attempts=attempts, next_at=next_at, last_reason=reason))
    return attempts, next_at


def _clear_retry(connection, match_id, kind):
    t = schema.sync_resource_retries
    connection.execute(t.delete().where(t.c.match_id == match_id, t.c.kind == kind))


def coverage(connection, owner):
    """Real counts for the Data Sync screen (never estimates)."""
    d, r, m = schema.discoveries, schema.resources, schema.matches
    totals = {kind: {"stored": 0, "pending": 0, "unavailable": 0, "invalid": 0} for kind in KINDS}
    for kind, status, count in connection.execute(
            select(r.c.kind, r.c.status, func.count()).select_from(d.join(r, r.c.match_id == d.c.match_id))
            .where(d.c.puuid == owner[0], d.c.region == owner[1]).group_by(r.c.kind, r.c.status)):
        totals[kind][status] = count
    oldest, newest = connection.execute(
        select(func.min(m.c.started_ms), func.max(m.c.started_ms)).select_from(d.join(m, m.c.match_id == d.c.match_id))
        .where(d.c.puuid == owner[0], d.c.region == owner[1])).first()
    discovered = connection.execute(select(func.count()).select_from(d).where(
        d.c.puuid == owner[0], d.c.region == owner[1])).scalar()
    return {"discovered": discovered, "details": totals["detail"], "timelines": totals["timeline"],
            "oldest_started_ms": oldest, "newest_started_ms": newest}
