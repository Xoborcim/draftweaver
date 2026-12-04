"""Background worker (M1): heartbeat, persistent job queue, cancellation, retry and graceful shutdown.

M1 job kinds are infrastructure checks only (``ping``, ``db_check``). Riot collection jobs arrive in M2; the worker is
already the only process that can read the Riot key (``ServerConfig.riot_api_key``), and it reports only whether a key
is configured, never the key itself.
"""

from __future__ import annotations

from datetime import timedelta
import logging
import os
import signal
import socket
import threading
import time
import uuid

from sqlalchemy import func, select, update

from riftlab.server import SERVER_VERSION
from riftlab.server.db import Database, schema, utcnow
from riftlab.server.logs import event

log = logging.getLogger("riftlab.worker")
RETRY_DELAYS = (30, 120, 600)


class Worker:
    def __init__(self, config, database: Database | None = None, *, worker_id=None):
        self.config = config
        self.database = database or Database(config.database_url)
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.stop_event = threading.Event()
        self.started_at = utcnow()
        self.handlers = {"ping": self._ping, "db_check": self._db_check}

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
                "state": state, "riot_key_configured": self.config.riot_key_configured()}, keys=("worker_id",))

    def run(self):
        event(log, "worker started", worker_id=self.worker_id, database=self.config.redacted_url(),
              riot_key_configured=self.config.riot_key_configured())
        last_beat = 0.0
        while not self.stop_event.is_set():
            if time.monotonic() - last_beat >= self.config.heartbeat_seconds:
                self.heartbeat()
                last_beat = time.monotonic()
            if not self.run_once():
                self.stop_event.wait(self.config.poll_seconds)
        self.heartbeat("stopped")
        event(log, "worker stopped", worker_id=self.worker_id)

    # -------------------------------------------------------------------------------------------------- jobs
    def run_once(self):
        """Claim and execute one job. Returns True if a job was processed."""
        with self.database.transaction() as connection:
            job = self.database.claim_next_job(connection, self.worker_id)
        if job is None:
            return False
        handler = self.handlers.get(job["kind"])
        try:
            if handler is None:
                raise NotImplementedError(f"Job kind {job['kind']!r} is not available in this server version.")
            result = handler(job)
            self._finish(job["id"], "done", result=result)
        except NotImplementedError as error:
            self._finish(job["id"], "failed", error=str(error))
        except Exception as error:
            attempts = job["attempts"]
            if attempts < job["max_attempts"]:
                delay = RETRY_DELAYS[min(attempts, len(RETRY_DELAYS)) - 1]
                self._finish(job["id"], "queued", error=f"{type(error).__name__}", not_before=utcnow() + timedelta(seconds=delay))
            else:
                self._finish(job["id"], "failed", error=f"{type(error).__name__}")
            event(log, "job failed", logging.WARNING, job_id=job["id"], kind=job["kind"], attempt=attempts,
                  error=type(error).__name__)
        return True

    def _finish(self, job_id, state, *, result=None, error=None, not_before=None):
        with self.database.transaction() as connection:
            connection.execute(update(schema.jobs).where(schema.jobs.c.id == job_id).values(
                state=state, result=result, error=error, not_before=not_before, updated_at=utcnow(),
                claimed_by=None if state == "queued" else self.worker_id))

    def _ping(self, job):
        return {"pong": True, "worker_id": self.worker_id, "echo": (job["payload"] or {}).get("nonce")}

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
