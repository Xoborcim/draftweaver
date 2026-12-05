from contextlib import closing
from datetime import datetime, timezone
import pytest
import json
import httpx

from fastapi.testclient import TestClient

from riftlab import cli
from riftlab.analytics import Filters, analytics, match_roster
from riftlab.archive import Archive
from riftlab.coaching import connect_training, save_goals, start_block, status
from riftlab.desktop_server import create_desktop_app
from riftlab.duo_store import discover_teammates
from riftlab.models import Account
from riftlab.sync import Collector
from riftlab.team import explore, group_analysis, member_archive, members, profile, refresh_ranks, register, set_roles
from test_duo import FRIEND, HIDDEN, PARTNER, THIRD, game
from test_exports import resolve, rows
from test_phase1 import NOW, PUUID, archive, client, directory


def test_readonly_analytics_and_desktop_auth(archive, directory):
    resolve(archive)
    game(archive, 1, (PARTNER, HIDDEN), timeline=True)
    result = analytics(archive, Filters(queue=420, role="BOTTOM"))
    assert result["summary"]["games"] == 1
    assert result["first_death"]["verified_deaths"] == 1
    assert result["first_death"]["median_ms"] == 400000
    assert result["summary"]["cs_min"]["value"] > result["summary"]["lane_cs_min"]["value"]
    assert result["phases"][0]["minutes_exposed"] == 14
    assert next(row for row in result["checkpoints"] if row["minute"] == 10)["cs"]["value"] == 50
    roster = match_roster(archive, "NA1_1")
    assert any(row["riot_id"] == "First#NA1" for row in roster) and len(roster) == 9
    token = "a"*64
    with TestClient(create_desktop_app(archive.settings, token, directory/"training.sqlite3")) as client:
        assert client.get("/history").status_code == 401
        client.headers["x-riftlab-session"] = token
        response = client.get("/analytics?queue=420&role=BOTTOM")
        assert response.status_code == 200
        assert response.json()["summary"]["games"] == 1
        assert PUUID not in client.get("/history/NA1_1").text
        assert client.get("/training").json()["blocks"][0]["name"] == "Laning consistency"


def test_duo_exports_differ_and_snapshot_reuses_dates(archive, directory, capsys):
    resolve(archive)
    for n in (1, 2):
        game(archive, n, (PARTNER,), queue=420)
    game(archive, 3, (FRIEND,), queue=440)
    game(archive, 2000, (PARTNER,), queue=420)
    discover_teammates(archive)
    day = datetime.fromtimestamp(NOW, timezone.utc).strftime("%Y-%m-%d")
    base = ["--database", str(archive.settings.database), "duo"]
    assert cli.main([*base, "analyze", "--queue", "420", "--to-date", day, "--min-games", "1", "--save"]) == 0
    snapshot = json.loads(capsys.readouterr().out)["snapshot_id"]
    solo, flex = directory/"solo", directory/"flex"
    assert cli.main([*base,"export","--snapshot",snapshot,"--output-dir",str(solo)]) == 0
    assert cli.main([*base,"export","--queue","440","--min-games","1","--output-dir",str(flex)]) == 0
    solo_matches = rows(solo/"duo_match_history.csv")
    flex_matches = rows(flex/"duo_match_history.csv")
    assert {row["queue_id"] for row in solo_matches} == {"420"}
    assert {row["match_id"] for row in solo_matches} == {"NA1_1","NA1_2"}
    assert {row["queue_id"] for row in flex_matches} == {"440"}
    metadata = json.loads((solo/"duo_metadata.json").read_text())
    assert metadata["queue_filter"] == "420" and metadata["personal_cohort_size"] == 2
    assert metadata["date_filter"]["until_ms"] > NOW * 1000
    assert metadata["eligible_partner_count"] >= 1 and metadata["generated_at_utc"]


def test_team_shared_archive_and_separate_discovery(archive):
    resolve(archive)
    game(archive, 1, (PARTNER,), timeline=True)
    friend = Archive(archive.db, archive.settings.model_copy(update={"riot_id":"First#NA1"}))
    record = register(archive, friend, Account(puuid=PARTNER, gameName="First", tagLine="NA1"))
    friend_token = record["member_id"]
    class Existing:
        def ids(self, puuid, **kwargs):
            assert puuid == PARTNER
            return ["NA1_1"] if kwargs["offset"] == 0 and kwargs.get("queue") != 440 else []
        def detail(self, match_id):
            raise AssertionError("Shared detail must be reused.")
        def timeline(self, match_id):
            raise AssertionError("Shared timeline must be reused.")
    scoped = member_archive(archive, members(archive, private=True)[friend_token])
    collector = Collector(scoped, Existing())
    assert collector.recent(PARTNER) == ("NA1_1",)
    collector.discover(PARTNER, max_pages=1)
    assert archive.db.execute("SELECT count(*) FROM raw_responses").fetchone()[0] == 2
    assert scoped.scan(PARTNER, "history")["offset"] == 1 and archive.scan(PUUID, "history")["offset"] == 0
    stats = profile(archive, friend_token, mode="with")
    assert [row["role"] for row in stats["role_columns"]] == ["TOP","JUNGLE","MIDDLE","BOTTOM","UTILITY"]
    assert stats["role_columns"][-1]["games"] == 1
    assert profile(archive, friend_token, mode="without")["role_columns"][-1]["games"] == 0


def test_team_explorer_enumerates_even_when_no_configuration_supported(archive):
    resolve(archive)
    tokens = ["self"]
    for index in range(4):
        name = f"Friend{index}"
        scoped = Archive(archive.db, archive.settings.model_copy(update={"riot_id":name+"#NA1"}))
        tokens.append(register(archive, scoped, Account(puuid=str(index)*78, gameName=name, tagLine="NA1"))["member_id"])
    result = explore(archive, tokens)
    assert result["assignments_tested"] == 120
    assert result["supported_assignments"] == 0 and result["configurations"] == []


def test_supported_team_configurations_rank_evidence_and_observed_groups(archive):
    resolve(archive)
    identities = (PARTNER, FRIEND, THIRD, "E"*78)
    for number in (1,2,3):
        game(archive, number, identities, queue=440, timeline=True)
    tokens = ["self"]
    for index, puuid in enumerate(identities):
        name = f"Friend{index}"
        scoped = Archive(archive.db, archive.settings.model_copy(update={"riot_id":name+"#NA1"}))
        tokens.append(register(archive, scoped, Account(puuid=puuid, gameName=name, tagLine="NA1"))["member_id"])
    outcome = explore(archive, tokens)
    assert outcome["supported_assignments"] == 1 and len(outcome["configurations"]) == 1
    best = outcome["configurations"][0]
    assert best["components"]["role_performance"] is not None
    assert best["components"]["role_preference"] is None
    assert best["sensitivity"]["low"] <= best["score"] <= best["sensitivity"]["high"]
    # Role-profile evidence: three games per role is below the established threshold, and it is said so.
    assert all(slot["games"] == 3 and slot["established"] is False and slot["role_share"] == 1 for slot in best["assignment"])
    assert best["limited_roles"] == 5 and best["least_evidence"]["games"] == 3
    assert any(len(group["members"])==5 and group["games"]==3 for group in group_analysis(archive))
    set_roles(archive, "self", ["TOP"], [])
    assert explore(archive, tokens)["allowed_by_role_preferences"] == 24
    assert explore(archive, tokens)["supported_assignments"] == 0
    def response(request):
        assert request.url.host == "na1.api.riotgames.com" and request.url.path.endswith(PARTNER)
        return httpx.Response(200, json=[{"queueType":"RANKED_FLEX_SR","tier":"GOLD","rank":"II"},
                                         {"queueType":"unknown","tier":"GOLD","rank":"II"}])
    with client(archive, response) as riot:
        ranks = refresh_ranks(archive, tokens[1], riot)
    assert len(ranks)==1 and ranks[0]["queue_id"]==440 and ranks[0]["observed_at_ms"]


def test_block_versions_and_notes_survive_goal_edits(directory):
    path = directory/"training.sqlite3"
    with closing(connect_training(path)) as db:
        initial = db.execute("SELECT version_id FROM training_blocks").fetchone()[0]
        updated = save_goals(db, "BOTTOM", {"cs_5":30})
        assert initial != updated
        assert db.execute("SELECT version_id FROM training_blocks").fetchone()[0] == initial
        newer = start_block(db, "BOTTOM", "Laning follow-up", 6)
    blocks = status(path)["blocks"]
    assert blocks[0]["id"] == newer and blocks[0]["goals"]["cs_5"] == 30
    assert blocks[1]["goals"]["cs_5"] == 25 and blocks[1]["closed_ms"] is not None


def test_team_explorer_chooses_lineups_from_a_larger_group(archive):
    resolve(archive)
    identities = (PARTNER, FRIEND, THIRD, "E"*78)
    for number in (1, 2, 3):
        game(archive, number, identities, queue=440, timeline=True)
    tokens = ["self"]
    for index, puuid in enumerate(identities + ("F"*78,)):
        name = f"Friend{index}"
        scoped = Archive(archive.db, archive.settings.model_copy(update={"riot_id": name + "#NA1"}))
        tokens.append(register(archive, scoped, Account(puuid=puuid, gameName=name, tagLine="NA1"))["member_id"])
    outcome = explore(archive, tokens)  # six people: five lineups of five that include "self", 120 permutations each
    assert outcome["pool_size"] == 6 and outcome["lineups_tested"] == 5 and outcome["assignments_tested"] == 600
    best = outcome["configurations"][0]
    assert best["bench"] == ["Friend4#NA1"], "the member without games in this queue sits out"
    assert len(best["assignment"]) == 5
    with pytest.raises(ValueError):
        explore(archive, tokens[1:])  # without "self"
