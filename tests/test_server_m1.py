"""M1 server tests. Every database test runs on SQLite and on an isolated embedded PostgreSQL."""

import io
import json
import logging
import os
from pathlib import Path
import shutil
import stat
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


# postgres_url and database fixtures live in tests/conftest.py (shared with the M2 tests).


def config(db, role="worker", secrets=None, **extra):
    return ServerConfig(role=role, database_url=str(db.engine.url.render_as_string(hide_password=False)),
                        secrets_dir=secrets or Path(tempfile.mkdtemp()), data_dir=Path(tempfile.gettempdir()),
                        heartbeat_seconds=0.05, poll_seconds=0.01, **extra)


# ---------------------------------------------------------------------------------------------- migrations

def test_migrations_reach_head_and_match_declared_schema(database):
    assert migrate.current(database) == migrate.head() == "s0004_sync"
    with database.read() as connection:
        context = MigrationContext.configure(connection, opts={
            "compare_type": False, "include_name": lambda name, kind, _parent: name != "server_alembic_version"})
        diff = compare_metadata(context, schema.metadata)
    assert diff == []  # a schema change without a migration fails here
    assert migrate.upgrade(database) == "s0004_sync"  # idempotent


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

    def spy(connection, worker_id, **kwargs):
        job = original(connection, worker_id, **kwargs)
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
    app = create_server_app(config(database, role="api"), database, pepper="p" * 40)
    with TestClient(app) as client:
        assert client.get("/v1/health").json()["status"] == "ok"
        not_ready = client.get("/v1/ready")
        assert not_ready.status_code == 503 and not_ready.json()["checks"]["worker"] == "absent"
        Worker(config(database), database).heartbeat()
        ready = client.get("/v1/ready")
        assert ready.status_code == 200 and ready.json()["checks"] == {"database": "ok", "migrations": "ok", "worker": "ok"}
        assert client.get("/v1/health").json() == {"status": "ok"}  # M3: probes reveal no version or server details
        # Private routes exist since M3 but require a session (tests/test_server_m3.py); there is no Riot passthrough.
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
    assert "USER ${RIFTLAB_UID}:${RIFTLAB_GID}" in dockerfile and "HEALTHCHECK" in dockerfile and "secrets" not in dockerfile.split("COPY", 1)[1]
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


# ------------------------------------------------------------------------- resource controls and staging tools

def test_maintenance_window_and_admission():
    from datetime import datetime, timezone
    from riftlab.server import resources
    noon = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    assert resources.in_window("", noon) and resources.in_window("11:00-13:00", noon)
    assert not resources.in_window("02:00-06:00", noon)
    assert resources.in_window("22:00-06:00", datetime(2026, 12, 4, 23, 30, tzinfo=timezone.utc))
    cfg = ServerConfig(role="worker", database_url="sqlite://", secrets_dir=Path("."), data_dir=Path("."),
                       max_load_per_cpu=1.0, min_available_mb=500)
    assert resources.bulk_allowed(cfg, {"load_per_cpu": 0.4, "available_mb": 3000}) == (True, None)
    assert not resources.bulk_allowed(cfg, {"load_per_cpu": 1.8, "available_mb": 3000})[0]
    assert not resources.bulk_allowed(cfg, {"load_per_cpu": 0.1, "available_mb": 200})[0]
    assert not resources.bulk_allowed(cfg, {"container_memory_mb": 480, "container_limit_mb": 512})[0]


def test_backpressure_runs_urgent_jobs_only(database, monkeypatch):
    from riftlab.server import resources
    worker = Worker(config(database), database)
    monkeypatch.setattr(resources, "bulk_allowed", lambda cfg, signals=None: (False, "host load high"))
    with database.transaction() as connection:
        bulk = database.enqueue(connection, "ping", priority=8)
        urgent = database.enqueue(connection, "ping", priority=1)
    assert worker.run_once() is True and worker.run_once() is False  # only the urgent job runs
    worker.heartbeat()
    with database.read() as connection:
        states = {row.id: row.state for row in connection.execute(select(schema.jobs))}
        assert connection.execute(select(schema.worker_heartbeat.c.state)).scalar() == "throttled"
    assert states == {bulk: "queued", urgent: "done"}
    monkeypatch.setattr(resources, "bulk_allowed", lambda cfg, signals=None: (True, None))
    assert worker.run_once() is True


def test_test_jobs_are_staging_only_and_cancel_running_job(database):
    plain = Worker(config(database), database)
    assert "fail_test" not in plain.handlers and "slow_test" not in plain.handlers
    staging = Worker(config(database, test_jobs=True, retry_delays=(0.0, 0.0, 0.0)), database)
    with database.transaction() as connection:
        flaky = database.enqueue(connection, "fail_test", {"succeed_on_attempt": 3})
    for _ in range(3):
        staging.run_once()
    with database.read() as connection:
        row = connection.execute(select(schema.jobs).where(schema.jobs.c.id == flaky)).mappings().one()
    assert row["state"] == "done" and row["attempts"] == 3 and row["result"] == {"succeeded_on_attempt": 3}
    with database.transaction() as connection:
        slow = database.enqueue(connection, "slow_test", {"steps": 30})
    runner = threading.Thread(target=staging.run_once)
    runner.start()
    threading.Event().wait(1.5)
    cancel(database, slow)
    runner.join(timeout=10)
    with database.read() as connection:
        assert connection.execute(select(schema.jobs.c.state).where(schema.jobs.c.id == slow)).scalar() == "cancelled"


def test_exclusive_kinds_do_not_overlap(database):
    worker = Worker(config(database, test_jobs=True, concurrency=2), database)
    with database.transaction() as connection:
        first = database.enqueue(connection, "slow_test", {"steps": 3}, priority=1)
        second = database.enqueue(connection, "slow_test", {"steps": 1}, priority=1)
        quick = database.enqueue(connection, "ping", priority=2)
    runner = threading.Thread(target=worker.run_once)
    runner.start()
    threading.Event().wait(0.8)
    assert worker.run_once() is True  # skips the second slow job and runs the ping instead
    with database.read() as connection:
        states = {row.id: row.state for row in connection.execute(select(schema.jobs))}
    assert states[first] == "running" and states[second] == "queued" and states[quick] == "done"
    runner.join(timeout=10)


def test_synthetic_fixture_imports_cleanly(database, tmp_path):
    from riftlab.server.fixtures import build, settings_for
    path = tmp_path / "synthetic.sqlite3"
    summary = build(path, matches=8)
    assert summary["valid"] and summary["counts"]["matches"] == 8
    with pytest.raises(FileExistsError):
        build(path)
    report = dry_run(path, database, tmp_path / "work", settings=settings_for(path), require_regression_pass=False)
    assert report["status"] == "verified" and report["stages"]["verify"]["owner_discovered"] == {"source": 8, "target": 8}


def test_staging_compose_is_isolated_and_bounded():
    staging = ROOT / "deploy" / "staging"
    compose = yaml.safe_load((staging / "compose.staging.yml").read_text(encoding="utf-8"))
    env = dict(line.split("=", 1) for line in (staging / "staging.env").read_text(encoding="utf-8").splitlines()
               if line and not line.startswith("#"))
    services = compose["services"]
    assert compose["name"] == "draftweaver-staging"
    assert all(svc["container_name"].startswith("draftweaver-staging-") for svc in services.values())
    assert all(net["name"].startswith("draftweaver-staging-") for net in compose["networks"].values())
    assert all(vol["name"].startswith("draftweaver-staging-") for vol in compose["volumes"].values())
    assert all(secret["file"].startswith("./staging-secrets/") for secret in compose["secrets"].values())
    assert services["api"]["ports"] == ["127.0.0.1:${STAGING_PORT:-8773}:8443"] and env["STAGING_PORT"] == "8773"
    assert "ports" not in services["postgres"] and "ports" not in services["worker"]
    assert services["worker"]["networks"] == ["backend"] and compose["networks"]["backend"]["internal"] is True
    assert [name for name, svc in services.items() if "riot_api_key" in svc.get("secrets", [])] == ["worker"]
    limits = {name: services[name]["mem_limit"] for name in ("postgres", "api", "worker")}
    assert limits == {"postgres": "${STAGING_POSTGRES_MEM:-1g}", "api": "${STAGING_API_MEM:-512m}", "worker": "${STAGING_WORKER_MEM:-512m}"}
    assert (env["STAGING_POSTGRES_MEM"], env["STAGING_API_MEM"], env["STAGING_WORKER_MEM"]) == ("1g", "512m", "512m")
    assert env["RIFTLAB_DB_NAME"] == "riftlab_staging" and env["RIFTLAB_WORKER_CONCURRENCY"] == "1"
    script = (staging / "init-staging-secrets.sh").read_text(encoding="utf-8")
    assert "STAGING-FAKE-NOT-A-RIOT-KEY" in script and "read " not in script  # never prompts for a real key
    smoke = (staging / "smoke-test.sh").read_text(encoding="utf-8")
    assert "Refusing: staging riot_api_key is not the fake staging key" in smoke


# ------------------------------------------------------------------- secret ownership and preflight (dev2)

from riftlab.server import preflight as pf


def secret(uid=1000, gid=1000, mode=0o600, size=24, readable=True):
    return pf.FileFacts(True, uid, gid, mode, size, readable)


def writable(uid=1000):
    return pf.DirFacts(True, uid, True)


def all_dirs(role, uid=1000):
    return {path: writable(uid) for path in pf.WRITABLE_DIRS[role]}


@pytest.mark.parametrize("uid", [1000, 1001, 2001, 65534])
def test_preflight_passes_when_container_identity_matches_secret_owner(uid):
    for role, names in pf.ROLE_SECRETS.items():
        secrets = {name: secret(uid, uid) for name in names}
        assert pf.evaluate(role, uid, uid, secrets, all_dirs(role, uid)) == [], role


def test_preflight_reports_mismatched_owner_with_actionable_fix():
    problems = pf.evaluate("migrate", 999, 999, {"postgres_password": secret(1000, 1000, readable=False)}, all_dirs("migrate"))
    assert len(problems) == 1
    assert "owned by UID 1000:1000 but the container runs as UID 999:999" in problems[0]
    assert "RIFTLAB_UID=1000 RIFTLAB_GID=1000" in problems[0]


def test_preflight_keeps_strict_secret_modes_and_reports_missing_and_root():
    for insecure in (0o640, 0o644, 0o604, 0o660, 0o666):
        problems = pf.evaluate("api", 1000, 1000, {"postgres_password": secret(mode=insecure), "token_pepper": secret()}, all_dirs("api"))
        assert any("must be 0600" in item for item in problems), oct(insecure)
    missing = pf.evaluate("worker", 1000, 1000, {"postgres_password": secret()}, all_dirs("worker"))
    assert missing == ["Secret riot_api_key is missing. Run the secret initialization script."]
    root = pf.evaluate("worker", 0, 0, {"postgres_password": secret(0, 0), "riot_api_key": secret(0, 0)}, all_dirs("worker", 0))
    assert any("running as root" in item for item in root)
    empty = pf.evaluate("migrate", 1000, 1000, {"postgres_password": secret(size=0)}, all_dirs("migrate"))
    assert empty == ["Secret postgres_password is empty."]


def test_preflight_enforces_api_and_worker_secret_isolation():
    leaked = pf.evaluate("api", 1000, 1000, {name: secret() for name in ("postgres_password", "token_pepper", "riot_api_key")},
                         all_dirs("api"))
    assert leaked == ["Secret riot_api_key must not be mounted into the api container."]
    assert pf.ROLE_SECRETS["worker"] == {"postgres_password", "riot_api_key"} and "token_pepper" in pf.FORBIDDEN_SECRETS["worker"]
    assert pf.ROLE_SECRETS["migrate"] == {"postgres_password"} and "riot_api_key" in pf.FORBIDDEN_SECRETS["migrate"]


def test_preflight_detects_volume_owned_by_older_image():
    dirs = {"/tmp": writable(1000), "/data": pf.DirFacts(True, 999, False)}
    problems = pf.evaluate("worker", 1000, 1000, {"postgres_password": secret(), "riot_api_key": secret()}, dirs)
    assert len(problems) == 1 and "/data is not writable by UID 1000 (owned by UID 999)" in problems[0]
    assert "recreate it or chown" in problems[0]


def test_preflight_reads_real_files_without_exposing_contents(tmp_path):
    (tmp_path / "postgres_password").write_text("super-secret-value")
    facts = pf._file_facts(tmp_path / "postgres_password")
    assert facts.exists and facts.readable and facts.size == len("super-secret-value")
    result = pf.run("migrate", tmp_path)
    assert "super-secret-value" not in json.dumps(result)


def test_cli_refuses_to_start_when_preflight_fails(monkeypatch, capsys):
    from riftlab.server import cli
    monkeypatch.setattr(pf, "run", lambda role, directory: {"role": role, "ok": False, "uid": 999, "gid": 999,
                                                            "problems": ["Secret postgres_password is owned by UID 1000:1000 …"]})
    for command in ("migrate", "api", "worker"):
        assert cli.main([command]) == 78
    error = capsys.readouterr().err
    assert "preflight failed" in error and "owned by UID 1000:1000" in error


def test_compose_files_run_as_configured_non_root_identity():
    for path, script in ((ROOT / "deploy" / "staging" / "compose.staging.yml", "init-staging-secrets.sh"),
                         (ROOT / "deploy" / "compose.yml", "init-secrets.sh")):
        compose = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name in ("migrate", "api", "worker"):
            service = compose["services"][name]
            assert service["user"].startswith("${RIFTLAB_UID:?") and ":${RIFTLAB_GID:?" in service["user"], (path, name)
            assert set(service["build"]["args"]) == {"RIFTLAB_UID", "RIFTLAB_GID"}
            assert script in service["user"]
        assert "user" not in compose["services"]["postgres"]  # the official image manages its own non-root user
    staging = yaml.safe_load((ROOT / "deploy" / "staging" / "compose.staging.yml").read_text(encoding="utf-8"))
    # Existing staging volumes keep their names, so a database created by dev1 can be reused if desired.
    assert staging["volumes"]["pgdata"]["name"] == "draftweaver-staging-pgdata"
    assert staging["services"]["postgres"]["environment"]["POSTGRES_DB"] == "riftlab_staging"


def test_dockerfile_identity_and_build_reliability():
    text = (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "ARG RIFTLAB_UID=10001" in text and "ARG RIFTLAB_GID=10001" in text  # never silently 1000
    assert "USER ${RIFTLAB_UID}:${RIFTLAB_GID}" in text and "USER root" not in text
    assert 'test "${RIFTLAB_UID}" -gt 0' in text  # refuses to build a root identity
    assert 'install -d -o "${RIFTLAB_UID}" -g "${RIFTLAB_GID}" -m 0750 /data /backups /work' in text
    assert "PIP_RETRIES=8" in text and "PIP_DEFAULT_TIMEOUT=60" in text
    for insecure in ("trusted-host", "--insecure", "verify=False", "chmod 777", "chmod -R"):
        assert insecure not in text


def test_secret_scripts_record_identity_and_never_use_root():
    staging = (ROOT / "deploy" / "staging" / "init-staging-secrets.sh").read_text(encoding="utf-8")
    production = (ROOT / "deploy" / "init-secrets.sh").read_text(encoding="utf-8")
    for script in (staging, production):
        assert "Refusing to use UID/GID 0" in script
        assert "chmod 600" in script and "chmod 777" not in script and "chmod -R" not in script
        assert "stat -c '%u:%g'" in script  # existing files with another owner are reported, not silently changed
    assert "staging.ids.env" in staging and "STAGING-FAKE-NOT-A-RIOT-KEY" in staging and "read -r" not in staging
    assert "RIFTLAB_UID=%s" in production
    preflight_sh = (ROOT / "deploy" / "staging" / "preflight.sh").read_text(encoding="utf-8")
    for expected in ("owned by ${uid}:${gid}", "mode 600", "image built for", "draftweaver-staging-workerdata",
                     "preflight --role"):
        assert expected in preflight_sh


# ------------------------------------------------------------------- tmpfs and mount ownership (dev3)

import re

STAGING_COMPOSE = ROOT / "deploy" / "staging" / "compose.staging.yml"
PRODUCTION_COMPOSE = ROOT / "deploy" / "compose.yml"


def interpolate(text, env):
    """Minimal Compose interpolation: ${VAR}, ${VAR:-default}, ${VAR:?error}. Raises on a missing required value."""
    def substitute(match):
        name, op, arg = match.group(1), match.group(2), match.group(3)
        value = env.get(name)
        if value:
            return value
        if op == ":?":
            raise KeyError(f"{name}: {arg}")
        if op == ":-":
            return arg
        return ""
    return re.sub(r"\$\{([A-Z_][A-Z0-9_]*)(?:(:\?|:-)([^}]*))?\}", substitute, text)


def rendered(path, uid, gid):
    env = {"RIFTLAB_UID": str(uid), "RIFTLAB_GID": str(gid), "RIFTLAB_BIND": "100.64.0.1"}
    return yaml.safe_load(interpolate(path.read_text(encoding="utf-8"), env))


def tmpfs_entries(service):
    value = service.get("tmpfs", [])
    return [value] if isinstance(value, str) else list(value)


@pytest.mark.parametrize("uid,gid", [(1000, 1000), (1001, 1002), (2001, 2001), (65534, 65534)])
def test_tools_work_tmpfs_is_owned_by_configured_identity(uid, gid):
    compose = rendered(STAGING_COMPOSE, uid, gid)
    tools = compose["services"]["tools"]
    assert tmpfs_entries(tools) == ["/tmp", f"/work:size=512m,uid={uid},gid={gid},mode=0750"]
    assert tools["user"] == f"{uid}:{gid}"
    assert {k: str(v) for k, v in tools["build"]["args"].items()} == {"RIFTLAB_UID": str(uid), "RIFTLAB_GID": str(gid)}


def test_tmpfs_ownership_uses_variables_not_hardcoded_ids():
    raw = yaml.safe_load(STAGING_COMPOSE.read_text(encoding="utf-8"))
    work = [entry for entry in tmpfs_entries(raw["services"]["tools"]) if entry.startswith("/work")]
    assert work == ["/work:size=512m,uid=${RIFTLAB_UID},gid=${RIFTLAB_GID},mode=0750"]
    assert "uid=1000" not in STAGING_COMPOSE.read_text(encoding="utf-8")
    with pytest.raises(KeyError, match="RIFTLAB_UID"):
        interpolate(STAGING_COMPOSE.read_text(encoding="utf-8"), {"RIFTLAB_GID": "1000"})


@pytest.mark.parametrize("path", [STAGING_COMPOSE, PRODUCTION_COMPOSE])
def test_every_writable_mount_is_owned_by_runtime_user_and_checked(path):
    """Audit guard: a new tmpfs or volume must be owned by the runtime user and covered by preflight."""
    compose = rendered(path, 2001, 2002)
    role_of = {"migrate": "migrate", "api": "api", "worker": "worker", "tools": "tools"}
    for name, service in compose["services"].items():
        if name == "postgres":
            assert service["volumes"] == ["pgdata:/var/lib/postgresql/data"]  # owned by the image's postgres user
            assert not tmpfs_entries(service)
            continue
        if name == "mock-riot":  # staging-only synthetic Riot API: stateless, unprivileged, internal, no secrets
            assert path == STAGING_COMPOSE
            assert service["user"] == "2001:2002" and service["read_only"] is True and service["cap_drop"] == ["ALL"]
            assert not service.get("volumes") and not service.get("ports") and not service.get("secrets")
            assert list(service["networks"]) == ["backend"]
            assert all(e.split(":")[0] in pf.SHARED_TMP_DIRS for e in tmpfs_entries(service)), tmpfs_entries(service)
            continue
        role = role_of[name]
        assert service["user"] == "2001:2002" and service["read_only"] is True and service["cap_drop"] == ["ALL"]
        checked = set(pf.WRITABLE_DIRS[role]) | set(pf.MOUNTED_WRITABLE_DIRS.get(role, []))
        for entry in tmpfs_entries(service):
            target, _, options = entry.partition(":")
            assert target in checked, (name, target)
            if target in pf.SHARED_TMP_DIRS:
                continue  # Docker default 1777 (sticky): shared scratch space
            opts = dict(item.split("=", 1) for item in options.split(",") if "=" in item)
            assert opts.get("uid") == "2001" and opts.get("gid") == "2002" and opts.get("mode") in ("0750", "0700"), entry
        for volume in service.get("volumes", []):
            target = volume.split(":")[1]
            if volume.endswith(":ro"):  # read-only inputs (imports, non-secret configuration) are never writable dirs
                assert target not in checked, (name, target)
                continue
            assert target in checked, (name, target)


def test_preflight_explains_root_owned_tmpfs():
    dirs = {"/tmp": writable(1000), "/work": pf.DirFacts(True, 0, False, 0o755, 0)}
    problems = pf.evaluate("tools", 1000, 1000, {"postgres_password": secret()}, dirs)
    assert len(problems) == 1
    assert "/work is not writable by UID 1000 (owned by UID 0)" in problems[0]
    assert "tmpfs" in problems[0] and "uid=${RIFTLAB_UID},gid=${RIFTLAB_GID},mode=0750" in problems[0]


@pytest.mark.parametrize("uid", [1000, 1001, 4242])
def test_preflight_accepts_tmpfs_owned_by_custom_identity(uid):
    dirs = {"/tmp": pf.DirFacts(True, 0, True, 0o1777, 0), "/work": pf.DirFacts(True, uid, True, 0o750, uid)}
    assert pf.evaluate("tools", uid, uid, {"postgres_password": secret(uid, uid)}, dirs) == []


def test_preflight_rejects_world_writable_private_directories():
    for role, path in (("tools", "/work"), ("worker", "/data"), ("worker", "/backups")):
        dirs = {p: writable(1000) for p in pf.WRITABLE_DIRS[role]}
        dirs[path] = pf.DirFacts(True, 1000, True, 0o777, 1000)
        secrets = {name: secret() for name in pf.ROLE_SECRETS[role]}
        problems = pf.evaluate(role, 1000, 1000, secrets, dirs)
        assert any(f"Directory {path} is world-writable" in item for item in problems), (role, path)
    # Strict secret checks are still in force alongside the directory checks.
    assert pf.evaluate("tools", 1000, 1000, {"postgres_password": secret(mode=0o644)}, all_dirs("tools"))


def test_preflight_checks_backups_only_when_mounted():
    secrets = {"postgres_password": secret(), "riot_api_key": secret()}
    assert pf.evaluate("worker", 1000, 1000, secrets, all_dirs("worker")) == []  # production: not mounted
    dirs = all_dirs("worker") | {"/backups": pf.DirFacts(True, 0, False, 0o755, 0)}
    problems = pf.evaluate("worker", 1000, 1000, secrets, dirs)
    assert len(problems) == 1 and "/backups is not writable by UID 1000" in problems[0]


def test_dev3_scripts_check_tmpfs_and_backups():
    preflight_sh = (ROOT / "deploy" / "staging" / "preflight.sh").read_text(encoding="utf-8")
    assert 'want_work="/work:size=512m,uid=${uid},gid=${gid},mode=0750"' in preflight_sh
    assert "--profile tools config" in preflight_sh
    smoke = (ROOT / "deploy" / "staging" / "smoke-test.sh").read_text(encoding="utf-8")
    assert "tools /work tmpfs owned by" in smoke and "worker /backups bind mount writable" in smoke
    env = (ROOT / "deploy" / "staging" / "staging.env").read_text(encoding="utf-8")
    assert "STAGING_IMAGE_TAG=0.9.0-dev1" in env  # current staging image (M5)
    assert "RIFTLAB_RIOT_COLLECTION=mock" in env and "RIFTLAB_RIOT_COLLECTION=live" not in env
    for path in (STAGING_COMPOSE, PRODUCTION_COMPOSE, ROOT / "deploy" / "Dockerfile"):
        text = path.read_text(encoding="utf-8")
        assert "mode=1777" not in text and "mode=0777" not in text and "chmod 777" not in text


# ------------------------------------------------------------------- M1 closeout: clean package extraction

import importlib.util
import shutil
import stat
import subprocess
import tarfile


def build_package_into(directory, target="staging"):
    spec = importlib.util.spec_from_file_location("build_package", ROOT / "deploy" / "build_package.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main(directory, target=target) == 0
    archives = list(Path(directory).glob("*.tar.gz"))
    assert len(archives) == 1
    return archives[0]


def test_clean_extraction_creates_reports_directory(tmp_path):
    archive = build_package_into(tmp_path / "out")
    target = tmp_path / "extract"
    with tarfile.open(archive) as tar:
        names = tar.getnames()
        tar.extractall(target, filter="data")
    root = target / "draftweaver-staging"
    staging = root / "deploy" / "staging"
    # The archive carries no empty directories and nothing generated on a host.
    assert not any("/reports" in name or "staging-secrets" in name.replace("init-staging-secrets", "")
                   or name.endswith("staging.ids.env") for name in names)
    assert not (staging / "reports").exists()
    assert (staging / "ensure-staging-dirs.sh").exists()
    for script in ("init-staging-secrets.sh", "preflight.sh", "smoke-test.sh"):
        assert "ensure-staging-dirs.sh" in (staging / script).read_text(encoding="utf-8"), script
    with tarfile.open(archive) as tar:
        assert tar.getmember("draftweaver-staging/deploy/staging/ensure-staging-dirs.sh").mode == 0o755
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash not available; static checks above still ran")
    for _ in range(2):  # creating twice is safe and leaves the directory in place
        result = subprocess.run([bash, "ensure-staging-dirs.sh"], cwd=staging, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    assert (staging / "reports").is_dir()
    if os.name == "posix":
        assert stat.S_IMODE((staging / "reports").stat().st_mode) == 0o700


def test_group_package_carries_the_group_stack_and_nothing_from_staging(tmp_path):
    archive = build_package_into(tmp_path / "out", target="group")
    with tarfile.open(archive) as tar:
        names = tar.getnames()
        modes = {m.name: m.mode for m in tar.getmembers()}
        compose = tar.extractfile("draftweaver-group/deploy/group/compose.group.yml").read().decode()
        env = tar.extractfile("draftweaver-group/deploy/group/group.env").read().decode()
    assert all(name.startswith("draftweaver-group/") for name in names)
    for required in ("compose.group.yml", "group.env", "init-group-secrets.sh", "set-riot-key.sh", "README.md"):
        assert f"draftweaver-group/deploy/group/{required}" in names, required
    assert modes["draftweaver-group/deploy/group/set-riot-key.sh"] == 0o755
    assert not any("deploy/staging" in name or "group-secrets/" in name or name.endswith("group.ids.env") for name in names)
    assert "mock-riot" not in compose and chr(13) not in compose
    # Shipped safe: real collection off, HTTPS required behind one trusted proxy.
    assert "RIFTLAB_RIOT_COLLECTION=disabled" in env and "RIFTLAB_REQUIRE_HTTPS=1" in env
