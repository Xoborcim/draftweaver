"""Recurring weaknesses and change detection: no conclusions from small samples or noise."""

import random

from riftlab import insights


def game(i, *, early=0, cs10=70, csd=0, gd=0, won=True, cs15=110, cs25=190, mid=(1, 11.0), cs_min=7.0, deaths=4,
         queue=420, role="BOTTOM", eligible=True):
    return {"match_id": f"NA1_{i}", "started_ms": 1_760_000_000_000 - i * 3_600_000, "queue_id": queue, "role": role,
            "eligible": eligible, "won": won, "cs_min": cs_min, "deaths": deaths, "duration_s": 1800, "vision_score": 30,
            "kill_participation": .5,
            "facts": {"early_deaths": early, "cs_at": {"10": cs10, "15": cs15, "25": cs25}, "cs_diff_at_10": csd,
                      "gold_diff_at_10": gd, "mid_deaths": mid[0], "mid_minutes": mid[1]}}


def find(result, key):
    return next(p for p in result["patterns"] if p["pattern"] == key)


def test_small_samples_never_produce_a_weakness():
    rows = [game(i, early=1) for i in range(6)]  # 6/6 early deaths, but only 6 games
    result = insights.insights(rows)
    assert result["enough_data"] is False and result["weaknesses"] == []
    assert find(result, "early_deaths")["interval"]["count"] == 6


def test_clear_recurring_pattern_is_flagged_with_a_realistic_goal():
    rows = [game(i, early=1 if i % 4 else 0) for i in range(30)]  # 22/30 games with an early death
    result = insights.insights(rows)
    early = find(result, "early_deaths")
    assert early["recurring"] and early["interval"]["low"] > 1 / 3
    goal = early["suggested_goal"]
    assert goal["goal"] == "deathless_before_10_rate" and goal["target"] == round(goal["current"] + .15, 2)


def test_borderline_rate_is_not_called_recurring():
    rows = [game(i, early=1 if i % 5 == 0 else 0) for i in range(30)]  # 20%: interval reaches below one third
    assert not find(insights.insights(rows), "early_deaths")["recurring"]


def test_mid_game_farming_decline_and_unconverted_leads():
    rows = [game(i, cs15=120, cs25=160, gd=800, won=i % 3 == 0) for i in range(24)]
    result = insights.insights(rows)
    assert find(result, "midgame_cs_decline")["recurring"]  # 4 CS/min after 15:00 vs 8 before
    lead = find(result, "lead_not_converted")
    assert lead["games"] == 24 and lead["recurring"] and "suggested_goal" not in lead


def test_noise_is_not_reported_as_change_but_a_real_shift_is():
    # with no real change, "improved"/"declined" must be rare (nominal 5%; measured over many players)
    false = 0
    for seed in range(400):
        rng = random.Random(seed)
        noisy = [game(i, cs_min=7 + rng.gauss(0, .6)) for i in range(30)]
        false += next(c for c in insights.insights(noisy)["changes"] if c["metric"] == "cs_min")["state"] != "within_normal_variation"
    assert false / 400 <= 0.07, false
    rng = random.Random(3)
    shifted = [game(i, cs_min=(8.2 if i < 10 else 6.4) + rng.gauss(0, .4)) for i in range(30)]
    change = next(c for c in insights.insights(shifted)["changes"] if c["metric"] == "cs_min")
    assert change["state"] == "improved" and change["low"] > 0
    deaths = [game(i, deaths=(7 if i < 10 else 3) + rng.choice((0, 1))) for i in range(30)]
    assert next(c for c in insights.insights(deaths)["changes"] if c["metric"] == "deaths")["state"] == "declined"


def test_only_eligible_summoners_rift_games_count():
    rows = [game(i, early=1, queue=450) for i in range(20)] + [game(100 + i, early=1, eligible=False) for i in range(20)]
    result = insights.insights(rows)
    assert result["games"] == 0 and result["weaknesses"] == []
    assert insights.insights([game(i) for i in range(20)], role="TOP")["games"] == 0


def test_server_insights_view_is_group_scoped(database):
    from test_sync_m5 import Sync
    env = Sync(database)
    env.refresh()
    env.drain()
    response = env.call("GET", f"/v1/groups/{env.group}/accounts/{env.owner}/views/insights")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["games"] > 0 and "weaknesses" in data and "puuid" not in response.text.lower()
    outsider = env.world.member(env.admin, env.group, "erin")
    members = env.call("GET", f"/v1/groups/{env.group}/members").json()["members"]
    env.call("DELETE", f"/v1/groups/{env.group}/members/{next(m['id'] for m in members if m['username'] == 'erin')}")
    assert env.call("GET", f"/v1/groups/{env.group}/accounts/{env.owner}/views/insights", outsider).status_code in (401, 404)
    env.world.client.close()
