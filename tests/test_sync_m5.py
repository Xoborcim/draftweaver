"""M5 automatic match synchronization: synthetic Riot service only, never a real Riot request.

Every test runs on SQLite and PostgreSQL (the ``database`` fixture). The synthetic Riot service
(``riftlab.server.sync.mock_riot``) enforces Riot-like rate limits, counts every request per endpoint and match, and
injects faults (429 with Retry-After, 5xx, connection resets, corrupt payloads, delayed publication).
"""

from __future__ import annotations

from datetime import timedelta
import json
import logging
from pathlib import Path
import tempfile
import threading
import time

import pytest
from sqlalchemy import func, select, update

from riftlab.server import fixtures
from riftlab.server.auth import operator
from riftlab.server.config import ServerConfig
from riftlab.server.db import schema, utcnow
from riftlab.server.sync import ingest
from riftlab.server.sync.jobs import PRIORITY, schedule_periodic
from riftlab.server.sync.limiter import Budget
from riftlab.server.sync.mock_riot import MockRiot
from riftlab.server.sync.riot_api import MOCK_TOKEN, CollectionDisabled, RiotApi, collection_mode
from riftlab.server.worker import Worker

from test_server_m3 import PASSWORD, World

MOCK_URL = "http://mock-riot.test"
OWNER, FRIEND = fixtures.OWNER_PUUID, fixtures.FRIENDS[0][1]
TEST_LIMITS = "500:1,20000:120"  # generous so tests are fast; the budget tests use the personal-key defaults
FAKE_KEY = "RGAPI-00000000-1111-2222-3333-444444444444"


class Clock:
    def __init__(self):
        self.now = time.time()

    def __call__(self):
        return self.now


def worker_config(database, **extra):
    secrets = Path(tempfile.mkdtemp())
    values = dict(role="worker", database_url=database.engine.url.render_as_string(hide_password=False),
                  secrets_dir=secrets, data_dir=secrets, riot_collection="mock", riot_mock_url=MOCK_URL,
                  retry_delays=(0.0, 0.0, 0.0), worker_stale_seconds=5.0, riot_app_limits=TEST_LIMITS)
    values.update(extra)
    return ServerConfig(**values)


class Sync:
    """A group with tracked synthetic accounts, the API, a worker and the synthetic Riot service."""

    def __init__(self, database, *, matches=24, friends=1, **config):
        self.database = database
        self.clock = Clock()
        self.mock = MockRiot(matches=matches, social=True, clock=self.clock, app_limits=((500, 1), (20000, 120)))
        self.world = World(database, riot_collection="mock", riot_mock_url=MOCK_URL,
                           **{k: v for k, v in config.items() if k.startswith("sync_")})
        self.group, self.admin = self.world.bootstrap()
        now = time.time()
        people = [(OWNER, fixtures.OWNER_RIOT_ID)] + [(puuid, f"{name}#TEST") for name, puuid in
                                                      fixtures.FRIENDS[:friends]]
        with database.transaction() as connection:
            database.insert_ignore(connection, schema.accounts, [
                {"puuid": puuid, "region": "americas", "riot_id": riot_id, "platform": "NA1", "resolved_at": now}
                for puuid, riot_id in people])
        self.refs = [operator.attach_account(database, group_ref=self.group, puuid=puuid)["account"]
                     for puuid, _ in people]
        with database.read() as connection:
            self.ids = {row.public_id: row.id for row in connection.execute(select(schema.league_accounts))}
        self.worker = Worker(worker_config(database, **config), database)
        self.worker.riot_transport = self.mock.transport()

    @property
    def owner(self):
        return self.refs[0]

    @property
    def friend(self):
        return self.refs[1]

    def call(self, method, path, token=None, **kwargs):
        return self.world.call(method, path, token or self.admin, **kwargs)

    def refresh(self, ref=None, token=None):
        response = self.call("POST", f"/v1/groups/{self.group}/accounts/{ref or self.owner}/sync/refresh", token)
        assert response.status_code == 202, response.text
        return response.json()

    def status(self, ref=None, token=None):
        response = self.call("GET", f"/v1/groups/{self.group}/accounts/{ref or self.owner}/sync", token)
        assert response.status_code == 200, response.text
        return response.json()

    def request(self, ref, token=None):
        return self.call("GET", f"/v1/sync/requests/{ref}", token).json()

    def drain(self, *, steps=400, fast_forward=True):
        """Run jobs until the queue is empty. ``fast_forward`` makes deferred jobs due at once (simulated time)."""
        for _ in range(steps):
            if fast_forward:
                self.release_cooldowns()
                with self.database.transaction() as connection:
                    connection.execute(update(schema.jobs).where(schema.jobs.c.state == "queued")
                                       .values(not_before=None))
            if not self.worker.run_once():
                return
        raise AssertionError("queue did not drain")

    def release_cooldowns(self):
        with self.database.transaction() as connection:
            connection.execute(update(schema.riot_rate_windows).values(cooldown_until=None))
            connection.execute(update(schema.sync_resource_retries).values(next_at=utcnow() - timedelta(seconds=1)))

    def jobs(self, **where):
        j = schema.jobs
        with self.database.read() as connection:
            query = select(j)
            for key, value in where.items():
                query = query.where(j.c[key] == value)
            return [dict(row) for row in connection.execute(query.order_by(j.c.id)).mappings()]

    def count(self, table, **where):
        with self.database.read() as connection:
            query = select(func.count()).select_from(table)
            for key, value in where.items():
                query = query.where(table.c[key] == value)
            return connection.execute(query).scalar()

    def discovered(self, puuid):
        return self.count(schema.discoveries, puuid=puuid)

    def verify_owner(self, ref, username="bob"):
        """A member who claimed ``ref`` and was verified by the admin (the M3 flow)."""
        token = self.world.member(self.admin, self.group, username)
        claim = self.call("POST", "/v1/me/accounts", token, json={"group": self.group, "account": ref})
        assert claim.status_code in (200, 201), claim.text
        verified = self.call("POST", f"/v1/groups/{self.group}/claims/{claim.json()['id']}/verify")
        assert verified.status_code in (200, 204), verified.text
        return token


@pytest.fixture
def sync(database):
    env = Sync(database)
    yield env
    env.world.client.close()


# ---------------------------------------------------------------------------------------------- discovery, dedupe
def test_initial_discovery_then_incremental_sync_requests_only_new_data(sync):
    first = sync.refresh()
    sync.drain()
    request = sync.request(first["request"])
    assert request["state"] == "done" and request["result"]["new_matches"] == 24
    assert request["result"]["details_stored"] == 24 and request["result"]["timelines_stored"] == 20
    assert sync.count(schema.matches) == 24 and sync.discovered(OWNER) == 24
    assert sync.mock.stats()["max_per_resource"] == 1  # every detail and timeline requested exactly once
    before = dict(sync.mock.requests)
    new = sync.mock.add_game(1)
    sync.refresh()
    sync.drain()
    delta = {key: count - before.get(key, 0) for key, count in sync.mock.requests.items() if count != before.get(key)}
    assert delta == {("ids", OWNER): 1, ("detail", new): 1, ("timeline", new): 1}, delta
    status = sync.status()
    assert status["latest_match"]["match_id"] == new and status["new_matches_last_run"] == 1
    assert status["state"] == "idle" and status["error"] is None and status["coverage"]["discovered"] == 25
    assert status["timelines"] == {"stored": 21, "of_matches_with_details": 25, "not_yet_available": 4, "invalid": 0}


def test_shared_matches_are_fetched_once_for_several_tracked_friends(sync):
    sync.refresh(sync.owner)
    sync.refresh(sync.friend)
    sync.drain()
    shared = [match_id for match_id, match in sync.mock.matches.items() if FRIEND in match["puuids"]]
    assert shared and sync.discovered(FRIEND) == len(shared)
    for match_id in shared:
        assert sync.mock.requests[("detail", match_id)] == 1
        assert sync.count(schema.matches, match_id=match_id) == 1
    assert sync.count(schema.raw_responses, kind="detail") == 24
    st = schema.owner_state
    with sync.database.read() as connection:
        generations = dict(connection.execute(select(st.c.owner_puuid, st.c.generation)).all())
    assert generations[OWNER] >= 1 and generations[FRIEND] >= 1  # both owners' caches were invalidated
    derives = [job for job in sync.jobs(kind="sync_derive") if job["state"] == "done"]
    assert {job["payload"]["account_id"] for job in derives} == set(sync.ids.values())


def test_concurrent_jobs_on_two_workers_never_fetch_a_match_twice(sync):
    second = Worker(worker_config(sync.database), sync.database)
    second.riot_transport = sync.mock.transport()
    sync.refresh(sync.owner)
    sync.refresh(sync.friend)
    errors = []

    def run(worker):
        try:
            for _ in range(200):
                with sync.database.transaction() as connection:
                    connection.execute(update(schema.jobs).where(schema.jobs.c.state == "queued").values(not_before=None))
                if not worker.run_once() and not sync.jobs(state="queued") and not sync.jobs(state="running"):
                    return
        except Exception as error:  # pragma: no cover - reported below
            errors.append(error)

    threads = [threading.Thread(target=run, args=(w,)) for w in (sync.worker, second)]
    [t.start() for t in threads]
    [t.join(120) for t in threads]
    assert not errors
    assert sync.mock.stats()["max_per_resource"] == 1
    assert sync.count(schema.matches) == 24 and all(job["state"] in ("done",) for job in sync.jobs())


def test_overlapping_requests_share_one_job(sync):
    bob = sync.verify_owner(sync.owner)
    first = sync.refresh()
    second = sync.refresh(token=bob)
    assert second["joined_existing"] and not first["joined_existing"]
    assert len(sync.jobs(kind="sync_account")) == 1
    sync.drain()
    assert sync.request(first["request"])["state"] == "done"
    assert sync.request(second["request"], bob)["state"] == "done"
    assert sync.mock.requests[("ids", OWNER)] == 2  # two pages of 20; never a second identical refresh


# ---------------------------------------------------------------------------------------------- queue
def test_priority_order_and_backfill_never_blocks_post_game(sync):
    db = sync.database
    with db.transaction() as connection:
        for kind, payload, priority in (("sync_backfill", {"account_id": 1, "target": 10}, 5),
                                        ("sync_timelines", {}, 4), ("sync_account", {"account_id": 1, "mode": "periodic"}, 3),
                                        ("sync_account", {"account_id": 1, "mode": "recent"}, 2),
                                        ("sync_account", {"account_id": 1, "mode": "post_game"}, 1)):
            db.enqueue(connection, kind, payload, priority=priority)
    order = []
    with db.transaction() as connection:
        while (job := db.claim_next_job(connection, "probe")) is not None:
            order.append(job["priority"])
    assert order == [1, 2, 3, 4, 5]
    assert PRIORITY == {"post_game": 1, "recent": 2, "periodic": 3, "timelines": 4, "backfill": 5, "population": 6}


def test_backfill_yields_between_matches_when_urgent_work_arrives(sync):
    sync.mock = MockRiot(matches=150, social=True, clock=sync.clock, app_limits=((500, 1), (20000, 120)))
    sync.worker.riot_transport = sync.mock.transport()
    response = sync.call("POST", f"/v1/groups/{sync.group}/accounts/{sync.owner}/sync/backfill", json={"matches": 150})
    assert response.status_code == 202, response.text
    sync.worker.run_once()  # lists the first 100 IDs (one request) and defers to the next slice
    sync.refresh()          # urgent work arrives while the backfill is in progress
    calls = []
    original = sync.worker.handlers["sync_account"]
    sync.worker.handlers["sync_account"] = lambda job: calls.append(job["id"]) or original(job)
    for _ in range(3):
        sync.worker.run_once()
    assert calls, "the user refresh ran before the backfill finished"
    backfill = sync.jobs(kind="sync_backfill")[0]
    assert backfill["state"] == "queued"  # still has slices left, preempted rather than blocking
    sync.drain()
    status = sync.status()
    assert status["backfill"]["state"] in ("limit", "complete") and sync.count(schema.matches) == 150


def test_resource_constraints_pause_bulk_work_but_not_post_game(sync, monkeypatch):
    from riftlab.server import resources
    monkeypatch.setattr(resources, "bulk_allowed", lambda config, signals=None: (False, "host load"))
    with sync.database.transaction() as connection:
        sync.database.enqueue(connection, "sync_backfill", {"account_id": 1, "target": 5}, priority=5)
        sync.database.enqueue(connection, "sync_account", {"account_id": 1, "mode": "recent"}, priority=2)
    while sync.worker.run_once():  # the refresh and its analytics update run; the backfill waits
        pass
    states = {job["kind"]: job["state"] for job in sync.jobs()}
    assert states["sync_account"] == "done" and states["sync_derive"] == "done" and states["sync_backfill"] == "queued"
    assert sync.jobs(kind="sync_backfill")[0]["attempts"] == 0


def test_cancellation_of_queued_and_running_work(sync):
    first = sync.refresh()
    cancelled = sync.call("POST", f"/v1/sync/requests/{first['request']}/cancel").json()
    assert cancelled["state"] == "cancelled" and sync.mock.stats()["requests"] == {}
    sync.mock = MockRiot(matches=60, social=True, clock=sync.clock, app_limits=((500, 1), (20000, 120)))
    sync.worker.riot_transport = sync.mock.transport()
    sync.call("POST", f"/v1/groups/{sync.group}/accounts/{sync.owner}/sync/backfill", json={"matches": 40})
    sync.worker.run_once()  # IDs listed
    job = sync.jobs(kind="sync_backfill")[0]
    original = sync.worker.cancel_requested
    seen = []

    def cancel_after_two(job_id):
        seen.append(job_id)
        return len(seen) > 2 or original(job_id)

    sync.worker.cancel_requested = cancel_after_two
    with sync.database.transaction() as connection:
        connection.execute(update(schema.jobs).where(schema.jobs.c.id == job["id"]).values(not_before=None))
    sync.worker.run_once()
    assert sync.jobs(kind="sync_backfill")[0]["state"] == "cancelled"
    assert 0 < sync.count(schema.matches) < 40  # stopped between matches; what was stored stays valid
    assert ingest_valid(sync.database)


def test_worker_crash_recovery_requeues_interrupted_work_and_releases_locks(sync):
    db = sync.database
    sync.refresh()
    with db.transaction() as connection:
        job = db.claim_next_job(connection, "dead-worker")
        db.upsert(connection, schema.worker_heartbeat, {"worker_id": "dead-worker", "version": "x", "state": "running",
                                                        "started_at": utcnow(), "beat_at": utcnow() - timedelta(minutes=5)},
                  keys=("worker_id",))
        db.insert_ignore(connection, schema.sync_locks, [{"key": "account:1", "holder": f"job:{job['id']}",
                                                          "expires_at": utcnow() + timedelta(minutes=10)}])
    assert sync.worker.recover_interrupted() == 1
    assert sync.jobs()[0]["state"] == "queued" and sync.count(schema.sync_locks) == 0
    sync.drain()
    assert sync.jobs(kind="sync_account")[0]["state"] == "done" and sync.count(schema.matches) == 24
    # a live worker's running job is never taken over
    sync.refresh()
    with db.transaction() as connection:
        db.claim_next_job(connection, sync.worker.worker_id)
    assert sync.worker.recover_interrupted() == 0


def test_restart_resumes_after_partial_progress_without_duplicates(sync):
    sync.mock.fault("detail", network=True, count=99, match_id=None)
    sync.refresh()
    with sync.database.transaction() as connection:
        connection.execute(update(schema.jobs).values(not_before=None))
    sync.worker.run_once()  # IDs discovered and committed, then the network fails
    assert sync.discovered(OWNER) == 24 and sync.count(schema.matches) == 0
    restarted = Worker(worker_config(sync.database), sync.database)  # a new process after a restart
    restarted.riot_transport = sync.mock.transport()
    sync.worker = restarted
    sync.mock.faults.clear()
    sync.drain()
    assert sync.count(schema.matches) == 24 and sync.discovered(OWNER) == 24
    # the failed attempts are retried, but no resource is downloaded twice and the IDs are not re-listed from scratch
    assert sync.mock.stats()["max_served_per_resource"] == 1


# ---------------------------------------------------------------------------------------------- Riot failures
def test_429_with_retry_after_defers_shares_the_cooldown_and_is_not_a_failure(sync):
    sync.mock.fault("ids", status=429, retry_after=7, limit_type="application")
    first = sync.refresh()
    sync.worker.run_once()
    job = sync.jobs()[0]
    assert job["state"] == "queued" and job["attempts"] == 0 and "_failures" not in job["payload"]
    assert job["not_before"] is not None
    status = sync.status()
    assert status["state"] == "retrying" and status["error"]["kind"] == "rate_limited" and status["retry"]["next_at"]
    budget = Budget.from_config(sync.database, sync.worker.config)
    assert 5 < budget.acquire("americas", "detail", 1) <= 8  # the whole application budget waits, any job
    overview = sync.call("GET", f"/v1/groups/{sync.group}/sync/overview").json()
    cooling = [row for row in overview["rate_budget"] if row["cooldown_seconds"]]
    assert cooling and cooling[0]["scope"] == "app" and cooling[0]["cooldown_reason"] == "rate_limited"
    sync.drain()
    assert sync.request(first["request"])["state"] == "done" and sync.status()["error"] is None


def test_method_429_cools_down_only_that_method(sync):
    sync.mock.fault("detail", status=429, retry_after=30, limit_type="method")
    sync.refresh()
    sync.worker.run_once()
    budget = Budget.from_config(sync.database, sync.worker.config)
    assert budget.acquire("americas", "detail", 1) > 20
    assert budget.acquire("americas", "timeline", 1) == 0.0


def test_shared_budget_uses_headers_reserves_headroom_and_spans_processes(database):
    clock = Clock()
    one = Budget(database, app_limits="10:1,40:120", reserve_fraction=0.2, clock=clock)
    two = Budget(database, app_limits="10:1,40:120", reserve_fraction=0.2, clock=clock)
    granted = [budget.acquire("europe", "detail", 5) for budget in (one, two) * 5]
    assert granted.count(0.0) == 8 and all(wait > 0 for wait in granted[8:])  # bulk stops at 80% of 10
    assert one.acquire("europe", "detail", 1) == 0.0 and two.acquire("europe", "detail", 2) == 0.0
    assert one.acquire("europe", "detail", 1) > 0  # urgent work used the reserve; the window is full
    clock.now += 1.01
    assert one.acquire("europe", "ids", 1) == 0.0  # a new 1-second window; the 120-second window still counts
    # Riot's headers replace the configured defaults and raise counts the server had not seen
    one.observe("europe", "ids", {"X-App-Rate-Limit": "20:1,100:120", "X-App-Rate-Limit-Count": "1:1,95:120",
                                  "X-Method-Rate-Limit": "2000:10", "X-Method-Rate-Limit-Count": "1:10"})
    rows = {(row["scope"], row["period_seconds"]): row for row in one.diagnostics()}
    assert rows[("app", 120)]["capacity"] == 100 and rows[("app", 120)]["source"] == "header"
    assert rows[("app", 120)]["used"] == 95 and rows[("method:ids", 10)]["capacity"] == 2000
    assert one.acquire("europe", "ids", 5) > 0      # bulk: 95 >= 80 allowed
    assert one.acquire("europe", "ids", 1) == 0.0   # urgent work still has the reserve
    assert all(set(row) >= {"routing", "scope", "capacity", "used"} for row in one.diagnostics())


def test_transient_network_and_server_failures_retry_with_backoff_then_recover(sync):
    sync.mock.fault("detail", network=True, count=2)
    sync.mock.fault("timeline", status=503, count=1)
    first = sync.refresh()
    for _ in range(2):
        sync.release_cooldowns()
        with sync.database.transaction() as connection:
            connection.execute(update(schema.jobs).values(not_before=None))
        sync.worker.run_once()
        job = sync.jobs(kind="sync_account")[0]
        assert job["state"] == "queued" and job["payload"]["_failures"] >= 1 and job["attempts"] == 0
        assert sync.status()["state"] == "retrying" and sync.status()["retry"]["count"] >= 1
    sync.drain()
    assert sync.request(first["request"])["state"] == "done" and sync.count(schema.matches) == 24
    status = sync.status()
    assert status["state"] == "idle" and status["retry"] is None and status["error"] is None


def test_persistent_network_failure_ends_in_a_clear_terminal_state(sync):
    sync.mock.fault("ids", network=True, count=99)
    first = sync.refresh()
    sync.drain()
    request = sync.request(first["request"])
    assert request["state"] == "failed" and request["error"]["kind"] == "network"
    assert "network" in request["error"]["message"].lower()
    status = sync.status()
    assert status["state"] == "error" and status["error"]["kind"] == "network"
    assert sync.mock.requests[("ids", OWNER)] == 6  # first try plus five bounded retries


def test_invalid_payloads_are_rejected_without_partial_updates(sync):
    target = sorted(sync.mock.matches)[-1]
    sync.mock.fault("detail", corrupt=True, count=1, match_id=target)
    sync.refresh()
    sync.worker.run_once()
    assert sync.count(schema.raw_responses, match_id=target) == 0
    assert sync.count(schema.matches, match_id=target) == 0 and sync.count(schema.participants, match_id=target) == 0
    assert sync.status()["error"]["kind"] == "integrity"
    sync.drain()
    assert sync.count(schema.matches, match_id=target) == 1 and ingest_valid(sync.database)


def test_payload_for_another_match_or_without_the_account_is_refused(sync):
    with sync.database.transaction() as connection:
        owner = ingest.archive_owner(sync.database, connection, {"puuid": OWNER, "region": "americas",
                                                                 "riot_id": fixtures.OWNER_RIOT_ID, "platform": "NA1"})
        ingest.discover(sync.database, connection, owner, ["ST1_0000000001"])
    other = sync.mock.matches["ST1_0000000002"]["detail"]
    with pytest.raises(Exception) as wrong:
        ingest.store(sync.database, "ST1_0000000001", "detail", other, owner=owner)
    assert type(wrong.value).__name__ == "IntegrityFailure"
    stranger = ("Z" * 78, "americas")
    with pytest.raises(Exception) as missing:
        ingest.store(sync.database, "ST1_0000000001", "detail", sync.mock.matches["ST1_0000000001"]["detail"],
                     owner=stranger)
    assert type(missing.value).__name__ == "IntegrityFailure"
    assert sync.count(schema.raw_responses) == 0


def test_riot_auth_failure_stops_without_retrying(sync):
    sync.mock.fault("ids", status=403, count=1)
    first = sync.refresh()
    sync.drain()
    assert sync.request(first["request"])["error"]["kind"] == "riot_auth"
    assert sync.mock.requests[("ids", OWNER)] == 1


# ---------------------------------------------------------------------------------------------- availability
def test_delayed_match_v5_availability_is_not_a_failure(sync):
    bob = sync.verify_owner(sync.owner)
    sync.refresh()
    sync.drain()
    start = sync.clock.now * 1000 - 40 * 60_000
    match_id = sync.mock.add_game(2, delay=300, started_ms=start, duration=1800, champion="Jhin")
    body = {"group": sync.group, "account": sync.owner, "game_start_ms": int(start), "duration_s": 1800,
            "champion_id": fixtures.CHAMPION_IDS["Jhin"]}
    posted = sync.call("POST", "/v1/sync/post-game", bob, json=body)
    assert posted.status_code == 202, posted.text
    ref = posted.json()["request"]
    for _ in range(3):  # Riot has not published the match yet: the request waits, it does not fail
        with sync.database.transaction() as connection:
            connection.execute(update(schema.jobs).values(not_before=None))
        sync.worker.run_once()
        view = sync.request(ref, bob)
        assert view["state"] == "waiting_for_riot" and view["next_check_at"] and view["checks"]["done"] >= 1
    sync.clock.now += 301
    sync.drain()
    view = sync.request(ref, bob)
    assert view["state"] == "done" and view["result"]["status"] == "verified"
    assert view["result"]["match_id"] == match_id and view["result"]["timeline"] == "stored"


def test_post_game_gives_up_cleanly_when_the_match_never_appears(sync):
    bob = sync.verify_owner(sync.owner)
    start = int(sync.clock.now * 1000 - 30 * 60_000)
    ref = sync.call("POST", "/v1/sync/post-game", bob, json={
        "group": sync.group, "account": sync.owner, "game_start_ms": start, "duration_s": 1500}).json()["request"]
    sync.drain()
    view = sync.request(ref, bob)
    assert view["state"] == "done" and view["result"]["status"] == "not_yet_available"
    assert view["result"]["match_id"] is None


def test_missing_timeline_is_recovered_later_by_the_timeline_job(sync):
    match_id = sync.mock.add_game(3, timeline_delay=None)
    sync.refresh()
    sync.drain()
    assert sync.count(schema.matches, match_id=match_id) == 1
    assert sync.count(schema.timeline_frames, match_id=match_id) == 0
    assert sync.count(schema.sync_resource_retries, match_id=match_id) == 1
    assert sync.status()["timelines"]["not_yet_available"] == 5  # 4 fixture matches without a timeline + this one
    sync.mock.matches[match_id]["timeline_at"] = sync.clock.now  # Riot publishes it now
    sync.release_cooldowns()
    assert schedule_periodic(sync.worker) == 1
    sync.drain()
    assert sync.count(schema.timeline_frames, match_id=match_id) > 0
    assert sync.count(schema.sync_resource_retries, match_id=match_id) == 0
    assert sync.mock.requests[("detail", match_id)] == 1  # the detail was never requested again


def test_partial_availability_detail_now_timeline_later(sync):
    match_id = sync.mock.add_game(4, timeline_delay=600)
    first = sync.refresh()
    sync.drain(fast_forward=False)
    assert sync.request(first["request"])["state"] == "done"
    with sync.database.read() as connection:
        assert ingest.resource(connection, match_id, "detail").status == "stored"
        assert ingest.resource(connection, match_id, "timeline").status == "unavailable"
    sync.clock.now += 601
    sync.release_cooldowns()
    schedule_periodic(sync.worker)
    sync.drain()
    with sync.database.read() as connection:
        assert ingest.resource(connection, match_id, "timeline").status == "stored"


# ---------------------------------------------------------------------------------------------- backfill
def test_backfill_is_bounded_resumable_and_reports_real_progress(sync):
    sync.mock = MockRiot(matches=130, social=True, clock=sync.clock, app_limits=((500, 1), (20000, 120)))
    sync.worker.riot_transport = sync.mock.transport()
    sync.refresh()
    sync.drain()
    assert sync.count(schema.matches) == 100  # a refresh reads at most 5 pages of 20; older history is backfill
    too_deep = sync.call("POST", f"/v1/groups/{sync.group}/accounts/{sync.owner}/sync/backfill", json={"matches": 201})
    assert too_deep.status_code == 400
    accepted = sync.call("POST", f"/v1/groups/{sync.group}/accounts/{sync.owner}/sync/backfill", json={"matches": 115})
    assert accepted.status_code == 202
    sync.worker.run_once()
    progress = sync.status()["backfill"]
    assert progress["state"] == "running" and progress["target"] == 115 and progress["matches_listed"] == 100
    sync.drain()
    progress = sync.status()["backfill"]
    assert progress["state"] == "limit" and progress["imported"] == 15 and sync.count(schema.matches) == 115
    sync.call("POST", f"/v1/groups/{sync.group}/accounts/{sync.owner}/sync/backfill", json={"matches": 200})
    sync.drain()
    assert sync.status()["backfill"]["state"] == "complete" and sync.count(schema.matches) == 130
    assert sync.mock.stats()["max_per_resource"] == 1


# ---------------------------------------------------------------------------------------------- canonical updates
def test_newer_version_replaces_older_atomically_and_keeps_the_old_raw_version(sync):
    sync.refresh(sync.owner)
    sync.refresh(sync.friend)
    sync.drain()
    shared = next(match_id for match_id, match in sync.mock.matches.items() if FRIEND in match["puuids"])
    st = schema.owner_state
    with sync.database.read() as connection:
        before = dict(connection.execute(select(st.c.owner_puuid, st.c.generation)).all())
        old_version = connection.execute(select(schema.matches.c.game_version).where(
            schema.matches.c.match_id == shared)).scalar()
    sync.mock.revise(shared)
    revised = sync.mock.matches[shared]["detail"]
    owner = (OWNER, "americas")
    outcome, affected = ingest.store(sync.database, shared, "detail", revised, owner=owner)
    assert outcome == "replaced" and {OWNER, FRIEND} <= {puuid for puuid, _ in affected}
    with sync.database.read() as connection:
        after = dict(connection.execute(select(st.c.owner_puuid, st.c.generation)).all())
        version = connection.execute(select(schema.matches.c.game_version).where(
            schema.matches.c.match_id == shared)).scalar()
    assert old_version != version == "16.23.800.1001"
    assert after[OWNER] == before[OWNER] + 1 and after[FRIEND] == before[FRIEND] + 1
    assert sync.count(schema.raw_responses, match_id=shared, kind="detail") == 2  # old version preserved
    assert sync.count(schema.matches, match_id=shared) == 1 and sync.count(schema.participants, match_id=shared) == 10
    assert ingest.store(sync.database, shared, "detail", revised, owner=owner)[0] == "unchanged"
    assert ingest_valid(sync.database)


def test_a_failure_during_a_version_switch_leaves_no_mixed_rows(sync, monkeypatch):
    sync.refresh()
    sync.drain()
    match_id = sorted(sync.mock.matches)[0]
    sync.mock.revise(match_id)
    from riftlab.server.sync import ingest as module

    def explode(*_args, **_kwargs):
        raise RuntimeError("power loss in the middle of the switch")

    monkeypatch.setattr(module, "rederive_canonical", explode)
    with pytest.raises(RuntimeError):
        ingest.store(sync.database, match_id, "detail", sync.mock.matches[match_id]["detail"],
                     owner=(OWNER, "americas"))
    with sync.database.read() as connection:
        row = connection.execute(select(schema.resources.c.sha256).where(
            schema.resources.c.match_id == match_id, schema.resources.c.kind == "detail")).scalar()
        version = connection.execute(select(schema.matches.c.game_version).where(
            schema.matches.c.match_id == match_id)).scalar()
    assert version == "16.23.800.1000" and sync.count(schema.raw_responses, match_id=match_id, kind="detail") == 1
    assert row is not None and ingest_valid(sync.database)


def test_cache_invalidation_and_incremental_analytics_after_new_matches(sync):
    from riftlab.server.analytics_service import cached, owner_settings
    sync.refresh()
    sync.drain()
    settings = owner_settings(fixtures.OWNER_RIOT_ID)
    first, hit = cached(sync.database, settings, "analytics")
    assert not hit and cached(sync.database, settings, "analytics")[1]
    sync.mock.add_game(5)
    sync.refresh()
    sync.drain()
    second, hit = cached(sync.database, settings, "analytics")
    assert not hit and second != first  # the new match invalidated the cached result
    derive = [job for job in sync.jobs(kind="sync_derive") if job["state"] == "done"][-1]
    assert derive["result"]["summaries_built"] == 1 and derive["result"]["summaries_unchanged"] == 24


# ---------------------------------------------------------------------------------------------- permissions
def test_member_permissions_and_settings(sync):
    carol = sync.world.member(sync.admin, sync.group, "carol")
    base = f"/v1/groups/{sync.group}/accounts/{sync.owner}/sync"
    assert sync.call("GET", base, carol).json()["permissions"] == {"refresh": False, "backfill": False,
                                                                     "settings": False, "post_game": False}
    assert sync.call("POST", base + "/refresh", carol).status_code == 403
    assert sync.call("POST", base + "/backfill", carol, json={"matches": 10}).status_code == 403
    assert sync.call("GET", base + "/settings", carol).status_code == 403
    assert sync.call("PATCH", base + "/settings", carol, json={"members_may_refresh": True}).status_code == 403
    assert "settings" not in sync.call("GET", base, carol).json()
    changed = sync.call("PATCH", base + "/settings", json={"members_may_refresh": True, "backfill_max_matches": 50})
    assert changed.status_code == 200 and changed.json()["members_may_refresh"] is True
    assert sync.call("POST", base + "/refresh", carol).status_code == 202
    assert sync.call("POST", base + "/backfill", json={"matches": 51}).status_code == 400
    assert sync.call("PATCH", base + "/settings", json={"backfill_max_matches": 999999}).status_code == 400
    assert sync.call("PATCH", base + "/settings", json={"enabled": False}).status_code == 200
    assert sync.call("POST", base + "/refresh").status_code == 403  # disabled for everyone
    events = [event["event"] for event in sync.call("GET", f"/v1/groups/{sync.group}/audit").json()["events"]]
    assert "sync.settings_changed" in events and "sync.refresh_requested" in events


def test_group_isolation_and_request_visibility(sync):
    other_group, dave = sync.world.second_group()
    paths = [("GET", f"/v1/groups/{sync.group}/accounts/{sync.owner}/sync"),
             ("POST", f"/v1/groups/{sync.group}/accounts/{sync.owner}/sync/refresh"),
             ("GET", f"/v1/groups/{sync.group}/sync/overview"),
             ("GET", f"/v1/groups/{other_group}/accounts/{sync.owner}/sync")]
    for method, path in paths:
        assert sync.call(method, path, dave).status_code == 404, path
    mine = sync.refresh()
    assert sync.call("GET", f"/v1/sync/requests/{mine['request']}", dave).status_code == 404
    assert sync.call("POST", f"/v1/sync/requests/{mine['request']}/cancel", dave).status_code == 404
    erin = sync.world.member(sync.admin, sync.group, "erin")
    assert sync.call("GET", f"/v1/sync/requests/{mine['request']}", erin).status_code == 404  # not hers
    assert sync.call("GET", f"/v1/sync/requests/{mine['request']}").status_code == 200       # admin's own
    overview = sync.call("GET", f"/v1/groups/{sync.group}/sync/overview", erin)
    assert overview.status_code == 403


def test_post_game_only_for_the_verified_owner_and_no_identity_lookup(sync):
    carol = sync.world.member(sync.admin, sync.group, "carol")
    bob = sync.verify_owner(sync.owner)
    body = {"group": sync.group, "account": sync.owner, "game_start_ms": int(time.time() * 1000) - 1_800_000}
    assert sync.call("POST", "/v1/sync/post-game", carol, json=body).status_code == 403
    assert sync.call("POST", "/v1/sync/post-game", json=body).status_code == 403  # admins are not the owner
    assert sync.call("POST", "/v1/sync/post-game", bob, json={**body, "account": sync.friend}).status_code == 403
    assert sync.call("POST", "/v1/sync/post-game", bob, json={**body, "riot_id": "Someone#EUW"}).status_code == 400
    assert sync.call("POST", "/v1/sync/post-game", bob, json={**body, "puuid": OWNER}).status_code == 400
    old = {**body, "game_start_ms": int(time.time() * 1000) - 3 * 86_400_000}
    assert sync.call("POST", "/v1/sync/post-game", bob, json=old).status_code == 400
    assert sync.call("POST", "/v1/sync/post-game", bob, json=body).status_code == 202
    routes = [getattr(route, "path", "") for route in sync.world.app.routes]
    assert not [path for path in routes if "riot" in path.lower() or "puuid" in path.lower() or "proxy" in path]
    assert not [path for path in routes if "sync" in path and "{match" in path]


def test_request_rate_limits(database):
    env = Sync(database)
    env.world.limiter.limits["sync_request"] = (2, 600)
    assert env.call("POST", f"/v1/groups/{env.group}/accounts/{env.owner}/sync/refresh").status_code == 202
    assert env.call("POST", f"/v1/groups/{env.group}/accounts/{env.friend}/sync/refresh").status_code == 202
    limited = env.call("POST", f"/v1/groups/{env.group}/accounts/{env.owner}/sync/refresh")
    assert limited.status_code == 429 and limited.json()["error"]["code"] == "rate_limited"
    env.world.client.close()


# ---------------------------------------------------------------------------------------------- reconciliation
def test_completed_game_is_reconciled_by_identity_time_and_champion(sync):
    bob = sync.verify_owner(sync.owner)
    now = sync.clock.now * 1000
    earlier = sync.mock.add_game(6, started_ms=now - 80 * 60_000, duration=1700, champion="Lux")
    target = sync.mock.add_game(7, started_ms=now - 35 * 60_000, duration=1900, champion="Ahri")
    body = {"group": sync.group, "account": sync.owner, "game_start_ms": int(now - 36 * 60_000), "duration_s": 1880,
            "champion_id": fixtures.CHAMPION_IDS["Ahri"]}
    ref = sync.call("POST", "/v1/sync/post-game", bob, json=body).json()["request"]
    sync.drain()
    view = sync.request(ref, bob)
    assert view["result"]["status"] == "verified" and view["result"]["match_id"] == target != earlier
    wrong = sync.call("POST", "/v1/sync/post-game", bob, json={**body, "champion_id": fixtures.CHAMPION_IDS["Lux"],
                                                                 "game_start_ms": int(now - 20 * 60_000)}).json()
    sync.drain()
    assert sync.request(wrong["request"], bob)["result"]["status"] == "not_yet_available"


# ---------------------------------------------------------------------------------------------- secrets, modes
def test_collection_modes_and_activation(database, tmp_path):
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "riot_api_key").write_text(FAKE_KEY)
    live = worker_config(database, riot_collection="live", riot_mock_url=None, secrets_dir=secrets)
    assert collection_mode(live, database) == "live_not_activated"
    with pytest.raises(CollectionDisabled):
        RiotApi(live, database)
    assert collection_mode(worker_config(database, riot_collection="disabled"), database) == "disabled"
    assert collection_mode(worker_config(database, environment="production"), database) == "mock_refused"
    riot = worker_config(database, riot_mock_url="https://americas.api.riotgames.com")
    with pytest.raises(CollectionDisabled):
        RiotApi(riot, database)
    api_role = worker_config(database, riot_collection="live", role="api", secrets_dir=secrets)
    with database.transaction() as connection:
        database.insert_ignore(connection, schema.server_settings, [{"key": "riot_collection_live",
                                                                     "value": {"activated_by": "test"}}])
    assert collection_mode(live, database) == "live"
    with pytest.raises(Exception):  # only the worker role can ever read the key
        RiotApi(api_role, database)


def test_no_secret_leakage_in_requests_logs_or_responses(database, tmp_path, caplog):
    env = Sync(database)
    (env.worker.config.secrets_dir / "riot_api_key").write_text(FAKE_KEY)
    env.mock.fault("ids", status=500, count=1)
    caplog.set_level(logging.DEBUG)
    env.refresh()
    env.drain()
    assert set(env.mock.tokens) == {MOCK_TOKEN}  # mock mode never sends a real key, even when one is configured
    texts = [caplog.text, json.dumps(env.status()),
             env.call("GET", f"/v1/groups/{env.group}/sync/overview").text,
             env.call("GET", "/v1/sync/requests").text]
    for text in texts:
        assert FAKE_KEY not in text and "RGAPI" not in text and MOCK_TOKEN not in text
        assert OWNER not in text and FRIEND not in text and "X-Riot-Token" not in text
        assert "payload" not in text and "claimed_by" not in text and "dedupe" not in text
    env.world.client.close()


def test_disabled_collection_refuses_requests_and_schedules_nothing(database):
    env = Sync(database)
    env.worker = Worker(worker_config(database, riot_collection="disabled", sync_periodic_minutes=5), database)
    env.world.app.state.sync.config = env.worker.config
    response = env.call("POST", f"/v1/groups/{env.group}/accounts/{env.owner}/sync/refresh")
    assert response.status_code == 409 and response.json()["error"]["code"] == "collection_disabled"
    assert schedule_periodic(env.worker) == 0 and env.jobs() == []
    env.world.client.close()


def test_periodic_refresh_is_deduplicated_and_respects_settings(database):
    env = Sync(database, sync_periodic_minutes=30)
    refreshes = lambda: len([job for job in env.jobs(state="queued") if job["kind"] == "sync_account"])
    assert schedule_periodic(env.worker) == 2 and schedule_periodic(env.worker) == 0
    env.drain()
    schedule_periodic(env.worker)
    assert not [job for job in env.jobs(state="queued") if job["kind"] == "sync_account"]  # both refreshed just now
    env.drain()
    env.call("PATCH", f"/v1/groups/{env.group}/accounts/{env.friend}/sync/settings", json={"periodic": False})
    with database.transaction() as connection:
        connection.execute(update(schema.sync_accounts).values(last_attempt_at=utcnow() - timedelta(hours=2)))
    schedule_periodic(env.worker)  # may also queue the missing-timelines job when retries are due
    assert refreshes() == 1
    assert [job["payload"]["account_id"] for job in env.jobs(state="queued") if job["kind"] == "sync_account"] == [env.ids[env.owner]]
    env.world.client.close()


def ingest_valid(database):
    """Every stored resource's raw bytes re-derive exactly the stored normalized rows (archive invariant)."""
    from riftlab.server import import_verify
    from riftlab.server.importer import derive_normalized
    import gzip
    import hashlib
    r, a = schema.resources, schema.raw_responses
    with database.read() as connection:
        resources = [tuple(row) for row in connection.execute(select(r.c.match_id, r.c.kind, r.c.status, r.c.sha256))]
        raw = {(row.match_id, row.kind, row.sha256): bytes(row.body_gzip) for row in connection.execute(select(a))}
        for (match_id, kind, digest), body in raw.items():
            if hashlib.sha256(gzip.decompress(body)).hexdigest() != digest:
                return False
        derived = derive_normalized(raw, resources)
        for name, columns in import_verify._NORMALIZED_COLUMNS.items():
            table = schema.ARCHIVE_TABLES[name]
            stored = {tuple(row) for row in connection.execute(select(*[table.c[c] for c in columns]))}
            if stored != derived[name]:
                return False
    return True


def test_live_activation_is_a_separate_audited_operator_step(database, capsys):
    from argparse import Namespace
    from riftlab.server.cli import _sync_command
    from riftlab.server.sync import riot_api
    staging = worker_config(database, riot_collection="live", environment="staging")
    production = worker_config(database, riot_collection="live", environment="production")
    activate = Namespace(sync_command="activate-live", approved_by="owner", yes=True)
    assert riot_api.collection_mode(production, database) == "live_not_activated"  # configuration alone is not enough
    assert _sync_command(Namespace(sync_command="activate-live", approved_by="owner", yes=False), production, database) == 2
    assert _sync_command(activate, staging, database) == 2
    assert _sync_command(activate, worker_config(database), database) == 2  # mock configuration
    assert riot_api.activation(database) is None
    assert _sync_command(activate, production, database) == 0
    assert riot_api.collection_mode(production, database) == "live"
    assert _sync_command(Namespace(sync_command="status"), production, database) == 0
    assert _sync_command(Namespace(sync_command="deactivate-live"), production, database) == 0
    assert riot_api.collection_mode(production, database) == "live_not_activated"
    with database.read() as connection:
        events = connection.execute(select(schema.auth_audit_events.c.event)).scalars().all()
    assert "sync.live_activated" in events and "sync.live_deactivated" in events
    output = capsys.readouterr().out
    assert "RGAPI" not in output and "puuid" not in output.lower()


# ---------------------------------------------------------------------------------------------- Account-V1 resolution
def _request(sync, riot_id):
    response = sync.call("POST", f"/v1/groups/{sync.group}/accounts",
                         json={"riot_id": riot_id, "region": "americas", "platform": "na1"})
    assert response.status_code == 201, response.text
    with sync.database.read() as connection:
        return connection.execute(select(schema.league_accounts.c.id, schema.group_league_accounts.c.group_id)
                                  .select_from(schema.league_accounts.join(schema.group_league_accounts))
                                  .where(schema.league_accounts.c.public_id == response.json()["id"])).first()


def _resolve(sync, row):
    with sync.database.transaction() as connection:
        sync.database.enqueue(connection, "resolve_account", {"group_id": row.group_id, "account_id": row.id},
                              priority=2, dedupe_key=f"resolve:{row.id}")


def test_requested_riot_id_is_resolved_once_tracked_and_synchronized(sync):
    name, puuid = fixtures.FRIENDS[1]                     # appears in synthetic matches but is not tracked yet
    row = _request(sync, f"{name.upper()}#test")          # case differs from Riot's canonical form
    _resolve(sync, row)
    sync.drain()
    account_calls = sum(n for (method, _), n in sync.mock.requests.items() if method == "account")
    assert account_calls == 1
    with sync.database.read() as connection:
        a = connection.execute(select(schema.league_accounts).where(schema.league_accounts.c.id == row.id)).mappings().one()
        status = connection.execute(select(schema.group_league_accounts.c.status).where(
            schema.group_league_accounts.c.account_id == row.id)).scalar()
    assert a["puuid"] == puuid and a["riot_id"] == f"{name}#TEST" and a["source"] == "riot" and status == "tracked"
    assert [j["state"] for j in sync.jobs(kind="resolve_account")] == ["done"]
    assert any(j["state"] == "done" and j["payload"]["account_id"] == row.id for j in sync.jobs(kind="sync_account"))
    assert sync.discovered(puuid) > 0


def test_request_for_an_already_tracked_puuid_merges_and_closes_the_placeholder(sync):
    name, puuid = fixtures.FRIENDS[0]                     # already tracked by the fixture
    row = _request(sync, f"{name}#TEST")
    _resolve(sync, row)
    sync.drain()
    with sync.database.read() as connection:
        placeholder = connection.execute(select(schema.group_league_accounts.c.status).where(
            schema.group_league_accounts.c.account_id == row.id)).scalar()
        holders = connection.execute(select(func.count()).select_from(schema.league_accounts)
                                     .where(schema.league_accounts.c.puuid == puuid)).scalar()
    assert placeholder == "removed" and holders == 1
    assert sync.jobs(kind="resolve_account")[0]["result"]["merged"] is True


def test_self_linked_request_keeps_the_claim_when_the_worker_resolves_it(sync):
    name, puuid = fixtures.FRIENDS[0]                     # known to the server: resolution merges into that account
    with sync.database.read() as connection:
        known = connection.execute(select(schema.league_accounts.c.public_id).where(
            schema.league_accounts.c.puuid == puuid)).scalar()
    assert sync.call("DELETE", f"/v1/groups/{sync.group}/accounts/{known}").status_code == 204  # not in this group now
    linked = sync.call("POST", "/v1/me/accounts/link",
                       json={"group": sync.group, "riot_id": f"{name}#TEST", "region": "americas", "platform": "na1"})
    assert linked.status_code == 201, linked.text
    body = linked.json()
    assert body["account_status"] == "requested", body     # tracked elsewhere on the server, not in this group's list
    with sync.database.read() as connection:
        row = connection.execute(select(schema.league_accounts.c.id, schema.group_league_accounts.c.group_id)
                                 .select_from(schema.league_accounts.join(schema.group_league_accounts))
                                 .where(schema.league_accounts.c.public_id == body["account"])).first()
    _resolve(sync, row)
    sync.drain()
    claim = next(c for c in sync.call("GET", "/v1/me/accounts").json()["accounts"] if c["id"] == body["id"])
    with sync.database.read() as connection:
        target = connection.execute(select(schema.league_accounts.c.public_id).where(
            schema.league_accounts.c.puuid == puuid)).scalar()
    assert claim["account"] == target and claim["account_status"] == "tracked" and claim["status"] == "claimed"


def test_linking_a_riot_id_looks_it_up_automatically_while_collection_runs(sync):
    name, puuid = fixtures.FRIENDS[1]
    with sync.database.read() as connection:
        known = connection.execute(select(schema.league_accounts.c.public_id).where(
            schema.league_accounts.c.puuid == puuid)).scalar()
    sync.call("DELETE", f"/v1/groups/{sync.group}/accounts/{known}")
    body = {"group": sync.group, "riot_id": f"{name}#TEST", "region": "americas", "platform": "na1"}
    linked = sync.call("POST", "/v1/me/accounts/link", json=body).json()
    assert linked["account_status"] == "requested"
    assert sync.call("POST", "/v1/me/accounts/link", json=body).status_code == 201  # linking again: no second job
    assert len([j for j in sync.jobs(kind="resolve_account") if j["state"] == "queued"]) == 1
    sync.drain()                                          # no operator command: the worker resolves it on its own
    claim = next(c for c in sync.call("GET", "/v1/me/accounts").json()["accounts"] if c["id"] == linked["id"])
    assert claim["account_status"] == "tracked" and claim["status"] == "claimed"


def test_unknown_riot_id_fails_clearly_and_leaves_the_request_pending(sync):
    row = _request(sync, "Nobody Here#NOPE")
    _resolve(sync, row)
    sync.drain()
    job = sync.jobs(kind="resolve_account")[0]
    assert job["state"] == "failed" and "riot_id_unknown" in json.dumps(job, default=str)
    with sync.database.read() as connection:
        assert connection.execute(select(schema.group_league_accounts.c.status).where(
            schema.group_league_accounts.c.account_id == row.id)).scalar() == "requested"


def test_resolution_never_runs_while_collection_is_disabled(database):
    env = Sync(database)
    try:
        row = _request(env, f"{fixtures.FRIENDS[2][0]}#TEST")
        env.worker = Worker(worker_config(database, riot_collection="disabled"), database)
        env.worker.riot_transport = env.mock.transport()
        _resolve(env, row)
        env.drain()
        assert sum(env.mock.requests.values()) == 0
        assert env.jobs(kind="resolve_account")[0]["state"] == "failed"
    finally:
        env.world.client.close()
