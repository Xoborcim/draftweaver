"""The shared Riot rate budget.

Every Riot request made by any worker thread or process first reserves a slot here, inside one database transaction
(``SELECT ... FOR UPDATE`` on PostgreSQL, ``BEGIN IMMEDIATE`` on SQLite), so jobs can never exhaust the budget
independently. Rows are fixed windows per routing value (``americas``, ``na1`` ...), scope (``app`` or
``method:<name>``) and window length:

* Application windows start from the configured personal-key defaults (``RIFTLAB_RIOT_APP_LIMITS``), which are
  defaults, not entitlements: as soon as Riot answers, ``X-App-Rate-Limit`` / ``X-Method-Rate-Limit`` replace them and
  the ``-Count`` headers raise the local count when Riot has seen more requests than we recorded.
* A 429 or a 503 with ``Retry-After`` puts the affected scope (``X-Rate-Limit-Type``: application, method or
  service) into a cooldown that every job honours. Without ``Retry-After`` a conservative default applies.
* Headroom: bulk priorities (timeline recovery, backfill) may use only ``1 - reserve_fraction`` of each window, so
  post-game and user refreshes always find capacity.

There is one key and one budget. Nothing here rotates keys or spreads requests over other credentials.
"""

from __future__ import annotations

import math
import time

from sqlalchemy import and_, delete, select, update

from riftlab.riot import windows
from riftlab.server.db import schema

APP = "app"
COOLDOWN_PERIOD = 0          # a row with period 0 only carries a cooldown for its scope
DEFAULT_PENALTY = 60.0       # seconds, when Riot sends 429 without Retry-After
BULK_PRIORITY = 4            # priorities >= this are bulk work and leave the reserve untouched


def method_scope(method):
    return f"method:{method}"


class Budget:
    def __init__(self, database, *, app_limits="20:1,100:120", reserve_fraction=0.2, clock=time.time):
        self.database, self.clock = database, clock
        self.defaults = dict(windows(app_limits))
        self.reserve = min(max(float(reserve_fraction), 0.0), 0.5)

    @classmethod
    def from_config(cls, database, config, clock=time.time):
        return cls(database, app_limits=config.riot_app_limits, reserve_fraction=config.riot_reserve_fraction,
                   clock=clock)

    # ------------------------------------------------------------------------------------------------ helpers
    def _rows(self, connection, routing, scopes):
        w = schema.riot_rate_windows
        query = select(w).where(w.c.routing == routing, w.c.scope.in_(scopes))
        if self.database.dialect == "postgresql":
            query = query.with_for_update()
        return [dict(row) for row in connection.execute(query).mappings()]

    def _ensure_defaults(self, connection, routing, now):
        w = schema.riot_rate_windows
        present = connection.execute(select(w.c.period).where(w.c.routing == routing, w.c.scope == APP,
                                                              w.c.period != COOLDOWN_PERIOD)).scalars().all()
        if not present:
            self.database.insert_ignore(connection, w, [
                {"routing": routing, "scope": APP, "period": period, "capacity": capacity, "source": "default",
                 "window_start": now, "used": 0} for period, capacity in self.defaults.items()])

    def allowed(self, capacity, priority):
        if priority >= BULK_PRIORITY:
            return max(1, capacity - math.ceil(capacity * self.reserve))
        return capacity

    # ------------------------------------------------------------------------------------------------ public
    def acquire(self, routing, method, priority):
        """Reserve one request. Returns 0.0 when reserved, otherwise the seconds to wait (nothing is reserved)."""
        now = self.clock()
        scopes = (APP, method_scope(method))
        w = schema.riot_rate_windows
        with self.database.transaction() as connection:
            self._ensure_defaults(connection, routing, now)
            rows = self._rows(connection, routing, scopes)
            wait = 0.0
            for row in rows:
                if row["cooldown_until"] and row["cooldown_until"] > now:
                    wait = max(wait, row["cooldown_until"] - now)
                if row["period"] == COOLDOWN_PERIOD:
                    continue
                active = now < row["window_start"] + row["period"]
                if active and row["used"] >= self.allowed(row["capacity"], priority):
                    wait = max(wait, row["window_start"] + row["period"] - now)
            if wait > 0:
                return wait
            for row in rows:
                if row["period"] == COOLDOWN_PERIOD:
                    continue
                key = and_(w.c.routing == routing, w.c.scope == row["scope"], w.c.period == row["period"])
                if now >= row["window_start"] + row["period"]:
                    connection.execute(update(w).where(key).values(window_start=now, used=1))
                else:
                    connection.execute(update(w).where(key).values(used=w.c.used + 1))
        return 0.0

    def observe(self, routing, method, headers):
        """Apply Riot's limit and count headers (they win over defaults and over local counts that are too low)."""
        now = self.clock()
        w = schema.riot_rate_windows
        with self.database.transaction() as connection:
            for label, scope in (("App", APP), ("Method", method_scope(method))):
                capacities = {period: amount for period, amount in windows(headers.get(f"X-{label}-Rate-Limit", ""))
                              if amount > 0}
                if not capacities:
                    continue
                counts = dict(windows(headers.get(f"X-{label}-Rate-Limit-Count", "")))
                existing = {row["period"]: row for row in self._rows(connection, routing, (scope,))}
                for period, capacity in capacities.items():
                    seen = counts.get(period, 0)
                    row = existing.get(period)
                    if row is None:
                        self.database.insert_ignore(connection, w, [{
                            "routing": routing, "scope": scope, "period": period, "capacity": capacity,
                            "source": "header", "window_start": now, "used": seen}])
                        continue
                    expired = now >= row["window_start"] + period
                    connection.execute(update(w).where(w.c.routing == routing, w.c.scope == scope, w.c.period == period)
                                       .values(capacity=capacity, source="header",
                                               window_start=now if expired else row["window_start"],
                                               used=seen if expired else max(row["used"], seen)))
                stale = [period for period, row in existing.items()
                         if period != COOLDOWN_PERIOD and period not in capacities and row["source"] == "default"]
                if stale:
                    connection.execute(delete(w).where(w.c.routing == routing, w.c.scope == scope,
                                                       w.c.period.in_(stale)))

    def penalize(self, routing, method, retry_after, limit_type=None, reason="rate_limited"):
        """Cooldown after 429 (or 503 with Retry-After). Applies to the scope Riot names; service limits and
        unnamed limits cool down the method, application limits cool down everything on this routing value."""
        now = self.clock()
        delay = retry_after if retry_after is not None and retry_after >= 0 else DEFAULT_PENALTY
        scope = APP if (limit_type or "").lower() == "application" else method_scope(method)
        until = now + delay
        w = schema.riot_rate_windows
        with self.database.transaction() as connection:
            self.database.insert_ignore(connection, w, [{
                "routing": routing, "scope": scope, "period": COOLDOWN_PERIOD, "capacity": 0, "source": "header",
                "window_start": now, "used": 0}])
            connection.execute(update(w).where(w.c.routing == routing, w.c.scope == scope,
                                               (w.c.cooldown_until.is_(None)) | (w.c.cooldown_until < until))
                               .values(cooldown_until=until, cooldown_reason=reason))
        return delay

    def diagnostics(self):
        """Safe budget view: numbers only (no key, no request URLs, no player identifiers)."""
        now = self.clock()
        w = schema.riot_rate_windows
        with self.database.read() as connection:
            rows = connection.execute(select(w).order_by(w.c.routing, w.c.scope, w.c.period)).mappings().all()
        result = []
        for row in rows:
            active = row["period"] and now < row["window_start"] + row["period"]
            cooldown = max(0.0, (row["cooldown_until"] or 0) - now)
            if row["period"] == COOLDOWN_PERIOD and not cooldown:
                continue
            result.append({
                "routing": row["routing"], "scope": row["scope"], "period_seconds": row["period"] or None,
                "capacity": row["capacity"] or None, "source": row["source"],
                "used": row["used"] if active else 0,
                "reserved_for_urgent": (row["capacity"] - self.allowed(row["capacity"], BULK_PRIORITY))
                if row["period"] else None,
                "resets_in_seconds": round(row["window_start"] + row["period"] - now, 1) if active else None,
                "cooldown_seconds": round(cooldown, 1) if cooldown else None,
                "cooldown_reason": row["cooldown_reason"] if cooldown else None})
        return result
