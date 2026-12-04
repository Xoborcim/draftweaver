"""Overlapping archive imports: repeated, partial, older-after-newer, newer-after-older, several accounts in the same
matches, several imports per owner, and interrupted retries. The server must keep one canonical record per match,
preserve every account-to-match relationship, and verify each import against an equivalent match cohort, never
against the owner's whole accumulated history. Runs on SQLite and PostgreSQL."""

from contextlib import closing
import gzip
import json
import shutil
import sqlite3

import pytest
from sqlalchemy import func, select

from riftlab.archive import Archive
from riftlab.db import connect
from riftlab.server.archive_import import ImportFailed, import_archive
from riftlab.server.db import schema
from riftlab.server.fixtures import FRIENDS, OWNER_PUUID, build, friend_view, settings_for

TOTAL = 40


@pytest.fixture(scope="session")
def snapshots(tmp_path_factory):
    """Snapshots of one owner's desktop archive (same seed, so shared matches have identical raw bytes)."""
    root = tmp_path_factory.mktemp("snapshots")
    paths = {"full": root / "full.sqlite3", "old": root / "old.sqlite3", "tail": root / "tail.sqlite3",
             "middle": root / "middle.sqlite3"}
    build(paths["full"], matches=TOTAL, social=True)
    build(paths["old"], matches=25, social=True)                 # an older snapshot: matches 1-25
    build(paths["tail"], matches=TOTAL, first=15, social=True)   # overlaps 15-25 with "old"
    build(paths["middle"], matches=32, first=10, social=True)    # overlaps both
    paths["friend"] = root / "friend.sqlite3"
    friend_view(paths["full"], paths["friend"], 0)                # a friend's archive sharing many matches
    return paths


def copy(snapshots, name, tmp_path):
    target = tmp_path / f"{name}.sqlite3"
    shutil.copyfile(snapshots[name], target)
    return target


def run(database, source, tmp_path, **options):
    settings = options.pop("settings", None) or settings_for(source)
    report = import_archive(source, database, tmp_path / "work", settings=settings, **options)
    assert report["status"] == "verified", report["discrepancies"]
    return report


def source_set(path, query):
    with closing(sqlite3.connect(path)) as db:
        return set(db.execute(query))


def server_set(database, query):
    with database.read() as connection:
        return set(tuple(row) for row in connection.exec_driver_sql(query))


def appearances_by_puuid_source(path, owner):
    return source_set(path, "SELECT t.teammate_puuid, a.match_id, a.participant_id FROM teammate_appearances a "
                            f"JOIN teammate_accounts t USING(partner_id) WHERE t.owner_puuid='{owner}'")


def appearances_by_puuid_server(database, owner):
    return server_set(database, "SELECT t.teammate_puuid, a.match_id, a.participant_id "
                                "FROM archive_teammate_appearances a JOIN archive_teammate_accounts t "
                                f"ON t.partner_id = a.partner_id WHERE t.owner_puuid='{owner}'")


def aliases_by_puuid_source(path, owner):
    return source_set(path, "SELECT t.teammate_puuid, l.riot_id, l.first_seen_ms, l.last_seen_ms FROM teammate_aliases l "
                            f"JOIN teammate_accounts t USING(partner_id) WHERE t.owner_puuid='{owner}'")


def aliases_by_puuid_server(database, owner):
    return server_set(database, "SELECT t.teammate_puuid, l.riot_id, l.first_seen_ms, l.last_seen_ms "
                                "FROM archive_teammate_aliases l JOIN archive_teammate_accounts t "
                                f"ON t.partner_id = l.partner_id WHERE t.owner_puuid='{owner}'")


def assert_canonical(database, expected_path):
    """The server holds exactly the expected archive's matches, once each, with the same Duo Lab index."""
    matches = source_set(expected_path, "SELECT match_id FROM matches")
    assert server_set(database, "SELECT match_id FROM archive_matches") == matches
    assert server_set(database, "SELECT match_id, kind, sha256 FROM archive_raw_responses") == \
        source_set(expected_path, "SELECT match_id, kind, sha256 FROM raw_responses")
    assert server_set(database, "SELECT match_id, kind FROM archive_resources") == \
        source_set(expected_path, "SELECT match_id, kind FROM resources")
    with database.read() as connection:
        assert connection.execute(select(func.count()).select_from(schema.participants)).scalar() == \
            len(source_set(expected_path, "SELECT match_id, participant_id FROM participants"))
    owner_matches = server_set(database, f"SELECT match_id FROM archive_discoveries WHERE puuid='{OWNER_PUUID}'")
    assert {row[0] for row in owner_matches} >= {row[0] for row in source_set(
        expected_path, f"SELECT match_id FROM discoveries WHERE puuid='{OWNER_PUUID}'")}
    assert appearances_by_puuid_server(database, OWNER_PUUID) == appearances_by_puuid_source(expected_path, OWNER_PUUID)
    assert aliases_by_puuid_server(database, OWNER_PUUID) == aliases_by_puuid_source(expected_path, OWNER_PUUID)
    with database.read() as connection:
        groups = connection.execute(select(schema.recurring_groups.c.games)
                                    .where(schema.recurring_groups.c.owner_puuid == OWNER_PUUID)).scalars().all()
    with closing(sqlite3.connect(expected_path)) as db:
        expected_games = [row[0] for row in db.execute("SELECT games FROM recurring_groups")]
    assert sorted(groups) == sorted(expected_games)


def assert_analytics_equal(database, expected_path):
    from riftlab.analytics import Filters, analytics, match_history
    from riftlab.server.compat import server_archive
    settings = settings_for(expected_path)
    with closing(connect(expected_path, read_only=True)) as db:
        archive = Archive(db, settings)
        desktop = json.loads(json.dumps([analytics(archive, Filters()), match_history(archive, Filters())], default=str))
    with database.read() as connection:
        archive = server_archive(connection, settings)
        server = json.loads(json.dumps([analytics(archive, Filters()), match_history(archive, Filters())], default=str))
    assert server == desktop


def test_repeated_identical_archive(database, snapshots, tmp_path):
    source = copy(snapshots, "full", tmp_path)
    first = run(database, source, tmp_path)
    second = run(database, source, tmp_path)
    assert all(value["status"] in ("already complete", "absent in source") for value in second["stages"]["load"].values())
    assert first["stages"]["duo_lab"]["owner0"]["cohort_matches"] == second["stages"]["duo_lab"]["owner0"]["cohort_matches"]
    assert_canonical(database, snapshots["full"])


def test_older_snapshot_after_newer(database, snapshots, tmp_path):
    run(database, copy(snapshots, "full", tmp_path), tmp_path)
    report = run(database, copy(snapshots, "old", tmp_path), tmp_path)
    duo = report["stages"]["duo_lab"]["owner0"]
    assert duo["cohort_matches"] < duo["server_owner_matches"]  # verified on the snapshot's cohort only
    assert report["stages"]["regression"]["scope"] == "source cohort"
    assert_canonical(database, snapshots["full"])
    assert_analytics_equal(database, snapshots["full"])


def test_newer_snapshot_after_older(database, snapshots, tmp_path):
    run(database, copy(snapshots, "old", tmp_path), tmp_path)
    run(database, copy(snapshots, "full", tmp_path), tmp_path)
    assert_canonical(database, snapshots["full"])
    assert_analytics_equal(database, snapshots["full"])


def test_partially_overlapping_snapshots_and_several_imports(database, snapshots, tmp_path):
    for name in ("old", "tail", "middle", "old"):
        report = run(database, copy(snapshots, name, tmp_path), tmp_path)
        assert report["stages"]["duo_lab"]["owner0"]["cohort_identical"]
    assert_canonical(database, snapshots["full"])  # old (1-25) + tail (15-40) = the full archive
    assert_analytics_equal(database, snapshots["full"])
    with database.read() as connection:
        batches = connection.execute(select(schema.import_batches.c.status)).scalars().all()
    assert batches == ["verified"] * 4


def test_several_accounts_in_the_same_matches(database, snapshots, tmp_path):
    mine, friend = copy(snapshots, "full", tmp_path), copy(snapshots, "friend", tmp_path)
    from riftlab.config import Settings
    friend_settings = Settings(riot_id=f"{FRIENDS[0][0]}#TEST", database=friend)
    run(database, friend, tmp_path, settings=friend_settings)
    run(database, mine, tmp_path)
    assert_canonical(database, snapshots["full"])  # shared matches stored once
    friend_puuid = FRIENDS[0][1]
    shared = source_set(friend, "SELECT match_id FROM discoveries")
    assert server_set(database, f"SELECT match_id FROM archive_discoveries WHERE puuid='{friend_puuid}'") >= shared
    assert appearances_by_puuid_server(database, friend_puuid) == appearances_by_puuid_source(friend, friend_puuid)
    assert appearances_by_puuid_server(database, OWNER_PUUID) == appearances_by_puuid_source(snapshots["full"],
                                                                                            OWNER_PUUID)
    run(database, friend, tmp_path, settings=friend_settings)  # and again, after the owner's archive
    assert_analytics_equal(database, snapshots["full"])


def test_interrupted_overlapping_import_then_retry(database, snapshots, tmp_path):
    run(database, copy(snapshots, "old", tmp_path), tmp_path)
    tail = copy(snapshots, "tail", tmp_path)
    with pytest.raises(ImportFailed):
        import_archive(tail, database, tmp_path / "work", settings=settings_for(tail), chunk_rows=20,
                       fail_after_chunks=4)
    run(database, tail, tmp_path, chunk_rows=20)
    assert_canonical(database, snapshots["full"])
    assert_analytics_equal(database, snapshots["full"])


def test_stale_desktop_duo_index_is_reported_not_failed(database, snapshots, tmp_path):
    """A desktop that synced matches but never reopened Duo Lab has an incomplete index. The server derives the
    full index from raw details; the source rows must be a subset of it, never contradict it."""
    stale = copy(snapshots, "full", tmp_path)
    with closing(sqlite3.connect(stale)) as db, db:
        db.execute("DELETE FROM teammate_appearances WHERE match_id >= 'ST1_0000000030'")
    report = run(database, stale, tmp_path)
    assert report["stages"]["duo_lab"]["owner0"]["source_index_missing_matches"] > 0
    assert_canonical(database, snapshots["full"])


def test_contradicting_duo_index_still_fails(database, snapshots, tmp_path):
    """Verification is not weakened: a source index row that the raw details do not support is a discrepancy."""
    bad = copy(snapshots, "full", tmp_path)
    with closing(sqlite3.connect(bad)) as db, db:
        db.execute("UPDATE teammate_appearances SET participant_id = participant_id + 5 "
                   "WHERE rowid IN (SELECT rowid FROM teammate_appearances LIMIT 1)")
    report = import_archive(bad, database, tmp_path / "work", settings=settings_for(bad))
    assert report["status"] == "discrepancies"
    assert any("teammate" in item for item in report["discrepancies"])


def test_conflicting_owner_choices_keep_the_server_copy_and_are_reported(database, snapshots, tmp_path):
    run(database, copy(snapshots, "full", tmp_path), tmp_path)
    changed = copy(snapshots, "old", tmp_path)
    with closing(sqlite3.connect(changed)) as db, db:
        db.execute("UPDATE teammate_preferences SET communication = 1 WHERE communication = 5")
    report = run(database, changed, tmp_path)
    assert report["stages"]["verify"]["teammate_preferences"]["kept_server_choice"] == 1
    assert server_set(database, "SELECT communication FROM archive_teammate_preferences WHERE communication IS NOT NULL "
                                "AND communication > 0") == {(5,)}


# ---------------------------------------------------------------- different raw versions of the same matches
REFETCHED = [f"ST1_{number:010d}" for number in (2, 3, 5, 8, 13, 21)]
RETIMED = ["ST1_0000000003", "ST1_0000000009"]  # timeline versions differ too (9: timeline only)


def refetched_copy(snapshots, tmp_path, name="refetched"):
    """The full archive, except that a few matches hold a different raw version (another desktop's bytes, fetched
    later): one participant's kills and the match duration differ, so normalized rows and analytics differ too."""
    from riftlab.archive import Archive
    from riftlab.server.fixtures import OWNER_PUUID as owner
    path = copy(snapshots, "full", tmp_path)
    path = path.rename(tmp_path / f"{name}.sqlite3")
    settings = settings_for(path)
    with closing(connect(path)) as db:
        archive = Archive(db, settings)
        for match_id in REFETCHED:
            body = gzip.decompress(db.execute(
                "SELECT r.body_gzip FROM raw_responses r JOIN resources s USING(match_id, kind, sha256) "
                "WHERE r.match_id=? AND r.kind='detail'", (match_id,)).fetchone()[0])
            detail = json.loads(body)
            detail["info"]["participants"][0]["kills"] += 3
            detail["info"]["gameDuration"] += 7
            with db:
                db.execute("DELETE FROM teammate_appearances WHERE match_id=?", (match_id,))
                db.execute("DELETE FROM participants WHERE match_id=?", (match_id,))
                db.execute("DELETE FROM matches WHERE match_id=?", (match_id,))
                db.execute("UPDATE resources SET status='pending', sha256=NULL WHERE match_id=? AND kind='detail'",
                           (match_id,))
            archive.save(owner, match_id, "detail", json.dumps(detail).encode())
        for match_id in RETIMED:
            body = gzip.decompress(db.execute(
                "SELECT r.body_gzip FROM raw_responses r JOIN resources s USING(match_id, kind, sha256) "
                "WHERE r.match_id=? AND r.kind='timeline'", (match_id,)).fetchone()[0])
            timeline = json.loads(body)
            timeline["info"]["frames"][1]["participantFrames"]["1"]["totalGold"] += 55
            with db:
                db.execute("DELETE FROM timeline_frames WHERE match_id=?", (match_id,))
                db.execute("DELETE FROM timeline_deaths WHERE match_id=?", (match_id,))
                db.execute("UPDATE resources SET status='pending', sha256=NULL WHERE match_id=? AND kind='timeline'",
                           (match_id,))
            archive.save(owner, match_id, "timeline", json.dumps(timeline).encode())
        assert archive.validate()["valid"]
    from riftlab.duo_store import discover_teammates
    with closing(connect(path)) as db:
        discover_teammates(Archive(db, settings))
    return path


def canonical_details(database):
    return server_set(database, "SELECT match_id, sha256 FROM archive_resources WHERE kind='detail'")


def test_newer_raw_version_replaces_the_canonical_record(database, snapshots, tmp_path):
    run(database, copy(snapshots, "full", tmp_path), tmp_path)
    newer = refetched_copy(snapshots, tmp_path)
    report = run(database, newer, tmp_path)
    assert report["stages"]["load"]["resources"]["versions_replaced"] == len(REFETCHED) + len(RETIMED)
    assert report["stages"]["verify"]["canonical_versions"]["inconsistent_matches"] == []
    assert server_set(database, "SELECT match_id, kind, sha256 FROM archive_resources") ==         source_set(newer, "SELECT match_id, kind, sha256 FROM resources")  # detail and timeline versions
    assert server_set(database, "SELECT match_id, frame_index, participant_id FROM archive_timeline_frames") ==         source_set(newer, "SELECT match_id, frame_index, participant_id FROM timeline_frames")
    assert canonical_details(database) == source_set(newer, "SELECT match_id, sha256 FROM resources WHERE kind='detail'")
    # every raw version is kept, one canonical record per match, rows derived from the canonical version
    assert server_set(database, "SELECT match_id, kind, sha256 FROM archive_raw_responses") == \
        source_set(newer, "SELECT match_id, kind, sha256 FROM raw_responses")
    versions = server_set(database, "SELECT match_id, count(*) FROM archive_raw_responses WHERE kind='detail' "
                                    "GROUP BY match_id HAVING count(*) > 1")
    assert versions == {(match_id, 2) for match_id in REFETCHED}
    assert server_set(database, "SELECT match_id FROM archive_matches") == source_set(newer, "SELECT match_id FROM matches")
    assert appearances_by_puuid_server(database, OWNER_PUUID) == appearances_by_puuid_source(newer, OWNER_PUUID)
    assert_analytics_equal(database, newer)


def test_older_raw_version_after_newer_keeps_the_newer_record(database, snapshots, tmp_path):
    newer = refetched_copy(snapshots, tmp_path)
    run(database, newer, tmp_path)
    older = copy(snapshots, "full", tmp_path)
    with closing(sqlite3.connect(older)) as db, db:  # the original desktop checked these matches earlier
        db.execute("UPDATE resources SET checked_at = checked_at - 86400")
    report = run(database, older, tmp_path)
    assert report["stages"]["verify"]["canonical_versions"]["source_matches_on_other_server_versions"] ==         len(set(REFETCHED) | set(RETIMED))
    assert report["stages"]["load"]["participants"]["rows_of_other_server_versions_skipped"] > 0
    assert report["stages"]["regression"]["cohort"]["identical_to_source"]  # the older version is still held intact
    assert canonical_details(database) == source_set(newer, "SELECT match_id, sha256 FROM resources WHERE kind='detail'")
    assert_analytics_equal(database, newer)


def test_interrupted_version_replacement_then_retry(database, snapshots, tmp_path):
    run(database, copy(snapshots, "full", tmp_path), tmp_path)
    newer = refetched_copy(snapshots, tmp_path)
    with closing(sqlite3.connect(newer)) as db:  # stop right after the resources load, before normalized rows
        rows = {name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                for name in ("accounts", "discoveries", "raw_responses", "resources")}
    chunks = sum(-(-count // 20) for count in rows.values())
    with pytest.raises(ImportFailed):
        import_archive(newer, database, tmp_path / "work", settings=settings_for(newer), chunk_rows=20,
                       fail_after_chunks=chunks)
    # The switch is atomic: canonical resources, normalized rows and cache generations committed together, so the
    # interrupted state holds complete rows of the new versions, never mixed or missing ones.
    from riftlab.server.import_verify import normalized_consistency
    with database.read() as connection:
        assert connection.execute(select(func.count()).select_from(schema.matches)).scalar() == TOTAL
    assert canonical_details(database) == source_set(newer, "SELECT match_id, sha256 FROM resources WHERE kind='detail'")
    assert normalized_consistency(database, [f"ST1_{n:010d}" for n in range(1, TOTAL + 1)])["inconsistent_matches"] == []
    run(database, newer, tmp_path, chunk_rows=20)
    assert server_set(database, "SELECT match_id FROM archive_matches") == source_set(newer, "SELECT match_id FROM matches")
    assert_analytics_equal(database, newer)


def test_inconsistent_canonical_rows_are_detected(database, snapshots, tmp_path):
    """Verification is not weakened: normalized rows that do not derive from the canonical raw version fail."""
    source = copy(snapshots, "full", tmp_path)
    run(database, source, tmp_path)
    with database.transaction() as connection:
        connection.exec_driver_sql("UPDATE archive_participants SET kills = kills + 1 "
                                   "WHERE match_id = 'ST1_0000000004' AND participant_id = 1")
    report = import_archive(source, database, tmp_path / "work2", settings=settings_for(source))
    assert report["status"] == "discrepancies"
    assert report["stages"]["verify"]["canonical_versions"]["inconsistent_matches"] == ["ST1_0000000004"]


def test_archive_check_repairs_rows_left_by_older_imports(database, snapshots, tmp_path):
    """Imports before 0.6.0.dev3 could leave rows derived from a superseded raw version. ``archive-check --repair``
    re-derives them from the canonical raw bytes; raw responses and resources are untouched."""
    from riftlab.server.archive_import import repair_canonical
    source = copy(snapshots, "full", tmp_path)
    run(database, source, tmp_path)
    raw_before = server_set(database, "SELECT match_id, kind, sha256 FROM archive_raw_responses")
    resources_before = server_set(database, "SELECT match_id, kind, status, sha256 FROM archive_resources")
    with database.transaction() as connection:
        connection.exec_driver_sql("UPDATE archive_participants SET kills = kills + 4 WHERE match_id IN "
                                   "('ST1_0000000004', 'ST1_0000000007')")
        connection.exec_driver_sql("DELETE FROM archive_timeline_frames WHERE match_id = 'ST1_0000000007'")
    check = repair_canonical(database)
    assert check["inconsistent_matches"] == ["ST1_0000000004", "ST1_0000000007"] and not check["applied"]
    repaired = repair_canonical(database, apply=True)
    assert repaired["repaired"] == 2 and repaired["inconsistent_after"] == []
    assert repair_canonical(database)["inconsistent_matches"] == []
    assert server_set(database, "SELECT match_id, kind, sha256 FROM archive_raw_responses") == raw_before
    assert server_set(database, "SELECT match_id, kind, status, sha256 FROM archive_resources") == resources_before
    assert_canonical(database, snapshots["full"])
    assert_analytics_equal(database, snapshots["full"])
    assert run(database, source, tmp_path)["status"] == "verified"


def test_version_switch_updates_other_accounts_sharing_the_match(database, snapshots, tmp_path):
    """A friend's Duo Lab index and analytics cache generation follow a canonical version change that another
    account's import caused in matches they share."""
    from riftlab.config import Settings
    from riftlab.server.import_verify import verify_duo
    friend = copy(snapshots, "friend", tmp_path)
    friend_owner = (FRIENDS[0][1], settings_for(friend).region)
    run(database, friend, tmp_path, settings=Settings(riot_id=f"{FRIENDS[0][0]}#TEST", database=friend))
    run(database, copy(snapshots, "full", tmp_path), tmp_path)
    shared = source_set(friend, "SELECT match_id FROM discoveries") & set((m,) for m in REFETCHED)
    assert shared  # the friend played in some of the re-fetched matches
    with database.read() as connection:
        before = connection.execute(select(schema.owner_state.c.generation).where(
            schema.owner_state.c.owner_puuid == friend_owner[0])).scalar()
    run(database, refetched_copy(snapshots, tmp_path), tmp_path)
    with database.read() as connection:
        after = connection.execute(select(schema.owner_state.c.generation).where(
            schema.owner_state.c.owner_puuid == friend_owner[0])).scalar()
    assert after > before
    with closing(sqlite3.connect(friend)) as db:
        report, problems = verify_duo(database, db, friend_owner)
    assert report["server_index_consistent"] and report["server_groups_consistent"], problems


def test_archive_check_is_read_only_and_repair_is_idempotent(database, snapshots, tmp_path):
    from riftlab.server.archive_import import repair_canonical
    run(database, copy(snapshots, "full", tmp_path), tmp_path)
    with database.transaction() as connection:
        connection.exec_driver_sql("UPDATE archive_matches SET duration_seconds = duration_seconds + 9 "
                                   "WHERE match_id = 'ST1_0000000006'")

    def state():
        with database.read() as connection:
            return {name: sorted(tuple(map(str, row)) for row in connection.execute(select(table)))
                    for name, table in schema.metadata.tables.items() if name != "worker_heartbeat"}
    before = state()
    assert repair_canonical(database)["inconsistent_matches"] == ["ST1_0000000006"]
    assert state() == before  # the check changes nothing
    first = repair_canonical(database, apply=True)
    assert first["repaired"] == 1 and first["inconsistent_after"] == []
    repaired = state()
    second = repair_canonical(database, apply=True)
    assert second == {"matches_checked": first["matches_checked"], "inconsistent_matches": [], "applied": False}
    assert state() == repaired  # a second repair changes nothing
