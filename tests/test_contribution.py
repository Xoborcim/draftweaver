"""Relative contribution (v1.0 F): per-player components, cohort rules, missing data, validation gate."""

from contextlib import closing
import random

from riftlab import contribution as rcs
from riftlab.archive import Archive
from riftlab.db import connect
from riftlab.derived import summarize_view
from riftlab.match_detail import match_detail
from riftlab.server import fixtures

ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")


def synthetic_row(rng, role, won, pid=1, team=100, **over):
    """A plausible per-player row: role-typical levels with noise (supports low gold, high vision, etc.)."""
    support, carry = role == "UTILITY", role in ("BOTTOM", "MIDDLE")
    row = {"participant_id": pid, "team_id": team, "role": role, "won": won,
           "gold_share": rng.gauss(.12 if support else .23 if carry else .2, .02),
           "damage_share": rng.gauss(.1 if support else .27 if carry else .2, .05),
           "kill_participation": rng.gauss(.6 if support else .55, .12), "cc_per_min": rng.gauss(.4 if support else .25, .1),
           "conversion": rng.gauss(1.6 if support else 1.0, .25), "deaths_per_10": rng.gauss(2.0, .7),
           "dead_share": rng.gauss(.08, .03), "building_share": rng.gauss(.05 if support else .22, .06),
           "objective_share": rng.gauss(.05 if support else .2, .08), "vision_per_min": rng.gauss(2.2 if support else .8, .3),
           "wards_killed_per_min": rng.gauss(.3 if support else .1, .07),
           "control_wards_per_min": rng.gauss(.15 if support else .04, .03),
           "gold_diff_10": rng.gauss(0, 400), "cs_diff_10": rng.gauss(0, 12), "xp_diff_10": rng.gauss(0, 300)}
    row.update(over)
    return row


def synthetic_matches(n, seed=3):
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        blue_won = rng.random() < .5
        out.append([synthetic_row(rng, role, blue_won if team == 100 else not blue_won, pid=i * 5 + j + 1, team=team)
                    for i, team in enumerate((100, 200)) for j, role in enumerate(ROLES)])
    return out


def test_percentiles_are_within_role_and_outcome_with_fallback():
    matches = synthetic_matches(400)
    ref = rcs.Reference([r for m in matches for r in m])
    pct, level, n = ref.percentile("UTILITY", True, "vision_per_min", 2.2)
    assert level == "role_outcome" and 35 < pct < 65 and n >= rcs.MIN_COHORT  # a typical support is mid-pack among supports
    small = rcs.Reference([r for m in matches[:12] for r in m])  # ~12 rows per role/outcome: below MIN_COHORT
    assert small.percentile("UTILITY", True, "vision_per_min", 2.2) is None


def test_missing_statistics_are_excluded_not_zero_and_coverage_gates_the_composite():
    matches = synthetic_matches(400)
    ref = rcs.Reference([r for m in matches for r in m])
    row = synthetic_row(random.Random(1), "TOP", True)
    full = rcs.score_row(row, ref)
    assert full["coverage"] == 1.0 and full["composite"] is not None
    no_timeline = rcs.score_row({**row, "gold_diff_10": None, "cs_diff_10": None, "xp_diff_10": None}, ref)
    assert "laning" not in no_timeline["components"] and no_timeline["coverage"] == 0.85
    assert no_timeline["composite"] is not None
    sparse = {k: (None if k not in ("participant_id", "team_id", "role", "won", "damage_share", "deaths_per_10") else v)
              for k, v in row.items()}
    assert rcs.score_row(sparse, ref)["composite"] is None  # two components: below four / 60%


def test_taking_resources_is_not_rewarded():
    matches = synthetic_matches(400)
    ref = rcs.Reference([r for m in matches for r in m])
    base = synthetic_row(random.Random(2), "MIDDLE", True)
    efficient = rcs.score_row({**base, "conversion": 1.3}, ref)["components"]["conversion"]["score"]
    greedy = rcs.score_row({**base, "conversion": 0.8}, ref)["components"]["conversion"]["score"]  # same output, more gold
    assert efficient > greedy


def test_validation_passes_on_role_typical_data_and_reports_every_check():
    matches = synthetic_matches(400)
    ref = rcs.Reference([r for m in matches for r in m])
    result = rcs.validate(matches, ref)
    names = {c["check"] for c in result["checks"]}
    assert names == {"enough_data", "weight_sensitivity", "role_bias", "outcome_bias", "constructed_cases"}
    assert result["passed"], result["checks"]
    cases = next(c for c in result["checks"] if c["check"] == "constructed_cases")["value"]
    assert cases["support"] > cases["farm_heavy_carry"] and cases["low_death_passive"] <= 50


def test_ineligible_games_get_no_contribution():
    view = {"match": {"queue_id": 450, "duration_s": 1500}, "participants": [{}] * 10}
    assert rcs.match_rows(view) == []
    view = {"match": {"queue_id": 420, "duration_s": 600}, "participants": [{}] * 10}
    assert rcs.match_rows(view) == []


def test_archive_end_to_end_no_forced_team_sum_and_composite_only_when_validated(tmp_path):
    path = tmp_path / "a.sqlite3"
    fixtures.build(path, matches=90)
    with closing(connect(path)) as db:
        archive = Archive(db, fixtures.settings_for(path))
        ids = [r[0] for r in db.execute("SELECT match_id FROM matches ORDER BY match_id")]
        summaries = [summarize_view(match_detail(archive, m, salt="t")) for m in ids]
    rows = summaries[0]["contribution"]
    assert len(rows) == 10 and {r["role"] for r in rows} == set(ROLES)
    with_timeline = next(s for s in summaries if s["facts"]["timeline"])
    assert all(r["gold_diff_10"] is not None for r in with_timeline["contribution"])
    without = next(s for s in summaries if not s["facts"]["timeline"])
    assert all(r["gold_diff_10"] is None for r in without["contribution"])
    assert all(r["cc_per_min"] is None for r in rows), "fixture has no CC field: missing, not zero"
    view = rcs.contribution_view(ids[5], summaries)
    assert view["available"] and len(view["players"]) == 10 and view["reference_matches"] == 89
    for p in view["players"]:
        for c in p["components"].values():
            assert 0 <= c["score"] <= 100 and c["cohort_n"] >= rcs.MIN_COHORT
        if not view["composite_enabled"]:
            assert p["composite"] is None
    if view["composite_enabled"]:
        team = [p["composite"] for p in view["players"] if p["team_id"] == 100]
        other = [p["composite"] for p in view["players"] if p["team_id"] == 200]
        assert abs(sum(team) - sum(other)) > 1e-6 or len(set(team)) > 1  # independent scores, no fixed sum
    assert "not a skill rating" in view["note"]
    assert rcs.contribution_view("missing", summaries)["available"] is False


def test_server_contribution_view_is_group_scoped(database):
    from test_sync_m5 import Sync
    env = Sync(database)
    env.refresh()
    env.drain()
    base = f"/v1/groups/{env.group}/accounts/{env.owner}/views"
    match_id = env.call("GET", base + "/explorer?limit=1").json()["data"]["matches"][0]["match_id"]
    response = env.call("GET", f"{base}/matches/{match_id}/contribution")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert "puuid" not in response.text.lower()
    if data["available"]:
        assert len(data["players"]) == 10 and "validation" in data
        assert all(p["composite"] is None for p in data["players"]) or data["composite_enabled"]
    assert env.call("GET", f"{base}/matches/XX_1/contribution").status_code == 404
    assert env.call("GET", f"{base}/matches/not-an-id/contribution").status_code == 404
    outsider = env.world.member(env.admin, env.group, "erin")
    members = env.call("GET", f"/v1/groups/{env.group}/members").json()["members"]
    env.call("DELETE", f"/v1/groups/{env.group}/members/{next(m['id'] for m in members if m['username'] == 'erin')}")
    assert env.call("GET", f"{base}/matches/{match_id}/contribution", outsider).status_code in (401, 404)
    env.world.client.close()


def test_too_few_reference_matches_never_validate():
    matches = synthetic_matches(60)
    ref = rcs.Reference([r for m in matches for r in m])
    result = rcs.validate(matches, ref)
    assert not result["passed"] and next(c for c in result["checks"] if c["check"] == "enough_data")["ok"] is False
