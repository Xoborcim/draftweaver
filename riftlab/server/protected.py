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


# ================================================================================================ desktop views (M4)
# The connected desktop renders the same screens as in standalone mode. These views call the same functions as the
# local desktop backend (riftlab.profiles over derived match summaries, riftlab.analytics, riftlab.team), on the
# server's derived summaries, after the same authorization. Private desktop data (bookmarks, notes, training goals,
# favourites, live sessions) is never sent to or stored on the server: the views take no training input and the
# desktop merges its local bookmarks and notes itself.
DERIVE_LIMIT = 400
EXPLORER_IDS = 200
PLAYER_KEY = re.compile(r"^[0-9a-f]{8,64}$")


class DesktopViews:
    def __init__(self, protected: ProtectedAnalytics):
        self.p = protected
        self._derive_lock = threading.Lock()
        self._contribution_cache: dict = {}  # account -> validation result for the current reference size

    def _derived(self, access, grant, settings):
        def compute():
            from riftlab.match_detail import player_key
            cache = service.ServerDerivedCache(self.p.database)
            with self._derive_lock:  # one writer of derived rows per API process
                refreshed = cache.refresh(settings, limit=DERIVE_LIMIT)
            key = refreshed["owner_key"] or player_key(self.p.salt, grant.puuid)
            return key, cache.summaries(key), cache.appearances(key), refreshed
        key, summaries, appearances, refreshed = self.p._compute(access, compute)
        return summaries, appearances, {"built": refreshed.get("built", 0), "pending": refreshed.get("pending", 0)}

    def analytics(self, access, group_ref, account_ref, params, *, heatmap_limit=5000):
        grant, settings = self.p._grant(access, group_ref, account_ref)
        result, hit = self.p._cached(access, settings, "analytics", params)
        heatmap = result.get("heatmap")
        if heatmap and len(heatmap.get("points") or ()) > heatmap_limit:
            result = {**result, "heatmap": {**heatmap, "points": heatmap["points"][:heatmap_limit], "truncated": True}}
        return self.p._envelope(grant, result, params=params, hit=hit)

    def explorer(self, access, group_ref, account_ref, params, *, result=None, teammate=None, teammate_champion=None,
                 opponent_champion=None, q=None, ids=None, offset=0, limit=50):
        from riftlab import profiles
        if result is not None and result not in ("win", "loss", "remake"):
            raise invalid_request("Unknown result filter.")
        if teammate is not None and not PLAYER_KEY.match(teammate):
            raise invalid_request("Unknown teammate.")
        for champion in (teammate_champion, opponent_champion):
            if champion is not None:
                filters(champion=champion)
        if q is not None and len(q) > 60:
            raise invalid_request("Search text is at most 60 characters.")
        selected = None
        if ids is not None:
            selected = [item for item in ids.split(",") if item]
            if len(selected) > EXPLORER_IDS or not all(MATCH_ID.match(item) for item in selected):
                raise invalid_request(f"At most {EXPLORER_IDS} match IDs.")
        grant, settings = self.p._grant(access, group_ref, account_ref)
        summaries, appearances, derived = self._derived(access, grant, settings)
        query = profiles.MatchQuery(params.get("queue"), params.get("role"), params.get("champion"),
                                    params.get("patch"), result, params.get("since_ms"), params.get("until_ms"),
                                    teammate, teammate_champion, opponent_champion, None, selected is not None,
                                    (q or "").strip() or None)
        tracked = self.p._group_player_keys(grant)
        page = profiles.browse(summaries, query, offset=offset, limit=limit, training={}, appearances=appearances,
                               tracked=tracked, bookmarks=frozenset(selected or ()), favorites=frozenset())
        for row in page["matches"]:  # bookmark state is the desktop's private data, merged locally
            row["bookmarked"] = False
        return self.p._envelope(grant, _strip_identifiers(page), params=params, derived=derived)

    def match(self, access, group_ref, account_ref, match_id):
        """Match detail plus the summary, neighbours and history-based coaching the desktop shows (no training)."""
        from riftlab import profiles
        envelope = self.p.match(access, group_ref, account_ref, match_id)
        grant, settings = self.p._grant(access, group_ref, account_ref)
        summaries, appearances, derived = self._derived(access, grant, settings)
        view = envelope["data"]
        summary = next((row for row in summaries if row["match_id"] == match_id), None)
        for player in view.get("participants") or ():
            key = player.get("player_key")
            player["favorite"] = False
            player["games_together"] = appearances.get(key, 0) if key else 0
        index = next((i for i, row in enumerate(summaries) if row["match_id"] == match_id), None)
        view["summary"] = summary
        view["bookmarked"] = False
        view["coaching"] = profiles.coaching(summary, summaries, view, training={}, notes=[]) if summary else None
        view["neighbors"] = {"newer": summaries[index - 1]["match_id"] if index else None,
                             "older": summaries[index + 1]["match_id"]
                             if index is not None and index + 1 < len(summaries) else None}
        return {**envelope, "data": _strip_identifiers(view), "derived": derived}

    def champion(self, access, group_ref, account_ref, champion, params):
        from riftlab import profiles
        filters(champion=champion)
        grant, settings = self.p._grant(access, group_ref, account_ref)
        summaries, appearances, derived = self._derived(access, grant, settings)
        queue = params.get("queue")
        mine = [row for row in summaries if (row.get("champion_name") or "").casefold() == champion.casefold()
                and row.get("eligible") and (queue is None or row["queue_id"] == queue)]
        roles = {row.get("role") for row in mine}
        selected = params.get("role") or (max(roles, key=lambda r: sum(row.get("role") == r for row in mine))
                                          if roles else None)
        result = profiles.champion_profile(summaries, champion, role=selected, queue=queue, patch=params.get("patch"),
                                           since_ms=params.get("since_ms"), until_ms=params.get("until_ms"),
                                           appearances=appearances)
        if result["games"]:
            scope = {**{k: v for k, v in params.items() if k != "role"}, "champion": champion}
            if selected:
                scope["role"] = selected
            result["analytics"], _ = self.p._cached(access, settings, "analytics", filters(**scope))
        result["favorite"] = False
        return self.p._envelope(grant, _strip_identifiers(result), params={**params, "champion": champion},
                                derived=derived)

    def records(self, access, group_ref, account_ref, *, role=None, queue=None):
        from riftlab import profiles
        checked = filters(role=role, queue=queue)
        grant, settings = self.p._grant(access, group_ref, account_ref)
        summaries, _, derived = self._derived(access, grant, settings)
        data = profiles.records(summaries, role=checked.get("role"), queue=checked.get("queue"))
        return self.p._envelope(grant, _strip_identifiers(data), params=checked, derived=derived)

    def insights(self, access, group_ref, account_ref, *, role=None, queue=None):
        from riftlab import insights
        checked = filters(role=role, queue=queue)
        grant, settings = self.p._grant(access, group_ref, account_ref)
        summaries, _, derived = self._derived(access, grant, settings)
        data = insights.insights(summaries, role=checked.get("role"), queue=checked.get("queue"))
        return self.p._envelope(grant, _strip_identifiers(data), params=checked, derived=derived)

    def roles(self, access, group_ref, account_ref):
        from riftlab import role_profiles
        grant, settings = self.p._grant(access, group_ref, account_ref)
        summaries, _, derived = self._derived(access, grant, settings)
        return self.p._envelope(grant, _strip_identifiers(role_profiles.profiles(summaries, cache=self._contribution_cache.setdefault(grant.id, {}))), derived=derived)

    def contribution(self, access, group_ref, account_ref, match_id):
        """Per-player contribution for one match of this account, relative to its other stored matches."""
        from riftlab import contribution
        if not isinstance(match_id, str) or not MATCH_ID.match(match_id):
            raise not_found()
        grant, settings = self.p._grant(access, group_ref, account_ref)
        summaries, _, derived = self._derived(access, grant, settings)
        if not any(row["match_id"] == match_id for row in summaries):
            raise not_found()
        cache = self._contribution_cache.setdefault(grant.id, {})
        data = contribution.contribution_view(match_id, summaries, validation_cache=cache)
        return self.p._envelope(grant, _strip_identifiers(data), derived=derived)

    def sessions(self, access, group_ref, account_ref, *, ranked=True):
        from riftlab import profiles
        grant, settings = self.p._grant(access, group_ref, account_ref)
        summaries, _, derived = self._derived(access, grant, settings)
        data = {"sessions": profiles.sessions(summaries, ranked_only=ranked),
                "form": profiles.form([row for row in summaries if not ranked or row["queue_id"] in profiles.RANKED], 20)}
        return self.p._envelope(grant, _strip_identifiers(data), params={"ranked": ranked}, derived=derived)

    def activity(self, access, group_ref, account_ref):
        from riftlab import profiles
        grant, settings = self.p._grant(access, group_ref, account_ref)
        summaries, _, derived = self._derived(access, grant, settings)
        return self.p._envelope(grant, {"games": profiles.activity(summaries)}, derived=derived)

    def search(self, access, group_ref, account_ref, text):
        """Champions and this account's matches. Other players are not searchable on the server."""
        from riftlab import profiles
        text = (text or "").strip()[:60]
        grant, settings = self.p._grant(access, group_ref, account_ref)
        summaries, _, derived = self._derived(access, grant, settings)
        return self.p._envelope(grant, profiles.search(summaries, [], text, []), derived=derived)

    def status(self, access, group_ref, account_ref):
        """What the server holds for this account: match counts and derivation progress (no collection details)."""
        grant, settings = self.p._grant(access, group_ref, account_ref)
        summaries, _, derived = self._derived(access, grant, settings)
        times = [row["started_ms"] for row in summaries if row.get("started_ms")]
        queues = {}
        for row in summaries:
            queues[str(row["queue_id"])] = queues.get(str(row["queue_id"]), 0) + 1
        return self.p._envelope(grant, {"matches": len(summaries), "queues": queues,
                                        "oldest_ms": min(times) if times else None,
                                        "newest_ms": max(times) if times else None}, derived=derived)

    # ------------------------------------------------------------------------------------------ Team Lab
    def _visible(self, access, grant, settings, tokens):
        visible, _ = self.p._compute(access, lambda: self.p._team_catalog(grant, settings))
        if not set(tokens) <= set(visible):
            raise not_found()

    def team_profile(self, access, group_ref, account_ref, member, *, queue=420, days=None, mode="all",
                     cohort=("self",)):
        if queue not in (420, 440) or mode not in ("all", "with", "without"):
            raise invalid_request("Team Lab queues are 420 or 440; modes are all, with or without.")
        days = bounded_int(days, "days", 1, 3650)
        cohort = tuple(dict.fromkeys(item for item in cohort if item))[:4] or ("self",)
        grant, settings = self.p._grant(access, group_ref, account_ref)
        self._visible(access, grant, settings, (member, *cohort))
        params = {"member_id": member, "queue": queue, "days": days, "mode": mode, "with_ids": list(cohort)}
        result, hit = self.p._cached(access, settings, "team_profile", params)
        return self.p._envelope(grant, _strip_identifiers(result), params=params, hit=hit)

    def team_pairs(self, access, group_ref, account_ref, left, right, *, queue=440, days=None):
        from riftlab.team import pair_profile
        if queue not in (420, 440) or left == right:
            raise invalid_request("Choose two different accounts and a ranked queue.")
        days = bounded_int(days, "days", 1, 3650)
        grant, settings = self.p._grant(access, group_ref, account_ref)
        self._visible(access, grant, settings, (left, right))

        def compute():
            with self.p.database.read() as connection:
                return pair_profile(server_archive(connection, settings), left, right, queue=queue, days=days)
        return self.p._envelope(grant, _strip_identifiers(self.p._compute(access, compute)),
                                params={"left": left, "right": right, "queue": queue, "days": days})

    def team_explore(self, access, group_ref, account_ref, members, *, queue=440, days=None, weights=None):
        from riftlab.team import explore
        if queue not in (420, 440) or not isinstance(members, list) or not 5 <= len(members) <= 9:
            raise invalid_request("Select five to nine accounts and a ranked queue.")
        days = bounded_int(days, "days", 1, 3650)
        grant, settings = self.p._grant(access, group_ref, account_ref)
        self._visible(access, grant, settings, members)

        def compute():
            with self.p.database.read() as connection:
                try:
                    return explore(server_archive(connection, settings), members, queue=queue, days=days,
                                   weights=weights)
                except ValueError as error:
                    raise invalid_request(str(error)) from None
        return self.p._envelope(grant, _strip_identifiers(self.p._compute(access, compute)),
                                params={"queue": queue, "days": days})


def _strip_identifiers(value, depth=0):
    """Defence in depth: never return PUUID fields even if a desktop function adds one later."""
    if depth > 12:
        return value
    if isinstance(value, dict):
        return {key: _strip_identifiers(item, depth + 1) for key, item in value.items() if key != "puuid"}
    if isinstance(value, list):
        return [_strip_identifiers(item, depth + 1) for item in value]
    return value

