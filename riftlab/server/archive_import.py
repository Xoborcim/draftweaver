"""Full, idempotent and resumable import of a desktop SQLite archive into the server database.

The M1 ``importer.dry_run`` remains the read-only rehearsal. This module performs the real import:

1. **Snapshot.** SHA-256 of the source, then a consistent copy through SQLite's online backup API. The source file is
   opened read-only and never written. All later stages read the copy.
2. **Pre-checks.** ``Archive.validate()`` on the copy (decompression, checksums, normalized rows reproduce from raw
   bytes) and the production regression checks.
3. **Load in bounded chunks.** Every source table is streamed in primary-key order, ``chunk_rows`` rows at a time.
   Each chunk and its progress record commit in one transaction, so an interruption loses at most the current chunk
   and a rerun with the same source resumes after the last committed chunk. Memory stays bounded by the chunk size.
4. **Merge rules (repeat imports never duplicate and never replace newer data with older data).**
   * Content-addressed or immutable rows (raw responses, discoveries, matches, participants, frames, deaths, scan pages,
     rank observations): insert, ignore existing.
   * ``accounts``: the newer ``resolved_at`` wins. ``resources``: the newer ``checked_at`` wins, except that a stored or
     invalid verdict is never downgraded to pending or unavailable (mirrors the desktop rule that a later 404 does not
     erase earlier evidence). ``scans``: the larger offset wins.
   * **One canonical version per match.** Raw responses are content-addressed, so different desktops may hold
     different bytes for the same match; all are kept, and ``resources`` names the canonical one. When a resource
     switches to another version, that match's normalized rows (and its Duo Lab appearances) are deleted in the same
     transaction and loaded from the new version; when the server keeps another (newer) version, the source's
     normalized rows for that match are not loaded. Verification re-derives the normalized rows of every source match
     from the server's canonical raw bytes and requires them to equal the stored rows.
   * Owner choices (teammate preferences, team members and roles): the server copy is authoritative after the first
     import; later imports add missing rows only. Free-text partner notes are not imported (desktop-private).
5. **Derived data is regenerated, not imported.** Teammate appearances, aliases and recurring groups are rebuilt from
   the imported raw details (``riftlab.server.teammates``) and must equal the source's own tables when present.
   Desktop duo rating snapshots and the desktop derived cache are never imported.
6. **Verification.** Every source row must be present in the target with identical values (or, for merge-rule tables,
   a demonstrably newer value), every raw response is byte-identical and its checksum recomputes, and the 33
   regression checks computed from the **server database** (through ``riftlab.server.compat``) must equal the
   source results value for value.
7. Owner cache generations are bumped when the owner's data changed, which invalidates derived analytics caches.
"""

from __future__ import annotations

from contextlib import closing
import gzip
import hashlib
from pathlib import Path
import sqlite3
import time

from sqlalchemy import and_, delete, func, or_, select, tuple_, update

from riftlab.archive import Archive
from riftlab.config import Settings
from riftlab.db import connect
from riftlab.regression import verify as regression_checks
from riftlab.server import SERVER_VERSION
from riftlab.server import import_verify
from riftlab.server.db import schema, utcnow
from riftlab.server.importer import file_sha256, snapshot

# Load order respects references. (source table, server table, primary key, merge rule)
PLAN = (
    ("accounts", schema.accounts, ("puuid", "region"), "newer:resolved_at"),
    ("discoveries", schema.discoveries, ("puuid", "region", "match_id"), "ignore"),
    ("raw_responses", schema.raw_responses, ("match_id", "kind", "sha256"), "ignore"),
    ("resources", schema.resources, ("match_id", "kind"), "resource"),
    ("matches", schema.matches, ("match_id",), "ignore"),
    ("participants", schema.participants, ("match_id", "participant_id"), "ignore"),
    ("timeline_frames", schema.timeline_frames, ("match_id", "frame_index", "participant_id"), "ignore"),
    ("timeline_deaths", schema.timeline_deaths, ("match_id", "frame_index", "event_index"), "ignore"),
    ("scans", schema.scans, ("puuid", "region", "scope"), "newer:offset"),
    ("scan_pages", schema.scan_pages, ("puuid", "region", "scope", "digest"), "ignore"),
    ("teammate_accounts", schema.teammate_accounts, ("partner_id",), "ignore"),
    ("teammate_preferences", schema.teammate_preferences, ("partner_id",), "ignore"),
    ("team_members", schema.team_members, ("member_id",), "ignore"),
    ("team_owner_preferences", schema.team_owner_preferences, ("owner_puuid", "owner_region"), "ignore"),
    ("official_rank_observations", schema.rank_observations, ("member_id", "queue_id", "observed_at_ms"), "ignore"),
)
DERIVED_SOURCE_TABLES = ("teammate_appearances", "teammate_aliases", "recurring_groups")
NOT_IMPORTED = {
    "api_requests": "operational rate-limit history; rebuilt by the server's own Riot client",
    "api_limits": "operational rate-limit configuration; rediscovered from Riot response headers",
    "api_cooldowns": "transient operational state",
    "duo_rating_snapshots": "derived; recomputed from source data on demand",
    "duo_metrics": "derived", "champion_pair_metrics": "derived", "role_pair_metrics": "derived",
    "teammate_preferences.notes": "free-text private notes stay on the desktop",
}
STORED = ("stored", "invalid")
# Per-archive provenance, not content: the first import's value is kept; differences are reported, not failed.
# (A friend's archive discovers the same match at another position and fetched it at another time.)
PROVENANCE = {"discoveries": {"ordinal"}, "raw_responses": {"fetched_at"}}
# Owner choices: the server copy is authoritative after the first import; conflicting source rows are reported.
OWNER_CHOICES = {"teammate_preferences", "team_members", "team_owner_preferences"}


class ImportFailed(RuntimeError):
    pass


class ImportCancelled(RuntimeError):
    pass


def _tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(db, name, table):
    source = [row[1] for row in db.execute(f"PRAGMA table_info({name})")]
    return [column for column in source if column in table.c]


def _stream(db, name, columns, key, chunk_rows, skip_chunks=0):
    cursor = db.execute(f"SELECT {', '.join(columns)} FROM {name} ORDER BY {', '.join(key)}")
    index = 0
    while True:
        rows = cursor.fetchmany(chunk_rows)
        if not rows:
            return
        if index >= skip_chunks:
            yield index, [dict(zip(columns, row)) for row in rows]
        index += 1


def _merge(database, connection, table, rows, rule, key):
    if rule == "ignore":
        return database.insert_ignore(connection, table, rows)
    statement = database._insert(table)
    excluded = statement.excluded
    columns = [column for column in rows[0] if column not in key]
    if rule.startswith("newer:"):
        field = rule.split(":", 1)[1]
        condition = or_(table.c[field].is_(None), excluded[field] > table.c[field])
    else:  # resource verdicts
        condition = and_(
            excluded.checked_at.is_not(None),
            or_(table.c.checked_at.is_(None), excluded.checked_at > table.c.checked_at),
            # Never downgrade a stored/invalid verdict to pending/unavailable. Explicit comparisons, because
            # expanding IN parameters cannot be used with executemany.
            or_(and_(table.c.status != STORED[0], table.c.status != STORED[1]),
                excluded.status == STORED[0], excluded.status == STORED[1]))
    statement = statement.on_conflict_do_update(index_elements=list(key), set_={c: excluded[c] for c in columns},
                                                where=condition).returning(*[table.c[k] for k in key])
    changed = 0
    for start in range(0, len(rows), 2000):
        changed += len(connection.execute(statement, rows[start:start + 2000]).all())
    return changed


def _generation_in(database, connection, owner):
    """``bump_generation`` inside an existing transaction (so cache invalidation commits with the data change)."""
    st = schema.owner_state
    current = connection.execute(select(st.c.generation).where(st.c.owner_puuid == owner[0],
                                                               st.c.region == owner[1])).scalar()
    matches = connection.execute(select(func.count()).select_from(schema.discoveries).where(
        schema.discoveries.c.puuid == owner[0], schema.discoveries.c.region == owner[1])).scalar()
    database.upsert(connection, st, {"owner_puuid": owner[0], "region": owner[1], "generation": (current or 0) + 1,
                                     "matches": matches, "updated_at": utcnow()}, keys=("owner_puuid", "region"))


def rederive_canonical(database, connection, keys):
    """Replace the normalized rows of ``keys`` = {(match_id, kind)} with rows derived from each match's canonical raw
    version, invalidate the Duo Lab index of every owner who discovered an affected match (appearances, aliases; the
    index is rebuilt by ``teammates.regenerate``) and bump the analytics cache generation of every account that
    discovered one. Runs inside the caller's transaction: either all of it commits or none of it does."""
    from riftlab.server.importer import derive_normalized
    keys = sorted(set(keys))
    if not keys:
        return set()
    r, a = schema.resources, schema.raw_responses
    columns = import_verify._NORMALIZED_COLUMNS
    match_ids = sorted({match_id for match_id, _ in keys})
    for start in range(0, len(match_ids), 200):
        part = match_ids[start:start + 200]
        wanted = {key for key in keys if key[0] in set(part)}
        resources = [tuple(row) for row in connection.execute(
            select(r.c.match_id, r.c.kind, r.c.status, r.c.sha256).where(r.c.match_id.in_(part)))
            if (row.match_id, row.kind) in wanted]
        raw = {(row.match_id, row.kind, row.sha256): bytes(row.body_gzip) for row in connection.execute(
            select(a.c.match_id, a.c.kind, a.c.sha256, a.c.body_gzip).select_from(
                r.join(a, (a.c.match_id == r.c.match_id) & (a.c.kind == r.c.kind) & (a.c.sha256 == r.c.sha256)))
            .where(r.c.match_id.in_(part), r.c.status == "stored"))}
        derived = derive_normalized(raw, resources)
        for name, kind in import_verify.KIND_OF.items():
            ids = sorted({match_id for match_id, k in wanted if k == kind})
            if not ids:
                continue
            table = schema.ARCHIVE_TABLES[name]
            connection.execute(delete(table).where(table.c.match_id.in_(ids)))
            rows = [dict(zip(columns[name], row)) for row in derived[name] if row[0] in set(ids)]
            for begin in range(0, len(rows), 2000):
                database.insert_ignore(connection, table, rows[begin:begin + 2000])
    d, t = schema.discoveries, schema.teammate_accounts
    owners = {tuple(row) for row in connection.execute(select(d.c.puuid, d.c.region).where(
        d.c.match_id.in_(match_ids)).distinct())}
    detail_ids = sorted({match_id for match_id, kind in keys if kind == "detail"})
    if detail_ids:
        for owner in sorted(owners):
            partners = select(t.c.partner_id).where(t.c.owner_puuid == owner[0], t.c.region == owner[1])
            connection.execute(delete(schema.teammate_appearances).where(
                schema.teammate_appearances.c.partner_id.in_(partners)))
            connection.execute(delete(schema.teammate_aliases).where(schema.teammate_aliases.c.partner_id.in_(partners)))
    for owner in sorted(owners):
        _generation_in(database, connection, owner)
    return owners


def _replace_switched_versions(database, connection, before, after):
    """Matches whose canonical raw version changed in this transaction get their rows re-derived (same transaction).
    Returns ``(number of (match, kind) versions replaced, affected owners)``."""
    switched = [key for key, sha in before.items() if sha is not None and after.get(key) != sha]
    return len(switched), rederive_canonical(database, connection, switched)


def _identity_maps(connection, source):
    """Source partner/member IDs -> server IDs (they differ only if another desktop imported the same people first)."""
    partners, members = {}, {}
    if "teammate_accounts" in _tables(source):
        t = schema.teammate_accounts
        server = {(row.owner_puuid, row.region, row.teammate_puuid): row.partner_id
                  for row in connection.execute(select(t.c.partner_id, t.c.owner_puuid, t.c.region, t.c.teammate_puuid))}
        for partner_id, owner, region, puuid in source.execute(
                "SELECT partner_id, owner_puuid, region, teammate_puuid FROM teammate_accounts"):
            partners[partner_id] = server.get((owner, region, puuid), partner_id)
    if "team_members" in _tables(source):
        t = schema.team_members
        server = {(row.owner_puuid, row.owner_region, row.member_puuid, row.member_region): row.member_id
                  for row in connection.execute(select(t.c.member_id, t.c.owner_puuid, t.c.owner_region,
                                                       t.c.member_puuid, t.c.member_region))}
        for member_id, *pair in source.execute(
                "SELECT member_id, owner_puuid, owner_region, member_puuid, member_region FROM team_members"):
            members[member_id] = server.get(tuple(pair), member_id)
    return partners, members


def _translate(name, rows, partners, members):
    if name == "teammate_preferences":
        for row in rows:
            row["partner_id"] = partners.get(row["partner_id"], row["partner_id"])
    elif name == "official_rank_observations":
        for row in rows:
            row["member_id"] = members.get(row["member_id"], row["member_id"])
    return rows


def _progress(connection, digest, name):
    pr = schema.import_progress
    return connection.execute(select(pr).where(pr.c.source_sha256 == digest, pr.c.table_name == name)).mappings().first()


def _record_progress(database, connection, digest, name, chunks, seen, inserted, complete):
    database.upsert(connection, schema.import_progress,
                    {"source_sha256": digest, "table_name": name, "chunks_done": chunks, "rows_seen": seen,
                     "rows_inserted": inserted, "complete": complete, "updated_at": utcnow()},
                    keys=("source_sha256", "table_name"))


def _owners(db):
    return [tuple(row) for row in db.execute("SELECT DISTINCT puuid, region FROM discoveries ORDER BY puuid, region")]


def _duo_owners(db, settings):
    """Accounts whose Duo Lab index the desktop built (plus the configured owner). Tracked friends' discoveries do not
    make them Duo Lab owners."""
    owners = set()
    if "teammate_accounts" in _tables(db):
        owners.update(tuple(row) for row in db.execute("SELECT DISTINCT owner_puuid, region FROM teammate_accounts"))
    account = Archive(db, settings).account()
    if account is not None:
        owners.add((account[0], account[1]))  # puuid, region (plain sqlite3 rows)
    return sorted(owners)


def _verify_table(database, source, name, table, key, rule, chunk_rows, partners, members, other=frozenset()):
    columns = _columns(source, name, table)
    missing = differing = newer = provenance = kept_server = 0
    kind = import_verify.KIND_OF.get(name)
    for _, rows in _stream(source, name, columns, key, chunk_rows):
        rows = _translate(name, rows, partners, members)
        if kind and other:
            # The server's canonical version of these matches is another raw version: their rows are verified by
            # re-derivation from the server's bytes (canonical_versions), not against the source's version.
            newer += sum((row["match_id"], kind) in other for row in rows)
            rows = [row for row in rows if (row["match_id"], kind) not in other]
        if name == "teammate_accounts":
            for row in rows:
                row["partner_id"] = partners.get(row["partner_id"], row["partner_id"])
        if name == "team_members":
            for row in rows:
                row["member_id"] = members.get(row["member_id"], row["member_id"])
        with database.read() as connection:
            for start in range(0, len(rows), 400):
                part = rows[start:start + 400]
                wanted = [tuple(row[k] for k in key) for row in part]
                found = {tuple(row[k] for k in key): row for row in connection.execute(
                    select(*[table.c[c] for c in columns]).where(tuple_(*[table.c[k] for k in key]).in_(wanted))
                ).mappings()}
                for row in part:
                    target = found.get(tuple(row[k] for k in key))
                    if target is None:
                        missing += 1
                        continue
                    target = {c: bytes(v) if isinstance(v, memoryview) else v for c, v in target.items()}
                    if target != row:
                        changed = {c for c in row if target.get(c) != row[c]}
                        if changed <= PROVENANCE.get(name, set()):
                            provenance += 1
                        elif rule.startswith("newer:") and (target[rule[6:]] or 0) > (row[rule[6:]] or 0):
                            newer += 1
                        elif rule == "resource" and (target["checked_at"] or 0) >= (row["checked_at"] or 0):
                            newer += 1
                        elif name in OWNER_CHOICES:
                            kept_server += 1
                        else:
                            differing += 1
    return {"missing": missing, "differing": differing, "kept_newer": newer, "provenance_differs": provenance,
            "kept_server_choice": kept_server}


def _verify_raw(database, chunk_rows):
    a = schema.raw_responses
    failures = checked = 0
    last = None
    while True:
        query = select(a.c.match_id, a.c.kind, a.c.sha256, a.c.body_gzip).order_by(a.c.match_id, a.c.kind, a.c.sha256)
        if last is not None:
            query = query.where(tuple_(a.c.match_id, a.c.kind, a.c.sha256) > tuple_(*last))
        with database.read() as connection:
            rows = connection.execute(query.limit(chunk_rows)).all()
        if not rows:
            return {"checked": checked, "checksum_failures": failures}
        for match_id, kind, digest, body in rows:
            checked += 1
            if hashlib.sha256(gzip.decompress(bytes(body))).hexdigest() != digest:
                failures += 1
        last = rows[-1][:3]


def _derived_source(source, name):
    if name not in _tables(source):
        return None
    if name == "teammate_appearances":
        return set(source.execute("SELECT partner_id, match_id, participant_id FROM teammate_appearances"))
    if name == "teammate_aliases":
        return set(source.execute("SELECT partner_id, riot_id, first_seen_ms, last_seen_ms FROM teammate_aliases"))
    return set(source.execute("SELECT owner_puuid, region, member_ids, games, last_seen_ms FROM recurring_groups"))


def _derived_target(connection, name, owners):
    if name == "teammate_appearances":
        ap, t = schema.teammate_appearances, schema.teammate_accounts
        rows = connection.execute(select(ap.c.partner_id, ap.c.match_id, ap.c.participant_id, t.c.owner_puuid, t.c.region)
                                  .select_from(ap.join(t, t.c.partner_id == ap.c.partner_id)))
        return {tuple(row[:3]) for row in rows if (row[3], row[4]) in owners}
    if name == "teammate_aliases":
        al, t = schema.teammate_aliases, schema.teammate_accounts
        rows = connection.execute(select(al.c.partner_id, al.c.riot_id, al.c.first_seen_ms, al.c.last_seen_ms,
                                         t.c.owner_puuid, t.c.region)
                                  .select_from(al.join(t, t.c.partner_id == al.c.partner_id)))
        return {tuple(row[:4]) for row in rows if (row[4], row[5]) in owners}
    rg = schema.recurring_groups
    rows = connection.execute(select(rg.c.owner_puuid, rg.c.region, rg.c.member_ids, rg.c.games, rg.c.last_seen_ms))
    return {tuple(row) for row in rows if (row[0], row[1]) in owners}


def bump_generation(database, owner, *, matches=None):
    st = schema.owner_state
    with database.transaction() as connection:
        current = connection.execute(select(st.c.generation).where(st.c.owner_puuid == owner[0],
                                                                   st.c.region == owner[1])).scalar()
        if matches is None:
            matches = connection.execute(select(func.count()).select_from(schema.discoveries).where(
                schema.discoveries.c.puuid == owner[0], schema.discoveries.c.region == owner[1])).scalar()
        database.upsert(connection, st, {"owner_puuid": owner[0], "region": owner[1], "generation": (current or 0) + 1,
                                         "matches": matches, "updated_at": utcnow()}, keys=("owner_puuid", "region"))
    return (current or 0) + 1


def import_archive(source: Path, database, workdir: Path, *, settings: Settings | None = None, chunk_rows=2000,
                   progress=lambda message: None, cancel=lambda: False, fail_after_chunks=None):
    """Import ``source`` into ``database``. ``fail_after_chunks`` simulates a crash (tests only)."""
    from riftlab.server import teammates
    from riftlab.server.compat import server_archive

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    started = time.time()
    report = {"tool_version": SERVER_VERSION, "target_dialect": database.dialect, "chunk_rows": chunk_rows,
              "stages": {}, "discrepancies": [], "not_imported": NOT_IMPORTED}
    fail = report["discrepancies"].append

    progress("Hashing and snapshotting the source archive (read-only).")
    digest = file_sha256(source)
    report["source_sha256"] = digest
    copy = workdir / f"source-snapshot-{digest[:16]}.sqlite3"
    if not copy.exists() or file_sha256(copy) != _snapshot_digest(workdir, digest):
        copy.unlink(missing_ok=True)
        snapshot(source, copy)
        (workdir / f"source-snapshot-{digest[:16]}.sha256").write_text(file_sha256(copy))
    settings = (settings or Settings()).model_copy(update={"database": copy})

    progress("Validating the snapshot and running regression checks.")
    with closing(connect(copy, read_only=True)) as db:
        validation = Archive(db, settings).validate()
        source_checks = {key: value["observed"] for key, value in regression_checks(Archive(db, settings)).items()} \
            if Archive(db, settings).account() else {}
        revision = db.execute("SELECT version_num FROM alembic_version").fetchone()
    report["source_revision"] = revision[0] if revision else None
    report["stages"]["pre_checks"] = {"archive_valid": validation["valid"],
                                      "raw_versions_checked": validation["raw_versions_checked"],
                                      "regression_checks": len(source_checks)}
    if not validation["valid"]:
        fail("Source archive validation failed: " + "; ".join(validation["errors"][:5]))
        return _finish(report, started)

    with database.transaction() as connection:
        batches = schema.import_batches
        connection.execute(update(batches).where(batches.c.source_sha256 == digest, batches.c.status == "running")
                           .values(status="interrupted", finished_at=utcnow()))
        batch_id = connection.execute(batches.insert().values(
            source_path=Path(source).name, source_sha256=digest, source_revision=report["source_revision"],
            tool_version=SERVER_VERSION, status="running", started_at=utcnow()).returning(batches.c.id)).scalar()
    report["batch_id"] = batch_id

    chunks_this_run = 0
    load = {}
    with closing(sqlite3.connect(copy.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        present = _tables(db)
        for name, table, key, rule in PLAN:
            if name not in present:
                load[name] = {"status": "absent in source"}
                continue
            with database.read() as connection:
                done = _progress(connection, digest, name)
                partners, members = _identity_maps(connection, db)
            if done and done["complete"]:
                load[name] = {"status": "already complete", "rows_seen": done["rows_seen"],
                              "rows_inserted_or_updated": done["rows_inserted"]}
                continue
            chunks, seen, changed = (done["chunks_done"], done["rows_seen"], done["rows_inserted"]) if done else (0, 0, 0)
            resumed_at = chunks
            columns = _columns(db, name, table)
            other = (import_verify.other_versions(database, db)
                     if name in import_verify.KIND_OF else set())  # server kept another version: do not mix
            replaced = skipped = 0
            progress(f"Loading {name}" + (f" (resuming after chunk {chunks})" if chunks else "") + ".")
            for index, rows in _stream(db, name, columns, key, chunk_rows, skip_chunks=chunks):
                if cancel():
                    raise ImportCancelled(f"Cancelled while loading {name}; rerun to resume.")
                if fail_after_chunks is not None and chunks_this_run >= fail_after_chunks:
                    raise ImportFailed(f"Simulated interruption while loading {name}.")
                rows = _translate(name, rows, partners, members)
                if name == "raw_responses":
                    for row in rows:
                        row["import_batch_id"] = batch_id
                if other:
                    kept = [row for row in rows if (row["match_id"], import_verify.KIND_OF[name]) not in other]
                    skipped += len(rows) - len(kept)
                else:
                    kept = rows
                with database.transaction() as connection:
                    if name == "resources":
                        keys = [(row["match_id"], row["kind"]) for row in rows]
                        before = import_verify.resource_versions(connection, keys)
                        changed += _merge(database, connection, table, rows, rule, key)
                        count, _ = _replace_switched_versions(
                            database, connection, before, import_verify.resource_versions(connection, keys))
                        replaced += count
                    elif kept:
                        changed += _merge(database, connection, table, kept, rule, key)
                    seen += len(rows)
                    chunks = index + 1
                    _record_progress(database, connection, digest, name, chunks, seen, changed, False)
                chunks_this_run += 1
            with database.transaction() as connection:
                _record_progress(database, connection, digest, name, chunks, seen, changed, True)
            load[name] = {"rows_seen": seen, "rows_inserted_or_updated": changed,
                          **({"resumed_after_chunk": resumed_at} if resumed_at else {}),
                          **({"versions_replaced": replaced} if replaced else {}),
                          **({"rows_of_other_server_versions_skipped": skipped} if skipped else {})}
        report["stages"]["load"] = load

        progress("Regenerating teammate appearances, aliases and recurring groups from raw details.")
        owners = _owners(db)
        duo_owners = _duo_owners(db, settings)
        report["stages"]["teammates"] = {f"owner{index}": teammates.regenerate(database, owner, cancel=cancel)
                                         for index, owner in enumerate(duo_owners)}
        # Other accounts' Duo Lab indexes may have been invalidated by a version switch (now or in an interrupted
        # earlier run); regeneration is incremental, so owners with nothing pending cost one query.
        with database.read() as connection:
            t = schema.teammate_accounts
            others = sorted({tuple(row) for row in connection.execute(select(t.c.owner_puuid, t.c.region).distinct())}
                            - set(duo_owners))
        for owner in others:
            teammates.regenerate(database, owner, cancel=cancel)
        progress("Verifying the Duo Lab index on the source's match cohort and the server's full history.")
        duo = {}
        for index, owner in enumerate(duo_owners):
            duo[f"owner{index}"], problems = import_verify.verify_duo(database, db, owner)
            for problem in problems:
                fail(problem)
        report["stages"]["duo_lab"] = duo

        progress("Verifying every source row in the target.")
        with database.read() as connection:
            partners, members = _identity_maps(connection, db)
        verify = {}
        other = import_verify.other_versions(database, db)
        for name, table, key, rule in PLAN:
            if name in present:
                verify[name] = _verify_table(database, db, name, table, key, rule, chunk_rows, partners, members,
                                             other)
                if verify[name]["missing"] or verify[name]["differing"]:
                    fail(f"{name}: {verify[name]['missing']} missing and {verify[name]['differing']} differing rows.")
        source_matches = [row[0] for row in db.execute("SELECT match_id FROM resources WHERE status = 'stored'")]
        verify["canonical_versions"] = {"source_matches_on_other_server_versions": len({m for m, _ in other}),
                                        **import_verify.normalized_consistency(database, source_matches)}
        if verify["canonical_versions"]["inconsistent_matches"]:
            bad = verify["canonical_versions"]["inconsistent_matches"]
            fail(f"{len(bad)} matches have normalized rows that do not derive from their canonical raw version "
                 f"(e.g. {bad[0]}).")
        verify["raw_responses_integrity"] = _verify_raw(database, 200)
        if verify["raw_responses_integrity"]["checksum_failures"]:
            fail("Raw responses failed checksum verification in the target.")
        report["stages"]["verify"] = verify

        if source_checks:
            progress("Recomputing the regression checks from the server's rows for the source's match cohort.")
            account = Archive(db, settings).account()
            regression = {"scope": "source cohort",
                          "cohort": import_verify.cohort_regression(database, db, PLAN, settings, source_checks, workdir)}
            if not regression["cohort"]["archive_valid"] or not regression["cohort"]["identical_to_source"]:
                fail("Regression checks on the server's rows for the source's cohort differ from the source.")
            same, source_count, server_count = import_verify.owner_cohorts_equal(database, db, account)
            if same and other:
                regression["server"] = (f"not comparable: the server holds other (newer) canonical versions of "
                                        f"{len({m for m, _ in other})} source matches")
            elif same:
                progress("Recomputing the regression checks directly from the server database.")
                with database.read() as connection:
                    target_checks = {key: value["observed"] for key, value in
                                     regression_checks(server_archive(connection, settings)).items()}
                differing = sorted(key for key in source_checks if source_checks[key] != target_checks.get(key))
                report["stages"]["regression_from_server"] = {"checks": len(target_checks),
                                                             "identical_to_source": not differing,
                                                             "differing": differing}
                regression["scope"] = "source cohort and whole server (same cohort)"
                if differing:
                    fail("Regression checks computed from the server database differ from the source.")
            else:
                regression["server"] = (f"not comparable: the server holds {server_count} matches for this account, "
                                        f"the source {source_count}")
            report["stages"]["regression"] = regression

    for owner in owners:
        bump_generation(database, owner)
    with database.transaction() as connection:
        connection.execute(update(schema.import_batches).where(schema.import_batches.c.id == batch_id).values(
            status="verified" if not report["discrepancies"] else "failed", finished_at=utcnow(),
            counts={name: value.get("rows_seen") for name, value in load.items() if isinstance(value, dict)},
            report={k: v for k, v in report.items() if k not in ("stages",)}))
    return _finish(report, started)


def repair_canonical(database, *, apply=False, progress=lambda message: None):
    """Find matches whose normalized rows do not derive from their canonical raw version (left by imports before
    0.6.0.dev3, which did not re-derive rows when a resource switched versions) and, with ``apply=True``, replace them
    with rows re-derived from the canonical raw bytes. Raw responses and resources are never changed. Returns a
    report; a second check after the repair must find nothing."""
    from riftlab.server import teammates
    with database.read() as connection:  # the check itself only reads
        match_ids = connection.execute(select(schema.resources.c.match_id).where(
            schema.resources.c.status == "stored").distinct()).scalars().all()
    progress(f"Re-deriving normalized rows of {len(match_ids)} matches from their canonical raw versions.")
    found = import_verify.normalized_consistency(database, match_ids)
    report = {"matches_checked": found["matches_checked"], "inconsistent_matches": found["inconsistent_matches"],
              "applied": False}
    bad = found["inconsistent_matches"]
    if not apply or not bad:
        return report
    owners = set()
    for start in range(0, len(bad), 50):  # each batch is one transaction: rows, Duo invalidation and generations
        part = bad[start:start + 50]
        with database.transaction() as connection:
            owners |= rederive_canonical(database, connection, [(m, k) for m in part for k in ("detail", "timeline")])
    with database.read() as connection:
        t = schema.teammate_accounts
        duo_owners = sorted({tuple(row) for row in connection.execute(select(t.c.owner_puuid, t.c.region).distinct())})
    report["teammates"] = {f"owner{index}": teammates.regenerate(database, owner)
                           for index, owner in enumerate(duo_owners)}
    report["owners_invalidated"] = len(owners)
    after = import_verify.normalized_consistency(database, bad)
    report.update(applied=True, repaired=len(bad), inconsistent_after=after["inconsistent_matches"])
    return report


def _snapshot_digest(workdir, digest):
    marker = Path(workdir) / f"source-snapshot-{digest[:16]}.sha256"
    return marker.read_text().strip() if marker.exists() else None


def _finish(report, started):
    report["status"] = "verified" if not report["discrepancies"] else "discrepancies"
    report["seconds"] = round(time.time() - started, 1)
    return report
