"""Append-only security audit events.

Stored: time, event, outcome, actor user id, group id, target kind and public id, a 12-hex-digit HMAC reference of
the client address, and a small details object. Never stored: passwords, tokens or token digests, invitation codes,
authorization headers, request bodies, clear-text addresses or PUUIDs. ``details`` passes through the log sanitizer
and is restricted to short scalar values.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import delete, insert, select

from riftlab.server.db import schema, utcnow
from riftlab.server.logs import SECRET_FIELD, sanitize

RETENTION_DAYS = 180
_ALLOWED_DETAIL = (str, int, float, bool, type(None))


def _clean(details):
    if not details:
        return None
    clean = {}
    for key, value in list(details.items())[:12]:
        if SECRET_FIELD.search(str(key)) or not isinstance(value, _ALLOWED_DETAIL):
            continue
        clean[str(key)[:32]] = sanitize(value)[:80] if isinstance(value, str) else value
    return clean or None


def record(connection, event, outcome="success", *, actor=None, group=None, target_kind=None, target_ref=None,
           client_ref=None, details=None):
    connection.execute(insert(schema.auth_audit_events).values(
        at=utcnow(), event=event, outcome=outcome, actor_user_id=actor, group_id=group, target_kind=target_kind,
        target_ref=target_ref, client_ref=client_ref, details=_clean(details)))


def group_events(connection, group_id, *, limit=50, before=None):
    """Events of one group for its admins: actor and target as public ids, no client references."""
    a, u = schema.auth_audit_events, schema.auth_users
    query = (select(a.c.id, a.c.at, a.c.event, a.c.outcome, u.c.public_id.label("actor"), u.c.username.label("actor_username"),
                    a.c.target_kind, a.c.target_ref, a.c.details)
             .select_from(a.outerjoin(u, u.c.id == a.c.actor_user_id))
             .where(a.c.group_id == group_id).order_by(a.c.id.desc()).limit(limit))
    if before is not None:
        query = query.where(a.c.id < before)
    return [dict(row) for row in connection.execute(query).mappings()]


def prune(connection, days=RETENTION_DAYS):
    a = schema.auth_audit_events
    return connection.execute(delete(a).where(a.c.at < utcnow() - timedelta(days=days))).rowcount
