"""Role performance profiles (v1.0 G): sample sizes, intervals, shrinkage toward the role baseline."""

import random

from riftlab import role_profiles
from test_contribution import ROLES, synthetic_row


def summaries(own_roles, seed=5, cs=7.0):
    rng = random.Random(seed)
    out = []
    for i, role in enumerate(own_roles):
        won = rng.random() < .5
        rows = [synthetic_row(rng, r, won if team == 100 else not won, pid=t * 5 + j + 1, team=team)
                for t, team in enumerate((100, 200)) for j, r in enumerate(ROLES)]
        pid = ROLES.index(role) + 1
        own = rows[pid - 1]
        out.append({"match_id": f"NA1_{i}", "started_ms": 1_760_000_000_000 - i * 3_600_000, "queue_id": 420, "role": role,
                    "eligible": True, "won": won, "participant_id": pid, "duration_s": 1800, "deaths": rng.randint(1, 8),
                    "cs_min": rng.gauss(cs, .8), "kill_participation": own["kill_participation"], "damage_share": own["damage_share"],
                    "gold_share": own["gold_share"], "vision_score": 30,
                    "gold_diff_10": own["gold_diff_10"], "champion_name": rng.choice(["Ahri", "Lux", "Jinx"]),
                    "champion_id": 1, "facts": {"gold_diff_at_10": own["gold_diff_10"], "cs_diff_at_10": own["cs_diff_10"]},
                    "contribution": rows})
    return out


def test_every_role_is_reported_with_honest_sample_labels():
    result = role_profiles.profiles(summaries(["BOTTOM"] * 40 + ["UTILITY"] * 4))
    by = {r["role"]: r for r in result["roles"]}
    assert set(by) == set(ROLES)
    assert by["BOTTOM"]["games"] == 40 and by["BOTTOM"]["established"]
    assert by["UTILITY"]["games"] == 4 and not by["UTILITY"]["established"]
    assert by["TOP"]["games"] == 0 and by["TOP"]["win_rate"] is None
    wr = by["BOTTOM"]["win_rate"]
    assert wr["low"] <= wr["rate"] <= wr["high"] and wr["n"] == 40


def test_shrinkage_pulls_small_samples_toward_the_role_baseline():
    result = role_profiles.profiles(summaries(["BOTTOM"] * 60 + ["UTILITY"] * 3))  # enough non-owner rows for a baseline
    by = {r["role"]: r for r in result["roles"]}
    for role, games in (("BOTTOM", 60), ("UTILITY", 3)):
        m = next(x for x in by[role]["metrics"] if x["metric"] == "kill_participation")
        assert m["n"] == games and m["baseline"] is not None
        weight = games / (games + role_profiles.PRIOR)
        assert abs(m["shrunk"] - (weight * m["mean"] + (1 - weight) * m["baseline"])) < 1e-9
    small = next(x for x in by["UTILITY"]["metrics"] if x["metric"] == "kill_participation")
    assert abs(small["shrunk"] - small["baseline"]) < abs(small["mean"] - small["baseline"]) or small["mean"] == small["baseline"]


def test_metric_without_a_baseline_is_not_shrunk_and_single_game_has_no_interval():
    result = role_profiles.profiles(summaries(["MIDDLE"]))
    m = {x["metric"]: x for x in next(r for r in result["roles"] if r["role"] == "MIDDLE")["metrics"]}
    assert m["cs_min"]["baseline"] is None and "shrunk" not in m["cs_min"]  # no CS rows for other players
    assert m["kill_participation"]["interval"] is None  # one game


def test_composite_appears_only_when_validation_passed():
    rows = summaries(["BOTTOM"] * 60)
    assert role_profiles.profiles(rows, validation={"passed": False})["roles"][3]["contribution"]["composite"] is None
    passed = role_profiles.profiles(rows, validation={"passed": True})
    bot = next(r for r in passed["roles"] if r["role"] == "BOTTOM")
    assert bot["contribution"]["composite"]["n"] == 60 and bot["contribution"]["composite"]["spread"] is not None


def test_server_roles_view_is_group_scoped(database):
    from test_sync_m5 import Sync
    env = Sync(database)
    env.refresh()
    env.drain()
    url = f"/v1/groups/{env.group}/accounts/{env.owner}/views/roles"
    response = env.call("GET", url)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["games"] > 0 and len(data["roles"]) == 5 and "puuid" not in response.text.lower()
    outsider = env.world.member(env.admin, env.group, "erin")
    members = env.call("GET", f"/v1/groups/{env.group}/members").json()["members"]
    env.call("DELETE", f"/v1/groups/{env.group}/members/{next(m['id'] for m in members if m['username'] == 'erin')}")
    assert env.call("GET", url, outsider).status_code in (401, 404)
    env.world.client.close()


def test_owner_is_not_in_the_role_baseline():
    rows = summaries(["BOTTOM"] * 60)
    for s in rows:  # make the owner's kill participation extreme: the baseline must not move toward it
        for r in s["contribution"]:
            if r["participant_id"] == s["participant_id"]:
                r["kill_participation"] = 5.0
        s["kill_participation"] = 5.0
    bot = next(r for r in role_profiles.profiles(rows, validation={"passed": False})["roles"] if r["role"] == "BOTTOM")
    kp = next(m for m in bot["metrics"] if m["metric"] == "kill_participation")
    assert kp["baseline"] < 1.0 and kp["mean"] == 5.0
