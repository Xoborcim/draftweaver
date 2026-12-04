"""Background worker: heartbeat, persistent job queue, cancellation, retry and graceful shutdown.

Job kinds: infrastructure checks (``ping``, ``db_check``), the M2 data jobs in ``riftlab.server.jobs``
(``archive_import``, ``derive_analytics``, ``analytics_warm``, ``backup``) and the M5 synchronization jobs in
``riftlab.server.sync.jobs``. The worker is the only process that can read the Riot key
(``ServerConfig.riot_api_key``), and it reports only whether a key is configured, never the key itself.

M5 additions:

* ``Deferred``: a handler asks to run again later (Match-V5 has not published the match yet, the shared Riot budget
  is used up, the account is locked by another job, a backfill slice ended). The job goes back to the queue with
  ``not_before`` and an optional new payload, and the deferral does not use up one of its bounded attempts.
* ``Terminal``: a clear, final failure with a short reason (no retries).
* Ordinary failures retry with exponential backoff and jitter (``RIFTLAB_RETRY_DELAYS`` ±25%).
* Recovery: jobs left ``running`` by a worker whose heartbeat is stale (crash, restart, power loss) are put back in
  the queue (or cancelled, if cancellation was requested), and their synchronization locks are released.
* A scheduler thread, separate from the heartbeat thread, recovers interrupted jobs and enqueues periodic work.
"""

from __future__ import annotations

from datetime import timedelta
import logging
import os
import signal
import socket
import threading
import time
import random
import uuid

from sqlalchemy import func, select, update

from riftlab.server import SERVER_VERSION
from riftlab.server.db import Database, schema, utcnow
from riftlab.server.logs import event
from riftlab.server import resources

log = logging.getLogger("riftlab.worker")
RETRY_DELAYS = (30, 120, 600)
CANCELLED = object()
MAX_DEFERRALS = 2000
SCHEDULER_SECONDS = 30.0


class Deferred(Exception):
    """Run this job again after ``seconds``; does not count as a failed attempt."""

    def __init__(self, seconds, reason, payload=None):
        super().__init__(reason)
        self.seconds, self.reason, self.payload = max(0.0, float(seconds)), reason, payload


class Terminal(Exception):
    """A final failure with a safe, short reason. Never retried."""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def backoff(delays, attempt, rng=random.random):
    """Exponential delay for ``attempt`` (1-based) from ``delays``, with ±25% jitter."""
    base = delays[min(attempt, len(delays)) - 1]
    return base * (0.75 + 0.5 * rng())
# Expensive kinds never run concurrently with each other, whatever the concurrency setting (M2 adds analytics kinds).
EXCLUSIVE_KINDS = {"db_check", "archive_import", "derive_analytics", "analytics_warm", "meta_aggregate", "backfill",
                   "backup", "slow_test"}


class Worker:
    def __init__(self, config, database: Database | None = None, *, worker_id=None):
        self.config = config
        self.database = database or Database(config.database_url)
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.stop_event = threading.Event()
        self.started_at = utcnow()
        self.exclusive_lock = threading.Lock()
        self.exclusive_running = False
        self.throttle_reason = None
        from riftlab.server.jobs import HANDLERS
        from riftlab.server.sync.jobs import HANDLERS as SYNC_HANDLERS
        self.handlers = {"ping": self._ping, "db_check": self._db_check,
                         **{kind: (lambda job, handler=handler: handler(self, job))
                            for kind, handler in {**HANDLERS, **SYNC_HANDLERS}.items()}}
        if config.test_jobs:  # staging acceptance tests only; never enabled in production configuration
            self.handlers.update(fail_test=self._fail_test, log_test=self._log_test, slow_test=self._slow_test)

    # ----------------------------------------------------------------------------------------------- lifecycle
    def install_signal_handlers(self):
        for name in ("SIGTERM", "SIGINT"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), lambda *_: self.stop())

    def stop(self):
        self.stop_event.set()

    def heartbeat(self, state="running"):
        with self.database.transaction() as connection:
            self.database.upsert(connection, schema.worker_heartbeat, {
                "worker_id": self.worker_id, "version": SERVER_VERSION, "started_at": self.started_at, "beat_at": utcnow(),
                "state": "throttled" if state == "running" and self.throttle_reason else state,
                "riot_key_configured": self.config.riot_key_configured()}, keys=("worker_id",))

    def run(self):
        event(log, "worker started", worker_id=self.worker_id, database=self.config.redacted_url(),
              riot_key_configured=self.config.riot_key_configured())
        self.heartbeat()

        def beat():  # separate thread so long jobs never make the worker look stale
            while not self.stop_event.wait(self.config.heartbeat_seconds):
                try:
                    self.heartbeat()
                except Exception as error:
                    event(log, "heartbeat failed", logging.WARNING, error=type(error).__name__)

        beater = threading.Thread(target=beat, name="heartbeat", daemon=True)
        beater.start()
        self.recover_interrupted()

        def schedule():  # periodic work and recovery; never blocks the heartbeat
            while not self.stop_event.wait(SCHEDULER_SECONDS):
                try:
                    self.recover_interrupted()
                    from riftlab.server.sync.jobs import schedule_periodic
                    schedule_periodic(self)
                except Exception as error:
                    event(log, "scheduler failed", logging.WARNING, error=type(error).__name__)

        scheduler = threading.Thread(target=schedule, name="scheduler", daemon=True)
        scheduler.start()
        def runner():
            while not self.stop_event.is_set():
                try:
                    worked = self.run_once()
                except Exception as error:  # database outage: back off, keep running, recover when it returns
                    event(log, "job loop error", logging.WARNING, error=type(error).__name__)
                    worked = False
                    self.stop_event.wait(5)
                if not worked:
                    self.stop_event.wait(self.config.poll_seconds)

        runners = [threading.Thread(target=runner, name=f"jobs-{index}") for index in range(self.config.concurrency)]
        [thread.start() for thread in runners]
        [thread.join() for thread in runners]  # a running job finishes its current step before shutdown completes
        beater.join(timeout=5)
        self.heartbeat("stopped")
        event(log, "worker stopped", worker_id=self.worker_id)

    # -------------------------------------------------------------------------------------------------- jobs
    def run_once(self):
        """Claim and execute one job. Returns True if a job was processed."""
        allowed, reason = resources.bulk_allowed(self.config)
        if reason != self.throttle_reason:
            event(log, "bulk work paused" if reason else "bulk work resumed", reason=reason)
            self.throttle_reason = reason
        with self.exclusive_lock:
            busy = self.exclusive_running
        with self.database.transaction() as connection:
            job = self.database.claim_next_job(connection, self.worker_id,
                                               max_priority=None if allowed else self.config.urgent_priority,
                                               exclude_kinds=EXCLUSIVE_KINDS if busy else ())
        if job is None:
            return False
        exclusive = job["kind"] in EXCLUSIVE_KINDS
        if exclusive:
            with self.exclusive_lock:
                conflict = self.exclusive_running
                self.exclusive_running = self.exclusive_running or True
            if conflict:  # another runner claimed an expensive job first: hand this one back untouched
                with self.database.transaction() as connection:
                    connection.execute(update(schema.jobs).where(schema.jobs.c.id == job["id"]).values(
                        state="queued", attempts=schema.jobs.c.attempts - 1, claimed_by=None,
                        not_before=utcnow() + timedelta(seconds=5), updated_at=utcnow()))
                return False
        try:
            return self._execute(job)
        finally:
            if exclusive:
                with self.exclusive_lock:
                    self.exclusive_running = False

    def _execute(self, job):
        handler = self.handlers.get(job["kind"])
        if job["cancel_requested"]:
            self._finish(job["id"], "cancelled")
            return True
        try:
            if handler is None:
                raise NotImplementedError(f"Job kind {job['kind']!r} is not available in this server version.")
            result = handler(job)
            self._finish(job["id"], "cancelled" if result == CANCELLED else "done", result=None if result == CANCELLED else result)
        except Deferred as deferral:
            self._defer(job, deferral)
        except Terminal as error:
            self._finish(job["id"], "failed", error=f"{error.kind}: {error}")
            event(log, "job failed permanently", logging.WARNING, job_id=job["id"], kind=job["kind"], reason=error.kind)
        except NotImplementedError as error:
            self._finish(job["id"], "failed", error=str(error))
        except Exception as error:
            attempts = job["attempts"]
            if attempts < job["max_attempts"]:
                delay = backoff(self.config.retry_delays or RETRY_DELAYS, attempts)
                self._finish(job["id"], "queued", error=f"{type(error).__name__}", not_before=utcnow() + timedelta(seconds=delay))
            else:
                self._finish(job["id"], "failed", error=f"{type(error).__name__}")
            event(log, "job failed", logging.WARNING, job_id=job["id"], kind=job["kind"], attempt=attempts,
                  error=type(error).__name__)
        return True

    def _defer(self, job, deferral):
        payload = dict(deferral.payload if deferral.payload is not None else job["payload"] or {})
        payload["_deferrals"] = int(payload.get("_deferrals", 0)) + 1
        if payload["_deferrals"] > MAX_DEFERRALS:
            self._finish(job["id"], "failed", error="deferred too often: " + deferral.reason)
            return
        with self.database.transaction() as connection:
            connection.execute(update(schema.jobs).where(schema.jobs.c.id == job["id"]).values(
                state="queued", attempts=schema.jobs.c.attempts - 1, claimed_by=None, payload=payload,
                error=None, not_before=utcnow() + timedelta(seconds=deferral.seconds), updated_at=utcnow()))

    def recover_interrupted(self):
        """Requeue jobs that a stopped or crashed worker left ``running``. Returns how many were recovered."""
        j, hb = schema.jobs, schema.worker_heartbeat
        stale = utcnow() - timedelta(seconds=self.config.worker_stale_seconds)
        with self.database.transaction() as connection:
            live = set(connection.execute(select(hb.c.worker_id).where(hb.c.beat_at >= stale,
                                                                       hb.c.state != "stopped")).scalars())
            live.add(self.worker_id)
            orphans = connection.execute(select(j.c.id, j.c.attempts, j.c.max_attempts, j.c.cancel_requested,
                                                j.c.claimed_by).where(j.c.state == "running")).all()
            recovered = 0
            for row in orphans:
                if row.claimed_by in live:
                    continue
                if row.cancel_requested:
                    state, error = "cancelled", None
                elif row.attempts >= row.max_attempts:
                    state, error = "failed", "interrupted: worker stopped during the last attempt"
                else:
                    state, error = "queued", "interrupted"
                connection.execute(update(j).where(j.c.id == row.id, j.c.state == "running").values(
                    state=state, claimed_by=None, error=error, not_before=None, updated_at=utcnow()))
                recovered += 1
            locks = schema.sync_locks
            running = {f"job:{job_id}" for job_id in connection.execute(
                select(j.c.id).where(j.c.state == "running")).scalars()}
            for key, holder in connection.execute(select(locks.c.key, locks.c.holder)).all():
                if holder not in running:
                    connection.execute(locks.delete().where(locks.c.key == key, locks.c.holder == holder))
        if recovered:
            event(log, "interrupted jobs recovered", count=recovered)
        return recovered

    def _finish(self, job_id, state, *, result=None, error=None, not_before=None):
        with self.database.transaction() as connection:
            connection.execute(update(schema.jobs).where(schema.jobs.c.id == job_id).values(
                state=state, result=result, error=error, not_before=not_before, updated_at=utcnow(),
                claimed_by=None if state == "queued" else self.worker_id))

    def _ping(self, job):
        return {"pong": True, "worker_id": self.worker_id, "echo": (job["payload"] or {}).get("nonce")}

    def cancel_requested(self, job_id):
        with self.database.read() as connection:
            return bool(connection.execute(select(schema.jobs.c.cancel_requested).where(schema.jobs.c.id == job_id)).scalar())

    # --- staging-only test jobs -----------------------------------------------------------------------------
    def _fail_test(self, job):
        """Fails until ``succeed_on_attempt`` (payload), exercising retry with backoff."""
        if job["attempts"] < int((job["payload"] or {}).get("succeed_on_attempt", 99)):
            raise OSError("synthetic transient failure")
        return {"succeeded_on_attempt": job["attempts"]}

    def _log_test(self, job):
        """Logs synthetic secrets so tests can confirm they are redacted in container logs."""
        event(log, "log_test RGAPI-11111111-2222-3333-4444-555555555555 Bearer stagingtokenvalue123",
              riot_api_key="RGAPI-should-not-appear", password="staging-password-should-not-appear", puuid="Q" * 78)
        return {"logged": True}

    def _slow_test(self, job):
        """Runs in steps and stops when cancellation is requested."""
        for step in range(int((job["payload"] or {}).get("steps", 30))):
            if self.cancel_requested(job["id"]):
                return CANCELLED
            time.sleep(1)
        return {"steps": step + 1}

    def _db_check(self, _job):
        counts = {}
        with self.database.read() as connection:
            for name, table in schema.ARCHIVE_TABLES.items():
                counts[name] = connection.execute(select(func.count()).select_from(table)).scalar()
        return {"archive_counts": counts}


def cancel(database: Database, job_id):
    """Request cancellation. Queued jobs are cancelled immediately; running jobs see the flag between steps."""
    with database.transaction() as connection:
        connection.execute(update(schema.jobs).where(schema.jobs.c.id == job_id).values(cancel_requested=True, updated_at=utcnow()))
        connection.execute(update(schema.jobs).where(schema.jobs.c.id == job_id, schema.jobs.c.state == "queued")
                           .values(state="cancelled", updated_at=utcnow()))
