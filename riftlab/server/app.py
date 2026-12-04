"""Server API (M1). Exposes only unauthenticated health and readiness probes.

No private application data is served until authentication exists (M3). There is no Riot passthrough of any kind:
the API container never receives the Riot key.
"""

from __future__ import annotations

from datetime import timedelta
import logging

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text

from riftlab.server import SERVER_VERSION
from riftlab.server.db import Database, utcnow
from riftlab.server.db import migrate, schema
from riftlab.server.logs import event

log = logging.getLogger("riftlab.api")


def create_server_app(config, database: Database | None = None):
    database = database or Database(config.database_url)
    app = FastAPI(title="RiftLab server", version=SERVER_VERSION, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.database = database

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers["cache-control"] = "no-store"
        response.headers["x-content-type-options"] = "nosniff"
        return response

    @app.get("/v1/health")
    def health():
        """Liveness: the process is up. Never touches private data."""
        return {"status": "ok", "service": "riftlab-api", "version": SERVER_VERSION}

    @app.get("/v1/ready")
    def ready():
        """Readiness: database reachable, migrations at head, worker heartbeat fresh."""
        checks = {"database": "unknown", "migrations": "unknown", "worker": "unknown"}
        healthy = True
        try:
            with database.read() as connection:
                connection.execute(text("SELECT 1"))
                checks["database"] = "ok"
                beat = connection.execute(select(func.max(schema.worker_heartbeat.c.beat_at))).scalar()
        except Exception as error:  # report, never leak details
            event(log, "readiness database check failed", logging.WARNING, error=type(error).__name__)
            checks["database"] = "unreachable"
            return JSONResponse({"status": "not_ready", "checks": checks, "version": SERVER_VERSION}, status_code=503)
        revision, expected = migrate.current(database), migrate.head()
        checks["migrations"] = "ok" if revision == expected else f"pending ({revision} → {expected})"
        healthy &= revision == expected
        if beat is not None and beat.tzinfo is None:
            beat = beat.replace(tzinfo=utcnow().tzinfo)
        fresh = beat is not None and utcnow() - beat <= timedelta(seconds=config.worker_stale_seconds)
        checks["worker"] = "ok" if fresh else "stale" if beat else "absent"
        healthy &= fresh
        return JSONResponse({"status": "ready" if healthy else "not_ready", "checks": checks, "version": SERVER_VERSION},
                            status_code=200 if healthy else 503)

    return app
