"""Fixed-window rate limits stored in the database (no Redis on a 2-core host).

Keys are HMAC digests (usernames, client addresses) or user ids, never clear text. ``hit`` increments atomically
with ``INSERT … ON CONFLICT DO UPDATE … RETURNING`` on both engines; ``check`` reads without counting (used for the
per-username login windows, which count failures only).
"""

from __future__ import annotations

import time

from sqlalchemy import delete, select
from sqlalchemy.dialects import postgresql, sqlite

from riftlab.server.db import schema

LIMITS = {  # bucket: (allowed events, window seconds)
    "login_user_min": (5, 60),
    "login_user_hour": (20, 3600),
    "login_client": (30, 60),
    "register_client": (10, 3600),
    "refresh_client": (60, 60),
    "api_user": (240, 60),
    "analytics_user": (120, 60),  # M4: one desktop screen makes 2-5 computations; CPU is bounded by the semaphore
    "sync_request": (10, 600),    # M5: manual refreshes per user (duplicates share one job anyway)
    "sync_post_game": (12, 3600),  # M5: completed-game reports per user (a game lasts at least ~15 minutes)
    "sync_backfill": (5, 3600),    # M5: administrator backfill requests per user
}


class RateLimited(Exception):
    def __init__(self, bucket, retry_after):
        super().__init__(bucket)
        self.bucket, self.retry_after = bucket, retry_after


class RateLimiter:
    def __init__(self, database, limits=None, clock=time.time):
        self.database = database
        self.limits = dict(LIMITS, **(limits or {}))
        self.clock = clock

    def _window(self, bucket):
        allowed, seconds = self.limits[bucket]
        now = int(self.clock())
        start = now - now % seconds
        return allowed, start, start + seconds - now

    def check(self, connection, bucket, key):
        allowed, start, remaining = self._window(bucket)
        t = schema.auth_rate_limits
        used = connection.execute(select(t.c.count).where(t.c.bucket == bucket, t.c.key_hash == key,
                                                          t.c.window_start == start)).scalar() or 0
        if used >= allowed:
            raise RateLimited(bucket, max(1, remaining))

    def hit(self, connection, bucket, key):
        allowed, start, remaining = self._window(bucket)
        t = schema.auth_rate_limits
        insert = (postgresql.insert(t) if self.database.dialect == "postgresql" else sqlite.insert(t)).values(
            bucket=bucket, key_hash=key, window_start=start, count=1)
        used = connection.execute(insert.on_conflict_do_update(
            index_elements=["bucket", "key_hash", "window_start"], set_={"count": t.c.count + 1})
            .returning(t.c.count)).scalar()
        if used > allowed:
            raise RateLimited(bucket, max(1, remaining))

    def prune(self, connection, older_than_seconds=7200):
        t = schema.auth_rate_limits
        return connection.execute(delete(t).where(t.c.window_start < int(self.clock()) - older_than_seconds)).rowcount
