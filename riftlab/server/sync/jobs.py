"""Synchronization jobs on the existing worker queue (one collection system; no second scheduler or fetch loop).

Kinds and priorities (lower runs first; ``RIFTLAB_URGENT_PRIORITY`` = 3 keeps 1-3 running when the host is busy):

=================  ========  =================================================================================
kind / mode        priority  work
=================  ========  =================================================================================
sync_account post_game  1    newest IDs since shortly before the game, fetch, reconcile the finished game
sync_account recent     2    user-requested refresh: new IDs until known history is reached, fetch them
sync_account periodic   3    the same, scheduled for enabled tracked accounts
sync_timelines          4    details/timelines Riot had not published yet (bounded retry schedule)
sync_backfill           5    older history in bounded slices; yields to more urgent work between matches
sync_derive        inherits  incremental Duo Lab index and match summaries for the affected owners
(population)            6    reserved, not implemented (population collection is out of scope)
=================  ========  =================================================================================

Guarantees:

* **No redundant Match-V5 requests.** Before fetching, a resource that is already stored is skipped (whoever fetched
  it: another friend's sync, an archive import). A per-match lease makes two jobs that discover the same match at
  the same time fetch it once. Requests for the same account share one queued job (``dedupe_key``).
* **One sync per account at a time** (account lease); the lease holder is the job, so recovery releases it.
* **Failures are classified.** Rate limits defer without counting as failures; network, Riot-side and integrity
  failures retry with exponential backoff and jitter up to ``FAILURE_DELAYS`` and then fail with a clear reason;
  a key problem (401/403) fails at once. Missing (404) details or timelines are *not* failures: they are scheduled
  for ``sync_timelines`` on ``RESOURCE_DELAYS`` and the job succeeds with what is available.
* **Cancellation** is checked between matches. **Restarts** resume naturally: progress (discoveries, stored
  resources, backfill offset) is committed as it happens and the worker requeues interrupted jobs.
"""

from __future__ import annotations

from datetime import timedelta
import logging
import random
import time

from sqlalchemy import and_, func, or_, select, update

from riftlab.server import resources as host
from riftlab.server.db import schema, utcnow
from riftlab.server.logs import event
from riftlab.server.sync import ingest
from riftlab.server.sync.riot_api import (CollectionDisabled, IntegrityFailure, NetworkFailure, NotFound, RateLimited,
                                          RiotApi, RiotAuthFailure, RiotUnavailable, collection_mode)

log = logging.getLogger("riftlab.sync")
PRIORITY = {"post_game": 1, "recent": 2, "periodic": 3, "timelines": 4, "backfill": 5, "population": 6}
LOCK_SECONDS = 900
FAILURE_DELAYS = (15, 60, 240, 900, 1800)
RESOURCE_DELAYS = (120, 600, 1800, 3600, 3 * 3600, 12 * 3600, 24 * 3600)
POST_GAME_DELAYS = (20, 40, 60, 90, 120, 180, 300, 300, 600, 600, 900)  # about 1 hour in total
START_WINDOW_MS = 6 * 60 * 1000        # reconcile: game start within 6 minutes of what the client observed
DURATION_TOLERANCE_S = 90              # and duration within 90 seconds
PAGES = {"post_game": 1, "recent": 5, "periodic": 2}
PAGE_SIZE = {"post_game": 5, "recent": 20, "periodic": 20}
OUTSTANDING_LIMIT = 100                # unfetched discoveries a refresh resumes per run (bounded work)


# ---------------------------------------------------------------------------------------------------- helpers
def account(connection, account_id):
    a = schema.league_accounts
    row = connection.execute(select(a.c.id, a.c.puuid, a.c.region, a.c.platform, a.c.riot_id)
                             .where(a.c.id == account_id)).mappings().first()
    return dict(row) if row else None


def set_state(database, account_id, **values):
    """Update an account's sync state (creating the row first, so partial updates never violate NOT NULL)."""
    s = schema.sync_accounts
    with database.transaction() as connection:
        database.insert_ignore(connection, s, [{"account_id": account_id, "state": "idle", "updated_at": utcnow()}])
        connection.execute(update(s).where(s.c.account_id == account_id).values(updated_at=utcnow(), **values))


def state_of(connection, account_id):
    s = schema.sync_accounts
    row = connection.execute(select(s).where(s.c.account_id == account_id)).mappings().first()
    return dict(row) if row else None


def lock(database, key, holder, seconds=LOCK_SECONDS):
    """Take or renew a lease. False if another live holder has it."""
    t = schema.sync_locks
    now = utcnow()
    with database.transaction() as connection:
        current = connection.execute(select(t.c.holder, t.c.expires_at).where(t.c.key == key)).first()
        if current is None:
            return database.insert_ignore(connection, t, [{"key": key, "holder": holder,
                                                           "expires_at": now + timedelta(seconds=seconds)}]) == 1
        from riftlab.server.auth import aware
        if current.holder != holder and aware(current.expires_at) > now:
            return False
        connection.execute(update(t).where(t.c.key == key, t.c.holder == current.holder)
                           .values(holder=holder, expires_at=now + timedelta(seconds=seconds)))
        return True


def unlock(database, key, holder):
    t = schema.sync_locks
    with database.transaction() as connection:
        connection.execute(t.delete().where(t.c.key == key, t.c.holder == holder))


def queue_derive(database, account_id, priority):
    with database.transaction() as connection:
        database.enqueue(connection, "sync_derive", {"account_id": account_id}, priority=priority,
                         dedupe_key=f"derive:{account_id}")


def owner_accounts(connection, owners):
    """League account ids for archive owners (puuid, region) - for derive jobs after shared-match changes."""
    a = schema.league_accounts
    if not owners:
        return []
    return list(connection.execute(select(a.c.id).where(or_(*[and_(a.c.puuid == p, a.c.region == r)
                                                               for p, r in owners]))).scalars())


def _jitter(seconds):
    return seconds * (0.75 + 0.5 * random.random())


class Context:
    """One running sync job: its account, Riot client, lease and counters."""

    def __init__(self, worker, job):
        self.worker, self.job, self.database = worker, job, worker.database
        self.payload = dict(job["payload"] or {})
        self.holder = f"job:{job['id']}"
        self.priority = job["priority"]
        self.started = time.monotonic()
        self.counts = {"requests_skipped_already_stored": 0, "details_stored": 0, "timelines_stored": 0,
                       "replaced": 0, "missing": 0}
        self.affected = set()

    def cancelled(self):
        return self.worker.cancel_requested(self.job["id"])

    def urgent_waiting(self):
        """A more urgent job is ready (or about to be): bulk work should end its slice."""
        j = schema.jobs
        soon = utcnow() + timedelta(seconds=30)
        with self.database.read() as connection:
            return connection.execute(select(func.count()).select_from(j).where(
                j.c.state == "queued", j.c.priority < self.priority, j.c.cancel_requested.is_(False),
                or_(j.c.not_before.is_(None), j.c.not_before <= soon))).scalar() > 0

    def fetch(self, api, acct, owner, match_id, kinds=ingest.KINDS, *, scheduled_ok=False):
        """Fetch what is missing for one match, exactly once across concurrent jobs. Resources on the delayed-
        availability schedule are skipped unless the caller is the timeline job (``scheduled_ok``)."""
        key = f"match:{match_id}"
        if not lock(self.database, key, self.holder, 120):
            from riftlab.server.worker import Deferred
            raise Deferred(_jitter(10), "match is being fetched by another job", self.payload)
        try:
            for kind in kinds:
                with self.database.read() as connection:
                    needed = ingest.needs_fetch(connection, match_id, kind)
                if needed and not scheduled_ok and (match_id, kind) in _retrying(self.database, [match_id]):
                    continue  # another job already learned Riot does not have it yet
                if not needed:
                    self.counts["requests_skipped_already_stored"] += 1
                    continue
                try:
                    raw = (api.detail if kind == "detail" else api.timeline)(acct["region"], match_id,
                                                                             priority=self.priority)
                except NotFound:
                    ingest.mark_missing(self.database, match_id, kind)
                    ingest.schedule_retry(self.database, match_id, kind, acct["id"], "not_available",
                                          delays=RESOURCE_DELAYS)
                    self.counts["missing"] += 1
                    if kind == "detail":
                        break  # without a detail a timeline cannot be verified for this account yet
                    continue
                outcome, affected = ingest.store(self.database, match_id, kind, raw, owner=owner)
                self.affected |= affected
                if outcome == "replaced":
                    self.counts["replaced"] += 1
                if outcome in ("stored", "replaced"):
                    self.counts[f"{kind}s_stored"] += 1
        finally:
            unlock(self.database, key, self.holder)

    def result(self, **extra):
        return {**self.counts, **extra, "seconds": round(time.monotonic() - self.started, 3)}


def run(worker, job, body, *, account_id, lock_account=True):
    """Common frame: Riot client, account lease, state bookkeeping and failure classification."""
    from riftlab.server.worker import CANCELLED, Deferred, Terminal
    ctx = Context(worker, job)
    database = ctx.database
    with database.read() as connection:
        acct = account(connection, account_id) if account_id is not None else None
    if account_id is not None and (acct is None or not acct["puuid"]):
        raise Terminal("account_unavailable", "The account is not registered with a verified PUUID.")
    try:
        api = RiotApi(worker.config, database, transport=getattr(worker, "riot_transport", None))  # tests: mock
    except CollectionDisabled as error:
        if account_id is not None:
            set_state(database, account_id, state="error", last_error_kind="collection_disabled",
                      last_error_at=utcnow())
        raise Terminal("collection_disabled", str(error)) from None
    account_key = f"account:{account_id}"
    try:
        if lock_account and account_id is not None and not lock(database, account_key, ctx.holder):
            raise Deferred(_jitter(15), "another synchronization of this account is running", ctx.payload)
        if account_id is not None:
            set_state(database, account_id, state="running", last_attempt_at=utcnow())
        try:
            result = body(ctx, api, acct)
        except RateLimited as error:
            wait = max(1.0, error.retry_after or 60)
            if account_id is not None:
                set_state(database, account_id, state="retrying", next_retry_at=utcnow() + timedelta(seconds=wait),
                          last_error_kind="rate_limited", last_error_at=utcnow())
            raise Deferred(wait + random.random(), "Riot rate budget", ctx.payload) from None
        except (NetworkFailure, RiotUnavailable, IntegrityFailure) as error:
            failures = int(ctx.payload.get("_failures", 0)) + 1
            if failures > len(FAILURE_DELAYS):
                if account_id is not None:
                    set_state(database, account_id, state="error", last_error_kind=error.kind, last_error_at=utcnow(),
                              retry_count=failures - 1, next_retry_at=None)
                raise Terminal(error.kind, f"gave up after {failures - 1} retries: {error}") from None
            delay = _jitter(FAILURE_DELAYS[failures - 1])
            if error.retry_after:
                delay = max(delay, error.retry_after)
            if account_id is not None:
                set_state(database, account_id, state="retrying", retry_count=failures, last_error_kind=error.kind,
                          last_error_at=utcnow(), next_retry_at=utcnow() + timedelta(seconds=delay))
            event(log, "sync retry scheduled", logging.WARNING, job_id=job["id"], kind=error.kind, attempt=failures)
            raise Deferred(delay, error.kind, {**ctx.payload, "_failures": failures}) from None
        except RiotAuthFailure as error:
            if account_id is not None:
                set_state(database, account_id, state="error", last_error_kind=error.kind, last_error_at=utcnow())
            raise Terminal(error.kind, str(error)) from None
        finally:
            if ctx.affected:
                with database.read() as connection:
                    others = owner_accounts(connection, ctx.affected)
                for other in others:
                    queue_derive(database, other, ctx.priority)
        if result is CANCELLED:
            if account_id is not None:
                set_state(database, account_id, state="idle")
            return CANCELLED
        return result
    finally:
        if lock_account and account_id is not None:
            unlock(database, account_key, ctx.holder)
        api.close()


# ---------------------------------------------------------------------------------------------------- handlers
def sync_account(worker, job):
    payload = job["payload"] or {}
    mode = payload.get("mode")
    if mode not in PAGES:
        from riftlab.server.worker import Terminal
        raise Terminal("bad_payload", "Unknown synchronization mode.")
    return run(worker, job, lambda ctx, api, acct: _account_body(ctx, api, acct, mode),
               account_id=int(payload.get("account_id", 0)))


def _account_body(ctx, api, acct, mode):
    from riftlab.server.worker import CANCELLED, Deferred
    database = ctx.database
    with database.transaction() as connection:
        owner = ingest.archive_owner(database, connection, acct)
    expect = ctx.payload.get("expect") or {}
    start_time = None
    if mode == "post_game" and expect.get("game_start_ms"):
        start_time = int(expect["game_start_ms"]) // 1000 - 3600
    new_ids, seen = [], []
    for page in range(PAGES[mode]):
        ids = api.match_ids(acct["region"], acct["puuid"], start=page * PAGE_SIZE[mode], count=PAGE_SIZE[mode],
                            start_time=start_time, priority=ctx.priority)
        seen += ids
        with database.transaction() as connection:
            new = ingest.discover(database, connection, owner, ids)
        new_ids += new
        if len(new) < len(ids) or len(ids) < PAGE_SIZE[mode]:
            break  # reached already known history: incremental discovery stops here
    if new_ids:
        ctx.affected.add(owner)
    with database.read() as connection:
        # This run's IDs plus anything discovered earlier and not fetched yet (an interrupted or deferred run,
        # a restart): resuming never depends on Riot listing the same IDs again.
        outstanding = ingest.outstanding(connection, owner, limit=OUTSTANDING_LIMIT)
        pending = [match_id for match_id in dict.fromkeys(seen + outstanding)
                   if ingest.needs_fetch(connection, match_id, "detail")
                   or ingest.needs_fetch(connection, match_id, "timeline")]
    retrying = _retrying(database, pending)
    for match_id in pending:
        if ctx.cancelled():
            return CANCELLED
        kinds = [kind for kind in ingest.KINDS if (match_id, kind) not in retrying]
        if kinds:
            ctx.fetch(api, acct, owner, match_id, kinds)
    with database.read() as connection:
        newest = connection.execute(
            select(schema.matches.c.match_id, schema.matches.c.started_ms)
            .select_from(schema.discoveries.join(schema.matches,
                                                 schema.matches.c.match_id == schema.discoveries.c.match_id))
            .where(schema.discoveries.c.puuid == owner[0], schema.discoveries.c.region == owner[1])
            .order_by(schema.matches.c.started_ms.desc()).limit(1)).first()
        cover = ingest.coverage(connection, owner)
    set_state(database, acct["id"], state="idle", last_success_at=utcnow(), last_new_matches=len(new_ids),
              newest_match_id=newest.match_id if newest else None, newest_started_ms=newest.started_ms if newest else None,
              oldest_started_ms=cover["oldest_started_ms"], retry_count=0, next_retry_at=None, last_error_kind=None)
    queue_derive(database, acct["id"], ctx.priority)
    extra = {"mode": mode, "new_matches": len(new_ids), "ids_seen": len(seen)}
    if mode == "post_game":
        found = reconcile(database, owner, expect)
        if found is None:
            waits = int(ctx.payload.get("_waits", 0))
            if waits < len(POST_GAME_DELAYS):
                raise Deferred(POST_GAME_DELAYS[waits], "waiting for Match-V5", {**ctx.payload, "_waits": waits + 1})
            extra.update(status="not_yet_available", match_id=None)
        else:
            extra.update(status="verified", **found)
    return ctx.result(**extra)


def _retrying(database, match_ids):
    """Resources on the delayed-availability schedule (due or not) are left to ``sync_timelines``, so refreshes never
    repeat a request Riot already answered with 404."""
    t = schema.sync_resource_retries
    if not match_ids:
        return set()
    with database.read() as connection:
        return {tuple(row) for row in connection.execute(select(t.c.match_id, t.c.kind).where(
            t.c.match_id.in_(match_ids)))}


def reconcile(database, owner, expect):
    """The finished game, identified by verified identifiers: the owner's PUUID in the stored detail, the champion
    (when the client reported one) and the start time / duration within tolerance. None if not available yet."""
    d, m, p, r = schema.discoveries, schema.matches, schema.participants, schema.resources
    start = expect.get("game_start_ms")
    if not start:
        return None
    query = (select(m.c.match_id, m.c.started_ms, m.c.duration_seconds, p.c.champion_id, p.c.champion_name)
             .select_from(d.join(m, m.c.match_id == d.c.match_id)
                          .join(p, and_(p.c.match_id == m.c.match_id, p.c.puuid == owner[0])))
             .where(d.c.puuid == owner[0], d.c.region == owner[1],
                    m.c.started_ms.between(int(start) - START_WINDOW_MS, int(start) + START_WINDOW_MS)))
    with database.read() as connection:
        rows = connection.execute(query).mappings().all()
        best = None
        for row in rows:
            if expect.get("champion_id") and row["champion_id"] != int(expect["champion_id"]):
                continue
            if expect.get("duration_s") and row["duration_seconds"] is not None and \
                    abs(row["duration_seconds"] - float(expect["duration_s"])) > DURATION_TOLERANCE_S:
                continue
            distance = abs(row["started_ms"] - int(start))
            if best is None or distance < best[0]:
                best = (distance, row)
        if best is None:
            return None
        timeline = connection.execute(select(r.c.status).where(r.c.match_id == best[1]["match_id"],
                                                                r.c.kind == "timeline")).scalar()
    return {"match_id": best[1]["match_id"], "timeline": timeline or "pending"}


def sync_timelines(worker, job):
    """Retry details and timelines that were not available, oldest due first, in a bounded batch."""
    from riftlab.server.worker import CANCELLED
    t = schema.sync_resource_retries
    batch = int((job["payload"] or {}).get("batch", 20))

    def body(ctx, _api, _acct):
        with ctx.database.read() as connection:
            due = connection.execute(select(t.c.match_id, t.c.kind, t.c.account_id).where(t.c.next_at <= utcnow())
                                     .order_by(t.c.next_at).limit(batch)).all()
        if True:
            for match_id, kind, account_id in due:
                if ctx.cancelled():
                    return CANCELLED
                if ctx.urgent_waiting():
                    break
                with ctx.database.read() as connection:
                    acct = account(connection, account_id)
                if acct is None or not acct["puuid"]:
                    continue
                if kind == "timeline":
                    with ctx.database.read() as connection:
                        if ingest.needs_fetch(connection, match_id, "detail"):
                            continue  # the detail comes first (it is on the schedule too)
                ctx.fetch(_api, acct, (acct["puuid"], acct["region"]), match_id, (kind,), scheduled_ok=True)
        return ctx.result(due=len(due))

    return run(worker, job, body, account_id=None, lock_account=False)


def sync_backfill(worker, job):
    payload = job["payload"] or {}
    return run(worker, job, lambda ctx, api, acct: _backfill_body(ctx, api, acct),
               account_id=int(payload.get("account_id", 0)))


def _backfill_body(ctx, api, acct):
    from riftlab.server.worker import CANCELLED, Deferred
    database, config = ctx.database, ctx.worker.config
    target = int(ctx.payload.get("target", 0))
    slice_size = config.sync_backfill_slice
    with database.transaction() as connection:
        owner = ingest.archive_owner(database, connection, acct)
        state = state_of(connection, acct["id"]) or {}
    offset = int(state.get("backfill_offset") or 0)
    imported = int(state.get("backfill_imported") or 0)
    d, r = schema.discoveries, schema.resources
    with database.read() as connection:  # history discovered earlier but not fetched yet (oldest last)
        pending = list(connection.execute(
            select(d.c.match_id).distinct().select_from(d.join(r, r.c.match_id == d.c.match_id))
            .where(d.c.puuid == owner[0], d.c.region == owner[1], r.c.status == "pending")
            .order_by(d.c.match_id.desc()).limit(slice_size)).scalars())
    if not pending:
        if state.get("backfill_state") == "complete":
            set_state(database, acct["id"], state="idle")
            return ctx.result(status="complete", offset=offset, imported=imported)
        if offset >= target:
            set_state(database, acct["id"], backfill_state="limit", state="idle")
            return ctx.result(status="limit", offset=offset, imported=imported)
        count = min(100, target - offset)
        ids = api.match_ids(acct["region"], acct["puuid"], start=offset, count=count, priority=ctx.priority)
        with database.transaction() as connection:
            new = ingest.discover(database, connection, owner, ids)
        if new:
            ctx.affected.add(owner)
        offset += len(ids)
        set_state(database, acct["id"], backfill_offset=offset, backfill_state="running")
        if len(ids) < count:
            set_state(database, acct["id"], backfill_state="complete", state="idle")
            if not new:
                return ctx.result(status="complete", offset=offset, imported=imported)
        raise Deferred(0, "next backfill slice", ctx.payload)
    for index, match_id in enumerate(pending):
        if ctx.cancelled():
            set_state(database, acct["id"], backfill_state="paused", state="idle")
            return CANCELLED
        if index and (ctx.urgent_waiting() or not host.bulk_allowed(config)[0]):
            reason = "yield to urgent work" if ctx.urgent_waiting() else "host busy"
            set_state(database, acct["id"], backfill_imported=imported)
            raise Deferred(0 if reason.startswith("yield") else 60, reason, ctx.payload)
        before = ctx.counts["details_stored"]
        ctx.fetch(api, acct, owner, match_id)
        imported += ctx.counts["details_stored"] - before
        set_state(database, acct["id"], backfill_imported=imported)
    raise Deferred(0, "next backfill slice", ctx.payload)


def sync_derive(worker, job):
    """Incremental analytics for one account after new or changed matches: Duo Lab index (new matches only), match
    summaries (only matches whose fingerprints changed). Team Lab and every cached analytics result are invalidated
    by the owner's cache generation, already bumped in the ingest transaction, and recomputed on demand."""
    from riftlab.server.analytics_service import ServerDerivedCache, owner_settings
    from riftlab.server import teammates
    from riftlab.server.worker import CANCELLED
    started = time.monotonic()
    account_id = int((job["payload"] or {}).get("account_id", 0))
    with worker.database.read() as connection:
        acct = account(connection, account_id)
        archived = connection.execute(select(schema.accounts.c.riot_id, schema.accounts.c.platform).where(
            schema.accounts.c.puuid == (acct or {}).get("puuid"),
            schema.accounts.c.region == (acct or {}).get("region"))).first() if acct else None
    if acct is None or archived is None:
        return {"skipped": "account has no archive yet"}
    cancel = lambda: worker.cancel_requested(job["id"])
    duo = teammates.regenerate(worker.database, (acct["puuid"], acct["region"]), cancel=cancel)
    summaries = ServerDerivedCache(worker.database).refresh(
        owner_settings(archived.riot_id, acct["region"], archived.platform), batch=25, cancel=cancel)
    if cancel():
        return CANCELLED
    return {"duo_matches_indexed": duo["matches_indexed"], "summaries_built": summaries["built"],
            "summaries_unchanged": summaries.get("unchanged"), "seconds": round(time.monotonic() - started, 3)}


# ---------------------------------------------------------------------------------------------------- scheduling
def eligible_accounts(connection, *, periodic=False):
    """Tracked accounts with a PUUID whose synchronization is enabled in at least one group."""
    a, ga, st = schema.league_accounts, schema.group_league_accounts, schema.sync_group_settings
    enabled = func.coalesce(st.c.enabled, True)
    query = (select(a.c.id).distinct().select_from(
        ga.join(a, a.c.id == ga.c.account_id)
          .outerjoin(st, and_(st.c.group_id == ga.c.group_id, st.c.account_id == ga.c.account_id)))
        .where(ga.c.status == "tracked", a.c.puuid.is_not(None), enabled.is_(True)))
    if periodic:
        query = query.where(func.coalesce(st.c.periodic, True).is_(True))
    return list(connection.execute(query).scalars())


def schedule_periodic(worker):
    """Called by the worker's scheduler thread. Enqueues (deduplicated) periodic refreshes that are due and the
    delayed-resource retries. Does nothing unless collection is active."""
    config, database = worker.config, worker.database
    if collection_mode(config, database) not in ("mock", "live"):
        return 0
    queued = 0
    with database.transaction() as connection:
        t = schema.sync_resource_retries
        if connection.execute(select(func.count()).select_from(t).where(t.c.next_at <= utcnow())).scalar():
            _, created = database.enqueue(connection, "sync_timelines", {}, priority=PRIORITY["timelines"],
                                          dedupe_key="timelines")
            queued += created
        if config.sync_periodic_minutes:
            due = utcnow() - timedelta(minutes=config.sync_periodic_minutes)
            s = schema.sync_accounts
            for account_id in eligible_accounts(connection, periodic=True):
                last = connection.execute(select(s.c.last_attempt_at).where(s.c.account_id == account_id)).scalar()
                from riftlab.server.auth import aware
                if last is not None and aware(last) > due:
                    continue
                _, created = database.enqueue(connection, "sync_account", {"account_id": account_id, "mode": "periodic"},
                                              priority=PRIORITY["periodic"], dedupe_key=f"refresh:{account_id}")
                queued += created
    return queued


def resolve_account(worker, job):
    """Resolve a group admin's requested Riot ID with Account-V1 and start tracking it (operator-approved).

    Runs only in the worker (the only holder of the Riot key) and only while collection is active. The placeholder
    request becomes the tracked account; if the PUUID is already known, that account is tracked instead and the
    placeholder is closed. A first ``recent`` synchronization is queued."""
    from riftlab.server.auth import audit, operator
    from riftlab.server.worker import Terminal
    payload = job["payload"] or {}
    a, ga = schema.league_accounts, schema.group_league_accounts
    with worker.database.read() as connection:
        request = connection.execute(select(a.c.id, a.c.public_id, a.c.riot_id, a.c.region)
                                     .select_from(ga.join(a, a.c.id == ga.c.account_id))
                                     .where(ga.c.group_id == int(payload.get("group_id", 0)),
                                            a.c.id == int(payload.get("account_id", 0)),
                                            ga.c.status == "requested")).first()
    if request is None:
        raise Terminal("not_found", "No pending account request with that id.")
    name, _, tag = (request.riot_id or "").partition("#")
    group_id = int(payload["group_id"])

    def body(ctx, api, _acct):
        found = api.account_by_riot_id(request.region, name, tag, priority=PRIORITY["recent"])
        if found is None:
            raise Terminal("riot_id_unknown", "Riot has no account with that Riot ID; check the spelling and tag.")
        with ctx.database.transaction() as connection:
            now = utcnow()
            existing = connection.execute(select(a.c.id, a.c.public_id).where(
                a.c.puuid == found["puuid"], a.c.region == request.region)).first()
            if existing is None:
                connection.execute(update(a).where(a.c.id == request.id).values(
                    puuid=found["puuid"], riot_id=found["riot_id"], source="riot", updated_at=now))
                target, ref = request.id, request.public_id
            else:
                connection.execute(update(ga).where(ga.c.group_id == group_id, ga.c.account_id == request.id)
                                   .values(status="removed", updated_at=now))
                target, ref = existing.id, existing.public_id
                operator.move_links(connection, group_id, request.id, target)
            operator._seen_name(connection, target, found["riot_id"], now)
            operator._track(connection, group_id, target, ref, now)
            audit.record(connection, "account.resolved", group=group_id, target_kind="account", target_ref=ref,
                         details={"via": "account-v1"})
            ctx.database.enqueue(connection, "sync_account", {"account_id": target, "mode": "recent"},
                                 priority=PRIORITY["recent"], dedupe_key=f"refresh:{target}")
        return ctx.result(account=ref, merged=existing is not None)

    return run(worker, job, body, account_id=None)


HANDLERS = {"sync_account": sync_account, "sync_timelines": sync_timelines, "sync_backfill": sync_backfill,
            "sync_derive": sync_derive, "resolve_account": resolve_account}
