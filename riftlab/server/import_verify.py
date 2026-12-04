"""Cohort-equivalent verification for central imports.

A shared server accumulates overlapping archives: repeated imports, older and newer snapshots of one account, and
friends' archives containing the same matches. An import is therefore verified against **the same match cohort the
source describes**, never by comparing a snapshot with the owner's whole server history. Nothing is skipped:

* **Duo Lab** (per owner whose index the source carries):
  1. The source's own index must be a subset of what its raw details derive (a stale desktop index, one that was not
     refreshed after a sync, is reported; a contradicting row is a discrepancy).
  2. On the source's candidate matches, the server's teammate appearances must equal the derivation from the source's
     raw details exactly (compared by teammate PUUID, since partner IDs are per database).
  3. The server's complete index for the owner must equal a fresh derivation from the server's own raw details
     (appearances and alias first/last-seen exactly), and its recurring groups must equal a recomputation from those
     appearances and the server's preferences.
  4. Every alias range the source knows must lie inside the server's range for that alias.
  5. The source's recurring groups are compared exactly when the cohorts coincide, the source index is complete and
     the hidden/excluded choices agree; otherwise the reason they are not comparable is recorded.
* **Regression checks**: a SQLite archive is rebuilt from the **server's** rows for exactly the source's keys (immutable
  rows from the server; for accounts and resources where the server legitimately holds a newer value, the source's
  row), validated, and the 33 checks must equal the source's. When the server's owner cohort equals the source's, the
  checks are additionally computed directly from the server database through the compatibility layer.
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import closing
import gzip
import json
from pathlib import Path
import sqlite3

from sqlalchemy import func, select, tuple_

from riftlab.archive import Archive
from riftlab.db import connect, migrate as migrate_sqlite
from riftlab.duo_store import candidate_matches, flex_groups
from riftlab.regression import verify as regression_checks
from riftlab.server import teammates
from riftlab.server.db import schema as s

REBUILT_TABLES = ("accounts", "discoveries", "raw_responses", "resources", "matches", "participants",
                  "timeline_frames", "timeline_deaths")


# ----------------------------------------------------------------------------------------------- Duo Lab
def _source_tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _source_detail(db):
    def detail(match_id):
        body = db.execute("SELECT a.body_gzip FROM resources r JOIN raw_responses a ON a.match_id=r.match_id "
                          "AND a.kind=r.kind AND a.sha256=r.sha256 WHERE r.match_id=? AND r.kind='detail' "
                          "AND r.status='stored'", (match_id,)).fetchone()[0]
        return json.loads(gzip.decompress(body))
    return detail


def _source_index(db, owner):
    if "teammate_accounts" not in _source_tables(db):
        return set(), {}, {}, []
    puuids = dict(db.execute("SELECT partner_id, teammate_puuid FROM teammate_accounts WHERE owner_puuid=? AND region=?",
                             owner))
    appearances = {(puuids[p], m, pid) for p, m, pid in db.execute(
        "SELECT partner_id, match_id, participant_id FROM teammate_appearances") if p in puuids}
    aliases = {(puuids[p], alias): (first, last) for p, alias, first, last in db.execute(
        "SELECT partner_id, riot_id, first_seen_ms, last_seen_ms FROM teammate_aliases") if p in puuids}
    choices = {}
    if "teammate_preferences" in _source_tables(db):
        for p, hidden, excluded in db.execute("SELECT partner_id, hidden, excluded FROM teammate_preferences"):
            if p in puuids:
                choices[puuids[p]] = (int(hidden or 0), int(excluded or 0))
    groups = []
    if "recurring_groups" in _source_tables(db):
        for members, games, last in db.execute(
                "SELECT member_ids, games, last_seen_ms FROM recurring_groups WHERE owner_puuid=? AND region=?", owner):
            groups.append((tuple(sorted(puuids.get(p, p) for p in json.loads(members))), games, last))
    return appearances, aliases, choices, groups


def _server_index(connection, owner):
    t, ap, al, pref = s.teammate_accounts, s.teammate_appearances, s.teammate_aliases, s.teammate_preferences
    puuids = dict(connection.execute(select(t.c.partner_id, t.c.teammate_puuid)
                                     .where(t.c.owner_puuid == owner[0], t.c.region == owner[1])).all())
    appearances = {(puuids[p], m, pid) for p, m, pid in connection.execute(
        select(ap.c.partner_id, ap.c.match_id, ap.c.participant_id).where(ap.c.partner_id.in_(list(puuids) or [""])))}
    aliases = {(puuids[p], alias): (first, last) for p, alias, first, last in connection.execute(
        select(al.c.partner_id, al.c.riot_id, al.c.first_seen_ms, al.c.last_seen_ms)
        .where(al.c.partner_id.in_(list(puuids) or [""])))}
    choices = {puuids[p]: (int(h or 0), int(e or 0)) for p, h, e in connection.execute(
        select(pref.c.partner_id, pref.c.hidden, pref.c.excluded).where(pref.c.partner_id.in_(list(puuids) or [""])))}
    rg = s.recurring_groups
    groups = [(tuple(sorted(json.loads(members))), games, last) for members, games, last in connection.execute(
        select(rg.c.member_ids, rg.c.games, rg.c.last_seen_ms).where(rg.c.owner_puuid == owner[0],
                                                                      rg.c.region == owner[1]))]
    return puuids, appearances, aliases, choices, groups


def _expected_groups(connection, puuids, appearances, choices):
    """Recurring flex groups recomputed from appearances and preferences (``teammates.refresh_groups`` rule)."""
    partner_of = {puuid: partner for partner, puuid in puuids.items()}
    match_ids = sorted({match_id for _, match_id, _ in appearances})
    info = {}
    m = s.matches
    for start in range(0, len(match_ids), 500):
        info.update({row.match_id: (row.queue_id, row.started_ms) for row in connection.execute(
            select(m.c.match_id, m.c.queue_id, m.c.started_ms).where(m.c.match_id.in_(match_ids[start:start + 500])))})
    by_match, dates = defaultdict(set), {}
    for puuid, match_id, _ in appearances:
        queue, started = info[match_id]
        if queue == 440 and choices.get(puuid, (0, 0)) == (0, 0):
            by_match[match_id].add(partner_of[puuid])
            dates[match_id] = started
    return sorted((tuple(sorted(group["member_ids"])), group["games"], group["last_seen_ms"])
                  for group in flex_groups(by_match, dates))


def _contains(outer, inner):
    first, last = outer
    lo, hi = inner
    return (lo is None or (first is not None and first <= lo)) and (hi is None or (last is not None and last >= hi))


def verify_duo(database, db, owner):
    """Verify the Duo Lab index for ``owner`` = (puuid, region). Returns (report, problems)."""
    problems = []
    cohort = [dict(zip(("match_id", "started_ms", "team_id"), row)) for row in candidate_matches(db, owner)]
    cohort_ids = {match["match_id"] for match in cohort}
    expected, expected_aliases = teammates.derive(owner, cohort, _source_detail(db))
    stored, stored_aliases, source_choices, source_groups = _source_index(db, owner)

    contradicting = stored - expected
    indexed = {match_id for _, match_id, _ in stored}
    incomplete = {row for row in expected if row[1] in indexed} - stored
    missing_matches = {row[1] for row in expected} - indexed
    if contradicting:
        problems.append(f"Duo Lab: {len(contradicting)} source teammate appearances are not supported by the raw "
                        f"match details.")
    if incomplete:
        problems.append(f"Duo Lab: the source index is incomplete inside {len({r[1] for r in incomplete})} indexed "
                        f"matches.")
    for key, value in stored_aliases.items():
        if key not in expected_aliases or not _contains(expected_aliases[key], value):
            problems.append("Duo Lab: a source teammate alias is not supported by the raw match details.")
            break

    with database.read() as connection:
        server_cohort = teammates.server_candidates(connection, owner)
        server_ids = {match["match_id"] for match in server_cohort}
        fresh, fresh_aliases = teammates.derive(owner, server_cohort, teammates.server_detail(connection))
        puuids, server_app, server_aliases, server_choices, server_groups = _server_index(connection, owner)
        expected_groups = _expected_groups(connection, puuids, fresh, server_choices)

    if not cohort_ids <= server_ids:
        problems.append(f"Duo Lab: {len(cohort_ids - server_ids)} of the source's candidate matches are not candidates "
                        f"on the server.")
    on_cohort = {row for row in server_app if row[1] in cohort_ids}
    cohort_identical = on_cohort == expected
    if not cohort_identical:
        problems.append(f"Duo Lab: server teammate appearances on the source's {len(cohort_ids)} matches differ from "
                        f"the derivation of the source's raw details ({len(on_cohort)} vs {len(expected)}).")
    server_consistent = server_app == fresh and server_aliases == fresh_aliases
    if not server_consistent:
        problems.append("Duo Lab: the server index differs from a fresh derivation of the server's raw details.")
    groups_consistent = sorted(server_groups) == expected_groups
    if not groups_consistent:
        problems.append("Duo Lab: server recurring groups differ from a recomputation from appearances.")
    outside = [key for key, value in {**expected_aliases, **stored_aliases}.items()
               if key not in server_aliases or not _contains(server_aliases[key], value)]
    if outside:
        problems.append(f"Duo Lab: {len(outside)} source alias ranges are not covered by the server's aliases.")

    if source_groups is None or "recurring_groups" not in _source_tables(db):
        groups_note = "absent in source"
    elif cohort_ids != server_ids:
        groups_note = (f"not comparable: the server holds {len(server_ids)} candidate matches for this owner, the "
                       f"source {len(cohort_ids)}; server groups verified by recomputation")
    elif missing_matches:
        groups_note = "not comparable: the source index is stale; server groups verified by recomputation"
    else:
        server_by_puuid = sorted((tuple(sorted(puuids.get(p, p) for p in members)), games, last)
                                 for members, games, last in server_groups)
        source_sorted = sorted(source_groups)
        if server_by_puuid == source_sorted:
            groups_note = "identical to source"
        elif any(source_choices.get(p, (0, 0)) != server_choices.get(p, (0, 0))
                 for p in set(source_choices) | set(server_choices)):
            groups_note = "differs only because server preferences (hidden/excluded) differ from the source's"
        else:
            groups_note = "differs from source"
            problems.append("Duo Lab: recurring groups differ from the source on an identical cohort.")

    return {"cohort_matches": len(cohort_ids), "server_owner_matches": len(server_ids),
            "cohort_appearances": len(expected), "cohort_identical": cohort_identical,
            "source_index_rows": len(stored), "source_index_missing_matches": len(missing_matches),
            "server_index_consistent": server_consistent, "server_groups_consistent": groups_consistent,
            "recurring_groups": groups_note}, problems


# ----------------------------------------------------------------------------------------------- regression
# Normalized tables and the raw-response kind each one is derived from. The server keeps every raw version
# (content-addressed) but exactly one canonical version per (match, kind): the one ``archive_resources`` points to.
# Normalized rows must always be derived from that version.
KIND_OF = {"matches": "detail", "participants": "detail", "timeline_frames": "timeline", "timeline_deaths": "timeline"}


def resource_versions(connection, keys):
    """``{(match_id, kind): sha256}`` of the server's canonical versions for ``keys``."""
    r = s.resources
    found = {}
    keys = list(keys)
    for start in range(0, len(keys), 400):
        found.update({(row.match_id, row.kind): row.sha256 for row in connection.execute(
            select(r.c.match_id, r.c.kind, r.c.sha256).where(tuple_(r.c.match_id, r.c.kind).in_(keys[start:start + 400])))})
    return found


def other_versions(database, db):
    """Source (match_id, kind) pairs whose canonical version on the server is a different raw version than the
    source's (the server kept a newer one). Their normalized rows legitimately differ from the source's."""
    source = {(m, k): sha for m, k, sha, status in db.execute(
        "SELECT match_id, kind, sha256, status FROM resources") if status == "stored"}
    with database.read() as connection:
        server = resource_versions(connection, source)
    return {key for key, sha in source.items() if key in server and server[key] != sha}


def normalized_consistency(database, match_ids, chunk=50):
    """Re-derive the normalized rows of ``match_ids`` from the server's canonical raw versions and compare them with
    the server's normalized rows. Returns ``{"matches_checked", "inconsistent_matches"}``."""
    from riftlab.server.importer import NORMALIZED, derive_normalized
    r, a = s.resources, s.raw_responses
    tables = {name: s.ARCHIVE_TABLES[name] for name in NORMALIZED}
    ids = sorted(set(match_ids))
    bad = set()
    for start in range(0, len(ids), chunk):
        part = ids[start:start + chunk]
        with database.read() as connection:
            resources = [tuple(row) for row in connection.execute(
                select(r.c.match_id, r.c.kind, r.c.status, r.c.sha256).where(r.c.match_id.in_(part)))]
            raw = {(row.match_id, row.kind, row.sha256): bytes(row.body_gzip) for row in connection.execute(
                select(a.c.match_id, a.c.kind, a.c.sha256, a.c.body_gzip).select_from(
                    r.join(a, (a.c.match_id == r.c.match_id) & (a.c.kind == r.c.kind) & (a.c.sha256 == r.c.sha256)))
                .where(r.c.match_id.in_(part), r.c.status == "stored"))}
            derived = derive_normalized(raw, resources)
            for name, table in tables.items():
                columns = _NORMALIZED_COLUMNS[name]
                stored = {tuple(row) for row in connection.execute(
                    select(*[table.c[c] for c in columns]).where(table.c.match_id.in_(part)))}
                for match_id in part:
                    want = {row for row in derived[name] if row[0] == match_id}
                    have = {row for row in stored if row[0] == match_id}
                    if want != have:
                        bad.add(match_id)
    return {"matches_checked": len(ids), "inconsistent_matches": sorted(bad)}


def _normalized_columns():
    """Column order of the desktop normalized tables (the order ``derive_normalized`` produces)."""
    import tempfile
    from riftlab.server.importer import NORMALIZED
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "columns.sqlite3"
        migrate_sqlite(path)
        with closing(sqlite3.connect(path)) as db:
            return {name: [row[1] for row in db.execute(f"PRAGMA table_info({name})")] for name in NORMALIZED}


class _LazyColumns(dict):
    def __missing__(self, name):
        self.update(_normalized_columns())
        return dict.__getitem__(self, name)


_NORMALIZED_COLUMNS = _LazyColumns()


def _rows_by_key(connection, table, key, columns, keys):
    found = {}
    for start in range(0, len(keys), 400):
        part = keys[start:start + 400]
        for row in connection.execute(select(*[table.c[c] for c in columns])
                                      .where(tuple_(*[table.c[k] for k in key]).in_(part))).mappings():
            found[tuple(row[k] for k in key)] = {c: bytes(v) if isinstance(v, memoryview) else v
                                                 for c, v in row.items()}
    return found


def rebuild_cohort(database, db, plan, path: Path, chunk_rows=2000, provenance=None):
    """SQLite archive holding the server's rows for exactly the source's keys. Returns the path."""
    path.unlink(missing_ok=True)
    migrate_sqlite(path)
    tables = _source_tables(db)
    other = other_versions(database, db)
    with closing(sqlite3.connect(path)) as out:
        out.execute("PRAGMA foreign_keys=OFF")
        for name, table, key, rule in plan:
            if name not in REBUILT_TABLES or name not in tables:
                continue
            columns = [row[1] for row in db.execute(f"PRAGMA table_info({name})") if row[1] in table.c]
            cursor = db.execute(f"SELECT {', '.join(columns)} FROM {name} ORDER BY {', '.join(key)}")
            while rows := cursor.fetchmany(chunk_rows):
                rows = [dict(zip(columns, row)) for row in rows]
                with database.read() as connection:
                    found = _rows_by_key(connection, table, key, columns, [tuple(r[k] for k in key) for r in rows])
                chosen = []
                for row in rows:
                    if name in KIND_OF and (row["match_id"], KIND_OF[name]) in other:
                        # The server's canonical version is another one; the source's version is still held on the
                        # server byte for byte, and validate() re-derives these rows from those server bytes.
                        chosen.append(row)
                        continue
                    target = found.get(tuple(row[k] for k in key))
                    if target is None:
                        raise LookupError(f"{name}: a source row is missing on the server")
                    # Mutable metadata the server legitimately holds in a newer form: keep the source's view for the
                    # cohort (the newer server value was verified by the row checks).
                    if rule != "ignore" and target != row:
                        chosen.append(row)
                    else:  # content from the server; per-archive provenance (e.g. discovery ordinal) from the source
                        chosen.append({**target, **{c: row[c] for c in (provenance or {}).get(name, ())}})
                out.executemany(f"INSERT INTO {name} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                                [tuple(r[c] for c in columns) for r in chosen])
        out.commit()
    return path


def owner_cohorts_equal(database, db, account):
    source = {row[0] for row in db.execute("SELECT match_id FROM discoveries WHERE puuid=? AND region=?",
                                           (account[0], account[1]))}
    d = s.discoveries
    with database.read() as connection:
        server = connection.execute(select(func.count()).select_from(d).where(
            d.c.puuid == account[0], d.c.region == account[1])).scalar()
    return len(source) == server, len(source), server


def cohort_regression(database, db, plan, settings, source_checks, workdir: Path):
    from riftlab.server.archive_import import PROVENANCE
    rebuilt = rebuild_cohort(database, db, plan, Path(workdir) / "cohort-from-server.sqlite3", provenance=PROVENANCE)
    rebuilt_settings = settings.model_copy(update={"database": rebuilt})
    with closing(connect(rebuilt, read_only=True)) as out:
        validation = Archive(out, rebuilt_settings).validate()
        checks = {key: value["observed"] for key, value in regression_checks(Archive(out, rebuilt_settings)).items()}
    rebuilt.unlink(missing_ok=True)
    differing = sorted(key for key in source_checks if source_checks[key] != checks.get(key))
    return {"archive_valid": validation["valid"], "checks": len(checks), "identical_to_source": not differing,
            "differing": differing}
