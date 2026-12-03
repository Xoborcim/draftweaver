import csv
import gzip
import json

import httpx
import pyarrow.parquet as pq

from riftlab import cli
from riftlab.exports import FILES
from riftlab.live_validation import validate_live
from riftlab.models import Account
from riftlab.sync import Collector
from test_phase1 import KEY, PUUID, account_response, archive, client, detail, directory, timeline


OTHER = "Q" * 78


def resolve(archive):
    archive.remember_account(Account(puuid=PUUID))


def save(archive, match_id, kind, payload):
    archive.save(PUUID, match_id, kind, json.dumps(payload).encode() if payload is not None else None)


def rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def make_ranked_fixture(archive):
    resolve(archive)
    archive.enqueue(PUUID, [f"NA1_{index}" for index in range(1, 56)])
    for index in range(1, 55):
        match_id = f"NA1_{index}"
        match = detail(match_id, queue=400 if index == 1 else 440 if index == 54 else 420)
        if index == 53:
            del match["info"]["gameStartTimestamp"]
        match["metadata"]["participants"].append(OTHER)
        player = match["info"]["participants"][0]
        player.update(kills=3, deaths=2, assists=5, neutralMinionsKilled=10, longestTimeSpentLiving=700,
                      challenges={"kda": 4, "apiKey": 1234}, summoner1Casts=2, summonerId=123,
                      riotIdGameName=KEY, puuidToken=999)
        match["info"]["participants"].append(
            {"puuid": OTHER, "participantId": 2, "teamId": 200, "teamPosition": "BOTTOM",
             "championName": "Ashe", "kills": 81, "summonerName": "do-not-export"}
        )
        save(archive, match_id, "detail", match)
    save(archive, "NA1_55", "detail", {"invalid": True})
    save(archive, "NA1_52", "timeline", None)
    save(archive, "NA1_51", "timeline", {"invalid": True})
    match_id = "NA1_54"
    payload = timeline(match_id)
    payload["metadata"]["participants"].append(OTHER)
    payload["info"]["frames"][0]["events"] += [
        {"type": "ITEM_PURCHASED", "timestamp": 59100, "itemId": 1001, "participantId": 1, "secret": KEY},
        {"type": "ELITE_MONSTER_KILL", "timestamp": 59200, "monsterType": "DRAGON", "killerId": 2},
        {"type": "LEVEL_UP", "timestamp": 59300, "participantId": 1},
    ]
    for minute in (10, 15):
        payload["info"]["frames"].append({
            "timestamp": minute * 60000, "events": [],
            "participantFrames": {
                "1": {"participantId": 1, "minionsKilled": 80, "jungleMinionsKilled": 2,
                      "xp": 3900, "totalGold": 3000, "currentGold": 550, "level": 7, "position": {"x": 17, "y": 25}},
                "2": {"participantId": 2, "minionsKilled": 70, "jungleMinionsKilled": 0, "totalGold": 2800},
            },
        })
    save(archive, match_id, "timeline", payload)


def test_export_cli_all_files_and_privacy(directory, archive, monkeypatch, capsys):
    make_ranked_fixture(archive)
    directory = directory / "export"
    monkeypatch.setenv("RIOT_API_KEY", KEY)
    assert cli.main(["--database", str(archive.settings.database), "export", "--output-dir", str(directory)]) == 0
    console = capsys.readouterr()
    assert KEY not in console.out + console.err
    assert set(path.name for path in directory.iterdir()) == set(FILES)
    career, ranked, recent = [rows(directory / filename) for filename in FILES[:3]]
    assert len(career) == 54 and len(ranked) == 53 and len(recent) == 50
    assert career[0]["champion_name"] == "Jhin" and career[0]["result"] == "win"
    assert career[0]["challenge_kda"] == "4" and career[0]["stat_longestTimeSpentLiving"] == "700"
    assert career[0]["stat_summoner1Casts"] == "2"
    assert ranked[0]["ranked_queue"] == "Flex" and ranked[1]["ranked_queue"] == "Solo/Duo"
    assert ranked[-1]["match_id"] == "NA1_53" and ranked[-1]["started_at_utc"] == ""
    assert recent[-1]["match_id"] == "NA1_4"
    frames = pq.read_table(directory / FILES[3]).to_pylist()
    assert len(frames) == 5
    assert frames[1]["minute"] == 10 and frames[1]["x"] == 17 and frames[1]["is_self"]
    assert frames[1]["current_gold"] == 550
    assert frames[2]["participant_id"] == 2 and not frames[2]["is_self"] and frames[2]["xp"] is None
    events = pq.read_table(directory / FILES[4]).to_pylist()
    assert [event["type"] for event in events] == ["CHAMPION_KILL", "ITEM_PURCHASED", "ELITE_MONSTER_KILL"]
    assert events[0]["victim_id"] == 1 and events[1]["item_id"] == 1001 and events[2]["monster_type"] == "DRAGON"
    coverage = json.loads((directory / FILES[5]).read_text(encoding="utf-8"))
    assert coverage["champions"] == {"Jhin": 54} and coverage["ranked_queues"] == {"Flex": 1, "Solo/Duo": 52}
    assert coverage["invalid_records"] == {"detail": 1, "timeline": 1}
    assert coverage["missing_timelines"] == {"invalid": 1, "pending": 52, "unavailable": 1}
    assert coverage["parquet_rows"] == {"events": 3, "timeline": 5}
    report = (directory / FILES[6]).read_text(encoding="utf-8")
    assert "| Last 50 | 50 | 100.0% (n=50)" in report
    assert "| Games with an early death | 100.0% (n=1)" in report
    assert "| CS difference at 10 min | 12.00 (n=1)" in report
    assert "| XP difference at 15 min | — (n=0)" in report
    assert "| 2026 Season 3 | 54 |" in report
    for filename in FILES:
        data = (directory / filename).read_bytes()
        assert all(secret.encode() not in data for secret in (KEY, OTHER, PUUID, "do-not-export", "stat_puuidToken",
                                                              "challenge_apiKey", "stat_summonerId"))
    for schema in (pq.read_schema(directory / filename) for filename in FILES[3:5]):
        assert not {"puuid", "summonerId", "riotIdGameName"} & set(schema.names)


def test_export_empty_and_corrupt_archive(directory, archive, capsys, monkeypatch):
    args = ["--database", str(archive.settings.database), "export", "--output-dir", str(directory / "export")]
    monkeypatch.delenv("RIOT_API_KEY", raising=False)
    assert cli.main(args) == 1
    assert "not been resolved" in capsys.readouterr().err
    resolve(archive)
    assert cli.main(args) == 0
    output = directory / "export"
    assert pq.read_table(output / FILES[3]).num_rows == 0
    assert pq.read_table(output / FILES[4]).num_rows == 0
    previous = (output / FILES[5]).read_bytes()
    archive.enqueue(PUUID, ["NA1_7"])
    save(archive, "NA1_7", "detail", detail("NA1_7"))
    with archive.db:
        archive.db.execute("UPDATE raw_responses SET body_gzip=?", (gzip.compress(b"changed"),))
    assert cli.main(args) == 1
    assert "Archive validation failed" in capsys.readouterr().err
    assert (output / FILES[5]).read_bytes() == previous


def test_archive_detects_changed_normalized_values(archive):
    resolve(archive)
    archive.enqueue(PUUID, ["NA1_7"])
    save(archive, "NA1_7", "detail", detail("NA1_7"))
    save(archive, "NA1_7", "timeline", timeline("NA1_7"))
    assert archive.validate()["valid"]
    with archive.db:
        archive.db.execute("UPDATE timeline_frames SET xp=xp+1")
    assert archive.validate()["errors"] == ["Corrupt archive or normalized rows: NA1_7 timeline"]


def test_live_validation_uses_real_pipeline_with_mock_http(archive):
    history_offsets = []
    match_requests = []

    def response(request):
        path = request.url.path
        if "/by-riot-id/" in path:
            return account_response(request)
        if "/accounts/by-puuid/" in path:
            assert path.endswith(PUUID)
            return httpx.Response(200, json={"puuid": PUUID, "gameName": "134340", "tagLine": "Mog"})
        if path.endswith("/ids"):
            query = request.url.params
            if query.get("queue"):
                assert "type" not in query
                candidates = [f"NA1_{index}" for index in range(50, 0, -1) if index != 4]
                if query["queue"] == "440":
                    candidates = ["NA1_4"]
                offset = int(query["start"])
                return httpx.Response(200, json=candidates[offset:offset + int(query["count"])])
            offset = int(query["start"])
            history_offsets.append(offset)
            return httpx.Response(200, json=[f"NA1_{index}" for index in range(1 + offset, 101 + offset)])
        match_requests.append(path)
        if path.endswith("/timeline"):
            return httpx.Response(200, json=timeline(path.split("/")[-2]))
        match_id = path.split("/")[-1]
        return httpx.Response(200, json=detail(match_id, queue=440 if match_id == "NA1_4" else 420))

    with client(archive, response) as riot:
        result = validate_live(Collector(archive, riot))
    assert result["valid"] and result["account_round_trip_verified"]
    assert result["recent_ranked"]["first_unique_ids"] == result["recent_ranked"]["repeat_unique_ids"] == 50
    assert result["recent_ranked"]["queue_counts"] == {"Solo/Duo (420)": 49, "Flex (440)": 1,
                                                      "other_queue": 0, "unknown": 0}
    assert result["recent_ranked"]["unchanged_after_repeat"]
    assert result["archive_validation"]["raw_versions_checked"] == len(match_requests) == 100
    assert result["historical_discovery_resume"]["result"] == "verified"
    assert history_offsets == [0, 100]
    assert KEY not in json.dumps(result) and PUUID not in json.dumps(result)
