"""M5 preparation for RCS (M5.1): feature-extraction interfaces and benchmark provenance. No scoring."""

import pytest

from riftlab.server.sync import features


def summary(n, *, timeline=True, eligible=True):
    facts = {"timeline": timeline}
    if timeline:
        facts.update(cs_diff_at_10=n - 5, gold_diff_at_10=100 * n, xp_diff_at_10=10, early_deaths=n % 2,
                     first_death_ms=420_000, mid_deaths=1, mid_minutes=11.0, team_gold_diff_at_10=250)
    return {"match_id": f"NA1_{n}", "queue_id": 420, "patch": "16.23", "role": "BOTTOM", "champion_id": 202,
            "eligible": eligible, "started_ms": 1_760_000_000_000 + n, "duration_s": 1800, "kda": 3.0 + n / 10,
            "cs_min": 7.0, "damage_share": 0.25, "gold_share": 0.22, "kill_participation": 0.6, "vision_score": 30,
            "time_dead_s": 90, "facts": facts}


def test_timeline_features_are_unmeasured_not_guessed_without_a_timeline():
    full, partial = features.extract(summary(1)), features.extract(summary(2, timeline=False))
    assert full.features["cs_diff_at_10"] == -4 and full.features["mid_deaths_per_10"] == pytest.approx(10 / 11)
    assert partial.features["kda"] == 3.2 and partial.features["vision_per_min"] == 1.0
    assert all(partial.features[key] is None for key in ("cs_diff_at_10", "early_deaths", "first_death_min"))
    assert set(full.features) == set(partial.features) and partial.timeline is False
    assert features.extract(summary(3, eligible=False)).features == {}  # remakes carry no features
    assert full.extractors == {"core": 1, "laning": 1, "deaths": 1} and full.feature_set == features.FEATURE_SET_VERSION


def test_benchmarks_are_descriptive_with_sample_size_and_provenance():
    summaries = [summary(n, timeline=n % 3 != 0) for n in range(30)]
    vectors = [features.extract(s) for s in summaries]
    kda = features.describe(vectors, summaries, "kda", population="personal")
    assert kda["sufficient"] and kda["n"] == 30 and kda["p25"] < kda["median"] < kda["p75"]
    prov = kda["provenance"]
    assert prov["population"] == "personal" and prov["queues"] == (420,) and prov["sample_size"] == 30
    assert prov["with_timeline"] == 20 and prov["purpose"] == "description"
    laning = features.describe(vectors, summaries, "cs_diff_at_10", population="group")
    assert laning["n"] == 20 and laning["missing"] == 10
    few = features.describe(vectors[:5], summaries[:5], "kda", population="personal")
    assert few == {**few, "sufficient": False} and "median" not in few
    assert not any(key in kda for key in ("score", "rank", "percentile"))


def test_research_dataset_is_never_a_calibration_source_and_populations_stay_separate():
    with pytest.raises(ValueError):
        features.describe([], [], "kda", population="personal", source="dataset_25k", purpose="calibration")
    with pytest.raises(ValueError):
        features.describe([], [], "kda", population="population")
    described = features.describe([], [], "kda", population="personal", source="dataset_25k")
    assert described["provenance"]["purpose"] == "description" and described["sufficient"] is False
