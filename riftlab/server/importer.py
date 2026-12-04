"""Verified import of a desktop SQLite archive into a server database (dry run against an isolated target).

Stages (each stage is one transaction; any discrepancy stops the run and is reported):

1. Snapshot: SHA-256 of the source file, then a consistent copy through SQLite's online backup API. The source is
   opened read-only and never written.
2. Pre-checks on the copy: ``Archive.validate()`` (decompression, hashes, normalized rows reproduce from raw bytes)
   and the production regression checks.
3. Re-derive normalized rows from raw responses with the existing parsers and require exact equality with the
   source tables.
4. Load accounts, discoveries (original ordinals), raw responses (byte-identical), resources and the re-derived rows.
   Inserts ignore primary-key conflicts, so re-running deduplicates instead of duplicating.
5. Read back from the target and verify counts, every raw-response checksum, the (match_id, kind, sha256) set,
   normalized row sets, account and participant mappings, queue classification and historical dates.
6. Rebuild a SQLite archive from the target's rows alone and rerun validation and the regression checks; the
   results must equal the source results value for value.
"""

from __future__ import annotations

from contextlib import closing
import gzip
import hashlib
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

from sqlalchemy import func, insert, select, update

from riftlab.archive import Archive, death_rows, frame_rows, match_row, participant_rows
from riftlab.config import Settings
from riftlab.db import connect, migrate as migrate_sqlite
from riftlab.models import detail_from, timeline_from
from riftlab.regression import verify as regression_checks
from riftlab.server import SERVER_VERSION
from riftlab.server.db import schema, utcnow

SOURCE_TABLES = ("accounts", "discoveries", "raw_responses", "resources", "matches", "participants",
                 "timeline_frames", "timeline_deaths")
NORMALIZED = ("matches", "participants", "timeline_frames", "timeline_deaths")


class ImportDiscrepancy(RuntimeError):
    pass


def file_sha256(path: Path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _backup(uri: str, destination: Path):
    with closing(sqlite3.connect(uri, uri=True)) as src, closing(sqlite3.connect(destination)) as dst:
        src.backup(dst)


def snapshot(source: Path, destination: Path):
    """Consistent copy of ``source`` in ``destination``; the source is only ever read.

    A WAL-mode archive in a read-only directory (the worker's ``/imports`` mount) cannot be opened even with
    ``mode=ro``, because SQLite must create its ``-shm`` index beside it. Then the archive file and its ``-wal`` are
    copied byte for byte into a private directory next to ``destination`` and the snapshot is taken from that copy."""
    source = Path(source).resolve()
    try:
        _backup(source.as_uri() + "?mode=ro", destination)
        return destination
    except sqlite3.OperationalError:
        destination.unlink(missing_ok=True)
    private = Path(tempfile.mkdtemp(prefix="riftlab-source-", dir=destination.parent))
    try:
        copy = private / "source.sqlite3"
        shutil.copyfile(source, copy)
        wal = source.with_name(source.name + "-wal")
        if wal.exists():
            shutil.copyfile(wal, private / "source.sqlite3-wal")
        _backup(copy.as_uri(), destination)
    finally:
        shutil.rmtree(private, ignore_errors=True)
    return destination


def read_table(db, name):
    columns = [row[1] for row in db.execute(f"PRAGMA table_info({name})")]
    rows = [tuple(row) for row in db.execute(f"SELECT {', '.join(columns)} FROM {name}")]
    return columns, rows


def derive_normalized(raw_by_key, resources):
    derived = {name: set() for name in NORMALIZED}
    for match_id, kind, status, sha256 in resources:
        if status != "stored":
            continue
        raw = gzip.decompress(raw_by_key[(match_id, kind, sha256)])
        if kind == "detail":
            info = detail_from(raw, match_id).info
            derived["matches"].add(match_row(match_id, info))
            derived["participants"].update(participant_rows(match_id, info.participants))
        else:
            timeline, deaths = timeline_from(raw, match_id)
            derived["timeline_frames"].update(frame_rows(match_id, timeline))
            derived["timeline_deaths"].update(death_rows(match_id, deaths))
    return derived


def check_results(checks):
    return {key: value["observed"] for key, value in checks.items()}, all(value["passed"] for value in checks.values())


def dry_run(source: Path, database, workdir: Path, *, settings: Settings | None = None, progress=lambda message: None,
            require_regression_pass=True):
    """``require_regression_pass`` enforces the production baseline thresholds (default). Source-versus-target
    equality of every regression observation is always enforced."""
    workdir.mkdir(parents=True, exist_ok=True)
    report = {"source_path": str(source), "tool_version": SERVER_VERSION, "target_dialect": database.dialect,
              "stages": {}, "discrepancies": []}
    started = time.time()

    def fail(message):
        report["discrepancies"].append(message)

    # 1. snapshot ---------------------------------------------------------------------------------------------
    progress("Hashing and snapshotting the source archive (read-only).")
    report["source_sha256"] = file_sha256(source)
    copy = snapshot(source, workdir / "source-snapshot.sqlite3")
    report["snapshot_sha256"] = file_sha256(copy)
    settings = (settings or Settings()).model_copy(update={"database": copy})

    # 2. pre-checks --------------------------------------------------------------------------------------------
    progress("Validating the snapshot and running regression checks.")
    with closing(connect(copy, read_only=True)) as db:
        validation = Archive(db, settings).validate()
        source_checks, source_passed = check_results(regression_checks(Archive(db, settings)))
        revision = db.execute("SELECT version_num FROM alembic_version").fetchone()
        tables = {name: read_table(db, name) for name in SOURCE_TABLES}
    report["source_revision"] = revision[0] if revision else None
    report["stages"]["pre_checks"] = {"archive_valid": validation["valid"], "raw_versions_checked": validation["raw_versions_checked"],
                                      "regression_passed": source_passed, "regression_checks": len(source_checks)}
    if not validation["valid"]:
        fail("Source archive validation failed: " + "; ".join(validation["errors"][:5]))
    if not source_passed and require_regression_pass:
        fail("Source regression checks failed before import.")

    # 3. re-derive normalized rows -------------------------------------------------------------------------------
    progress("Re-deriving normalized rows from raw responses.")
    raw_cols, raw_rows = tables["raw_responses"]
    raw_by_key = {(row[raw_cols.index("match_id")], row[raw_cols.index("kind")], row[raw_cols.index("sha256")]):
                  row[raw_cols.index("body_gzip")] for row in raw_rows}
    res_cols, res_rows = tables["resources"]
    resources = [(row[res_cols.index("match_id")], row[res_cols.index("kind")], row[res_cols.index("status")],
                  row[res_cols.index("sha256")]) for row in res_rows]
    derived = derive_normalized(raw_by_key, resources)
    for name in NORMALIZED:
        if derived[name] != set(tables[name][1]):
            fail(f"Re-derived {name} differ from the source ({len(derived[name])} derived, {len(tables[name][1])} stored).")
    report["stages"]["re_derivation"] = {name: len(derived[name]) for name in NORMALIZED}
    if report["discrepancies"]:
        return finish(report, started)

    # 4. load ----------------------------------------------------------------------------------------------------
    # The rehearsal compares whole tables, so the target must hold nothing but this source (re-runs are fine). A
    # shared database is refused before anything is written; the CLI creates a temporary database for this.
    source_matches = {row[tables["matches"][0].index("match_id")] for row in tables["matches"][1]}
    with database.read() as connection:
        foreign = [match_id for match_id in connection.execute(select(schema.matches.c.match_id)).scalars()
                   if match_id not in source_matches]
    if foreign:
        fail(f"The target already holds {len(foreign)} matches that are not in this source; a dry run needs an "
             "isolated target (use 'riftlab-server import-dry-run', which creates a temporary database, or the "
             "central 'import').")
        return finish(report, started)
    progress("Loading into the isolated target database.")
    with database.transaction() as connection:
        batch_id = connection.execute(insert(schema.import_batches).values(
            source_path=str(source_path_label(report)), source_sha256=report["source_sha256"],
            source_revision=report["source_revision"], tool_version=SERVER_VERSION, status="running",
            started_at=utcnow()).returning(schema.import_batches.c.id)).scalar()
    report["batch_id"] = batch_id
    inserted = {}
    for name in SOURCE_TABLES:
        columns, rows = tables[name]
        if name in NORMALIZED:
            rows = sorted(derived[name], key=lambda row: tuple("" if v is None else str(v) for v in row))
        dicts = [dict(zip(columns, row)) for row in rows]
        if name == "raw_responses":
            for row in dicts:
                row["import_batch_id"] = batch_id
        with database.transaction() as connection:
            inserted[name] = database.insert_ignore(connection, schema.ARCHIVE_TABLES[name], dicts)
    report["stages"]["load"] = {"inserted": inserted}

    # 5. read back and verify ------------------------------------------------------------------------------------
    progress("Reading back and verifying the target.")
    target = {}
    with database.read() as connection:
        for name in SOURCE_TABLES:
            table = schema.ARCHIVE_TABLES[name]
            columns = tables[name][0]
            target[name] = [tuple(row) for row in connection.execute(select(*[table.c[c] for c in columns]))]
    counts = {name: {"source": len(tables[name][1]), "target": len(target[name])} for name in SOURCE_TABLES}
    report["stages"]["verify"] = {"counts": counts}
    for name, pair in counts.items():
        if pair["source"] != pair["target"]:
            fail(f"{name}: {pair['source']} source rows but {pair['target']} target rows.")
    bad_hashes = 0
    raw_target_cols = tables["raw_responses"][0]
    for row in target["raw_responses"]:
        body = bytes(row[raw_target_cols.index("body_gzip")])
        if hashlib.sha256(gzip.decompress(body)).hexdigest() != row[raw_target_cols.index("sha256")]:
            bad_hashes += 1
        if body != raw_by_key.get((row[0], row[1], row[2])):
            bad_hashes += 1
    report["stages"]["verify"]["raw_checksum_failures"] = bad_hashes
    if bad_hashes:
        fail(f"{bad_hashes} raw responses failed checksum or byte comparison.")
    for name in SOURCE_TABLES:
        source_rows = {tuple(bytes(v) if isinstance(v, memoryview) else v for v in row) for row in tables[name][1]}
        target_rows = {tuple(bytes(v) if isinstance(v, memoryview) else v for v in row) for row in target[name]}
        if source_rows != target_rows:
            fail(f"{name}: row contents differ between source and target.")
    owner = settings
    with closing(connect(copy, read_only=True)) as db:
        account = Archive(db, owner).account()
        discovered = db.execute("SELECT count(*) FROM discoveries WHERE puuid=? AND region=?",
                                (account["puuid"], account["region"])).fetchone()[0] if account else 0
        queues = dict(db.execute("SELECT queue_id, count(*) FROM matches GROUP BY queue_id").fetchall())
    with database.read() as connection:
        target_discovered = connection.execute(select(func.count()).select_from(schema.discoveries).where(
            schema.discoveries.c.puuid == account["puuid"])).scalar() if account else 0
        target_queues = dict(connection.execute(select(schema.matches.c.queue_id, func.count()).group_by(schema.matches.c.queue_id)).all())
    report["stages"]["verify"].update(owner_discovered={"source": discovered, "target": target_discovered},
                                      queues_match=queues == target_queues)
    if discovered != target_discovered or queues != target_queues:
        fail("Owner discoveries or queue classification differ.")

    # 6. rebuild from target and rerun regression --------------------------------------------------------------
    progress("Rebuilding a SQLite archive from the target and rerunning the regression checks.")
    rebuilt = workdir / "rebuilt-from-target.sqlite3"
    rebuilt.unlink(missing_ok=True)
    migrate_sqlite(rebuilt)
    with closing(sqlite3.connect(rebuilt)) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        for name in SOURCE_TABLES:
            columns = tables[name][0]
            db.executemany(f"INSERT INTO {name} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                           [tuple(bytes(v) if isinstance(v, memoryview) else v for v in row) for row in target[name]])
        db.commit()
    rebuilt_settings = settings.model_copy(update={"database": rebuilt})
    with closing(connect(rebuilt, read_only=True)) as db:
        rebuilt_validation = Archive(db, rebuilt_settings).validate()
        target_checks, target_passed = check_results(regression_checks(Archive(db, rebuilt_settings)))
    differing = sorted(key for key in source_checks if source_checks[key] != target_checks.get(key))
    report["stages"]["regression_from_target"] = {"archive_valid": rebuilt_validation["valid"], "passed": target_passed,
                                                 "checks": len(target_checks), "identical_to_source": not differing,
                                                 "differing": differing}
    if not rebuilt_validation["valid"] or differing or (require_regression_pass and not target_passed):
        fail("Regression checks on data read back from the target differ from the source.")

    with database.transaction() as connection:
        connection.execute(update(schema.import_batches).where(schema.import_batches.c.id == batch_id).values(
            status="verified" if not report["discrepancies"] else "failed", finished_at=utcnow(),
            counts={name: pair["target"] for name, pair in counts.items()}, report={k: v for k, v in report.items() if k != "stages"}))
    return finish(report, started)


def source_path_label(report):
    return Path(report["source_path"]).name  # file name only; full local paths stay out of the server database


def finish(report, started):
    report["status"] = "verified" if not report["discrepancies"] else "discrepancies"
    report["seconds"] = round(time.time() - started, 1)
    return report
