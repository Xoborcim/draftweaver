"""M4 closeout: atomic protected backups.

The backup regression tests rebuild the exact M4 staging incident: the pre-upgrade point
``staging-20261204T172425Z`` was created by 0.7.0.dev1 (which had no protection marker), and the same-day smoke
backup ``staging-20261204T174106Z`` made by 0.8.0.dev2 pruned it under the newest-per-day rule.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re

import pytest

from riftlab.server import backup as backups

ROOT = Path(__file__).resolve().parents[1]


# ----------------------------------------------------------------------------------- atomic protected backups

def _point(root: Path, name: str, version: str | None, revision="s0003_auth", protected=None):
    path = root / name
    path.mkdir(parents=True)
    (path / "COMPLETE").write_text("{}")
    if version is not None:
        (path / "manifest.json").write_text(json.dumps({"server_version": version, "migration_revision": revision}))
    if protected:
        backups._write_protection(path, protected)
    return path


@pytest.fixture
def verified(monkeypatch):
    monkeypatch.setattr(backups, "verify", lambda path: {"ok": True, "problems": []})


def test_exact_m4_incident_pre_upgrade_point_from_older_release_survives(tmp_path, verified):
    drill = _point(tmp_path, "staging-20261204T095426Z", "0.7.0.dev1")       # M3 drill point, same release
    pre = _point(tmp_path, "staging-20261204T172425Z", "0.7.0.dev1")          # pre-upgrade, made by 0.7.0 (no marker)
    smoke = _point(tmp_path, "staging-20261204T174106Z", "0.8.0.dev2")        # same-day smoke point after upgrade
    result = backups.prune(tmp_path, "staging")
    assert pre.is_dir() and smoke.is_dir(), result
    assert result["upgrade_boundary"] == [pre.name]
    assert result["pruned"] == [drill.name]  # ordinary same-release same-day points still follow retention


def test_without_release_information_the_m4_behaviour_is_unchanged(tmp_path, verified):
    """Control: the same layout without manifests prunes the pre-upgrade point. This is the M4 failure, and it is why
    the boundary rule reads the manifest rather than relying on directory names."""
    _point(tmp_path, "staging-20261204T172425Z", None)
    _point(tmp_path, "staging-20261204T174106Z", None)
    assert backups.prune(tmp_path, "staging")["pruned"] == ["staging-20261204T172425Z"]


def test_schema_change_alone_is_a_boundary(tmp_path, verified):
    pre = _point(tmp_path, "staging-20261210T080000Z", "0.9.0.dev1", revision="s0003_auth")
    _point(tmp_path, "staging-20261210T090000Z", "0.9.0.dev1", revision="s0004_sync")
    assert pre.name in backups.prune(tmp_path, "staging")["upgrade_boundary"] and pre.is_dir()


def test_boundary_grace_expires_then_ordinary_retention_applies(tmp_path, verified):
    base = datetime(2026, 12, 4, 17, 0, tzinfo=timezone.utc)
    pre = _point(tmp_path, "staging-20261204T170000Z", "0.7.0.dev1")
    for day in range(0, 45):
        stamp = (base + timedelta(days=day, minutes=30)).strftime("%Y%m%dT%H%M%SZ")
        _point(tmp_path, f"staging-{stamp}", "0.8.0.dev2")
    points = backups.recovery_points(tmp_path, "staging")
    assert backups.boundary_points(points) == []  # 44 days after the upgrade: grace over
    keep, delete = backups.plan_retention(points, retention={"daily": 3, "weekly": 0, "monthly": 0})
    assert pre in delete


def test_protected_point_survives_daily_weekly_and_monthly_cleanup_for_two_years(tmp_path, verified):
    base = datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)
    protected = _point(tmp_path, f"staging-{base.strftime('%Y%m%dT%H%M%SZ')}", "0.9.0.dev1",
                       protected="pre-migration s0003 to s0004")
    for day in range(1, 730):
        stamp = (base + timedelta(days=day)).strftime("%Y%m%dT%H%M%SZ")
        _point(tmp_path, f"staging-{stamp}", "0.9.0.dev1")
    result = backups.prune(tmp_path, "staging")
    assert protected.is_dir() and protected.name in result["protected"]
    remaining = [point for point in backups.recovery_points(tmp_path, "staging") if not point["protected"]]
    assert len(remaining) <= 14 + 8 + 6 and len(result["pruned"]) > 600


def test_failed_backup_creation_removes_no_previous_point(tmp_path, monkeypatch):
    before = [_point(tmp_path, f"staging-2026120{day}T030000Z", "0.8.0.dev2") for day in range(1, 5)]
    key = tmp_path / "public.asc"
    key.write_text("not a key")

    def broken(*args, **kwargs):
        raise backups.BackupError("gpg failed")

    monkeypatch.setattr(backups, "key_fingerprint", broken)
    with pytest.raises(backups.BackupError):
        backups.create("sqlite:///unused.sqlite3", tmp_path, "staging", key, workdir=tmp_path,
                       protect="pre-migration s0003 to s0004")
    assert all(path.is_dir() and (path / "COMPLETE").is_file() for path in before)
    assert not any((path / "COMPLETE").exists() for path in tmp_path.glob(".partial-*"))


def test_cli_create_failure_never_reaches_retention(tmp_path, monkeypatch):
    from riftlab.server import cli
    store = tmp_path / "store"
    old = _point(store, "staging-20261201T030000Z", "0.8.0.dev2")
    key = tmp_path / "public.asc"
    key.write_text("x")
    pruned = []
    monkeypatch.setattr(backups, "create", lambda *a, **k: (_ for _ in ()).throw(backups.BackupError("dump failed")))
    monkeypatch.setattr(backups, "prune", lambda *a, **k: pruned.append(a))
    monkeypatch.setenv("RIFTLAB_DATABASE_URL", f"sqlite:///{(tmp_path / 'x.sqlite3').as_posix()}")
    monkeypatch.setenv("RIFTLAB_BACKUP_DIR", str(store))
    monkeypatch.setenv("RIFTLAB_BACKUP_PUBLIC_KEY", str(key))
    monkeypatch.setenv("RIFTLAB_ENVIRONMENT", "staging")
    with pytest.raises(backups.BackupError):
        cli.main(["backup", "create", "--protect", "pre-migration s0003 to s0004"])
    assert pruned == [] and old.is_dir()


def test_backup_and_protection_operations_are_never_reachable_over_http(database):
    from riftlab.server.app import create_server_app
    from tests.test_server_m1 import config
    app = create_server_app(config(database, role="api"), database, pepper="p" * 40)
    paths = [getattr(route, "path", "") for route in app.routes]
    assert paths and not [path for path in paths if re.search(r"backup|protect|retention|prune", path)]
