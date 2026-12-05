"""Server API. Two minimal unauthenticated probes plus the M3 authenticated API (``api_v1``).

Anonymous callers learn only a status word from ``/v1/health`` and ``/v1/ready``: no version, no configuration and
no private data. Everything else requires an application session (Tailscale is not authentication). There is no
Riot passthrough of any kind: the API container never receives the Riot key.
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


def create_server_app(config, database: Database | None = None, *, pepper: str | None = None, limiter=None,
                      hasher=None):
    from riftlab.server.api_v1 import BodyLimit, install
    from riftlab.server.auth.groups import GroupService
    from riftlab.server.auth.passwords import Hasher
    from riftlab.server.auth.ratelimit import RateLimiter
    from riftlab.server.auth.service import AuthService
    from riftlab.server.auth.tokens import Digester
    from riftlab.server.protected import ProtectedAnalytics

    database = database or Database(config.database_url)
    digester = Digester(pepper or config.token_pepper())
    limiter = limiter or RateLimiter(database, limits=config.rate_limits)
    app = FastAPI(title="RiftLab server", version=SERVER_VERSION, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.database = database
    app.state.auth = AuthService(database, digester, hasher or Hasher(config.hash_concurrency), limiter,
                                 access_ttl=config.access_ttl_seconds, refresh_ttl_days=config.refresh_ttl_days,
                                 family_ttl_days=config.family_ttl_days)
    from riftlab.server.sync import riot_api
    app.state.groups = GroupService(database, digester,
                                    lookups_active=lambda: riot_api.collection_mode(config, database) in ("live", "mock"))
    app.state.analytics = ProtectedAnalytics(database, limiter, concurrency=config.analytics_concurrency)
    from riftlab.server.sync.service import SyncService
    app.state.sync = SyncService(database, config, limiter)

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers["cache-control"] = "no-store"
        response.headers["x-content-type-options"] = "nosniff"
        response.headers["referrer-policy"] = "no-referrer"
        return response

    install(app, config, database, auth=app.state.auth, groups=app.state.groups, analytics=app.state.analytics,
            sync=app.state.sync)
    app.add_middleware(BodyLimit)

    @app.get("/v1/compat")
    def compat():
        """Desktop compatibility check before sign-in: API generation and revision only (no software version)."""
        from riftlab.server import API_GENERATION, API_REVISION, MINIMUM_DESKTOP
        return {"service": "riftlab", "api": API_GENERATION, "revision": API_REVISION,
                "minimum_desktop": MINIMUM_DESKTOP}

    @app.get("/v1/health")
    def health():
        """Liveness: the process is up. Never touches private data."""
        return {"status": "ok"}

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
            return JSONResponse({"status": "not_ready", "checks": checks}, status_code=503)
        revision, expected = migrate.current(database), migrate.head()
        checks["migrations"] = "ok" if revision == expected else "pending"
        healthy &= revision == expected
        if beat is not None and beat.tzinfo is None:
            beat = beat.replace(tzinfo=utcnow().tzinfo)
        fresh = beat is not None and utcnow() - beat <= timedelta(seconds=config.worker_stale_seconds)
        checks["worker"] = "ok" if fresh else "stale" if beat else "absent"
        healthy &= fresh
        return JSONResponse({"status": "ready" if healthy else "not_ready", "checks": checks},
                            status_code=200 if healthy else 503)

    return app
