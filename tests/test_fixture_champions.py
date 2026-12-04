"""Synthetic fixtures must use Riot's real champion IDs: the client draws art by championId, not by name."""

import random

from riftlab.server import fixtures


def test_fixture_champion_ids_match_names():
    # Spot-check against Riot's published IDs; the bug showed Varus (110) art for Nami.
    assert fixtures.CHAMPION_IDS["Nami"] == 267
    assert fixtures.CHAMPION_IDS["Jhin"] == 202
    assert len(set(fixtures.CHAMPION_IDS.values())) == len(fixtures.CHAMPION_IDS)
    detail = fixtures._detail("ST1_1", 1, random.Random(7), "UTILITY", 420)
    for player in detail["info"]["participants"]:
        assert player["championId"] == fixtures.CHAMPION_IDS[player["championName"]]
