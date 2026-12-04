"""Connection lifecycle and the small set of dialect-aware operations the server needs.

There is deliberately no generic SQL rewriting. Queries are built with SQLAlchemy Core, which binds parameters with
each driver's native style. The few places where engines differ semantically are explicit functions with one
implementation per dialect:

* ``insert_ignore`` — PostgreSQL and SQLite ``INSERT … ON CONFLICT DO NOTHING`` via each dialect's insert construct.
* ``upsert`` — ``ON CONFLICT (keys) DO UPDATE`` via each dialect's insert construct.
* ``claim_next_job`` — PostgreSQL ``SELECT … FOR UPDATE SKIP LOCKED``; SQLite serializes writers with
  ``BEGIN IMMEDIATE`` and a conditional ``UPDATE``.

Anything else is rejected with ``UnsupportedDialect`` instead of being emulated.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import create_engine, event, insert, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from riftlab.server.db import schema

SUPPORTED = ("postgresql", "sqlite")


class UnsupportedDialect(RuntimeError):
    pass


def utcnow():
    return datetime.now(timezone.utc)


class Database:
    def __init__(self, url: str, *, echo=False):
        parsed = make_url(url)
        self.dialect = parsed.get_backend_name()
        if self.dialect not in SUPPORTED:
            raise UnsupportedDialect(f"Unsupported database {self.dialect!r}.")
        if self.dialect == "sqlite":
            # One connection per checkout keeps SQLite file locking simple across threads and processes.
            self.engine = create_engine(url, echo=echo, poolclass=NullPool, connect_args={"timeout": 30})

            @event.listens_for(self.engine, "connect")
            def _sqlite_pragmas(connection, _record):
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA busy_timeout=30000")
                cursor.close()
                connection.isolation_level = None  # explicit transactions below

            @event.listens_for(self.engine, "begin")
            def _sqlite_begin(connection):
                connection.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            self.engine = create_engine(url, echo=echo, pool_pre_ping=True, pool_size=5, max_overflow=5,
                                        pool_recycle=1800)

    def dispose(self):
        self.engine.dispose()

    @contextmanager
    def transaction(self):
        """A single atomic unit of work. Commits on success, rolls back on any exception."""
        with self.engine.begin() as connection:
            yield connection

    @contextmanager
    def read(self):
        with self.engine.connect() as connection:
            yield connection

    # ------------------------------------------------------------------------------------------ dialect ops
    def _insert(self, table):
        if self.dialect == "postgresql":
            return postgresql.insert(table)
        if self.dialect == "sqlite":
            return sqlite.insert(table)
        raise UnsupportedDialect(self.dialect)

    def insert_ignore(self, connection, table, rows, *, chunk=2000):
        """Insert rows, skipping any that conflict with an existing primary key. Returns rows inserted."""
        inserted = 0
        for start in range(0, len(rows), chunk):
            batch = rows[start:start + chunk]
            if batch:
                # Count via RETURNING: driver rowcounts are not reliable for batched inserts on every engine.
                statement = self._insert(table).on_conflict_do_nothing().returning(*table.primary_key.columns)
                inserted += len(connection.execute(statement, batch).all())
        return inserted

    def upsert(self, connection, table, row, *, keys):
        statement = self._insert(table).values(**row)
        changes = {column: statement.excluded[column] for column in row if column not in keys}
        return connection.execute(statement.on_conflict_do_update(index_elements=list(keys), set_=changes))

    def claim_next_job(self, connection, worker_id, *, max_priority=None, exclude_kinds=()):
        """Atomically claim the highest-priority ready job, or return None.

        ``max_priority`` limits claims to urgent work (lower numbers are more urgent) while the host is under load or
        outside the maintenance window. ``exclude_kinds`` skips kinds that must not run concurrently right now."""
        now = utcnow()
        conditions = [schema.jobs.c.state == "queued", schema.jobs.c.cancel_requested.is_(False),
                      (schema.jobs.c.not_before.is_(None)) | (schema.jobs.c.not_before <= now)]
        if max_priority is not None:
            conditions.append(schema.jobs.c.priority <= max_priority)
        if exclude_kinds:
            conditions.append(schema.jobs.c.kind.not_in(list(exclude_kinds)))
        ready = (select(schema.jobs.c.id).where(*conditions)
                 .order_by(schema.jobs.c.priority, schema.jobs.c.id).limit(1))
        if self.dialect == "postgresql":
            job_id = connection.execute(ready.with_for_update(skip_locked=True)).scalar()
        elif self.dialect == "sqlite":
            job_id = connection.execute(ready).scalar()  # BEGIN IMMEDIATE already holds the write lock
        else:
            raise UnsupportedDialect(self.dialect)
        if job_id is None:
            return None
        claimed = connection.execute(update(schema.jobs).where(schema.jobs.c.id == job_id, schema.jobs.c.state == "queued")
                                     .values(state="running", claimed_by=worker_id, attempts=schema.jobs.c.attempts + 1,
                                             updated_at=now))
        if claimed.rowcount != 1:
            return None
        return connection.execute(select(schema.jobs).where(schema.jobs.c.id == job_id)).mappings().one()

    def enqueue(self, connection, kind, payload=None, *, priority=5):
        now = utcnow()
        return connection.execute(insert(schema.jobs).values(kind=kind, priority=priority, payload=payload or {},
                                                             state="queued", created_at=now, updated_at=now)
                                  .returning(schema.jobs.c.id)).scalar()
