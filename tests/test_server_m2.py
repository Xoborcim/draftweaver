"""M2: central archive import, desktop/server analytics parity, derived caches, privacy boundaries, worker jobs and
encrypted backups. Every test works on synthetic fixtures and temporary databases; no production data is touched."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile

import pytest
from sqlalchemy import String, func, inspect, select, text

from riftlab.archive import Archive
from riftlab.db import connect
from riftlab.server.archive_import import NOT_IMPORTED, ImportCancelled, ImportFailed, import_archive
from riftlab.server.config import ServerConfig
from riftlab.server.db import Database, migrate, schema
from riftlab.server.fixtures import FRIENDS, build, settings_for

from conftest import new_database_url

ROOT = Path(__file__).resolve().parents[1]
NOTE = "PRIVATE-DESKTOP-NOTE"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.fixture(scope="session")
def social_fixture(tmp_path_factory):
    """One synthetic social archive (Duo Lab, Team Lab, ranks, scans, a private note). Tests copy it, never write it."""
    path = tmp_path_factory.mktemp("fixture") / "social.sqlite3"
    summary = build(path, matches=36, social=True)
    assert summary["valid"]
    return path


@pytest.fixture
def source(social_fixture, tmp_path):
    copy = tmp_path / "source.sqlite3"
    shutil.copyfile(social_fixture, copy)
    return copy


def count(database, table):
    with database.read() as connection:
        return connection.execute(select(func.count()).select_from(table)).scalar()


def imported(database, source, tmp_path, **options):
    report = import_archive(source, database, tmp_path / "work", settings=settings_for(source), **options)
    assert report["status"] == "verified", report["discrepancies"]
    return report


# ----------------------------------------------------------------------------------------------- migrations
@pytest.mark.parametrize("kind", ["sqlite", "postgresql"])
def test_s0001_database_upgrades_to_s0002_keeping_rows(kind, tmp_path, request):
    from alembic import command
    db = Database(new_database_url(kind, tmp_path, request))
    try:
        with db.transaction() as connection:
            command.upgrade(migrate._config(connection), "s0001_baseline")
        with db.transaction() as connection:
            db.enqueue(connection, "ping", {"nonce": "kept"})
            db.insert_ignore(connection, schema.accounts, [{"puuid": "S" * 78, "region": "americas", "riot_id": "A#B",
                                                            "platform": "NA1", "resolved_at": 1.0}])
        assert migrate.upgrade(db) == migrate.head()  # s0002 and every later revision keep M1 rows
        names = set(inspect(db.engine).get_table_names())
        assert {table.name for table in schema.metadata.tables.values() if table.name in schema.M2_TABLES} <= names
        assert set(schema.M2_TABLES) <= names
        assert count(db, schema.jobs) == 1 and count(db, schema.accounts) == 1
        assert migrate.upgrade(db) == migrate.head()  # idempotent
    finally:
        db.dispose()


# ----------------------------------------------------------------------------------------------- import
def test_full_import_is_verified_byte_identical_and_idempotent(database, source, tmp_path):
    before = sha(source)
    report = imported(database, source, tmp_path)
    assert sha(source) == before  # the source archive is never modified
    stages = report["stages"]
    assert stages["regression_from_server"]["identical_to_source"]
    assert stages["regression"]["cohort"]["identical_to_source"]
    assert all(entry["cohort_identical"] and entry["server_index_consistent"] and entry["server_groups_consistent"]
               and entry["recurring_groups"] == "identical to source" for entry in stages["duo_lab"].values())
    with closing(sqlite3.connect(source)) as src, database.read() as connection:
        raw = {(m, k): (bytes(b), s) for m, k, b, s in src.execute(
            "SELECT match_id, kind, body_gzip, sha256 FROM raw_responses")}
        rows = connection.execute(select(schema.raw_responses.c.match_id, schema.raw_responses.c.kind,
                                         schema.raw_responses.c.body_gzip, schema.raw_responses.c.sha256)).all()
        assert len(rows) == len(raw) > 0
        for match_id, kind, body, digest in rows:
            assert (bytes(body), digest) == raw[(match_id, kind)]  # byte-identical compressed payloads
            assert hashlib.sha256(gzip.decompress(bytes(body))).hexdigest() == digest
        source_counts = {name: src.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                         for name in ("accounts", "discoveries", "matches", "participants", "timeline_frames",
                                      "timeline_deaths", "teammate_accounts", "teammate_appearances",
                                      "teammate_aliases", "recurring_groups", "team_members",
                                      "official_rank_observations", "scans", "scan_pages")}
    target = {name: count(database, schema.metadata.tables[f"archive_{name}"]) for name in source_counts}
    assert target == source_counts

    again = imported(database, source, tmp_path)  # repeat: nothing duplicated, nothing rewritten
    assert {name: count(database, schema.metadata.tables[f"archive_{name}"]) for name in source_counts} == target
    assert again["stages"]["regression_from_server"]["identical_to_source"]
    with database.read() as connection:
        batches = connection.execute(select(func.count()).select_from(schema.import_batches)).scalar()
    assert batches == 2


def test_interrupted_import_resumes_without_duplicates(database, source, tmp_path):
    with pytest.raises(ImportFailed):
        import_archive(source, database, tmp_path / "work", settings=settings_for(source), chunk_rows=25,
                       fail_after_chunks=3)
    with database.read() as connection:
        progress = connection.execute(select(schema.import_progress)).mappings().all()
        interrupted = connection.execute(select(schema.import_batches.c.status)).scalars().all()
    assert progress and not all(row["complete"] for row in progress)
    report = imported(database, source, tmp_path, chunk_rows=25)
    with database.read() as connection:
        progress = connection.execute(select(schema.import_progress)).mappings().all()
        states = connection.execute(select(schema.import_batches.c.status)).scalars().all()
    assert all(row["complete"] for row in progress)
    assert max(row["chunks_done"] for row in progress) > 1  # bounded chunks, not one huge transaction
    assert "interrupted" in states and report["status"] == "verified"
    with closing(sqlite3.connect(source)) as src:
        assert count(database, schema.participants) == src.execute("SELECT count(*) FROM participants").fetchone()[0]


def test_cancelled_import_raises_and_can_be_rerun(database, source, tmp_path):
    with pytest.raises(ImportCancelled):
        import_archive(source, database, tmp_path / "work", settings=settings_for(source), cancel=lambda: True)
    imported(database, source, tmp_path)


def test_older_source_never_replaces_newer_server_rows(database, source, tmp_path):
    imported(database, source, tmp_path)
    friend_puuid = FRIENDS[0][1]
    newer, older = tmp_path / "newer.sqlite3", tmp_path / "older.sqlite3"
    for path, riot_id, delta in ((newer, "Renamed Friend#TEST", 1000.0), (older, "Stale Friend#TEST", -1000.0)):
        shutil.copyfile(source, path)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE accounts SET riot_id = ?, resolved_at = resolved_at + ? WHERE puuid = ?",
                       (riot_id, delta, friend_puuid))
    imported(database, newer, tmp_path)
    imported(database, older, tmp_path)
    with database.read() as connection:
        riot_id = connection.execute(select(schema.accounts.c.riot_id)
                                     .where(schema.accounts.c.puuid == friend_puuid)).scalar()
    assert riot_id == "Renamed Friend#TEST"


def test_stored_raw_resources_are_never_downgraded(database, source, tmp_path):
    imported(database, source, tmp_path)
    from riftlab.server.archive_import import _merge
    with closing(sqlite3.connect(source)) as src:
        match_id, kind, digest, checked = src.execute(
            "SELECT match_id, kind, sha256, checked_at FROM resources WHERE status='stored' LIMIT 1").fetchone()
    resources = schema.resources
    with database.transaction() as connection:
        _merge(database, connection, resources, [{"match_id": match_id, "kind": kind, "status": "missing",
                                                  "sha256": None, "checked_at": (checked or 0) + 10_000,
                                                  "reason": "later 404"}], "resource", ("match_id", "kind"))
    with database.read() as connection:
        row = connection.execute(select(resources.c.status, resources.c.sha256)
                                 .where(resources.c.match_id == match_id, resources.c.kind == kind)).one()
    assert tuple(row) == ("stored", digest)


# ----------------------------------------------------------------------------------------------- privacy
def test_private_desktop_data_never_reaches_the_server(database, source, tmp_path):
    imported(database, source, tmp_path)
    with closing(sqlite3.connect(source)) as src:
        assert src.execute("SELECT count(*) FROM teammate_preferences WHERE notes LIKE ?", (f"%{NOTE}%",)).fetchone()[0]
    columns = {column.name for column in schema.teammate_preferences.c}
    assert "notes" not in columns
    names = set(inspect(database.engine).get_table_names())
    for private in ("api_requests", "api_limits", "api_cooldowns", "duo_snapshots", "replay_notes", "live_sessions",
                    "overlay_preferences", "training_preferences", "bookmarks"):
        assert private not in names and f"archive_{private}" not in names
    with database.read() as connection:  # the note text appears nowhere in any server table
        for table in schema.metadata.sorted_tables:
            for column in table.c:
                if isinstance(column.type, String):
                    hit = connection.execute(select(func.count()).select_from(table)
                                             .where(column.like(f"%{NOTE}%"))).scalar()
                    assert hit == 0, f"{table.name}.{column.name}"
    assert "teammate_preferences.notes" in json.dumps(NOT_IMPORTED)


def test_api_serves_archive_and_analytics_only_to_authenticated_callers(database):
    """M2 exposed no archive routes; since M3 they exist but every one of them requires a session."""
    from fastapi.testclient import TestClient
    from riftlab.server.app import create_server_app
    cfg = ServerConfig(role="api", database_url=database.engine.url.render_as_string(hide_password=False),
                       secrets_dir=Path(tempfile.mkdtemp()), data_dir=Path(tempfile.gettempdir()))
    app = create_server_app(cfg, database, pepper="p" * 40)
    public = {("GET", "/v1/health"), ("GET", "/v1/ready"), ("POST", "/v1/auth/login"), ("POST", "/v1/auth/register"),
              ("POST", "/v1/auth/refresh"), ("GET", "/v1/compat")}  # compat: public version handshake (M4)
    seen = set()
    with TestClient(app) as client:
        for route in _all_routes(app):
            for method in route.methods - {"HEAD", "OPTIONS"}:
                path = route.path.replace("{", "").replace("}", "")
                seen.add(route.path)
                status = client.request(method, path, json={}).status_code
                if (method, route.path) in public:
                    assert status in (200, 400, 503), (method, route.path)
                else:
                    assert status == 401, (method, route.path, status)
    assert any("/accounts/{account_id}/overview" in path for path in seen)
    assert not any("riot" in path or "raw" in path for path in seen)


def _all_routes(app):
    for route in app.routes:
        if getattr(route, "methods", None):
            yield route
        for inner in getattr(getattr(route, "original_router", None), "routes", ()):
            yield inner


# ----------------------------------------------------------------------------------------------- parity
from riftlab.server.acceptance import cases as _cases  # noqa: E402  (shared with the staging acceptance run)


def test_desktop_and_server_analytics_are_identical(database, source, tmp_path):
    from riftlab.server.compat import server_archive
    imported(database, source, tmp_path)
    settings = settings_for(source)
    with closing(connect(source, read_only=True)) as db:
        desktop = _cases(Archive(db, settings))
    with database.read() as connection:
        server = _cases(server_archive(connection, settings))
    assert desktop["history"] and desktop["team_members"] and desktop["partners"]
    assert [key for key in desktop if desktop[key] != server.get(key)] == []


def test_server_adapter_rejects_unregistered_sql(database):
    from riftlab.server.compat import ArchiveSession, UnsupportedStatement
    with database.read() as connection:
        session = ArchiveSession(connection)
        with pytest.raises(UnsupportedStatement):
            session.execute("DELETE FROM matches")
        with pytest.raises(UnsupportedStatement):
            session.execute("SELECT * FROM api_requests")


# ----------------------------------------------------------------------------------------------- caches
def test_derived_summaries_are_incremental_bounded_and_invalidated(database, source, tmp_path):
    from riftlab.server.analytics_service import ServerDerivedCache, cached, generation, invalidate
    imported(database, source, tmp_path)
    settings = settings_for(source)
    cache = ServerDerivedCache(database)
    first = cache.refresh(settings, batch=4, limit=5)
    assert first["built"] == 5 and first["pending"] > 0
    rest = cache.refresh(settings, batch=4)
    assert rest["built"] == first["pending"] and rest["pending"] == 0
    again = cache.refresh(settings)
    assert again["built"] == 0 and again["unchanged"] == first["built"] + rest["built"]
    ds = schema.derived_summaries
    with database.transaction() as connection:  # a changed source fingerprint re-derives exactly that match
        match_id = connection.execute(select(ds.c.match_id).limit(1)).scalar()
        connection.execute(ds.update().where(ds.c.match_id == match_id).values(fingerprint="stale"))
    assert cache.refresh(settings)["built"] == 1
    stopped = cache.refresh(settings, cancel=lambda: True)
    assert stopped["built"] == 0

    result, hit = cached(database, settings, "analytics", {})
    assert result and not hit
    assert cached(database, settings, "analytics", {}) == (result, True)
    _, before = generation(database, settings)
    invalidate(database, settings)
    _, after = generation(database, settings)
    assert after == before + 1
    recomputed, hit = cached(database, settings, "analytics", {})
    assert not hit and recomputed == result
    with database.read() as connection:
        generations = set(connection.execute(select(schema.analytics_cache.c.generation)).scalars())
    assert generations == {after}  # stale results purged, never served


def test_import_bumps_generation_so_cached_results_refresh(database, source, tmp_path):
    from riftlab.server.analytics_service import cached, generation
    imported(database, source, tmp_path)
    settings = settings_for(source)
    cached(database, settings, "history", {})
    _, before = generation(database, settings)
    imported(database, source, tmp_path)
    _, after = generation(database, settings)
    assert after > before
    assert cached(database, settings, "history", {})[1] is False


def test_server_analytics_match_desktop_functions(database, source, tmp_path):
    from riftlab.analytics import Filters, analytics
    from riftlab.server.analytics_service import cached
    imported(database, source, tmp_path)
    settings = settings_for(source)
    with closing(connect(source, read_only=True)) as db:
        desktop = json.loads(json.dumps(analytics(Archive(db, settings), Filters(queue=420)), default=str))
    assert cached(database, settings, "analytics", {"queue": 420})[0] == desktop


# ----------------------------------------------------------------------------------------------- worker jobs
def _worker(database, tmp_path, **extra):
    from riftlab.server.worker import Worker
    cfg = ServerConfig(role="worker", database_url=database.engine.url.render_as_string(hide_password=False),
                       secrets_dir=Path(tempfile.mkdtemp()), data_dir=tmp_path, heartbeat_seconds=0.05,
                       poll_seconds=0.01, max_load_per_cpu=1000, min_available_mb=0, work_dir=tmp_path / "w", **extra)
    return Worker(cfg, database)


def _job(database, worker, kind, payload):
    with database.transaction() as connection:
        job_id = database.enqueue(connection, kind, payload, priority=1)
    assert worker.run_once()
    with database.read() as connection:
        return connection.execute(select(schema.jobs).where(schema.jobs.c.id == job_id)).mappings().one()


def test_worker_runs_import_derive_and_warm_jobs(database, social_fixture, tmp_path):
    from riftlab.server.fixtures import OWNER_RIOT_ID
    from riftlab.server.worker import EXCLUSIVE_KINDS
    assert {"archive_import", "derive_analytics", "analytics_warm", "backup"} <= EXCLUSIVE_KINDS
    imports = tmp_path / "imports"
    imports.mkdir()
    shutil.copyfile(social_fixture, imports / "archive.sqlite3")
    worker = _worker(database, tmp_path, import_dir=imports)
    outside = _job(database, worker, "archive_import", {"source": "../../etc/passwd", "riot_id": OWNER_RIOT_ID})
    assert outside["state"] == "failed" and "import directory" in outside["error"]
    job = _job(database, worker, "archive_import", {"source": "archive.sqlite3", "riot_id": OWNER_RIOT_ID})
    assert job["state"] == "done" and job["result"]["status"] == "verified"
    job = _job(database, worker, "derive_analytics", {"riot_id": OWNER_RIOT_ID, "region": "americas"})
    assert job["state"] == "done" and job["result"]["pending"] == 0 and job["result"]["built"] > 0
    job = _job(database, worker, "analytics_warm", {"riot_id": OWNER_RIOT_ID})
    assert job["state"] == "done" and set(job["result"]["kinds"].values()) == {"computed"}
    missing = _job(database, worker, "backup", {})
    assert missing["state"] == "failed" and "RIFTLAB_BACKUP_DIR" in missing["error"]


# ----------------------------------------------------------------------------------------------- backups
from riftlab.server import backup as backups  # noqa: E402


def test_retention_keeps_daily_weekly_monthly_and_never_counts_incomplete_points():
    now = datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc)
    points = [{"path": Path(f"p{day:03d}"), "time": now - timedelta(days=day), "complete": True} for day in range(200)]
    points.insert(0, {"path": Path("partial-newest"), "time": now + timedelta(hours=1), "complete": False})
    keep, delete = backups.plan_retention(points)
    kept_days = sorted(int(path.name[1:]) for path in keep)
    assert kept_days[:14] == list(range(14))           # 14 daily
    assert len(keep) <= 14 + 8 + 6 and len(keep) >= 20  # plus weekly and monthly, overlapping
    assert max(kept_days) >= 120                        # newest point of each of six months reaches back ~4 months
    assert Path("partial-newest") not in keep and Path("partial-newest") not in delete
    assert backups.plan_retention([{"path": Path("old"), "time": now - timedelta(days=900), "complete": True}]) \
        == ([Path("old")], [])  # age alone never deletes the only recovery point


def test_prune_deletes_nothing_without_a_verified_recovery_point(tmp_path):
    for day in range(30):
        point = tmp_path / f"staging-{(datetime(2026, 1, 1) + timedelta(days=day)).strftime('%Y%m%dT%H%M%SZ')}"
        point.mkdir()
        (point / "COMPLETE").write_text("{}")  # complete marker but no valid contents: fails verification
    result = backups.prune(tmp_path, "staging")
    assert result["pruned"] == [] and "nothing is deleted" in result["skipped"]
    assert len(list(tmp_path.iterdir())) == 30


def _tools_available():
    try:
        import pixeltable_pgserver  # noqa: F401
    except ImportError:
        return False
    return shutil.which("gpg") is not None


@pytest.fixture
def pg_tools(monkeypatch):
    if not _tools_available():
        pytest.skip("gpg or embedded PostgreSQL tools not available")
    import pixeltable_pgserver
    monkeypatch.setenv("RIFTLAB_PG_BIN", str(Path(pixeltable_pgserver.__file__).parent / "pginstall" / "bin"))


@pytest.fixture
def offserver_key():
    """An ephemeral key pair standing in for the off-server key. Only the public half is given to ``create``."""
    home = Path(tempfile.mkdtemp(prefix="g"))  # short path: gpg-agent socket length limits
    gpg = ["gpg", "--batch", "--pinentry-mode", "loopback", "--homedir", backups._gpg_arg(home)]
    subprocess.run(gpg + ["--passphrase", "", "--quick-gen-key", "RiftLab Test Backup <test@invalid>",
                          "default", "default", "1d"], check=True, capture_output=True)
    public = home.parent / f"{home.name}-public.asc"
    public.write_bytes(subprocess.run(gpg + ["--armor", "--export"], check=True, capture_output=True).stdout)
    yield home, public
    if shutil.which("gpgconf"):
        subprocess.run(["gpgconf", "--homedir", backups._gpg_arg(home), "--kill", "gpg-agent"], capture_output=True)
    shutil.rmtree(home, ignore_errors=True)
    public.unlink(missing_ok=True)


@pytest.fixture
def pg_database(postgres_url, tmp_path, request):
    db = Database(new_database_url("postgresql", tmp_path, request))
    migrate.upgrade(db)
    yield db
    db.dispose()


def test_backup_create_verify_restore_isolated(pg_tools, offserver_key, pg_database, source, tmp_path):
    home, public = offserver_key
    imported(pg_database, source, tmp_path)
    url = pg_database.engine.url.render_as_string(hide_password=False)
    store = tmp_path / "store"
    manifest = backups.create(url, store, "staging", public, workdir=tmp_path,
                              config={"RIFTLAB_ENVIRONMENT": "staging", "RIFTLAB_DB_PASSWORD": "never",
                                      "RIFTLAB_TOKEN_PEPPER": "never"})
    point = store / manifest["name"]
    assert manifest["restore_check"]["identical"]
    assert sorted(path.name for path in point.iterdir()) == ["COMPLETE", "SHA256SUMS", "config.json.gpg",
                                                             "db.dump.gpg", "manifest.json"]
    assert b"never" not in (point / "manifest.json").read_bytes()
    assert not list(tmp_path.glob("riftlab-backup-*"))  # plaintext working files removed
    assert backups.verify(point)["ok"]

    live_before = backups.facts  # live database is never touched by a restore
    with pg_database.read() as connection:
        before = live_before(connection)
    report = backups.restore(point, url, gnupg_home=home, workdir=tmp_path)
    try:
        assert report["identical_to_manifest"] and report["decrypted"]
        assert report["restored_database"] != pg_database.engine.url.database
        assert backups.raw_payload_check(url, report["restored_database"]) == 0
        restored = Database(backups._admin_url(url, report["restored_database"]))
        with restored.read() as connection:
            settings_blob = connection.execute(text("SELECT count(*) FROM archive_teammate_preferences")).scalar()
        restored.dispose()
        assert settings_blob == count(pg_database, schema.teammate_preferences)
    finally:
        backups.drop_database(url, report["restored_database"])
    with pg_database.read() as connection:
        assert backups.facts(connection) == before
    decrypted = subprocess.run(["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "", "--homedir",
                                backups._gpg_arg(home), "--decrypt", backups._gpg_arg(point / "config.json.gpg")],
                               check=True, capture_output=True).stdout
    config = json.loads(decrypted)
    assert config["settings"] == {"RIFTLAB_ENVIRONMENT": "staging"}  # credentials never enter a backup

    with pytest.raises(backups.BackupError):
        backups.restore(point, url, gnupg_home=home, target_name=pg_database.engine.url.database)
    with pytest.raises(backups.BackupError):
        backups.drop_database(url, pg_database.engine.url.database)

    (point / "db.dump.gpg").write_bytes((point / "db.dump.gpg").read_bytes()[:-10] + b"0" * 10)
    checked = backups.verify(point)
    assert not checked["ok"] and "db.dump.gpg checksum mismatch" in checked["problems"]
    with pytest.raises(backups.BackupError):
        backups.restore(point, url, gnupg_home=home)


def test_failed_backup_keeps_previous_points_and_leaves_no_complete_marker(pg_tools, offserver_key, pg_database,
                                                                          tmp_path, monkeypatch):
    _, public = offserver_key
    url = pg_database.engine.url.render_as_string(hide_password=False)
    store = tmp_path / "store"
    first = backups.create(url, store, "staging", public, workdir=tmp_path, restore_check=False,
                           now=datetime(2026, 11, 1, tzinfo=timezone.utc))
    monkeypatch.setenv("RIFTLAB_PG_BIN", str(tmp_path / "missing-bin"))
    monkeypatch.setattr(backups, "_tool", lambda name: str(tmp_path / "missing-bin" / name)
                        if name.startswith("pg_") else shutil.which(name))
    with pytest.raises((backups.BackupError, OSError)):
        backups.create(url, store, "staging", public, workdir=tmp_path, now=datetime(2026, 11, 2, tzinfo=timezone.utc))
    points = backups.recovery_points(store, "staging")
    assert [point["path"].name for point in points] == [first["name"]] and points[0]["complete"]
    assert backups.verify(store / first["name"])["ok"]
    assert list(store.glob(".partial-*"))  # evidence of the failure stays, but never counts as a recovery point
    assert backups.prune(store, "staging")["pruned"] == []


def test_private_key_material_is_refused(pg_tools, offserver_key, tmp_path):
    home, _ = offserver_key
    secret = tmp_path / "secret.asc"
    secret.write_bytes(subprocess.run(["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "",
                                       "--homedir", backups._gpg_arg(home), "--armor", "--export-secret-keys"],
                                      check=True, capture_output=True).stdout)
    keyring = Path(tempfile.mkdtemp(prefix="k"))
    try:
        with pytest.raises(backups.BackupError):
            backups.key_fingerprint(secret, keyring)
    finally:
        shutil.rmtree(keyring, ignore_errors=True)


# ----------------------------------------------------------------------------------------------- shared definitions
def test_shared_definitions_agree_with_desktop_and_draftweaver_labels():
    from riftlab import definitions as d
    from riftlab.match_detail import PLATFORMS
    from types import SimpleNamespace
    from riftlab.models import match_basics
    from riftlab.team import ROLES
    assert d.ROLES == ROLES and d.PLATFORMS == PLATFORMS
    for version in ("16.23.729.1234", "9.3.1", "16.1", "garbage", ""):
        basics = match_basics(SimpleNamespace(gameVersion=version, gameDuration=None, gameEndTimestamp=None,
                                              gameStartTimestamp=1, gameCreation=1, participants=[]))
        assert d.patch(version) == basics[0]
    assert d.patch("16.23.1") == "16.23"  # Draftweaver assetVersion
    assert (d.queue_id("solo"), d.queue_id("flex"), d.queue_id(420), d.queue_id("ranked")) == (420, 440, 420, None)
    assert (d.platform("na1"), d.routing_region("euw1"), d.routing_region("xx")) == ("NA1", "europe", None)
    assert d.role("bottom") == "BOTTOM" and d.role("Invalid") is None and d.role("") is None
    assert d.champion_key("Kai'Sa") == d.champion_key("kaisa") and d.champion_key("Nunu & Willump") == "nunuwillump"


def test_population_data_is_not_part_of_the_personal_server_schema():
    names = set(schema.metadata.tables)
    assert not {name for name in names if name.startswith("meta") or "population" in name}
    source_files = (ROOT / "riftlab" / "server").rglob("*.py")
    assert not [path for path in source_files if "data.json" in path.read_text(encoding="utf-8")]


def test_staging_acceptance_passes_every_check_in_a_temporary_database(pg_tools, pg_database, tmp_path):
    from riftlab.server import acceptance
    url = pg_database.engine.url.render_as_string(hide_password=False)
    cfg = ServerConfig(role="cli", database_url=url, secrets_dir=Path(tempfile.mkdtemp()), data_dir=tmp_path,
                       environment="staging", backup_dir=tmp_path / "backups")
    with pg_database.read() as connection:
        live = backups.facts(connection)
    result = acceptance.run_isolated(cfg, tmp_path / "work", matches=30, ephemeral_key=True)
    assert [check["name"] for check in result["checks"] if not check["ok"]] == []
    assert len(result["checks"]) >= 17 and result["ok"]
    with pg_database.read() as connection:
        assert backups.facts(connection) == live  # the configured database is never written
        leftovers = connection.execute(text(
            "SELECT count(*) FROM pg_database WHERE datname LIKE 'riftlab_acceptance%' "
            "OR datname LIKE 'riftlab_restore%'")).scalar()
    assert leftovers == 0


# ----------------------------------------------------------------------------------------------- homelab staging fixes
def test_snapshot_falls_back_to_a_private_copy_when_the_source_directory_is_read_only(social_fixture, tmp_path,
                                                                                    monkeypatch):
    """A WAL archive in a read-only directory cannot be opened with ``mode=ro`` (SQLite must create ``-shm``). The
    snapshot then copies the bytes privately; the source is never written."""
    from riftlab.server import importer
    source = tmp_path / "imports" / "archive.sqlite3"
    source.parent.mkdir()
    shutil.copyfile(social_fixture, source)
    with closing(sqlite3.connect(source)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    before = sha(source)
    real, calls = importer._backup, []

    def read_only_directory(uri, destination):
        calls.append(uri)
        if uri.endswith("?mode=ro"):
            raise sqlite3.OperationalError("unable to open database file")
        return real(uri, destination)
    monkeypatch.setattr(importer, "_backup", read_only_directory)
    target = tmp_path / "work"
    target.mkdir()
    importer.snapshot(source, target / "snap.sqlite3")
    assert len(calls) == 2 and sha(source) == before
    assert sorted(path.name for path in target.iterdir()) == ["snap.sqlite3"]  # private copy removed
    with closing(sqlite3.connect(target / "snap.sqlite3")) as copy, closing(sqlite3.connect(social_fixture)) as orig:
        assert copy.execute("SELECT count(*), max(match_id) FROM matches").fetchone() == \
            orig.execute("SELECT count(*), max(match_id) FROM matches").fetchone()


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs POSIX directory permissions as a non-root user")
def test_central_import_reads_an_archive_from_a_read_only_directory(database, social_fixture, tmp_path):
    imports = tmp_path / "imports"
    imports.mkdir()
    shutil.copyfile(social_fixture, imports / "archive.sqlite3")
    before = sha(imports / "archive.sqlite3")
    os.chmod(imports, 0o555)
    try:
        report = imported(database, imports / "archive.sqlite3", tmp_path)
    finally:
        os.chmod(imports, 0o755)
    assert report["status"] == "verified" and sha(imports / "archive.sqlite3") == before
    assert sorted(path.name for path in imports.iterdir()) == ["archive.sqlite3"]


def test_dry_run_refuses_a_shared_target_without_writing(database, social_fixture, tmp_path):
    from riftlab.server.importer import dry_run
    imported(database, copy_fixture(social_fixture, tmp_path, "mine"), tmp_path)
    other = tmp_path / "other.sqlite3"
    build(other, matches=12, seed=99)
    with database.read() as connection:
        before = connection.execute(select(func.count()).select_from(schema.import_batches)).scalar()
        raw_before = connection.execute(select(func.count()).select_from(schema.raw_responses)).scalar()
    report = dry_run(other, database, tmp_path / "dry", settings=settings_for(other), require_regression_pass=False)
    assert report["status"] == "discrepancies" and "isolated target" in report["discrepancies"][0]
    with database.read() as connection:
        assert connection.execute(select(func.count()).select_from(schema.import_batches)).scalar() == before
        assert connection.execute(select(func.count()).select_from(schema.raw_responses)).scalar() == raw_before


def test_cli_dry_run_uses_a_temporary_database(tmp_path, monkeypatch, capsys):
    from riftlab.server import cli
    live = tmp_path / "live.sqlite3"
    url = f"sqlite:///{live.as_posix()}"
    monkeypatch.setenv("RIFTLAB_DATABASE_URL", url)
    db = Database(url)
    migrate.upgrade(db)
    db.dispose()
    archive = tmp_path / "a.sqlite3"
    build(archive, matches=8)
    from riftlab.server.fixtures import OWNER_RIOT_ID
    code = cli.main(["import-dry-run", str(archive), "--workdir", str(tmp_path / "w"), "--riot-id", OWNER_RIOT_ID,
                     "--fixture"])
    assert code == 0
    db = Database(url)
    with db.read() as connection:
        assert connection.execute(select(func.count()).select_from(schema.matches)).scalar() == 0
    db.dispose()
    assert not list((tmp_path / "w").glob("riftlab_dryrun-*.sqlite3"))


def copy_fixture(fixture, tmp_path, name):
    target = tmp_path / f"{name}.sqlite3"
    shutil.copyfile(fixture, target)
    return target


def test_backup_with_a_missing_key_writes_nothing_and_is_not_retried(database, tmp_path):
    root = tmp_path / "backups"
    with pytest.raises(backups.BackupError):
        backups.create("postgresql://unused/none", root, "staging", tmp_path / "absent.asc", workdir=tmp_path)
    assert not root.exists() or not list(root.iterdir())
    worker = _worker(database, tmp_path, backup_dir=root, backup_public_key=tmp_path / "absent.asc")
    job = _job(database, worker, "backup", {})
    assert job["state"] == "failed" and job["attempts"] == 1 and "public key" in job["error"]
    assert not root.exists() or not list(root.iterdir())


def test_staging_acceptance_with_the_operator_public_key_only(pg_tools, offserver_key, pg_database, tmp_path):
    """Staging never holds a private key: the run encrypts to the operator key, verifies ciphertext and leaves the
    real backup directory as it was; decryption is the off-server drill."""
    from riftlab.server import acceptance
    home, public = offserver_key
    url = pg_database.engine.url.render_as_string(hide_password=False)
    root = tmp_path / "backups"
    (root / "staging-20261201T000000Z").mkdir(parents=True)  # stands in for a real recovery point
    cfg = ServerConfig(role="cli", database_url=url, secrets_dir=Path(tempfile.mkdtemp()), data_dir=tmp_path,
                       environment="staging", backup_dir=root, backup_public_key=public)
    result = acceptance.run_isolated(cfg, tmp_path / "work", matches=20)
    names = [check["name"] for check in result["checks"]]
    assert [name for name in names if not next(c for c in result["checks"] if c["name"] == name)["ok"]] == []
    assert "recovery point encrypted to the configured public key" in names
    assert not any("decrypted restore" in name for name in names)
    assert sorted(path.name for path in root.iterdir()) == ["staging-20261201T000000Z"]
    missing = ServerConfig(role="cli", database_url=url, secrets_dir=Path(tempfile.mkdtemp()), data_dir=tmp_path,
                           environment="staging", backup_dir=root, backup_public_key=tmp_path / "absent.asc")
    result = acceptance.run_isolated(missing, tmp_path / "work2", matches=12)
    assert [c["name"] for c in result["checks"] if not c["ok"]] == ["operator backup public key configured"]
