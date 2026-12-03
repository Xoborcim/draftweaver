import json

import httpx
import pyarrow.parquet as pq
import pytest

from riftlab import cli
from riftlab.sync import Collector
from test_exports import resolve, rows, save
from test_phase1 import PUUID, archive, client, detail, directory


@pytest.mark.parametrize(("queue", "expected"), [
    ("solo", [74, 71]), ("440", [75, 72]),
    ("ranked", [75, 74, 72, 71]), ("all", [75, 74, 73, 72, 71]),
])
def test_recent_modes_use_exact_queues_and_continue_past_mismatches(archive, queue, expected):
    queue_ids = {"420": [74, 73, 71], "440": [75, 72], None: [75, 74, 73, 72, 71]}
    actual = {75: 440, 74: 420, 73: 710, 72: 440, 71: 420}
    timeline_ids = []
    queries = set()

    def response(request):
        path = request.url.path
        if path.endswith("/ids"):
            assert "type" not in request.url.params
            requested = request.url.params.get("queue")
            queries.add(requested)
            offset = int(request.url.params["start"])
            return httpx.Response(200, json=[f"NA1_{n}" for n in queue_ids[requested][offset:offset + 2]])
        index = int(path.split("NA1_")[1].split("/")[0])
        if path.endswith("/timeline"):
            timeline_ids.append(index)
            return httpx.Response(404)
        return httpx.Response(200, json=detail(f"NA1_{index}", actual[index]))

    resolve(archive)
    with client(archive, response) as riot:
        result = Collector(archive, riot).recent(PUUID, queue=queue)
    assert result == tuple(f"NA1_{n}" for n in expected)
    assert timeline_ids == expected
    assert queries == {"solo": {"420"}, "440": {"440"}, "ranked": {"420", "440"}, "all": {None}}[queue]


def test_combined_fills_fifty_across_queues_with_only_selected_timelines(archive):
    timeline_ids = []
    newest = list(range(70, 20, -1))

    def response(request):
        path = request.url.path
        if path.endswith("/ids"):
            query = request.url.params
            offset = int(query["start"])
            parity = int(query["queue"] == "440")
            ids = [f"NA1_{number}" for number in range(70, 0, -1) if number % 2 == parity]
            return httpx.Response(200, json=ids[offset:offset + int(query["count"])])
        number = int(path.split("NA1_")[1].split("/")[0])
        if path.endswith("/timeline"):
            timeline_ids.append(number)
            return httpx.Response(404)
        return httpx.Response(200, json=detail(f"NA1_{number}", 440 if number % 2 else 420))

    resolve(archive)
    with client(archive, response) as riot:
        result = Collector(archive, riot).recent(PUUID)
    assert result == tuple(f"NA1_{number}" for number in newest)
    assert timeline_ids == newest
    assert archive.coverage()["resources"]["detail"]["stored"] == 70


def test_derived_csv_and_optional_parquet_equivalents(archive, directory, capsys):
    resolve(archive)
    archive.enqueue(PUUID, ["NA1_1", "NA1_2", "NA1_3"])
    game = detail("NA1_1", gameDuration=1501)
    roster = game["info"]["participants"]
    roster[0].update(kills=1, deaths=1, assists=1)
    for index in range(2, 11):
        puuid = f"local-only-{index}"
        game["metadata"]["participants"].append(puuid)
        roster.append({"puuid": puuid, "participantId": index, "teamId": 100 if index <= 5 else 200,
                       "championName": "Ashe", "teamPosition": "BOTTOM" if index == 6 else "TOP"})
    save(archive, "NA1_1", "detail", game)
    frames = []
    for ms in (0, 300000, 600000, 840000, 900000, 1200000, 1500000, 1501000):
        frames.append({"timestamp": ms, "participantFrames": {
            str(index): {"participantId": index, "xp": ms // 100 + index, "level": 5,
                         "totalGold": 500 + ms // 1000 + 10 * index,
                         "minionsKilled": ms // 10000 + index, "jungleMinionsKilled": 0}
            for index in range(1, 11)
        }, "events": []})
    frames[2]["events"].append({"type": "CHAMPION_KILL", "timestamp": 596789, "killerId": 6, "victimId": 1,
                                "assistingParticipantIds": [7, 9], "position": {"x": 300, "y": 500}})
    frames[3]["events"].append({"type": "CHAMPION_KILL", "timestamp": 840000, "killerId": 1, "victimId": 6,
                                "assistingParticipantIds": []})
    frames[6]["events"].append({"type": "CHAMPION_KILL", "timestamp": 1498000, "killerId": 2, "victimId": 6,
                                "assistingParticipantIds": [1]})
    save(archive, "NA1_1", "timeline", {"metadata": game["metadata"], "info": {"frames": frames}})
    ambiguous = detail("NA1_2", gameDuration=610, participants=[
        {**roster[0]}, {**roster[5]}, {**roster[6], "teamPosition": "BOTTOM"},
    ])
    ambiguous["metadata"]["participants"] = [player["puuid"] for player in ambiguous["info"]["participants"]]
    save(archive, "NA1_2", "detail", ambiguous)
    save(archive, "NA1_2", "timeline", {"metadata": ambiguous["metadata"], "info": {"frames": [frames[2]]}})
    save(archive, "NA1_3", "detail", detail("NA1_3", gameDuration=301))
    output = directory / "compat"
    assert cli.main(["--database", str(archive.settings.database), "export", "--output-dir", str(output),
                     "--timeline-csv"]) == 0, capsys.readouterr()
    for stem in ("ranked_timeline", "ranked_events"):
        table = pq.read_table(output / f"{stem}.parquet")
        csv_rows = rows(output / f"{stem}.csv")
        assert table.column_names == list(csv_rows[0])
        assert table.num_rows == len(csv_rows)
    deaths = [row for row in rows(output / "ranked_deaths.csv") if row["match_id"] == "NA1_1"]
    assert len(deaths) == 1
    death = deaths[0]
    assert (death["champion_name"], death["role"], death["queue_id"], death["killer_champion"],
            death["timestamp_ms"], death["x"], death["y"], death["game_phase"]) == (
                "Jhin", "BOTTOM", "420", "Ashe", "596789", "300", "500", "early")
    assert json.loads(death["assisting_participant_ids"]) == [7, 9]
    checkpoints = rows(output / "ranked_checkpoints.csv")
    normal = [row for row in checkpoints if row["match_id"] == "NA1_1"]
    assert [int(row["checkpoint_minute"]) for row in normal] == [5, 10, 15, 20, 25]
    assert normal[0]["cs_difference"] == "-5" and normal[0]["team_gold_difference"] == "-250"
    ambiguous = [row for row in checkpoints if row["match_id"] == "NA1_2"]
    assert [row["checkpoint_minute"] for row in ambiguous] == ["5", "10"]
    assert ambiguous[1]["cs"] and ambiguous[1]["cs_difference"] == ambiguous[1]["team_gold_difference"] == ""
    missing = next(row for row in checkpoints if row["match_id"] == "NA1_3")
    assert missing["cs"] == missing["snapshot_timestamp_ms"] == ""
    phases = {row["game_phase"]: row for row in rows(output / "ranked_phase_metrics.csv") if row["match_id"] == "NA1_1"}
    assert phases["early"]["cs"] == "84" and phases["early"]["gold"] == "840"
    assert phases["early"]["deaths"] == phases["mid"]["kills"] == phases["mid"]["assists"] == "1"
    assert phases["late"]["kills"] == "0"
    assert all("local-only" not in path.read_text(encoding="utf-8") for path in output.glob("*.csv"))
