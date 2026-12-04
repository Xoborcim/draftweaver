"""Protected recovery points: retention (daily, weekly, monthly) never deletes them and they take no retention slot."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from riftlab.server import backup as backups
from tests.test_server_m2 import offserver_key, pg_database, pg_tools  # noqa: F401  (fixtures)

NOW = datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc)


def _points(days, protected=(), complete=True):
    return [{"path": Path(f"p{day:03d}"), "time": NOW - timedelta(days=day), "complete": complete,
             "protected": day in protected} for day in days]


def test_protected_points_are_kept_and_take_no_retention_slot():
    ordinary = _points(range(200))
    baseline_keep, baseline_delete = backups.plan_retention(ordinary)
    # Protect points that ordinary retention would delete (old, between monthly picks) and one it would keep anyway.
    deleted_days = sorted(int(path.name[1:]) for path in baseline_delete)
    chosen = {deleted_days[0], deleted_days[len(deleted_days) // 2], deleted_days[-1], 0}
    keep, delete = backups.plan_retention(_points(range(200), protected=chosen))
    assert {f"p{day:03d}" for day in chosen} <= {path.name for path in keep}
    assert not {f"p{day:03d}" for day in chosen} & {path.name for path in delete}
    # Ordinary points are judged as if the protected ones did not exist: protection never consumes a daily, weekly
    # or monthly slot, so ordinary retention keeps at least as many points as before.
    others = [point for point in _points(range(200)) if int(point["path"].name[1:]) not in chosen]
    alone_keep, alone_delete = backups.plan_retention(others)
    assert {path for path in keep if int(path.name[1:]) not in chosen} == set(alone_keep)
    assert set(delete) == set(alone_delete)
    assert len(alone_keep) >= len([path for path in baseline_keep if int(path.name[1:]) not in chosen])


def test_protected_point_far_older_than_monthly_window_survives():
    points = _points(range(0, 400, 3), protected={399})
    keep, delete = backups.plan_retention(points)
    assert Path("p399") in keep and Path("p399") not in delete
    assert Path("p396") in delete  # its unprotected neighbour follows ordinary retention


def test_newest_ordinary_point_is_still_kept_when_the_newest_point_is_protected():
    points = [{"path": Path("protected-newest"), "time": NOW, "complete": True, "protected": True},
              {"path": Path("ordinary"), "time": NOW - timedelta(minutes=5), "complete": True, "protected": False}]
    keep, delete = backups.plan_retention(points)
    assert sorted(path.name for path in keep) == ["ordinary", "protected-newest"] and delete == []


def test_same_day_protected_pre_migration_point_survives_the_daily_newest_rule():
    points = [{"path": Path("after-upgrade"), "time": NOW, "complete": True, "protected": False},
              {"path": Path("pre-migration"), "time": NOW - timedelta(hours=1), "complete": True, "protected": True},
              {"path": Path("earlier-same-day"), "time": NOW - timedelta(hours=2), "complete": True,
               "protected": False}]
    keep, delete = backups.plan_retention(points)
    assert {path.name for path in keep} == {"after-upgrade", "pre-migration"} and delete == [Path("earlier-same-day")]


def test_incomplete_protected_directory_is_never_a_recovery_point():
    points = _points([0]) + [{"path": Path("partial"), "time": NOW - timedelta(days=1), "complete": False,
                              "protected": True}]
    keep, delete = backups.plan_retention(points)
    assert Path("partial") not in keep and Path("partial") not in delete


def test_points_without_protection_key_keep_the_m2_behaviour():
    points = [{"path": Path(f"p{day}"), "time": NOW - timedelta(days=day), "complete": True} for day in range(40)]
    keep, delete = backups.plan_retention(points)
    assert len(keep) + len(delete) == 40 and Path("p0") in keep


def _store(tmp_path, days, protected=()):
    names = {}
    for day in days:
        name = f"staging-{(NOW - timedelta(days=day)).strftime('%Y%m%dT%H%M%SZ')}"
        (tmp_path / name).mkdir()
        (tmp_path / name / "COMPLETE").write_text("{}")
        if day in protected:
            backups._write_protection(tmp_path / name, "pre-migration test")
        names[day] = name
    return names


def test_prune_never_removes_protected_points(tmp_path, monkeypatch):
    monkeypatch.setattr(backups, "verify", lambda path: {"ok": True, "problems": []})
    names = _store(tmp_path, range(0, 300, 2), protected={150, 298})
    result = backups.prune(tmp_path, "staging", now=NOW)
    assert names[150] in result["protected"] and names[298] in result["protected"]
    assert (tmp_path / names[150]).is_dir() and (tmp_path / names[298]).is_dir()
    assert names[150] not in result["pruned"] and result["pruned"]
    assert all(not (tmp_path / name).exists() for name in result["pruned"])


def test_prune_rechecks_protection_before_deleting(tmp_path, monkeypatch):
    monkeypatch.setattr(backups, "verify", lambda path: {"ok": True, "problems": []})
    names = _store(tmp_path, [0, 1, 2], protected={2})
    listed = backups.recovery_points
    monkeypatch.setattr(backups, "recovery_points", lambda root, env: [
        {**point, "protected": False} for point in listed(root, env)])  # a stale listing that missed the marker
    result = backups.prune(tmp_path, "staging", retention={"daily": 1, "weekly": 0, "monthly": 0}, now=NOW)
    assert (tmp_path / names[2]).is_dir() and names[2] not in result["pruned"]
    assert result["pruned"] == [names[1]]


def test_protect_requires_a_reason_and_a_verified_point(tmp_path, monkeypatch):
    names = _store(tmp_path, [0])
    point = tmp_path / names[0]
    with pytest.raises(backups.BackupError, match="not a complete, verified"):
        backups.protect(point, "pre-migration s0003 to s0004")  # real verify: no checksums, no ciphertext
    monkeypatch.setattr(backups, "verify", lambda path: {"ok": True, "problems": []})
    for reason in ("", "x", "a\nb", "x" * 200, "rm -rf / ; $(boom)", None):
        with pytest.raises(backups.BackupError, match="reason is required"):
            backups.protect(point, reason)
    first = backups.protect(point, "pre-migration s0003 to s0004")
    assert first["already"] is False and first["reason"] == "pre-migration s0003 to s0004"
    again = backups.protect(point, "milestone v0.8.0-m4")
    assert again["already"] is True and again["reason"] == "pre-migration s0003 to s0004"  # first reason kept
    assert backups.recovery_points(tmp_path, "staging")[0]["protected"] is True


def test_unprotect_requires_the_exact_name_and_returns_the_point_to_retention(tmp_path, monkeypatch):
    monkeypatch.setattr(backups, "verify", lambda path: {"ok": True, "problems": []})
    names = _store(tmp_path, [0, 1], protected={1})
    point = tmp_path / names[1]
    for wrong in ("", "yes", names[0], point.name.upper()):
        with pytest.raises(backups.BackupError, match="Refused"):
            backups.unprotect(point, wrong)
    assert backups.protection(point) is not None
    retention = {"daily": 1, "weekly": 0, "monthly": 0}
    assert backups.prune(tmp_path, "staging", retention=retention, now=NOW)["pruned"] == []
    removed = backups.unprotect(point, point.name)
    assert removed["was_protected"] is True and removed["previous"]["reason"] == "pre-migration test"
    assert point.is_dir()  # unprotecting deletes nothing by itself
    assert backups.prune(tmp_path, "staging", retention=retention, now=NOW)["pruned"] == [names[1]]
    assert backups.unprotect(tmp_path / names[0], names[0])["was_protected"] is False


def test_create_with_protection_survives_same_day_retention(pg_tools, offserver_key, pg_database, tmp_path):  # noqa: F811
    _, public = offserver_key
    url = pg_database.engine.url.render_as_string(hide_password=False)
    store = tmp_path / "store"
    base = datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)
    with pytest.raises(backups.BackupError, match="reason is required"):
        backups.create(url, store, "staging", public, workdir=tmp_path, restore_check=False, now=base, protect="!")
    assert not store.exists() or not any(store.iterdir())  # refused before anything was written
    early = backups.create(url, store, "staging", public, workdir=tmp_path, restore_check=False,
                           now=base - timedelta(hours=1))
    pre = backups.create(url, store, "staging", public, workdir=tmp_path, restore_check=False, now=base,
                         protect="pre-migration s0003 to s0004")
    assert backups.verify(store / pre["name"])["ok"]  # the marker is outside SHA256SUMS and does not break verify
    after = backups.create(url, store, "staging", public, workdir=tmp_path, restore_check=False,
                           now=base + timedelta(hours=1))
    result = backups.prune(store, "staging")
    assert result["pruned"] == [early["name"]] and result["protected"] == [pre["name"]]
    assert sorted(result["kept"]) == sorted([pre["name"], after["name"]])
    assert backups.protection(store / pre["name"])["reason"] == "pre-migration s0003 to s0004"


def test_cli_protect_list_unprotect(tmp_path, monkeypatch, capsys):
    import json
    from riftlab.server import cli
    monkeypatch.setattr(backups, "verify", lambda path: {"ok": True, "problems": []})
    store = tmp_path / "store"
    store.mkdir()
    names = _store(store, [0, 1])
    monkeypatch.setenv("RIFTLAB_DATABASE_URL", f"sqlite:///{(tmp_path / 'x.sqlite3').as_posix()}")
    monkeypatch.setenv("RIFTLAB_BACKUP_DIR", str(store))
    monkeypatch.setenv("RIFTLAB_ENVIRONMENT", "staging")

    def run(*argv):
        code = cli.main(["backup", *argv])
        return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])

    assert run("protect", names[1], "--reason", "pre-migration s0003 to s0004")[0] == 0
    code, listing = run("list")
    assert code == 0 and {item["name"]: item["protected"] for item in listing} == {names[0]: False, names[1]: True}
    assert [item["protection"]["reason"] for item in listing if item["protected"]] == ["pre-migration s0003 to s0004"]
    code, refused = run("unprotect", names[1], "--confirm", "yes")
    assert code == 2 and "Refused" in refused["error"] and backups.protection(store / names[1])
    assert run("protect", "../outside", "--reason", "pre-migration test")[0] == 2
    code, removed = run("unprotect", names[1], "--confirm", names[1])
    assert code == 0 and removed["was_protected"] and backups.protection(store / names[1]) is None
