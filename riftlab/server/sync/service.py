"""Permission-checked synchronization operations for the API. Every decision is made here, never in the routes.

Rules (docs/selfhosted/17-m5-design.md §6):

* An account is addressed only by its public id **inside a group** (``Access.account``): tracked there and not
  withheld, otherwise ``not_found``. There is no endpoint that takes a Riot ID or PUUID, so the API cannot be used to
  enumerate players or as a generic Riot proxy, and a request can never reach another group's data.
* **Status** of a visible account: any active member of the group.
* **Refresh**: group administrators; the account's verified owner; other members only when an administrator enabled
  ``members_may_refresh`` for that account in that group.
* **Backfill** and **settings**: group administrators only; backfill depth is capped by the group setting and by the
  server's ``RIFTLAB_SYNC_BACKFILL_CAP``.
* **Post-game**: only the verified owner of the account (the desktop maps the League client's actual signed-in
  account to one of the caller's own verified accounts; the server checks it again).
* **Requests** (``sync_requests``) are visible to their requester and to administrators of the request's group. Job
  rows, payloads, worker ids and Riot details are never returned.
* Requests are rate limited per user (``sync_request``, ``sync_post_game``, ``sync_backfill``) and duplicates share one
  queued job, so repeated or overlapping requests from several friends cost no extra Riot calls.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import and_, func, insert, or_, select, update

from riftlab.server.auth import AuthError, aware, forbidden, invalid_request, not_found
from riftlab.server.auth import audit
from riftlab.server.auth.ratelimit import RateLimited
from riftlab.server.auth.tokens import public_id
from riftlab.server.db import schema, utcnow
from riftlab.server.sync import ingest
from riftlab.server.sync.jobs import POST_GAME_DELAYS, PRIORITY
from riftlab.server.sync.limiter import Budget
from riftlab.server.sync.riot_api import collection_mode

DEFAULTS = {"enabled": True, "periodic": True, "members_may_refresh": False, "backfill_max_matches": 200}
ERRORS = {  # safe, fixed messages per error kind (no exception text, no URLs, no identifiers)
    "network": "The server could not reach Riot (network or TLS failure). It will retry automatically.",
    "rate_limited": "Waiting for the shared Riot request budget.",
    "riot_unavailable": "Riot's service was temporarily unavailable. It will retry automatically.",
    "integrity": "Riot returned data that failed verification; nothing was stored. It will retry automatically.",
    "riot_auth": "The server's Riot API access was refused. The operator must check the key.",
    "collection_disabled": "Automatic collection is not active on this server.",
    "account_unavailable": "This account is not registered for collection.",
}
STATE_LABELS = {"queued": "queued", "running": "running", "done": "done", "failed": "failed", "cancelled": "cancelled"}


def _iso(value):
    return aware(value).isoformat() if value is not None else None


def _ms_iso(value):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat() if value is not None else None


class SyncService:
    def __init__(self, database, config, limiter):
        self.database, self.config, self.limiter = database, config, limiter

    # ------------------------------------------------------------------------------------------------ helpers
    def _limit(self, connection, bucket, user_id):
        try:
            self.limiter.hit(connection, bucket, str(user_id))
        except RateLimited as error:
            raise AuthError(429, "rate_limited", "Too many synchronization requests. Try again shortly.",
                            retry_after=error.retry_after) from None

    def mode(self):
        return collection_mode(self.config, self.database)

    def _active(self):
        if self.mode() not in ("mock", "live"):
            raise AuthError(409, "collection_disabled", ERRORS["collection_disabled"])

    @staticmethod
    def settings_of(connection, group_id, account_id):
        st = schema.sync_group_settings
        row = connection.execute(select(st.c.enabled, st.c.periodic, st.c.members_may_refresh,
                                        st.c.backfill_max_matches).where(st.c.group_id == group_id,
                                                                         st.c.account_id == account_id)).mappings().first()
        return {**DEFAULTS, **(dict(row) if row else {})}

    @staticmethod
    def _verified_owner(connection, account_id, user_id, group_id=None):
        links = schema.league_account_links
        query = select(links.c.id).where(links.c.account_id == account_id, links.c.user_id == user_id,
                                         links.c.status == "verified")
        if group_id is not None:
            query = query.where(links.c.group_id == group_id)
        return connection.execute(query).first() is not None

    def _permissions(self, connection, grant, user_id, settings):
        admin = grant.group.role == "admin"
        owner = self._verified_owner(connection, grant.id, user_id, grant.group.id)
        return {"refresh": bool(settings["enabled"]) and (admin or owner or bool(settings["members_may_refresh"])),
                "backfill": admin and bool(settings["enabled"]), "settings": admin, "post_game": owner}

    @staticmethod
    def _account_jobs(connection, account_id):
        j = schema.jobs
        keys = or_(j.c.dedupe_key == f"refresh:{account_id}", j.c.dedupe_key == f"backfill:{account_id}",
                   j.c.dedupe_key == f"derive:{account_id}", j.c.dedupe_key.like(f"post_game:{account_id}:%"))
        return connection.execute(select(j.c.kind, j.c.state, j.c.priority, j.c.not_before, j.c.updated_at,
                                         j.c.payload).where(keys, j.c.state.in_(("queued", "running")))
                                  .order_by(j.c.priority, j.c.id)).mappings().all()

    # ------------------------------------------------------------------------------------------------ status
    def status(self, access, group_ref, account_ref):
        with self.database.read() as connection:
            grant = access.account(connection, group_ref, account_ref)
            settings = self.settings_of(connection, grant.group.id, grant.id)
            permissions = self._permissions(connection, grant, access.principal.user_id, settings)
            state = connection.execute(select(schema.sync_accounts).where(
                schema.sync_accounts.c.account_id == grant.id)).mappings().first()
            cover = ingest.coverage(connection, (grant.puuid, grant.region)) if grant.puuid else None
            jobs = self._account_jobs(connection, grant.id)
        state = dict(state) if state else {}
        kind = state.get("last_error_kind")
        running = next((job for job in jobs if job["state"] == "running"), None)
        active = None
        if running is not None:
            active = {"kind": _job_label(running), "since": _iso(running["updated_at"]), "progress": None}
            if running["kind"] == "sync_backfill" and state.get("backfill_target"):
                active["progress"] = {"matches_listed": state.get("backfill_offset", 0),
                                      "target": state["backfill_target"],
                                      "imported": state.get("backfill_imported", 0)}
        timelines = None
        if cover:
            stored_details = cover["details"]["stored"]
            timelines = {"stored": cover["timelines"]["stored"], "of_matches_with_details": stored_details,
                         "not_yet_available": cover["timelines"]["unavailable"] + cover["timelines"]["pending"],
                         "invalid": cover["timelines"]["invalid"]}
        overall = state.get("state") or "never"
        if overall in ("idle", "never") and any(job["state"] == "queued" for job in jobs):
            overall = "queued"
        result = {
            "account": grant.public_id, "riot_id": grant.riot_id, "collection": self.mode(),
            "enabled": bool(settings["enabled"]), "state": overall,
            "last_attempt_at": _iso(state.get("last_attempt_at")), "last_success_at": _iso(state.get("last_success_at")),
            "latest_match": {"match_id": state["newest_match_id"], "started_at": _ms_iso(state["newest_started_ms"])}
            if state.get("newest_match_id") else None,
            "new_matches_last_run": state.get("last_new_matches"),
            "coverage": {"discovered": cover["discovered"], "details": cover["details"],
                         "oldest_match_at": _ms_iso(cover["oldest_started_ms"]),
                         "newest_match_at": _ms_iso(cover["newest_started_ms"])} if cover else None,
            "timelines": timelines,
            "backfill": {"state": state.get("backfill_state", "none"), "matches_listed": state.get("backfill_offset", 0),
                         "target": state.get("backfill_target", 0), "imported": state.get("backfill_imported", 0)},
            "pending_jobs": [{"kind": _job_label(job), "state": job["state"],
                              "not_before": _iso(job["not_before"]) if job["state"] == "queued" else None}
                             for job in jobs],
            "active": active,
            "retry": {"count": state.get("retry_count", 0), "next_at": _iso(state.get("next_retry_at"))}
            if state.get("retry_count") or state.get("next_retry_at") else None,
            "error": {"kind": kind, "message": ERRORS.get(kind, "Synchronization failed."),
                      "at": _iso(state.get("last_error_at"))} if kind else None,
            "permissions": permissions,
        }
        if permissions["settings"]:
            result["settings"] = settings
        return result

    # ------------------------------------------------------------------------------------------------ actions
    def _request(self, connection, grant, user_id, kind, job_id):
        ref = public_id()
        connection.execute(insert(schema.sync_requests).values(
            public_id=ref, job_id=job_id, group_id=grant.group.id, account_id=grant.id, requested_by=user_id,
            kind=kind, created_at=utcnow()))
        return ref

    def refresh(self, access, group_ref, account_ref, client):
        self._active()
        user = access.principal.user_id
        with self.database.transaction() as connection:
            grant = access.account(connection, group_ref, account_ref)
            settings = self.settings_of(connection, grant.group.id, grant.id)
            if not self._permissions(connection, grant, user, settings)["refresh"]:
                raise forbidden()
            if not grant.puuid:
                raise AuthError(409, "account_unavailable", ERRORS["account_unavailable"])
            self._limit(connection, "sync_request", user)
            job_id, created = self.database.enqueue(connection, "sync_account",
                                                    {"account_id": grant.id, "mode": "recent"},
                                                    priority=PRIORITY["recent"], dedupe_key=f"refresh:{grant.id}")
            ref = self._request(connection, grant, user, "refresh", job_id)
            audit.record(connection, "sync.refresh_requested", actor=user, group=grant.group.id, target_kind="account",
                         target_ref=grant.public_id, client_ref=client.ref, details={"joined_existing": not created})
        return {"request": ref, "joined_existing": not created}

    def backfill(self, access, group_ref, account_ref, matches, client):
        self._active()
        user = access.principal.user_id
        with self.database.transaction() as connection:
            grant = access.account(connection, group_ref, account_ref)
            if grant.group.role != "admin":
                raise forbidden()
            settings = self.settings_of(connection, grant.group.id, grant.id)
            if not settings["enabled"]:
                raise AuthError(409, "sync_disabled", "Synchronization is disabled for this account.")
            limit = min(int(settings["backfill_max_matches"]), self.config.sync_backfill_cap)
            if not 1 <= int(matches) <= limit:
                raise invalid_request(f"Backfill depth must be between 1 and {limit} matches.")
            if not grant.puuid:
                raise AuthError(409, "account_unavailable", ERRORS["account_unavailable"])
            self._limit(connection, "sync_backfill", user)
            state = connection.execute(select(schema.sync_accounts.c.backfill_offset).where(
                schema.sync_accounts.c.account_id == grant.id)).scalar()
            s = schema.sync_accounts
            self.database.insert_ignore(connection, s, [{"account_id": grant.id, "state": "idle", "updated_at": utcnow()}])
            connection.execute(update(s).where(s.c.account_id == grant.id).values(
                backfill_target=int(matches), updated_at=utcnow(),
                backfill_state="limit" if state is not None and int(matches) <= state else "running"))
            job_id, created = self.database.enqueue(connection, "sync_backfill",
                                                    {"account_id": grant.id, "target": int(matches)},
                                                    priority=PRIORITY["backfill"], dedupe_key=f"backfill:{grant.id}")
            if not created:  # an earlier backfill is still running: it continues to the new target
                connection.execute(update(schema.jobs).where(schema.jobs.c.id == job_id).values(
                    payload={"account_id": grant.id, "target": int(matches)}))
            ref = self._request(connection, grant, user, "backfill", job_id)
            audit.record(connection, "sync.backfill_requested", actor=user, group=grant.group.id, target_kind="account",
                         target_ref=grant.public_id, client_ref=client.ref, details={"matches": int(matches)})
        return {"request": ref, "joined_existing": not created, "target": int(matches)}

    def settings(self, access, group_ref, account_ref):
        with self.database.read() as connection:
            grant = access.account(connection, group_ref, account_ref)
            if grant.group.role != "admin":
                raise forbidden()
            return {**self.settings_of(connection, grant.group.id, grant.id),
                    "backfill_cap": self.config.sync_backfill_cap}

    def update_settings(self, access, group_ref, account_ref, changes, client):
        allowed = {"enabled": bool, "periodic": bool, "members_may_refresh": bool, "backfill_max_matches": int}
        clean = {key: value for key, value in changes.items() if key in allowed and value is not None}
        if "backfill_max_matches" in clean and not 0 <= clean["backfill_max_matches"] <= self.config.sync_backfill_cap:
            raise invalid_request(f"backfill_max_matches must be between 0 and {self.config.sync_backfill_cap}.")
        with self.database.transaction() as connection:
            grant = access.account(connection, group_ref, account_ref)
            if grant.group.role != "admin":
                raise forbidden()
            current = self.settings_of(connection, grant.group.id, grant.id)
            new = {**current, **clean}
            self.database.upsert(connection, schema.sync_group_settings, {
                "group_id": grant.group.id, "account_id": grant.id, **new,
                "updated_by": access.principal.user_id, "updated_at": utcnow()}, keys=("group_id", "account_id"))
            audit.record(connection, "sync.settings_changed", actor=access.principal.user_id, group=grant.group.id,
                         target_kind="account", target_ref=grant.public_id, client_ref=client.ref,
                         details={key: value for key, value in clean.items()})
        return {**new, "backfill_cap": self.config.sync_backfill_cap}

    def post_game(self, access, group_ref, account_ref, game, client):
        """The desktop reports that the signed-in League account finished a game."""
        self._active()
        user = access.principal.user_id
        now_ms = int(utcnow().timestamp() * 1000)
        start = int(game["game_start_ms"])
        if not now_ms - 24 * 3_600_000 <= start <= now_ms + 300_000:
            raise invalid_request("game_start_ms must be within the last 24 hours.")
        with self.database.transaction() as connection:
            grant = access.account(connection, group_ref, account_ref)
            if not self._verified_owner(connection, grant.id, user, grant.group.id):
                raise forbidden()
            settings = self.settings_of(connection, grant.group.id, grant.id)
            if not settings["enabled"]:
                raise AuthError(409, "sync_disabled", "Synchronization is disabled for this account.")
            if not grant.puuid:
                raise AuthError(409, "account_unavailable", ERRORS["account_unavailable"])
            self._limit(connection, "sync_post_game", user)
            expect = {"game_start_ms": start}
            for key in ("duration_s", "champion_id", "queue_id"):
                if game.get(key) is not None:
                    expect[key] = int(game[key])
            job_id, created = self.database.enqueue(
                connection, "sync_account", {"account_id": grant.id, "mode": "post_game", "expect": expect},
                priority=PRIORITY["post_game"], dedupe_key=f"post_game:{grant.id}:{start // 60000}")
            ref = self._request(connection, grant, user, "post_game", job_id)
            audit.record(connection, "sync.post_game", actor=user, group=grant.group.id, target_kind="account",
                         target_ref=grant.public_id, client_ref=client.ref, details={"joined_existing": not created})
        return {"request": ref, "joined_existing": not created}

    # ------------------------------------------------------------------------------------------------ requests
    def _request_row(self, connection, access, request_ref, *, write=False):
        r, j, a = schema.sync_requests, schema.jobs, schema.league_accounts
        row = connection.execute(select(r.c.id, r.c.public_id, r.c.kind, r.c.created_at, r.c.requested_by,
                                        r.c.group_id, r.c.job_id, a.c.public_id.label("account"), j.c.state,
                                        j.c.result, j.c.error, j.c.not_before, j.c.payload, j.c.updated_at)
                                 .select_from(r.join(j, j.c.id == r.c.job_id).join(a, a.c.id == r.c.account_id))
                                 .where(r.c.public_id == request_ref)).mappings().first() \
            if isinstance(request_ref, str) else None
        if row is None:
            raise not_found()
        grants = {grant.id: grant for grant in access.groups}
        grant = grants.get(row["group_id"])
        mine = row["requested_by"] == access.principal.user_id
        if grant is None or not (mine or grant.role == "admin"):
            raise not_found()
        return row

    def request(self, access, request_ref):
        with self.database.read() as connection:
            row = self._request_row(connection, access, request_ref)
        return _request_view(row)

    def cancel(self, access, request_ref, client):
        from riftlab.server.worker import cancel as cancel_job
        with self.database.read() as connection:
            row = self._request_row(connection, access, request_ref)
        if row["state"] in ("queued", "running"):
            cancel_job(self.database, row["job_id"])
        with self.database.transaction() as connection:
            audit.record(connection, "sync.cancelled", actor=access.principal.user_id, group=row["group_id"],
                         target_kind="sync_request", target_ref=row["public_id"], client_ref=client.ref)
            row = self._request_row(connection, access, request_ref)
        return _request_view(row)

    def my_requests(self, access, *, limit=20):
        r, j, a = schema.sync_requests, schema.jobs, schema.league_accounts
        groups = [grant.id for grant in access.groups]
        if not groups:
            return []
        with self.database.read() as connection:
            rows = connection.execute(select(r.c.id, r.c.public_id, r.c.kind, r.c.created_at, r.c.requested_by,
                                             r.c.group_id, r.c.job_id, a.c.public_id.label("account"), j.c.state,
                                             j.c.result, j.c.error, j.c.not_before, j.c.payload, j.c.updated_at)
                                      .select_from(r.join(j, j.c.id == r.c.job_id).join(a, a.c.id == r.c.account_id))
                                      .where(r.c.requested_by == access.principal.user_id, r.c.group_id.in_(groups))
                                      .order_by(r.c.id.desc()).limit(limit)).mappings().all()
        return [_request_view(row) for row in rows]

    # ------------------------------------------------------------------------------------------------ admin
    def overview(self, access, group_ref):
        grant = access.admin(group_ref)
        a, ga, s, j, hb = (schema.league_accounts, schema.group_league_accounts, schema.sync_accounts, schema.jobs,
                           schema.worker_heartbeat)
        with self.database.read() as connection:
            rows = connection.execute(select(a.c.id, a.c.public_id, a.c.riot_id, s.c.state, s.c.last_success_at,
                                             s.c.last_error_kind, s.c.retry_count, s.c.backfill_state)
                                      .select_from(ga.join(a, a.c.id == ga.c.account_id)
                                                   .outerjoin(s, s.c.account_id == a.c.id))
                                      .where(ga.c.group_id == grant.id, ga.c.status == "tracked")
                                      .order_by(a.c.riot_id)).mappings().all()
            queue = connection.execute(select(j.c.kind, j.c.state, func.count()).where(
                j.c.kind.like("sync_%"), j.c.state.in_(("queued", "running"))).group_by(j.c.kind, j.c.state)).all()
            beat = connection.execute(select(func.max(hb.c.beat_at))).scalar()
            oldest = connection.execute(select(func.min(j.c.created_at)).where(
                j.c.kind.like("sync_%"), j.c.state == "queued")).scalar()
            retries = connection.execute(select(func.count()).select_from(schema.sync_resource_retries)).scalar()
        budget = Budget.from_config(self.database, self.config)
        return {
            "collection": self.mode(),
            "accounts": [{"id": row["public_id"], "riot_id": row["riot_id"], "state": row["state"] or "never",
                          "last_success_at": _iso(row["last_success_at"]),
                          "error": row["last_error_kind"], "retry_count": row["retry_count"] or 0,
                          "backfill": row["backfill_state"] or "none"} for row in rows],
            "queue": [{"kind": kind, "state": state, "count": count} for kind, state, count in queue],
            "oldest_queued_at": _iso(oldest),
            "resources_waiting_for_riot": retries,
            "worker_last_seen_at": _iso(beat),
            "rate_budget": budget.diagnostics(),
        }


def _job_label(job):
    if job["kind"] == "sync_account":
        return (job["payload"] or {}).get("mode", "refresh")
    return {"sync_backfill": "backfill", "sync_timelines": "timelines", "sync_derive": "analytics"}.get(job["kind"],
                                                                                                        "other")


def _request_view(row):
    payload = row["payload"] or {}
    result = row["result"] or {}
    state = row["state"]
    if state == "queued" and payload.get("_waits"):
        state = "waiting_for_riot"
    elif state == "queued" and payload.get("_failures"):
        state = "retrying"
    view = {"id": row["public_id"], "kind": row["kind"], "account": row["account"], "state": state,
            "created_at": _iso(row["created_at"]), "updated_at": _iso(row["updated_at"]),
            "next_check_at": _iso(row["not_before"]) if row["state"] == "queued" else None}
    if row["kind"] == "post_game":
        view["checks"] = {"done": int(payload.get("_waits", 0)), "max": len(POST_GAME_DELAYS) + 1}
    if row["state"] == "done":
        keep = ("new_matches", "details_stored", "timelines_stored", "missing", "status", "match_id", "timeline",
                "imported", "offset")
        view["result"] = {key: result.get(key) for key in keep if key in result}
    if row["state"] == "failed":
        kind = (row["error"] or "").split(":", 1)[0]
        view["error"] = {"kind": kind if kind in ERRORS else "failed", "message": ERRORS.get(kind, "Synchronization failed.")}
    return view
