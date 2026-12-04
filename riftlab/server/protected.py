"""Protected analytics: the M2 analytics surfaces behind M3 authorization.

Order of operations for every call (docs/selfhosted/11-m3-design.md §9):

1. ``access.account(group, account)`` authorizes the caller for one tracked League account of one of their groups.
   Nothing from the request reaches a query or a cache key before this succeeds.
2. The archive account is resolved by PUUID and region (never by a Riot ID from the request). The desktop adapter
   looks the owner up by Riot ID, so the resolved PUUID is checked again to rule out rename collisions.
3. Results come from the unchanged M2 functions and the M2 analytics cache (``analytics_service.cached``), whose
   entries depend only on the archive account and parameters, never on the viewer.
4. Viewer- and group-specific shaping (Team Lab masking, pagination, bounds) happens after the cache, uncached.

Metric definitions, filters, sample sizes and uncertainty fields are exactly what ``riftlab.analytics``,
``riftlab.duo``, ``riftlab.team`` and ``riftlab.profiles`` return. Raw archive payloads are never returned.
"""

from __future__ import annotations

import re
import threading

from sqlalchemy import and_, select

from riftlab.server import analytics_service as service
from riftlab.server.auth import AuthError, busy, invalid_request, not_found
from riftlab.server.auth.groups import Access, AccountGrant
from riftlab.server.auth.ratelimit import RateLimited, RateLimiter
from riftlab.server.compat import server_archive
from riftlab.server.db import schema

ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
QUEUES = {400, 420, 430, 440, 450, 490, 700, 900, 1700, 1900}
PATCH = re.compile(r"^\d{1,2}\.\d{1,2}$")
MAX_SPAN_MS = 5 * 366 * 86_400_000
MATCH_ID = re.compile(r"^[A-Z0-9]{2,5}_\d{1,15}$")
MAX_OFFSET, MAX_LIMIT = 100_000, 100


def bounded_int(value, name, low, high, default=None):
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise invalid_request(f"{name} must be an integer from {low} to {high}.")
    return value


def filters(queue=None, role=None, champion=None, patch=None, since_ms=None, until_ms=None):
    """Validated ``riftlab.analytics.Filters`` arguments (the desktop's own filter semantics)."""
    if queue is not None and queue not in QUEUES:
        raise invalid_request("Unknown queue.")
    if role is not None and role.upper() not in ROLES:
        raise invalid_request("Unknown role.")
    if champion is not None and (not 1 <= len(champion) <= 32 or not re.match(r"^[\w' .&-]+$", champion)):
        raise invalid_request("Unknown champion.")
    if patch is not None and not PATCH.match(patch):
        raise invalid_request("Patches look like 14.23.")
    for value in (since_ms, until_ms):
        bounded_int(value, "Dates", 0, 4_102_444_800_000)
    if since_ms is not None and until_ms is not None and not 0 < until_ms - since_ms <= MAX_SPAN_MS:
        raise invalid_request("The date range must be positive and at most five years.")
    return {key: value for key, value in {"queue": queue, "role": role.upper() if role else None, "champion": champion,
                                          "patch": patch, "since_ms": since_ms, "until_ms": until_ms}.items()
            if value is not None}


class ProtectedAnalytics:
    def __init__(self, database, limiter: RateLimiter, *, concurrency=2, wait_seconds=10.0):
        self.database = database
        self.limiter = limiter
        self._slots = threading.BoundedSemaphore(concurrency)
        self._wait = wait_seconds
        self._salt = None

    @property
    def salt(self):
        if self._salt is None:
            self._salt = service.salt(self.database)
        return self._salt

    # ------------------------------------------------------------------------------------------ authorization
    def _grant(self, access: Access, group_ref, account_ref):
        with self.database.read() as connection:
            grant = access.account(connection, group_ref, account_ref)
            if grant.puuid is None:
                raise AuthError(404, "no_data", "No archived data for this account yet.")
            acc = schema.accounts
            row = connection.execute(select(acc.c.riot_id, acc.c.platform).where(
                acc.c.puuid == grant.puuid, acc.c.region == grant.region)).first()
        if row is None:
            raise AuthError(404, "no_data", "No archived data for this account yet.")
        settings = service.owner_settings(row.riot_id, grant.region, row.platform)
        with self.database.read() as connection:
            resolved = server_archive(connection, settings).account()
        if resolved is None or resolved["puuid"] != grant.puuid:
            raise AuthError(409, "archive_ambiguous",
                            "This account's Riot ID is shared with another archived account; ask the operator.")
        return grant, settings

    def _compute(self, access, function):
        """Run an analytics computation inside the per-user budget and the global concurrency bound."""
        try:
            with self.database.transaction() as connection:
                self.limiter.hit(connection, "analytics_user", str(access.principal.user_id))
        except RateLimited as error:
            raise AuthError(429, "rate_limited", "Too many analytics requests. Try again shortly.",
                            retry_after=error.retry_after) from None
        if not self._slots.acquire(timeout=self._wait):
            raise busy()
        try:
            return function()
        finally:
            self._slots.release()

    def _cached(self, access, settings, kind, params):
        result, hit = self._compute(access, lambda: service.cached(self.database, settings, kind, params,
                                                                   salt_value=self.salt))
        if result is None:
            raise AuthError(404, "no_data", "No archived data for this account yet.")
        return result, hit

    @staticmethod
    def _envelope(grant: AccountGrant, data, *, params=None, hit=None, **extra):
        return {"account": {"id": grant.public_id, "riot_id": grant.riot_id, "region": grant.region},
                "group": grant.group.public_id, "filters": params or {}, "cache": "hit" if hit else "miss",
                "data": data, **extra}

    # ------------------------------------------------------------------------------------------ analytics()
    SECTIONS = {
        "overview": ("summary", "seasons", "leads", "deathless_comparison"),
        "champions": ("champions", "comparison"),
        "roles": ("roles",),
        "rolling": ("rolling",),
        "sessions": ("sessions",),
        "laning": ("checkpoints", "leads"),
        "economy": ("phases", "checkpoints"),
        "deaths": ("first_death", "phases", "heatmap", "deathless_comparison"),
        "records": ("records",),
    }

    def section(self, access, group_ref, account_ref, name, params, *, heatmap_limit=2000):
        grant, settings = self._grant(access, group_ref, account_ref)
        result, hit = self._cached(access, settings, "analytics", params)
        data = {key: result[key] for key in self.SECTIONS[name] if key in result}
        if "heatmap" in data:
            points = data["heatmap"]["points"]
            data["heatmap"] = {"bounds": data["heatmap"]["bounds"], "points": points[:heatmap_limit],
                               "total_points": len(points), "truncated": len(points) > heatmap_limit}
        return self._envelope(grant, data, params=params, hit=hit)

    def matches(self, access, group_ref, account_ref, params, *, limit=50, offset=0):
        grant, settings = self._grant(access, group_ref, account_ref)
        history, hit = self._cached(access, settings, "history", params)
        page = history[offset:offset + limit]
        return self._envelope(grant, page, params=params, hit=hit,
                              page={"limit": limit, "offset": offset, "total": len(history),
                                    "next_offset": offset + limit if offset + limit < len(history) else None})

    def match(self, access, group_ref, account_ref, match_id):
        if not isinstance(match_id, str) or not MATCH_ID.match(match_id):
            raise not_found()
        grant, settings = self._grant(access, group_ref, account_ref)
        tracked = self._group_player_keys(grant)

        def compute():
            from riftlab.match_detail import match_detail
            with self.database.read() as connection:
                return match_detail(server_archive(connection, settings), match_id, salt=self.salt, tracked=tracked)
        view = self._compute(access, compute)
        if view is None:  # not a match this account played (or not archived): indistinguishable from unknown
            raise not_found()
        return self._envelope(grant, _strip_identifiers(view))

    def _group_player_keys(self, grant: AccountGrant):
        """Player key -> League account public id, for accounts tracked in the same group only."""
        a, ga = schema.league_accounts, schema.group_league_accounts
        with self.database.read() as connection:
            rows = connection.execute(select(a.c.puuid, a.c.public_id).select_from(ga.join(a, a.c.id == ga.c.account_id))
                                      .where(ga.c.group_id == grant.group.id, ga.c.status == "tracked",
                                             ga.c.withheld.is_(False), a.c.puuid.is_not(None))).all()
        from riftlab.match_detail import player_key
        return {player_key(self.salt, puuid): ref for puuid, ref in rows}

    def matchups(self, access, group_ref, account_ref, champion, params):
        """Lane-opponent results for one champion (``riftlab.profiles.champion_profile`` on derived summaries)."""
        if not champion:
            raise invalid_request("Choose a champion.")
        filters(champion=champion)
        grant, settings = self._grant(access, group_ref, account_ref)

        def compute():
            from riftlab.match_detail import player_key
            from riftlab.profiles import champion_profile
            cache = service.ServerDerivedCache(self.database)
            refreshed = cache.refresh(settings)
            key = refreshed["owner_key"] or player_key(self.salt, grant.puuid)
            summaries = cache.summaries(key)
            profile = champion_profile(summaries, champion, role=params.get("role"), queue=params.get("queue"),
                                       patch=params.get("patch"), since_ms=params.get("since_ms"),
                                       until_ms=params.get("until_ms"), appearances={})
            return profile, refreshed
        profile, refreshed = self._compute(access, compute)
        data = {key: profile.get(key) for key in ("champion", "role", "games", "matchups", "pairings", "summary")
                if key in profile}
        return self._envelope(grant, data, params={**params, "champion": champion},
                              derived={"built": refreshed.get("built", 0), "pending": refreshed.get("pending", 0)})

    # ------------------------------------------------------------------------------------------ Duo Lab
    def duo(self, access, group_ref, account_ref, *, queue=None, last=None, days=None, min_games=5):
        if queue is not None and str(queue) not in ("420", "440"):
            raise invalid_request("Duo Lab queues are 420 or 440.")
        params = {key: value for key, value in {
            "queue": str(queue) if queue is not None else None, "last": bounded_int(last, "last", 1, 2000),
            "days": bounded_int(days, "days", 1, 3650), "min_games": bounded_int(min_games, "min_games", 1, 100, 5),
        }.items() if value is not None}
        grant, settings = self._grant(access, group_ref, account_ref)
        result, hit = self._cached(access, settings, "duo", params)
        return self._envelope(grant, _strip_identifiers(result), params=params, hit=hit)

    # ------------------------------------------------------------------------------------------ Team Lab
    def _team_catalog(self, grant: AccountGrant, settings):
        """Team members of this archive account: visible by Riot ID only if tracked in the same group."""
        from riftlab import team
        with self.database.read() as connection:
            catalog = team.members(server_archive(connection, settings), private=True)
        visible_puuids = {puuid for puuid, _ in self._tracked_puuids(grant)}
        return {token: member for token, member in catalog.items()
                if token == "self" or member.get("puuid") in visible_puuids}, catalog

    def _tracked_puuids(self, grant):
        a, ga = schema.league_accounts, schema.group_league_accounts
        with self.database.read() as connection:
            return connection.execute(select(a.c.puuid, a.c.public_id).select_from(ga.join(a, a.c.id == ga.c.account_id))
                                      .where(ga.c.group_id == grant.group.id, ga.c.status == "tracked",
                                             ga.c.withheld.is_(False), a.c.puuid.is_not(None))).all()

    def team(self, access, group_ref, account_ref, *, queue=440, days=None, member=None):
        if queue not in (420, 440):
            raise invalid_request("Team Lab queues are 420 or 440.")
        days = bounded_int(days, "days", 1, 3650)
        grant, settings = self._grant(access, group_ref, account_ref)
        visible, catalog = self._compute(access, lambda: self._team_catalog(grant, settings))
        names = {member_["riot_id"]: token for token, member_ in catalog.items()}
        members = [{key: value for key, value in record.items() if key != "puuid"} for record in visible.values()]
        if member is not None:
            if member not in visible:
                raise not_found()
            params = {"member_id": member, "queue": queue, "days": days}
            result, hit = self._cached(access, settings, "team_profile", params)
            return self._envelope(grant, {"members": members, "profile": _strip_identifiers(result)},
                                  params=params, hit=hit)
        params = {"queue": queue, "days": days}
        groups, hit = self._cached(access, settings, "team_groups", params)
        masked = [{**group_, "members": [name if names.get(name) in visible else "hidden"
                                         for name in group_["members"]]} for group_ in groups]
        return self._envelope(grant, {"members": members, "groups": masked}, params=params, hit=hit,
                              hidden_members=len(catalog) - len(visible))

    # ------------------------------------------------------------------------------------------ ranks
    def ranks(self, access, group_ref, account_ref, *, limit=100):
        """Official, dated Riot rank observations of this account only. No estimates, no MMR."""
        grant, _ = self._grant(access, group_ref, account_ref)
        r, t = schema.rank_observations, schema.team_members
        with self.database.read() as connection:
            rows = connection.execute(select(r.c.queue_id, r.c.tier, r.c.division, r.c.observed_at_ms)
                                      .select_from(r.join(t, t.c.member_id == r.c.member_id))
                                      .where(and_(t.c.member_puuid == grant.puuid, t.c.member_region == grant.region))
                                      .distinct().order_by(r.c.observed_at_ms.desc()).limit(limit)).mappings().all()
        return self._envelope(grant, [dict(row) for row in rows], source="official Riot League-V4 observations")


def _strip_identifiers(value, depth=0):
    """Defence in depth: never return PUUID fields even if a desktop function adds one later."""
    if depth > 12:
        return value
    if isinstance(value, dict):
        return {key: _strip_identifiers(item, depth + 1) for key, item in value.items() if key != "puuid"}
    if isinstance(value, list):
        return [_strip_identifiers(item, depth + 1) for item in value]
    return value

