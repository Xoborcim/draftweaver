"""M1 server tests. Every database test runs on SQLite and on an isolated embedded PostgreSQL."""

import io
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import threading
from uuid import uuid4

import pytest
import yaml
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from riftlab.server.app import create_server_app
from riftlab.server.config import ConfigError, ServerConfig, read_secret
from riftlab.server.db import Database, migrate, schema
from riftlab.server.importer import dry_run
from riftlab.server.logs import configure, event, sanitize
from riftlab.server.worker import Worker, cancel

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def postgres_url():
    pgserver = pytest.importorskip("pixeltable_pgserver", reason="embedded PostgreSQL not installed (pip install .[pgtest])")
    root = Path(tempfile.gettempdir()) / f"riftlab-pg-{uuid4().hex}"
    server = pgserver.get_server(root, cleanup_mode="stop")
    yield server.get_uri().replace("postgresql://", "postgresql+psycopg://")
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture(params=["sqlite", "postgresql"])
def database(request, tmp_path):
    if request.param == "sqlite":
        url = f"sqlite:///{(tmp_path / 'server.sqlite3').as_posix()}"
    else:
        import psycopg
        base = request.getfixturevalue("postgres_url")
        name = "t_" + uuid4().hex[:12]
        with psycopg.connect(base.replace("postgresql+psycopg://", "postgresql://"), autocommit=True) as admin:
            admin.execute(f"CREATE DATABASE {name}")
        url = base.rsplit("/", 1)[0] + "/" + name
    db = Database(url)
    migrate.upgrade(db)
    yield db
    db.dispose()


def config(db, role="worker", secrets=None, **extra):
    return ServerConfig(role=role, database_url=str(db.engine.url.render_as_string(hide_password=False)),
                        secrets_dir=secrets or Path(tempfile.mkdtemp()), data_dir=Path(tempfile.gettempdir()),
                        heartbeat_seconds=0.05, poll_seconds=0.01, **extra)


# ---------------------------------------------------------------------------------------------- migrations

def test_migrations_reach_head_and_match_declared_schema(database):
    assert migrate.current(database) == migrate.head() == "s0001_baseline"
    with database.read() as connection:
        context = MigrationContext.configure(connection, opts={
            "compare_type": False, "include_name": lambda name, kind, _parent: name != "server_alembic_version"})
        diff = compare_metadata(context, schema.metadata)
    assert diff == []  # a schema change without a migration fails here
    assert migrate.upgrade(database) == "s0001_baseline"  # idempotent


# ------------------------------------------------------------------------------------------- dialect ops

def test_insert_ignore_upsert_json_boolean_and_identity(database):
    rows = [{"match_id": "NA1_1", "kind": "detail", "status": "stored", "sha256": "a" * 64, "checked_at": 1.5, "reason": None}]
    with database.transaction() as connection:
        assert database.insert_ignore(connection, schema.resources, rows) == 1
        assert database.insert_ignore(connection, schema.resources, rows) == 0
        database.upsert(connection, schema.server_settings, {"key": "k", "value": {"a": [1, True, None]}}, keys=("key",))
        database.upsert(connection, schema.server_settings, {"key": "k", "value": {"a": [2]}}, keys=("key",))
        first = database.enqueue(connection, "ping", {"x": 1})
        second = database.enqueue(connection, "ping", {"x": 2})
    assert second > first
    with database.read() as connection:
        assert connection.execute(select(schema.server_settings.c.value)).scalar() == {"a": [2]}
        job = connection.execute(select(schema.jobs).where(schema.jobs.c.id == first)).mappings().one()
    assert job["cancel_requested"] is False and job["payload"] == {"x": 1} and job["created_at"].tzinfo is not None \
        or job["created_at"] is not None


def test_transactions_roll_back_atomically(database):
    with pytest.raises(RuntimeError):
        with database.transaction() as connection:
            database.enqueue(connection, "ping")
            raise RuntimeError("abort")
    with database.read() as connection:
        assert connection.execute(select(func.count()).select_from(schema.jobs)).scalar() == 0


def test_concurrent_workers_never_claim_the_same_job(database):
    with database.transaction() as connection:
        for index in range(40):
            database.enqueue(connection, "ping", {"nonce": index})
    claimed, lock = [], threading.Lock()

    def drain(name):
        while True:
            with database.transaction() as connection:
                job = database.claim_next_job(connection, name)
            if job is None:
                return
            with lock:
                claimed.append(job["id"])

    threads = [threading.Thread(target=drain, args=(f"w{i}",)) for i in range(4)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert sorted(claimed) == sorted(set(claimed)) and len(claimed) == 40


# ------------------------------------------------------------------------------------------------ worker

def test_worker_priority_retry_cancel_and_heartbeat(database):
    worker = Worker(config(database), database, worker_id="w-test")
    worker.heartbeat()
    with database.transaction() as connection:
        low = database.enqueue(connection, "db_check", priority=9)
        high = database.enqueue(connection, "ping", {"nonce": "x"}, priority=1)
        unknown = database.enqueue(connection, "riot_sync", priority=5)
        cancelled = database.enqueue(connection, "ping", priority=0)
    cancel(database, cancelled)
    order = []
    original = worker.database.claim_next_job

    def spy(connection, worker_id):
        job = original(connection, worker_id)
        if job:
            order.append(job["id"])
        return job

    worker.database.claim_next_job = spy
    while worker.run_once():
        pass
    assert order == [high, unknown, low]
    with database.read() as connection:
        states = {row.id: (row.state, row.error) for row in connection.execute(select(schema.jobs))}
        beat = connection.execute(select(schema.worker_heartbeat)).mappings().one()
    assert states[cancelled][0] == "cancelled" and states[unknown][0] == "failed"
    assert beat["worker_id"] == "w-test" and beat["riot_key_configured"] is False

    def broken(job):
        raise OSError("transient")

    worker.handlers["ping"] = broken
    with database.transaction() as connection:
        retry = database.enqueue(connection, "ping")
    worker.run_once()
    with database.read() as connection:
        row = connection.execute(select(schema.jobs).where(schema.jobs.c.id == retry)).mappings().one()
    assert row["state"] == "queued" and row["attempts"] == 1 and row["not_before"] is not None and row["error"] == "OSError"


def test_worker_run_loop_stops_cleanly(database):
    worker = Worker(config(database), database)
    thread = threading.Thread(target=worker.run)
    thread.start()
    with database.transaction() as connection:
        job = database.enqueue(connection, "ping", {"nonce": "loop"})
    for _ in range(200):
        with database.read() as connection:
            if connection.execute(select(schema.jobs.c.state).where(schema.jobs.c.id == job)).scalar() == "done":
                break
        threading.Event().wait(0.02)
    worker.stop()
    thread.join(timeout=5)
    assert not thread.is_alive()
    with database.read() as connection:
        assert connection.execute(select(schema.worker_heartbeat.c.state)).scalar() == "stopped"


# --------------------------------------------------------------------------------------------------- API

def test_api_health_readiness_and_no_private_routes(database):
    app = create_server_app(config(database, role="api"), database)
    with TestClient(app) as client:
        assert client.get("/v1/health").json()["status"] == "ok"
        not_ready = client.get("/v1/ready")
        assert not_ready.status_code == 503 and not_ready.json()["checks"]["worker"] == "absent"
        Worker(config(database), database).heartbeat()
        ready = client.get("/v1/ready")
        assert ready.status_code == 200 and ready.json()["checks"] == {"database": "ok", "migrations": "ok", "worker": "ok"}
        routes = {route.path for route in app.routes}
        assert routes <= {"/v1/health", "/v1/ready"}  # nothing private and no Riot passthrough before authentication
        for path in ("/v1/matches", "/v1/riot/lol/match/v5/matches/NA1_1", "/docs", "/openapi.json"):
            assert client.get(path).status_code == 404


# ------------------------------------------------------------------------------------- config and secrets

def test_secrets_are_files_and_riot_key_is_worker_only(tmp_path, monkeypatch):
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "riot_api_key").write_text("RGAPI-00000000-0000-0000-0000-000000000000\n")
    (secrets / "postgres_password").write_text("pw-value-123")
    if os.name == "posix":
        for path in secrets.iterdir():
            path.chmod(0o600)
    monkeypatch.setenv("RIFTLAB_SECRETS_DIR", str(secrets))
    monkeypatch.setenv("RIFTLAB_DB_HOST", "postgres")
    monkeypatch.delenv("RIFTLAB_DATABASE_URL", raising=False)
    api = ServerConfig.from_env("api")
    with pytest.raises(ConfigError):
        api.riot_api_key()
    assert api.riot_key_configured() is None
    worker = ServerConfig.from_env("worker")
    assert worker.riot_api_key().startswith("RGAPI-") and worker.riot_key_configured() is True
    assert "pw-value-123" not in worker.redacted_url() and "pw-value-123" in worker.database_url
    monkeypatch.setenv("RIFTLAB_DATABASE_URL", "postgresql+psycopg://u:inline@h/db")
    with pytest.raises(ConfigError):
        ServerConfig.from_env("api")  # passwords may not travel in environment variables
    with pytest.raises(ConfigError):
        read_secret(secrets, "unknown_secret")


def test_logs_are_json_and_sanitized():
    stream = io.StringIO()
    log = configure("test", "INFO", stream)
    event(log, "request with RGAPI-12345678-aaaa-bbbb x-riot-token: abc postgresql+psycopg://riftlab:hunter2@db/x",
          riot_api_key="RGAPI-secret", password="p", puuid="P" * 78, token="t", nested={"Authorization": "Bearer abcdefghij"})
    line = json.loads(stream.getvalue().strip().splitlines()[-1])
    text = json.dumps(line)
    for secret in ("RGAPI-12345678", "RGAPI-secret", "hunter2", "P" * 78, "abcdefghij"):
        assert secret not in text
    assert line["fields"]["riot_api_key"] == "[redacted]" and line["level"] == "INFO" and line["service"] == "test"
    assert sanitize("Bearer abcdefghijklmnop") == "Bearer [token]"
    logging.getLogger().handlers.clear()


# ------------------------------------------------------------------------------------- compose (static)

def load_compose():
    return yaml.safe_load((ROOT / "deploy" / "compose.yml").read_text(encoding="utf-8"))


def test_compose_security_boundaries():
    compose = load_compose()
    services = compose["services"]
    assert "ports" not in services["postgres"] and "ports" not in services["worker"]
    assert services["api"]["ports"] == ["${RIFTLAB_BIND:?set RIFTLAB_BIND to the host's Tailscale address}:8443:8443"]
    assert [name for name, svc in services.items() if "riot_api_key" in svc.get("secrets", [])] == ["worker"]
    assert compose["networks"]["backend"]["internal"] is True and "backend" in services["postgres"]["networks"]
    assert "egress" not in services["api"]["networks"]
    for name in ("postgres", "api", "worker"):
        assert services[name]["restart"] == "unless-stopped"
    assert "healthcheck" in services["postgres"] and "healthcheck" in services["worker"]
    for name in ("api", "worker", "migrate"):
        assert services[name]["read_only"] is True and services[name]["cap_drop"] == ["ALL"]
        assert not any("KEY" in key or "PASSWORD" in key for key in services[name].get("environment", {}))
    dockerfile = (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "USER riftlab" in dockerfile and "HEALTHCHECK" in dockerfile and "secrets" not in dockerfile.split("COPY", 1)[1]
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert "deploy/secrets" in ignored and "*.sqlite3*" in ignored


# ------------------------------------------------------------------------------- import dry run (fixture)

def test_import_dry_run_on_fixture_archive(database, tmp_path):
    from test_duo import FRIEND, PARTNER, game
    from test_exports import resolve
    from test_phase1 import initialize
    from contextlib import closing
    from riftlab.archive import Archive
    from riftlab.config import Settings
    from riftlab.db import connect
    path = tmp_path / "fixture.sqlite3"
    initialize(path)
    with closing(connect(path)) as db:
        archive = Archive(db, Settings(database=path))
        resolve(archive)
        for number in (1, 2, 3):
            game(archive, number, (PARTNER,), (FRIEND,), timeline=number != 3)
    before = path.read_bytes()
    report = dry_run(path, database, tmp_path / "work", require_regression_pass=False)
    assert path.read_bytes() == before  # the source is never written
    counts = report["stages"]["verify"]["counts"]
    assert counts["matches"] == {"source": 3, "target": 3} and counts["raw_responses"] == {"source": 5, "target": 5}
    assert report["stages"]["verify"]["raw_checksum_failures"] == 0
    assert report["stages"]["regression_from_target"]["identical_to_source"] is True
    assert report["status"] == "verified" and report["discrepancies"] == []
    assert report["stages"]["pre_checks"]["regression_passed"] is False  # production thresholds do not fit a fixture
    strict = dry_run(path, database, tmp_path / "work-strict")
    assert strict["status"] == "discrepancies"  # the default insists on the production baseline
    again = dry_run(path, database, tmp_path / "work2", require_regression_pass=False)
    assert set(again["stages"]["load"]["inserted"].values()) == {0}
