from collections import Counter
from math import exp, lgamma, log, log1p
from statistics import mean, pstdev


MIN_SAMPLE = 3
SEASON_WINDOW_MS = 120 * 86_400_000
MODEL_VERSION = "2"
COMPONENT_WEIGHTS = {"shared_results": 35, "performance_impact": 25, "coordination": 20,
                     "consistency": 15, "role_compatibility": 5}
IMPACT_METRICS = {
    "deaths_per_game": -2, "deaths_per_10m": -1, "early_deaths": -1, "deathless_first_10m": 0.25,
    "cs_per_minute": 2, "cs_at_10m": 20, "cs_at_15m": 30,
    "gold_diff_at_10m": 500, "gold_diff_at_15m": 750, "xp_diff_at_10m": 500, "xp_diff_at_15m": 750,
    "damage_per_minute": 300, "kill_participation": 0.25, "lead_conversion": 0.25, "time_dead_seconds": -120,
    # Resource allocation (reported with and without the partner; not part of the composite score).
    "gold_share": 0.05, "damage_share": 0.05,
}
# Use a single representative metric per family in the composite.
IMPACT_SCORE_METRICS = ("deaths_per_10m", "cs_per_minute", "gold_diff_at_15m", "damage_per_minute",
                        "kill_participation", "lead_conversion")


def beta_fraction(a, b, x):
    # Continued fraction for the regularized incomplete beta function.
    def stable(value):
        return value if abs(value) >= 1e-30 else 1e-30

    c, d = 1.0, 1 / stable(1 - (a + b) * x / (a + 1))
    value = d
    for m in range(1, 401):
        for coefficient in (m * (b - m) * x / ((a + 2*m - 1) * (a + 2*m)),
                            -(a + m) * (a + b + m) * x / ((a + 2*m) * (a + 2*m + 1))):
            d = 1 / stable(1 + coefficient * d)
            c = stable(1 + coefficient / c)
            step = d * c
            value *= step
        if abs(step - 1) < 1e-12:
            break
    return value


def beta_cdf(x, a, b):
    if x <= 0 or x >= 1:
        return float(x >= 1)
    factor = exp(lgamma(a+b) - lgamma(a) - lgamma(b) + a*log(x) + b*log1p(-x))
    if x < (a+1)/(a+b+2):
        return factor * beta_fraction(a, b, x) / a
    return 1 - factor * beta_fraction(b, a, 1-x) / b


def beta_quantile(probability, a, b):
    lower, upper = 0.0, 1.0
    for _ in range(52):
        midpoint = (lower + upper) / 2
        if beta_cdf(midpoint, a, b) < probability:
            lower = midpoint
        else:
            upper = midpoint
    return (lower + upper) / 2


def control_matches(shared, other_games):
    results = {}
    for game in shared:
        same_role = [control for control in other_games if game["role"] is not None
                     and game["role"] == control["role"] and game["queue_id"] == control["queue_id"]]
        exact = [control for control in same_role if game["patch"] and game["patch"] == control["patch"]
                 and game["champion_name"] and game["champion_name"] == control["champion_name"]]
        nearby = [control for control in same_role if game["started_ms"] is not None and control["started_ms"] is not None
                  and abs(game["started_ms"] - control["started_ms"]) <= SEASON_WINDOW_MS]
        near_champion = [control for control in nearby if game["champion_name"]
                         and game["champion_name"] == control["champion_name"]]
        tiers = (("role_champion_patch", exact), ("role_champion_120d", near_champion), ("role_120d", nearby))
        available = [(tier, candidates) for tier, candidates in tiers if len(candidates) >= MIN_SAMPLE]
        if available:
            results[game["match_id"]] = available
    return results


def metric_controls(game, controls, value):
    for tier, baseline in controls.get(game["match_id"], ()):
        available = {control["match_id"]: value(control) for control in baseline}
        available = {key: entry for key, entry in available.items() if entry is not None}
        if len(available) >= MIN_SAMPLE:
            return tier, available
    return None, {}


def matched_values(shared, controls, value):
    pairs, unique_controls = [], {}
    tiers = Counter()
    for game in shared:
        observed = value(game)
        if observed is None:
            continue
        tier, available = metric_controls(game, controls, value)
        if available:
            tiers[tier] += 1
            pairs.append((observed, mean(available.values())))
            unique_controls.update(available)
    return pairs, unique_controls, dict(tiers)


def shared_results(shared, controls, strength):
    outcomes = [game["won"] for game in shared if game["won"] is not None]
    pairs, baseline_matches, tiers = matched_values(shared, controls, lambda game: game["won"])
    baseline = mean(pair[1] for pair in pairs) if pairs else None
    wins, losses = sum(outcomes), len(outcomes) - sum(outcomes)
    # Half a success and failure keep empirically extreme priors proper.
    center = (baseline * len(baseline_matches) + 0.5) / (len(baseline_matches) + 1) if baseline is not None else 0.5
    def posterior(sample):
        if not sample:
            return None, None, None
        positives = sum(sample)
        a, b = positives + strength * center, len(sample) - positives + strength * (1 - center)
        return a / (a+b), beta_quantile(0.025, a, b), beta_quantile(0.975, a, b)

    adjusted, low, high = posterior(outcomes)
    matched, matched_low, matched_high = posterior([left for left, _ in pairs])
    return {
        "games": len(shared), "wins": wins, "losses": losses, "result_n": len(outcomes),
        "raw_win_rate": mean(outcomes) if outcomes else None,
        "adjusted_win_rate": adjusted, "credible_low": low, "credible_high": high,
        "personal_baseline": baseline, "baseline_n": len(baseline_matches), "matched_shared_results_n": len(pairs),
        "matched_adjusted_win_rate": matched,
        "adjusted_win_rate_difference": matched - baseline if matched is not None else None,
        "difference_credible_low": matched_low - baseline if matched_low is not None else None,
        "difference_credible_high": matched_high - baseline if matched_high is not None else None,
        "matched_raw_win_rate_difference": mean(left-right for left, right in pairs) if pairs else None,
        "control_tiers": tiers,
        "prior_source": "matched_personal_baseline" if baseline is not None else "neutral",
    }


def impact_metrics(shared, controls, metrics):
    results = {}
    for key in IMPACT_METRICS:
        value = lambda game: metrics[game["match_id"]].get(key)
        pairs, without, tiers = matched_values(shared, controls, value)
        results[key] = {
            "shared_observed_n": sum(value(game) is not None for game in shared),
            "shared_matched_n": len(pairs), "baseline_n": len(without),
            "shared_mean": mean(value for value, _ in pairs) if pairs else None,
            "without_mean": mean(value for _, value in pairs) if pairs else None,
            "difference": mean(left-right for left, right in pairs) if pairs else None,
            "control_tiers": tiers,
        }
    return results


def bounded(value):
    return max(0, min(100, value))


def score_components(results, impact, coordination_summary, consistency, role_pairs):
    effects = [impact[key]["difference"] / IMPACT_METRICS[key] for key in IMPACT_SCORE_METRICS
               if impact[key]["shared_matched_n"] >= MIN_SAMPLE]
    role_effects = [(row["adjusted_win_rate_difference"], row["matched_shared_results_n"]) for row in role_pairs
                    if row["matched_shared_results_n"] >= MIN_SAMPLE and row["adjusted_win_rate_difference"] is not None]
    coord = coordination_summary.get("excess_joint_participation", {})
    components = {
        "shared_results": bounded(50 + 100 * results["adjusted_win_rate_difference"])
        if results["matched_shared_results_n"] >= MIN_SAMPLE else None,
        "performance_impact": bounded(50 + 25 * mean(effects)) if effects else None,
        "coordination": bounded(50 + 200 * coord["mean"]) if coord.get("n", 0) >= MIN_SAMPLE else None,
        "consistency": bounded(50 + 20 * (consistency["baseline_residual_sd"] - consistency["shared_residual_sd"]))
        if consistency["n"] >= MIN_SAMPLE else None,
        "role_compatibility": bounded(50 + 100 * sum(effect*n for effect, n in role_effects)
                                      / sum(n for _, n in role_effects)) if role_effects else None,
    }
    return components


def score_rating(components, weights, results):
    active = [key for key in COMPONENT_WEIGHTS if components[key] is not None and weights[key] > 0]
    total = sum(weights[key] for key in active)
    coverage = total / sum(weights.values())
    if not total:
        return {"score": None, "coverage": coverage, "components": active,
                "sensitivity_low": None, "sensitivity_high": None}
    score = sum(components[key] * weights[key] for key in active) / total
    result_weight = weights["shared_results"] if "shared_results" in active else 0
    low = bounded(50 + 100 * results["difference_credible_low"]) if result_weight else 0
    high = bounded(50 + 100 * results["difference_credible_high"]) if result_weight else 0
    return {"score": score, "coverage": coverage, "components": active,
            "sensitivity_low": low * result_weight / total,
            "sensitivity_high": (high * result_weight + 100 * (total - result_weight)) / total}


def consistency_metrics(shared, controls, metrics):
    residuals, matched_controls = [], {}
    def observed(game):
        return metrics[game["match_id"]].get("deaths_per_10m")

    for game in shared:
        value = observed(game)
        _, comparable = metric_controls(game, controls, observed)
        if value is not None and len(comparable) >= MIN_SAMPLE:
            average = mean(comparable.values())
            residuals.append(value - average)
            for match, deaths in comparable.items():
                matched_controls.setdefault(match, []).append(deaths - average)
    n = len(residuals)
    enough = n >= MIN_SAMPLE and len(matched_controls) >= MIN_SAMPLE
    return {"n": n, "baseline_n": len(matched_controls),
            "shared_residual_sd": pstdev(residuals) if enough else None,
            "baseline_residual_sd": pstdev(mean(values) for values in matched_controls.values()) if enough else None,
            "high_death_frequency": mean(value > 1 for value in residuals) if enough else None}
