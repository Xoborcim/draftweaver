from contextlib import closing
import gzip
from importlib.util import find_spec
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import gettempdir
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from riftlab import cli
from riftlab.api import create_app
from riftlab.archive import Archive
from riftlab.config import Credentials, Settings
from riftlab.db import connect, migrate, sync_lock
from riftlab.models import detail_from, match_basics
from riftlab.riot import InvalidCredentials, RateLimited, RiotClient, RiotError
from riftlab.schema import DDL
from riftlab.sync import Collector

KEY = "fixture-key-not-valid"
PUUID = "P" * 78
NOW = 1_800_000_000


@pytest.fixture
def directory():
    root = Path(gettempdir()) / f"riftlab-test-{uuid4().hex}"
    root.mkdir()
    try:
        yield root
    finally:
        shutil.rmtree(root)


def initialize(path):
    if find_spec("alembic"):
        migrate(path)
    elif not path.exists():
        with closing(connect(path)) as db:
            db.executescript(DDL)


@pytest.fixture
def archive(directory):
    path = directory / "archive.sqlite3"
    initialize(path)
    with closing(connect(path)) as db:
        yield Archive(db, Settings(database=path))


class Clock:
    def __init__(self):
        self.now = NOW

    def read(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def client(archive, handler, clock=None, **kwargs):
    clock = clock or Clock()
    return RiotClient(archive.db, "americas", Credentials(key=KEY), transport=httpx.MockTransport(handler),
                      clock=clock.read, sleep=clock.sleep, **kwargs)


def detail(match_id, queue=420, **overrides):
    game = int(match_id.split("_")[1])
    info = {"queueId": queue, "mapId": 11, "gameVersion": "16.24.10", "gameDuration": 1420,
            "gameStartTimestamp": NOW*1000 + game*60000,
            "participants": [{"participantId": 1, "puuid": PUUID, "teamId": 100,
                              "championName": "Jhin", "teamPosition": "BOTTOM", "win": True, "totalMinionsKilled": 180}]}
    return {"metadata": {"matchId": match_id, "participants": [PUUID]}, "info": info | overrides}


def timeline(match_id):
    return {"metadata": {"matchId": match_id, "participants": [PUUID]}, "info": {"frames": [
        {"timestamp": 60019, "participantFrames": {"1": {"participantId": 1, "xp": 260, "totalGold": 703}},
         "events": [{"type": "CHAMPION_KILL", "timestamp": 59001, "victimId": 1, "killerId": 2,
                     "position": {"x": 800, "y": 400}}]},
    ]}}


def account_response(request):
    assert request.url.host == "americas.api.riotgames.com"
    assert request.headers["X-Riot-Token"] == KEY
    assert "api_key" not in request.url.params
    assert request.url.path.endswith("/134340/Mog")
    return httpx.Response(200, json={"puuid": PUUID, "gameName": "134340", "tagLine": "Mog"})


def test_backfill_prioritizes_ranked_and_probes_older_with_exact_raw_archive(archive):
    requests = []
    old = (NOW*1000+4*60000)//1000+1
    raw = json.dumps(detail("NA1_9"), indent=1).encode()

    def response(request):
        path = request.url.path
        if "/riot/account" in path:
            return account_response(request)
        if path.endswith("/ids"):
            query = request.url.params
            assert "startTime" not in query and "type" not in query
            start = int(query["start"])
            scope = query.get("queue") or query.get("endTime") or "history"
            requests.append((scope, start))
            if scope in ("420", "440"):
                assert int(query["count"]) <= 50
                return httpx.Response(200, json=[{"420": "NA1_9", "440": "NA1_8"}[scope]] if not start else [])
            assert query["count"] == "100"
            pages = {0: ["NA1_9", "NA1_8"], 2: ["NA1_8", "NA1_4"]} if scope == "history" else (
                {0: ["NA1_4", "NA1_2"]} if scope == str(old) else {})
            return httpx.Response(200, json=pages.get(start, []))
        requests.append(path)
        if path.endswith("/timeline"):
            match_id = path.split("/")[-2]
            return httpx.Response(404) if match_id == "NA1_4" else httpx.Response(200, json=timeline(match_id))
        match_id = path.split("/")[-1]
        return httpx.Response(200, content=raw) if match_id == "NA1_9" else httpx.Response(
            200, json=detail(match_id, 450 if match_id == "NA1_4" else 440))

    with client(archive, response) as riot:
        sync = Collector(archive, riot)
        sync.backfill(sync.puuid())
        coverage = archive.coverage()
        before = requests.count("/lol/match/v5/matches/NA1_4")
        sync.backfill(PUUID)
        assert requests.count("/lol/match/v5/matches/NA1_4") == before
    assert requests.index("/lol/match/v5/matches/NA1_8/timeline") < requests.index(("history", 0))
    assert ("history", 4) in requests
    assert coverage["discovered"] == 4 and coverage["queues"] == {"420": 1, "440": 2, "450": 1}
    assert coverage["resources"]["timeline"] == {"pending": 0, "stored": 3, "unavailable": 1, "invalid": 0}
    assert coverage["oldest_match"] < coverage["newest_match"]
    assert gzip.decompress(archive.db.execute("SELECT body_gzip FROM raw_responses WHERE match_id='NA1_9' AND kind='detail'").fetchone()[0]) == raw
    assert archive.db.execute("SELECT timestamp_ms FROM timeline_deaths LIMIT 1").fetchone()[0] == 59001
    assert archive.validate() == {"valid": True, "raw_versions_checked": 7, "errors": []}


def test_cursor_resumes_and_does_not_mark_repeated_page_complete(archive):
    pages = []

    def response(request):
        if "/riot/account" in request.url.path:
            return account_response(request)
        pages.append(int(request.url.params["start"]))
        return httpx.Response(200, json=["NA1_1", "NA1_2"])

    with client(archive, response) as riot:
        sync = Collector(archive, riot)
        puuid = sync.puuid()
        assert sync.discover(puuid, max_pages=1) == "running"
    with client(archive, response) as riot, pytest.raises(RiotError, match="repeated"):
        Collector(archive, riot).discover(PUUID)
    assert pages == [0, 2]
    assert archive.coverage()["scans"][0]["state"] == "stalled"
    assert archive.coverage()["discovered"] == 2


def test_resume_keeps_completed_detail_and_retries_only_timeline(archive):
    fail = True
    paths = []

    def response(request):
        path = request.url.path
        paths.append(path)
        if "/riot/account" in path:
            return account_response(request)
        if path.endswith("/ids"):
            return httpx.Response(200, json=["NA1_7"] if request.url.params["start"] == "0" else [])
        if path.endswith("/timeline"):
            return httpx.Response(503) if fail else httpx.Response(200, json=timeline("NA1_7"))
        return httpx.Response(200, json=detail("NA1_7"))

    with client(archive, response, attempts=1) as riot:
        sync = Collector(archive, riot)
        with pytest.raises(RiotError, match="503"):
            sync.recent(sync.puuid())
    fail = False
    with client(archive, response) as riot:
        Collector(archive, riot).recent(PUUID)
    assert paths.count("/lol/match/v5/matches/NA1_7") == 1
    assert archive.coverage()["resources"]["timeline"]["stored"] == 1


def test_recent_downloads_details_and_timelines_for_exactly_50_ranked_ids(archive):
    requested = []
    ids = [f"NA1_{number}" for number in range(100, 50, -1)]

    def response(request):
        path = request.url.path
        if "/riot/account" in path:
            return account_response(request)
        if path.endswith("/ids"):
            assert dict(request.url.params) == {"start": "0", "count": "50", "queue": "420"}
            return httpx.Response(200, json=ids)
        suffix = path.split("/matches/")[1]
        requested.append(suffix)
        match_id = suffix.split("/")[0]
        return httpx.Response(200, json=timeline(match_id) if suffix.endswith("timeline") else detail(match_id))

    with client(archive, response) as riot:
        sync = Collector(archive, riot)
        assert sync.recent(sync.puuid(), queue="solo") == tuple(ids)
    assert requested == ids + [match + "/timeline" for match in ids]
    assert archive.coverage()["resources"]["timeline"]["stored"] == 50


def test_invalid_response_retained_and_archive_corruption_reported(archive):
    with client(archive, account_response) as riot:
        Collector(archive, riot).resolve()
    archive.enqueue(PUUID, ["NA1_1"])
    archive.save(PUUID, "NA1_1", "detail", b'{"bad":2}')
    assert archive.coverage()["resources"]["detail"]["invalid"] == 1
    assert archive.db.execute("SELECT count(*) FROM matches").fetchone()[0] == 0
    archive.save(PUUID, "NA1_1", "detail", json.dumps(detail("NA1_1")).encode())
    assert archive.validate()["raw_versions_checked"] == 2
    with archive.db:
        archive.db.execute("UPDATE raw_responses SET body_gzip=?", (b"corrupt",))
    assert not archive.validate()["valid"]


def test_archive_write_is_atomic(archive):
    with client(archive, account_response) as riot:
        Collector(archive, riot).resolve()
    archive.enqueue(PUUID, ["NA1_1"])
    with archive.db:
        archive.db.execute("CREATE TRIGGER fail_participant BEFORE INSERT ON participants BEGIN SELECT RAISE(ABORT,'forced'); END")
    with pytest.raises(sqlite3.IntegrityError):
        archive.save(PUUID, "NA1_1", "detail", json.dumps(detail("NA1_1")).encode())
    assert archive.db.execute("SELECT count(*) FROM raw_responses").fetchone()[0] == 0
    assert archive.db.execute("SELECT count(*) FROM matches").fetchone()[0] == 0
    assert archive.coverage()["resources"]["detail"]["pending"] == 1


def test_retry_after_survives_new_client_and_credential_failures_are_safe(archive):
    clock = Clock()
    actual = []

    def first(request):
        actual.append(clock.read())
        return httpx.Response(429, headers={"Retry-After": "8", "X-Rate-Limit-Type": "service"})

    with client(archive, first, clock, attempts=1) as riot, pytest.raises(RateLimited):
        riot.account(archive.settings.riot_id)

    def expired(request):
        actual.append(clock.read())
        return httpx.Response(403, text=KEY)

    with client(archive, expired, clock) as riot, pytest.raises(InvalidCredentials) as error:
        riot.account(archive.settings.riot_id)
    assert actual == [NOW, NOW+8]
    assert KEY not in str(error.value)


def test_advertised_method_limit_and_redirect_refusal(archive):
    clock, timestamps = Clock(), []

    def response(request):
        timestamps.append(clock.read())
        return httpx.Response(200, headers={"X-Method-Rate-Limit": "1:5"}, json=[])

    with client(archive, response, clock) as riot:
        riot.ids(PUUID)
        riot.ids(PUUID)
    assert timestamps[1] >= timestamps[0]+5
    with client(archive, lambda _: httpx.Response(302, headers={"Location":"https://elsewhere.invalid"}), clock) as riot:
        with pytest.raises(RiotError, match="302"):
            riot.timeline("NA1_1")


def test_legacy_duration_and_missing_values_are_explicit():
    raw = json.dumps(detail("NA1_1", gameVersion="11.19.1", gameDuration=1601000, gameStartTimestamp=0, gameCreation=1600000000000)).encode()
    assert match_basics(detail_from(raw, "NA1_1").info) == ("11.19", 1600000000000, "creation", 1601, "legacy_milliseconds", None)
    assert match_basics(detail_from(raw, "NA1_1").info)[-1] is None


def test_sqlite_lock_blocks_overlapping_collectors(directory):
    path = directory / "archive.sqlite3"
    with sync_lock(path):
        with pytest.raises(RuntimeError, match="Another"):
            with sync_lock(path):
                assert False
    with sync_lock(path):
        pass


def test_cli_and_local_api(directory, monkeypatch, capsys):
    path = directory / "archive.sqlite3"
    monkeypatch.setenv("RIOT_API_KEY", KEY)
    monkeypatch.setattr(cli, "migrate", initialize)

    def response(request):
        return account_response(request) if "/riot/account" in request.url.path else httpx.Response(200, json=[])

    monkeypatch.setattr(cli, "RiotClient", lambda db, region, secret: RiotClient(db, region, secret, transport=httpx.MockTransport(response)))
    for command in ("resolve", "discover", "recent", "backfill"):
        assert cli.main(["--database", str(path), command]) == 0
        assert KEY not in capsys.readouterr().out
    monkeypatch.delenv("RIOT_API_KEY")
    for command in ("status", "validate"):
        assert cli.main(["--database", str(path), command]) == 0
    with TestClient(create_app(Settings(database=path))) as api:
        assert api.get("/health").json() == {"status":"ok"}
        assert api.get("/coverage").json()["resolved"] is True
        assert "puuid" not in api.get("/coverage").text


def test_alembic_upgrade_and_second_run(directory):
    pytest.importorskip("alembic")
    path = directory / "archive.sqlite3"
    migrate(path)
    migrate(path)
    with closing(connect(path, read_only=True)) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0003_team"
