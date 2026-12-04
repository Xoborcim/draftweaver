"""Opponent/context-adjusted laning (v1.0 H): used only when it beats the role average on held-out games."""

import random

from riftlab import opponent_adjust as oa

LANES = ("TOP", "MIDDLE", "BOTTOM", "UTILITY")
CHAMPS = [f"C{i}" for i in range(30)]


def world(n, *, jungle_effect=350.0, matchup_effect=True, seed=4):
    rng = random.Random(seed)
    strength = {c: rng.gauss(0, 250) if matchup_effect else 0.0 for c in CHAMPS}
    matches = []
    for i in range(n):
        rows = []
        for role in LANES:
            a, b = rng.sample(CHAMPS, 2)
            jf, ja = rng.choice((0, 0, 0, 1, 1, 2)), rng.choice((0, 0, 0, 1, 1, 2))
            gd = strength[a] - strength[b] + jungle_effect * (jf - ja) + rng.gauss(0, 500)
            rows.append({"participant_id": len(rows) + 1, "team_id": 100, "role": role, "champion": a,
                         "gold_diff_10": gd, "cs_diff_10": gd / 40, "jungle_for_10": jf, "jungle_against_10": ja})
            rows.append({"participant_id": len(rows) + 1, "team_id": 200, "role": role, "champion": b,
                         "gold_diff_10": -gd, "cs_diff_10": -gd / 40, "jungle_for_10": ja, "jungle_against_10": jf})
        matches.append((1_700_000_000_000 + i * 3_600_000, rows))
    return matches


def test_real_context_effects_are_learned_and_pass_the_held_out_test():
    model = oa.fit(world(300))
    gold = model["targets"]["gold_diff_10"]
    assert gold["usable"] and gold["gain"] >= oa.MIN_GAIN and gold["test_rows"] >= oa.MIN_TEST
    assert 250 < gold["coefficients"]["jungle_for"] < 450 and -450 < gold["coefficients"]["jungle_against"] < -250
    assert gold["coefficients"]["matchup"] > 0.3


def test_noise_is_not_used():
    model = oa.fit(world(300, jungle_effect=0.0, matchup_effect=False))
    assert not model["targets"]["gold_diff_10"]["usable"]
    assert "R² gain" in model["targets"]["gold_diff_10"]["reason"]


def test_too_little_data_is_not_used_and_adjust_returns_none():
    model = oa.fit(world(20))
    assert not model["targets"]["gold_diff_10"]["usable"]
    row = world(1)[0][1][0]
    assert oa.adjust(row, "C1", model)["gold_diff_10"] is None


def test_adjustment_removes_the_context_part():
    model = oa.fit(world(300))
    base = {"participant_id": 1, "team_id": 100, "role": "MIDDLE", "champion": "C1", "gold_diff_10": 500.0, "cs_diff_10": 12.0,
            "jungle_for_10": 0, "jungle_against_10": 0}
    helped = oa.adjust({**base, "jungle_for_10": 2}, "C1", model)["gold_diff_10"]
    alone = oa.adjust(base, "C1", model)["gold_diff_10"]
    assert helped < alone  # the same lead with two jungle takedowns behind it is worth less after adjustment
    assert oa.adjust({**base, "jungle_for_10": None}, "C1", model)["gold_diff_10"] is None  # no timeline: no adjustment
    assert "_coef" not in str(oa.public(model))
