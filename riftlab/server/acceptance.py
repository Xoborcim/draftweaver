"""M2 staging acceptance: the same checks the test-suite runs, executed inside the deployed image on synthetic data.

``run`` builds a synthetic social archive (Duo Lab, Team Lab, rank observations, scans and a private desktop note),
imports it twice into the configured database, compares every analytics surface between the desktop SQLite code path
and the server PostgreSQL code path, exercises derived caches, checks privacy boundaries and, when ``gpg`` and the
PostgreSQL client are present, creates, verifies, restores (into a new database) and tamper-tests an encrypted
recovery point with an **ephemeral** key pair that lives only in the private working directory.

No production data, real identities or credentials are involved; nothing contacts Riot.
"""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from sqlalchemy import String, func, select

PRIVATE_MARKER = "PRIVATE-DESKTOP-NOTE"


def cases(archive):
    """Every analytics surface the desktop exposes, as plain JSON, for desktop/server equivalence."""
    from riftlab import team
    from riftlab.analytics import Filters, analytics, match_history, match_roster
    from riftlab.duo import DuoFilters, analyze
    from riftlab.duo_store import owner_key, visible_partners
    from riftlab.match_detail import match_detail
    from riftlab.profiles import member_history
    account = archive.account()
    some = [game["match_id"] for game in match_history(archive, Filters())][::5]
    coverage = archive.coverage()
    out = {"coverage": {key: value for key, value in coverage.items() if key != "scans"},
           "scans": sorted(map(json.dumps, coverage.get("scans", [])))}
    for label, filters in {"all": Filters(), "solo": Filters(queue=420), "flex": Filters(queue=440),
                           "adc": Filters(queue=420, role="BOTTOM"), "support": Filters(role="UTILITY")}.items():
        out[f"analytics_{label}"] = analytics(archive, filters)
    out["history"] = match_history(archive, Filters())
    out["rosters"] = {match_id: match_roster(archive, match_id) for match_id in some}
    out["details"] = {match_id: match_detail(archive, match_id, salt="parity") for match_id in some}
    out["member_history"] = member_history(archive, account["puuid"], account["region"])
    for label, filters in {"duo": DuoFilters(as_of_ms=1_900_000_000_000),
                           "duo_flex": DuoFilters(queue="440", as_of_ms=1_900_000_000_000),
                           "duo_min2": DuoFilters(min_games=2, as_of_ms=1_900_000_000_000)}.items():
        out[label] = {key: value for key, value in analyze(archive, filters).items() if key != "generated_at_ms"}
    out["partners"] = visible_partners(archive.db, owner_key(archive))
    out["team_members"] = team.members(archive, private=True)
    out["team_groups"] = team.group_analysis(archive, 440, None)
    out["team_profile_self"] = team.profile(archive, "self", queue=420)
    out["team_profile_friend"] = team.profile(archive, "friend-synthetic0", queue=440)
    out["team_pair"] = team.pair_profile(archive, "self", "friend-synthetic0")
    try:  # the fixture tracks three members; both sides must refuse a five-member exploration identically
        out["team_explore"] = team.explore(archive, ["self", "friend-synthetic0", "friend-synthetic1"])
    except ValueError as error:
        out["team_explore"] = f"ValueError: {error}"
    return json.loads(json.dumps(out, default=str, sort_keys=True))


def parity(source: Path, database, settings):
    from riftlab.archive import Archive
    from riftlab.db import connect
    from riftlab.server.compat import server_archive
    started = time.monotonic()
    with closing(connect(source, read_only=True)) as db:
        desktop = cases(Archive(db, settings))
    desktop_seconds = time.monotonic() - started
    started = time.monotonic()
    with database.read() as connection:
        server = cases(server_archive(connection, settings))
    return {"cases": len(desktop), "differing": [key for key in desktop if desktop[key] != server.get(key)],
            "desktop_seconds": round(desktop_seconds, 2), "server_seconds": round(time.monotonic() - started, 2)}


def table_counts(database):
    from riftlab.server.db import schema
    with database.read() as connection:
        return {table.name: connection.execute(select(func.count()).select_from(table)).scalar()
                for table in schema.ARCHIVE_TABLES.values()}


def private_marker_hits(database, marker=PRIVATE_MARKER):
    from riftlab.server.db import schema
    hits = []
    with database.read() as connection:
        for table in schema.metadata.sorted_tables:
            for column in table.c:
                if isinstance(column.type, String) and connection.execute(
                        select(func.count()).select_from(table).where(column.like(f"%{marker}%"))).scalar():
                    hits.append(f"{table.name}.{column.name}")
    return hits


def _ephemeral_key(home: Path):
    from riftlab.server.backup import _gpg_arg, _tool
    gpg = [_tool("gpg"), "--batch", "--pinentry-mode", "loopback", "--homedir", _gpg_arg(home)]
    subprocess.run(gpg + ["--passphrase", "", "--quick-gen-key", "Staging Ephemeral Backup Key <staging@invalid>",
                          "default", "default", "1d"], check=True, capture_output=True)
    public = home.parent / "ephemeral-public.asc"
    public.write_bytes(subprocess.run(gpg + ["--armor", "--export"], check=True, capture_output=True).stdout)
    return public


def run(database, database_url, workdir: Path, *, matches=120, backup_root: Path | None = None, environment="staging",
        log=lambda message: None):
    """Run every M2 acceptance check. Returns ``{"checks": [{"name", "ok", "detail"}], "timings": {...}}``."""
    from riftlab.server import backup as backups
    from riftlab.server.analytics_service import ServerDerivedCache, cached, invalidate
    from riftlab.server.archive_import import import_archive
    from riftlab.server.db import schema
    from riftlab.server.fixtures import build, settings_for

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    checks, timings = [], {}

    def check(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        log(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")

    source = workdir / f"m2-fixture-{time.time_ns()}.sqlite3"
    started = time.monotonic()
    summary = build(source, matches=matches, social=True)
    timings["fixture_build_s"] = round(time.monotonic() - started, 1)
    settings = settings_for(source)
    before = backups.sha256_file(source)

    started = time.monotonic()
    report = import_archive(source, database, workdir / "import", settings=settings)
    timings["import_s"] = round(time.monotonic() - started, 1)
    regression = report["stages"].get("regression_from_server", {})
    cohort = report["stages"].get("regression", {}).get("cohort", {})
    check(f"central import of {matches}-match social fixture verified", report["status"] == "verified",
          f"{timings['import_s']} s; discrepancies {len(report['discrepancies'])}")
    check("regression checks identical to source (server rows for the cohort, and the server database directly)",
          cohort.get("identical_to_source") and regression.get("identical_to_source"), f"{regression.get('checks')} checks")
    duo = report["stages"].get("duo_lab", {})
    check("Duo Lab index derived on the server identical to the source cohort and self-consistent",
          duo and all(entry["cohort_identical"] and entry["server_index_consistent"] and entry["server_groups_consistent"]
                      for entry in duo.values()),
          ", ".join(f"{entry['cohort_appearances']} appearances on {entry['cohort_matches']} matches, groups "
                    f"{entry['recurring_groups']}" for entry in duo.values()))
    counts = table_counts(database)

    started = time.monotonic()
    again = import_archive(source, database, workdir / "import", settings=settings)
    timings["repeat_import_s"] = round(time.monotonic() - started, 1)
    check("repeat import is idempotent (verified, no duplicates)",
          again["status"] == "verified" and table_counts(database) == counts,
          f"{timings['repeat_import_s']} s; {counts.get('archive_matches')} matches, "
          f"{counts.get('archive_raw_responses')} raw responses")
    check("source archive unchanged by import", backups.sha256_file(source) == before)

    result = parity(source, database, settings)
    timings.update(parity_desktop_s=result["desktop_seconds"], parity_server_s=result["server_seconds"])
    check("desktop SQLite and server PostgreSQL analytics identical", not result["differing"],
          f"{result['cases']} surfaces; differing: {result['differing'] or 'none'}")

    cache = ServerDerivedCache(database)
    started = time.monotonic()
    first = cache.refresh(settings)
    timings["derive_s"] = round(time.monotonic() - started, 1)
    second = cache.refresh(settings)
    check("derived summaries built incrementally", first["pending"] == 0 and second["built"] == 0,
          f"{first['built']} built in {timings['derive_s']} s, rerun built {second['built']}")
    started = time.monotonic()
    _, hit_first = cached(database, settings, "analytics", {})
    timings["analytics_miss_s"] = round(time.monotonic() - started, 2)
    started = time.monotonic()
    _, hit_second = cached(database, settings, "analytics", {})
    timings["analytics_hit_s"] = round(time.monotonic() - started, 3)
    invalidate(database, settings)
    _, hit_third = cached(database, settings, "analytics", {})
    check("analytics cache: miss, hit, explicit invalidation", (hit_first, hit_second, hit_third) == (False, True, False),
          f"miss {timings['analytics_miss_s']} s, hit {timings['analytics_hit_s']} s")

    check("private desktop notes absent from the server database", not private_marker_hits(database))
    check("teammate preferences carry no notes column", "notes" not in schema.teammate_preferences.c)

    if backup_root is None:
        check("backup create/verify/restore", False, "no backup directory configured")
    else:
        try:
            backups._tool("gpg"), backups._tool("pg_dump"), backups._tool("pg_restore")
        except backups.BackupError as error:
            check("backup tools present (gpg, pg_dump 16, pg_restore 16)", False, str(error))
        else:
            check("backup tools present (gpg, pg_dump 16, pg_restore 16)", True)
            home = Path(tempfile.mkdtemp(prefix="rlg-"))  # private 0700, short path (gpg-agent socket limits)
            try:
                public = _ephemeral_key(home)
                with database.read() as connection:
                    live = backups.facts(connection)
                started = time.monotonic()
                manifest = backups.create(database_url, backup_root, environment, public, workdir=workdir,
                                          config={"RIFTLAB_ENVIRONMENT": environment})
                timings["backup_create_s"] = round(time.monotonic() - started, 1)
                point = Path(backup_root) / manifest["name"]
                check("encrypted recovery point created with restore check",
                      manifest.get("restore_check", {}).get("identical"),
                      f"{manifest['name']}, {manifest['dump_bytes']} bytes, {timings['backup_create_s']} s")
                check("ciphertext integrity verified without the private key", backups.verify(point)["ok"])
                started = time.monotonic()
                restored = backups.restore(point, database_url, gnupg_home=home, workdir=workdir)
                timings["backup_restore_s"] = round(time.monotonic() - started, 1)
                mismatches = backups.raw_payload_check(database_url, restored["restored_database"])
                backups.drop_database(database_url, restored["restored_database"])
                check("decrypted restore into a new isolated database matches the manifest",
                      restored["identical_to_manifest"] and not mismatches,
                      f"{restored['restored_database']} (dropped), {timings['backup_restore_s']} s")
                with database.read() as connection:
                    check("live database untouched by backup and restore", backups.facts(connection) == live)
                tampered = workdir / f"tampered-{manifest['name']}"
                shutil.copytree(point, tampered)
                data = (tampered / "db.dump.gpg").read_bytes()
                (tampered / "db.dump.gpg").write_bytes(data[:-16] + bytes(16))
                check("tampered recovery point is detected", not backups.verify(tampered)["ok"])
                shutil.rmtree(tampered, ignore_errors=True)
                pruned = backups.prune(backup_root, environment)
                check("retention keeps the newest verified point", manifest["name"] in pruned["kept"],
                      f"kept {len(pruned['kept'])}, pruned {len(pruned['pruned'])}")
            except Exception as error:  # report, never crash the acceptance run
                check("backup create/verify/restore", False, f"{type(error).__name__}: {str(error)[:300]}")
            finally:
                if shutil.which("gpgconf"):
                    subprocess.run(["gpgconf", "--homedir", backups._gpg_arg(home), "--kill", "gpg-agent"],
                                   capture_output=True)
                shutil.rmtree(home, ignore_errors=True)  # the ephemeral private key never outlives the run
                (home.parent / "ephemeral-public.asc").unlink(missing_ok=True)
    source.unlink(missing_ok=True)
    return {"checks": checks, "timings": timings, "fixture": summary["counts"],
            "ok": all(entry["ok"] for entry in checks)}


def run_isolated(config, workdir: Path, *, matches=120, log=lambda message: None):
    """``run`` against a new temporary database on the configured server, dropped afterwards. The configured (live)
    database is never written: parity needs an owner whose data comes from this fixture alone."""
    from sqlalchemy.engine import make_url
    from riftlab.server import backup as backups
    from riftlab.server.db import Database, migrate
    url = make_url(config.database_url)
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    if url.get_backend_name() == "sqlite":
        target = url.set(database=str(workdir / f"acceptance-{time.time_ns()}.sqlite3")).render_as_string(
            hide_password=False)
        name = None
    else:
        name = backups._isolated_name("riftlab_acceptance")
        backups._create_database(config.database_url, name)
        target = backups._admin_url(config.database_url, name)
    database = Database(target)
    try:
        migrate.upgrade(database)
        result = run(database, target, workdir, matches=matches, backup_root=config.backup_dir,
                     environment=config.environment, log=log)
        result["database"] = f"temporary {name or 'sqlite file'} (dropped)"
        return result
    finally:
        database.dispose()
        if name:
            backups.drop_database(config.database_url, name)
        elif make_url(target).database:
            Path(make_url(target).database).unlink(missing_ok=True)
