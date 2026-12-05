from contextlib import closing
from pathlib import Path

import pytest

from riftlab import cli
from riftlab.archive import Archive
from riftlab.config import Settings
from riftlab.db import connect, migrate, sync_lock
from riftlab.duo import DuoFilters, analyze
from riftlab.duo_export import FILES
from riftlab.duo_statistics import beta_quantile, control_matches, matched_values, shared_results
from riftlab.duo_store import change_preferences, discover_teammates, owner_key, visible_partners
from test_exports import resolve, rows, save
from test_phase1 import KEY, PUUID, archive, detail, directory


PARTNER, FRIEND, THIRD, HIDDEN = ("A" * 78, "B" * 78, "C" * 78, "D" * 78)


def game(archive, number, allies=(), foes=(), *, queue=420, won=True, role="BOTTOM", timeline=False,
         alias="First", deaths=1, champion="Jhin"):
    match_id = f"NA1_{number}"
    archive.enqueue(PUUID, [match_id])
    payload = detail(match_id, queue=queue, gameDuration=1600)
    participants = payload["info"]["participants"]
    participants[0].update(teamPosition=role, championName=champion, win=won, kills=2, deaths=deaths,
                           assists=1, neutralMinionsKilled=8, totalDamageDealtToChampions=12500, goldEarned=11000,
                           totalTimeSpentDead=25)
    for idx in range(2, 11):
        choices, offset = (allies, 2) if idx <= 5 else (foes, 6)
        puuid = choices[idx-offset] if idx-offset < len(choices) else f"{number:06}{idx:02}" + "r" * 70
        roles = ("BOTTOM", "UTILITY", "JUNGLE", "MIDDLE", "TOP")
        participants.append({
            "puuid": puuid, "participantId": idx, "teamId": 100 if idx <= 5 else 200,
            "teamPosition": roles[(idx - 1) % 5], "championName": "Lulu" if puuid == PARTNER else "Ashe",
            "kills": 2 if idx == 2 else 0, "riotIdGameName": alias if puuid == PARTNER else "Fixture",
            "riotIdTagline": "NA1", "isHidden": puuid == HIDDEN, "win": won if idx <= 5 else not won,
            "deaths": 2 if idx <= 5 else 4, "goldEarned": 9000 + 100 * idx, "totalDamageDealtToChampions": 8000 + 500 * idx,
        })
    payload["metadata"]["participants"] = [player["puuid"] for player in participants]
    if not archive.db.execute("SELECT 1 FROM matches WHERE match_id=?", (match_id,)).fetchone():
        save(archive, match_id, "detail", payload)
    if timeline:
        frames = []
        for minute in (0, 5, 10, 15, 20, 25, 27):
            frames.append({
                "timestamp": minute * 60000, "events": [],
                "participantFrames": {str(idx): {
                    "participantId": idx, "minionsKilled": minute * 5, "jungleMinionsKilled": 0,
                    "xp": minute * 250 + idx, "totalGold": minute * 330 + (300 if idx <= 5 else 0),
                } for idx in range(1, 11)},
            })
        frames[1]["events"] = [
            {"type": "CHAMPION_KILL", "timestamp": 200000, "killerId": 1, "victimId": 8,
             "assistingParticipantIds": [2]},
            {"type": "CHAMPION_KILL", "timestamp": 240000, "killerId": 2, "victimId": 7,
             "assistingParticipantIds": [1]},
            {"type": "CHAMPION_KILL", "timestamp": 290000, "killerId": 2, "victimId": 7,
             "assistingParticipantIds": []},
        ]
        frames[2]["events"] = [
            {"type": "CHAMPION_KILL", "timestamp": 400000, "killerId": 6, "victimId": 1,
             "assistingParticipantIds": []},
            {"type": "CHAMPION_KILL", "timestamp": 480000, "killerId": 1, "victimId": 9,
             "assistingParticipantIds": []},
        ]
        save(archive, match_id, "timeline", {"metadata": payload["metadata"], "info": {"frames": frames}})
    return match_id


def token(archive, puuid):
    row = archive.db.execute("SELECT partner_id FROM teammate_accounts WHERE teammate_puuid=?", (puuid,)).fetchone()
    return row[0] if row else None


def test_stable_accounts_alias_history_and_teammate_only(archive):
    resolve(archive)
    game(archive, 1, (PARTNER, HIDDEN), (FRIEND,))
    game(archive, 2, (PARTNER,), alias="Renamed")
    game(archive, 2, (PARTNER,), alias="Renamed")
    first = discover_teammates(archive)
    assert first == discover_teammates(archive)
    assert first["recurring_teammates"] == 1
    person = token(archive, PARTNER)
    assert visible_partners(archive.db, owner_key(archive))[person]["riot_id"] == "Renamed#NA1"
    assert token(archive, FRIEND) is None and token(archive, HIDDEN) is None
    assert [row[0] for row in archive.db.execute(
        "SELECT riot_id FROM teammate_aliases WHERE partner_id=? ORDER BY first_seen_ms", (person,),
    )] == ["First#NA1", "Renamed#NA1"]
    assert archive.db.execute("SELECT count(*) FROM teammate_appearances WHERE partner_id=?", (person,)).fetchone()[0] == 2


def test_beta_small_sample_and_neutral_prior():
    assert beta_quantile(0.025, 1, 1) == pytest.approx(0.025)
    assert beta_quantile(0.975, 2, 2) == pytest.approx(1 - beta_quantile(0.025, 2, 2))
    result = shared_results([{"won": 1, "match_id": "x"}], {}, 10)
    assert result["raw_win_rate"] == 1 and result["adjusted_win_rate"] == pytest.approx(6/11)
    assert result["credible_low"] < 0.5 < result["credible_high"]
    assert result["personal_baseline"] is None and result["prior_source"] == "neutral"


def test_metric_falls_back_to_comparable_role_when_precise_controls_are_missing():
    player = {"match_id": "own", "role": "BOTTOM", "queue_id": 420, "champion_name": "Jhin",
              "patch": "16.23", "started_ms": 1800000000000, "cs": 8}
    controls = [{**player, "match_id": str(index), "cs": None if index < 3 else 6,
                 "champion_name": "Jhin" if index < 3 else "Ashe"} for index in range(6)]
    pairs, baseline, tiers = matched_values([player], control_matches([player], controls), lambda game: game["cs"])
    assert pairs == [(8, 6)] and len(baseline) == 3 and tiers == {"role_120d": 1}


def test_duo_migration_preserves_phase_one_payloads_and_history_checkpoint(directory):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL
    from riftlab import db as database_module

    path = directory / "phase1.sqlite3"
    engine = create_engine(URL.create("sqlite", database=str(path)))
    config = Config()
    config.set_main_option("script_location", str(Path(database_module.__file__).with_name("migrations")))
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "0001_history")
    finally:
        engine.dispose()
    with closing(connect(path)) as db:
        old = Archive(db, Settings(database=path))
        resolve(old)
        game(old, 1, (PARTNER,), timeline=True)
        old.scan(PUUID, "history")
        old.checkpoint(PUUID, "history", 0, ["NA1_1"])
        saved = old.coverage(), list(map(tuple, db.execute("SELECT * FROM raw_responses")))
    migrate(path)
    migrate(path)
    with closing(connect(path)) as db:
        updated = Archive(db, Settings(database=path))
        assert saved == (updated.coverage(), list(map(tuple, db.execute("SELECT * FROM raw_responses"))))
        assert updated.validate()["valid"]
        assert discover_teammates(updated)["teammates"] == 4


def test_queue_role_baseline_isolation_and_missing_timeline(archive):
    resolve(archive)
    for index in (1, 2, 3):
        game(archive, index, (PARTNER,), timeline=index != 3)
    for index in (4, 5, 6):
        game(archive, index, won=False, deaths=4)
    game(archive, 7, role="JUNGLE")
    game(archive, 8, queue=440, allies=(PARTNER,))
    game(archive, 9, queue=440, won=True)
    game(archive, 10, foes=(PARTNER,))
    discover_teammates(archive)
    # A match archived after the last Duo indexing pass may not become a control.
    game(archive, 11, (PARTNER,), won=False)
    data = analyze(archive, DuoFilters(min_games=1))
    partners = [row for row in data["partners"] if row["partner_id"] == token(archive, PARTNER)]
    solo, flex = partners
    assert [row["queue_id"] for row in partners] == [420, 440]
    assert solo["results"]["baseline_n"] == 3 and solo["results"]["personal_baseline"] == 0
    assert solo["impact"]["deaths_per_game"]["difference"] == -3
    assert solo["impact"]["early_deaths"]["shared_observed_n"] == 2
    assert solo["impact"]["early_deaths"]["difference"] is None
    assert solo["coordination"]["reciprocal_assists"] == {"mean": 2, "n": 2}
    assert solo["coordination"]["combined_bot_gold_at_15m"]["n"] == 2
    assert solo["role_pairs"][0]["bot_lane_games"] == 3
    assert solo["rating"]["coverage"] < 1
    assert flex["results"]["personal_baseline"] is None and flex["rating"]["observed_compatibility_index"] is None
    assert not analyze(archive, DuoFilters(min_games=2, role_pair=("JUNGLE", "UTILITY")))["partners"]


def test_overlapping_flex_groups_are_observations_and_hide_preferences(archive):
    resolve(archive)
    for index in (1, 2):
        game(archive, index, (PARTNER, FRIEND, THIRD), queue=440)
    game(archive, 3, (PARTNER, FRIEND), queue=440)
    discover_teammates(archive)
    first, second, third = [token(archive, value) for value in (PARTNER, FRIEND, THIRD)]
    groups = {frozenset(group["member_ids"]): group["games"]
              for group in analyze(archive)["recurring_flex_groups"]}
    assert groups[frozenset((first, second))] == 3
    assert groups[frozenset((first, second, third))] == 2
    change_preferences(archive, first, {"hidden": True})
    groups = analyze(archive)["recurring_flex_groups"]
    assert groups and all(first not in row["member_ids"] for row in groups)


def test_duo_cli_exports_privatized_and_snapshots(archive, directory, capsys, monkeypatch):
    resolve(archive)
    game(archive, 1, (PARTNER, FRIEND, HIDDEN), alias="=Visible")
    game(archive, 2, (PARTNER, FRIEND), alias="=Visible", role="MIDDLE")
    base = ["--database", str(archive.settings.database), "duo"]
    monkeypatch.delenv("RIOT_API_KEY", raising=False)
    with sync_lock(archive.settings.database):
        assert cli.main([*base, "discover"]) == 1
        assert "Another RiftLab synchronization" in capsys.readouterr().err
    assert cli.main([*base, "discover"]) == 0
    person, hidden = token(archive, PARTNER), token(archive, FRIEND)
    assert cli.main([*base, "preference", person, "--confirmed", "--favorite", "--enjoyment", "5",
                     "--notes", "private note"]) == 0
    assert cli.main([*base, "preference", hidden, "--excluded"]) == 0
    assert cli.main([*base, "analyze", "--min-games", "2", "--save"]) == 0
    assert archive.db.execute("SELECT count(*) FROM duo_rating_snapshots").fetchone()[0] == 1
    assert archive.db.execute("SELECT count(*) FROM duo_metrics").fetchone()[0] == 6
    assert cli.main([*base, "compare", "--min-games", "1", "--partner", person]) == 0
    assert cli.main([*base, "rank", "--min-games", "1", "--confirmed-only"]) == 0
    audit = capsys.readouterr()
    assert "private note" not in audit.out and "=Visible#NA1" in audit.out
    path = directory / "duo"
    args = [*base, "export", "--min-games", "2", "--output-dir", str(path)]
    assert cli.main(args) == 0
    assert set(FILES) == {file.name for file in path.iterdir()}
    for file in path.iterdir():
        content = file.read_text(encoding="utf-8")
        assert all(value not in content for value in (PARTNER, FRIEND, HIDDEN, PUUID, KEY, hidden, "private note"))
    rankings = rows(path / "duo_rankings.csv")
    assert rankings[0]["riot_id"] == "'=Visible#NA1"
    pairings = rows(path / "duo_champion_pairs.csv")
    assert {row["pairing_type"] for row in pairings if row["riot_id"] == "'=Visible#NA1"} == {"adc_support", "other"}
    assert cli.main([*args, "--anonymize"]) == 0
    rankings = rows(path / "duo_rankings.csv")
    assert rankings[0]["partner"] == person and "riot_id" not in rankings[0]
    assert all("=Visible" not in file.read_text(encoding="utf-8") for file in path.iterdir())
    assert all(hidden not in file.read_text(encoding="utf-8") for file in path.iterdir())


def test_resource_shares_are_exact_and_unknown_when_any_teammate_is_missing():
    from riftlab.duo_observations import team_shares
    players = [{"participantId": i, "teamId": 100, "goldEarned": g, "totalDamageDealtToChampions": d}
               for i, g, d in ((1, 12000, 20000), (2, 8000, 5000), (3, 10000, 10000), (4, 10000, 10000), (5, 10000, 5000))]
    players += [{"participantId": 6, "teamId": 200, "goldEarned": 99999, "totalDamageDealtToChampions": 99999}]
    detail = {"info": {"participants": players}}
    assert team_shares(detail, 100, 1) == {"gold_share": 0.24, "damage_share": 0.4}
    assert team_shares(detail, 100, 2, "partner_") == {"partner_gold_share": 0.16, "partner_damage_share": 0.1}
    players[3]["goldEarned"] = None   # one teammate unknown: the share is unknown, not computed from four players
    assert team_shares(detail, 100, 1)["gold_share"] is None and team_shares(detail, 100, 1)["damage_share"] == 0.4


def test_resource_shares_are_reported_with_and_without_the_partner(archive):
    resolve(archive)
    for index in (1, 2, 3):
        game(archive, index, (PARTNER,))
    for index in (4, 5, 6):
        game(archive, index)
    discover_teammates(archive)
    solo = next(r for r in analyze(archive, DuoFilters(min_games=1))["partners"] if r["partner_id"] == token(archive, PARTNER))
    assert {"gold_share", "damage_share"} <= set(solo["impact"])
    assert "gold_share" not in str(solo["rating"])   # resource allocation is reported, never scored
    # "Together" is averaged per game over the same games for both players, never a sum of two separate averages.
    coord = solo["coordination"]
    assert coord["pair_gold_share"]["n"] == coord["partner_gold_share"]["n"] == 3
    assert 0 < coord["pair_gold_share"]["mean"] <= 1
