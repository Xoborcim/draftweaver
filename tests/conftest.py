"""Shared server test fixtures: one embedded PostgreSQL per session and a fresh migrated database per test."""

from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

import pytest


@pytest.fixture(scope="session")
def postgres_url():
    pgserver = pytest.importorskip("pixeltable_pgserver", reason="embedded PostgreSQL not installed (pip install .[pgtest])")
    root = Path(tempfile.gettempdir()) / f"riftlab-pg-{uuid4().hex}"
    server = pgserver.get_server(root, cleanup_mode="stop")
    yield server.get_uri().replace("postgresql://", "postgresql+psycopg://")
    shutil.rmtree(root, ignore_errors=True)


def new_database_url(kind, tmp_path, request):
    if kind == "sqlite":
        return f"sqlite:///{(tmp_path / f'server-{uuid4().hex[:6]}.sqlite3').as_posix()}"
    import psycopg
    base = request.getfixturevalue("postgres_url")
    name = "t_" + uuid4().hex[:12]
    with psycopg.connect(base.replace("postgresql+psycopg://", "postgresql://"), autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
    return base.rsplit("/", 1)[0] + "/" + name


@pytest.fixture(params=["sqlite", "postgresql"])
def database(request, tmp_path):
    from riftlab.server.db import Database, migrate
    db = Database(new_database_url(request.param, tmp_path, request))
    migrate.upgrade(db)
    yield db
    db.dispose()
