"""Relative contribution (v1.0 F, design: docs/rcs/relative-contribution-score.md).

Per match, every one of the ten players gets component scores: percentiles of observed per-match statistics within a
reference cohort of players in the **same role and with the same match outcome**, built from every match stored for
this account (all ten players of each). Nothing here is a skill rating, a rank, MMR or a prediction; it describes one
match relative to comparable rows in the stored data.

Rules (from the design):

* Each raw statistic belongs to exactly one component. Missing statistics are excluded, never treated as zero.
* Resource *acquisition* (gold share) is shown but not scored; resource *conversion* (output share per gold share)
  is scored, so taking a teammate's resources is not rewarded.
* Teammates' scores are independent: there is no forced team sum.
* Cohorts need ``MIN_COHORT`` rows; otherwise the role-only cohort is used; otherwise the component is unavailable.
  Components on cohorts smaller than ``SOLID_COHORT`` are labelled provisional.
* A composite is computed only when at least four components cover at least 60% of the weight, and it is shown only
  when :func:`validate` passes on the same reference data (weight sensitivity, role and outcome bias, constructed
  cases). Otherwise the UI shows the components alone.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from statistics import mean

METHOD_VERSION = "rcs-1"
SR_QUEUES = {400, 420, 430, 440, 490, 700}
MIN_DURATION_S = 15 * 60
MIN_COHORT, SOLID_COHORT = 50, 200
MIN_REFERENCE_MATCHES = 100  # below this the composite is not validated, whatever the other checks say

# component -> (weight, [(metric, higher_is_better)])
COMPONENTS = {
    "combat": (0.20, [("damage_share", True), ("kill_participation", True), ("cc_per_min", True)]),
    "conversion": (0.20, [("conversion", True)]),
    "laning": (0.15, [("gold_diff_10", True), ("cs_diff_10", True), ("xp_diff_10", True)]),
    "survival": (0.15, [("deaths_per_10", False), ("dead_share", False)]),
    "objectives": (0.15, [("building_share", True), ("objective_share", True)]),
    "vision": (0.15, [("vision_per_min", True), ("wards_killed_per_min", True), ("control_wards_per_min", True)]),
}
LABELS = {"combat": "Combat", "conversion": "Resource conversion", "laning": "Laning", "survival": "Survival",
          "objectives": "Objectives", "vision": "Vision and map control"}
EXPLAIN = {
    "combat": "Share of team champion damage, kill participation and crowd control applied per minute.",
    "conversion": "Damage, objective damage, healing/shielding and crowd-control shares divided by gold share: output per unit of team resources used.",
    "laning": "Gold, CS and experience difference to the lane opponent at 10:00 (needs the timeline and a unique lane opponent).",
    "survival": "Deaths per 10 minutes and share of the game spent dead (fewer is better).",
    "objectives": "Share of team damage to buildings and to epic monsters and other objectives.",
    "vision": "Vision score, wards cleared and control wards bought, per minute.",
}


def _share(value, total):
    return value / total if value is not None and total else None


def _per_min(value, duration_s):
    return value * 60 / duration_s if value is not None and duration_s else None


def _frame_at(frames, ms=600_000, tolerance=75_000):
    best = [f for f in frames if f.get("t") is not None and f["t"] <= ms and ms - f["t"] <= tolerance]
    return max(best, key=lambda f: f["t"]) if best else None


def match_rows(view):
    """Raw contribution metrics for every player of one match view (match_detail shape), or [] if not eligible."""
    match, players = view["match"], view["participants"]
    duration = match.get("duration_s")
    if match.get("queue_id") not in SR_QUEUES or not duration or duration < MIN_DURATION_S or len(players) != 10:
        return []
    def support(p):
        heal, shield = p.get("healing_teammates"), p.get("shielding_teammates")
        return None if heal is None and shield is None else (heal or 0) + (shield or 0)

    fields = {"damage": lambda p: p.get("damage_to_champions"), "gold": lambda p: p.get("gold"),
              "buildings": lambda p: p.get("damage_to_buildings"), "objectives": lambda p: p.get("damage_to_objectives"),
              "support": support, "cc": lambda p: p.get("time_ccing_s")}
    teams = {}
    for p in players:  # a team total is unknown (None) if any member's value is missing: shares are then excluded
        t = teams.setdefault(p["team_id"], {k: 0 for k in fields})
        for key, get in fields.items():
            value = get(p)
            t[key] = None if value is None or t[key] is None else t[key] + value
    frame = _frame_at((view.get("timeline") or {}).get("frames") or []) if (view.get("timeline") or {}).get("available") else None
    snap = (frame or {}).get("participants") or {}
    snap = {int(k): v for k, v in snap.items()} if isinstance(snap, dict) else {s["participant_id"]: s for s in snap}
    # Jungle involvement in each lane before 10:00 (timeline kill events): takedowns on a player's lane opponent with
    # their own jungler participating, and on the player with the enemy jungler participating.
    junglers = {}
    for p in players:
        if p.get("role") == "JUNGLE":
            junglers[p["team_id"]] = None if p["team_id"] in junglers else p["participant_id"]  # two junglers: unknown
    kills10 = [e for e in (view.get("timeline") or {}).get("events") or () if e.get("type") == "CHAMPION_KILL"
               and e.get("t") is not None and e["t"] < 600_000] if frame else None
    rows = []
    for p in players:
        t = teams[p["team_id"]]
        gold_share = _share(p.get("gold"), t["gold"])
        shares = [_share(p.get("damage_to_champions"), t["damage"]), _share(p.get("damage_to_objectives"), t["objectives"]),
                  _share(support(p), t["support"]),
                  _share(p.get("time_ccing_s"), t["cc"])]
        known = [s for s in shares if s is not None]
        row = {
            "participant_id": p["participant_id"], "team_id": p["team_id"], "role": p.get("role"), "won": p.get("won"),
            "gold_share": gold_share,
            "gold_per_min": _per_min(p.get("gold"), duration),
            "damage_per_1k_gold": (p["damage_to_champions"] * 1000 / p["gold"]
                                   if p.get("damage_to_champions") is not None and p.get("gold") else None),
            "damage_share": shares[0], "kill_participation": p.get("kill_participation"),
            "cc_per_min": _per_min(p.get("time_ccing_s"), duration),
            "conversion": (sum(known) / gold_share) if known and gold_share else None,
            "deaths_per_10": None if p.get("deaths") is None else p["deaths"] * 600 / duration,
            "dead_share": None if p.get("time_dead_s") is None else p["time_dead_s"] / duration,
            "building_share": _share(p.get("damage_to_buildings"), t["buildings"]),
            "objective_share": shares[1],
            "vision_per_min": _per_min(p.get("vision_score"), duration),
            "wards_killed_per_min": _per_min(p.get("wards_killed"), duration),
            "control_wards_per_min": _per_min(p.get("control_wards"), duration),
            "gold_diff_10": None, "cs_diff_10": None, "xp_diff_10": None,
        }
        opponents = [q for q in players if q["team_id"] != p["team_id"] and q.get("role") and q.get("role") == p.get("role")]
        row["champion"] = p.get("champion_name")
        row["jungle_for_10"] = row["jungle_against_10"] = None
        own_j = junglers.get(p["team_id"])
        enemy_j = junglers.get(opponents[0]["team_id"]) if len(opponents) == 1 else None
        if kills10 is not None and len(opponents) == 1 and p.get("role") != "JUNGLE" and own_j is not None and enemy_j is not None:
            involved = lambda e, j: j is not None and (e.get("killer_id") == j or j in (e.get("assists") or ()))
            row["jungle_for_10"] = sum(1 for e in kills10 if e.get("victim_id") == opponents[0]["participant_id"] and involved(e, own_j))
            row["jungle_against_10"] = sum(1 for e in kills10 if e.get("victim_id") == p["participant_id"] and involved(e, enemy_j))
        mine, theirs = snap.get(p["participant_id"]), snap.get(opponents[0]["participant_id"]) if len(opponents) == 1 else None
        if mine and theirs:
            for key in ("gold", "cs", "xp"):
                if mine.get(key) is not None and theirs.get(key) is not None:
                    row[f"{key}_diff_10"] = mine[key] - theirs[key]
        rows.append(row)
    return rows if all(r["role"] for r in rows) else []


class Reference:
    """Sorted metric values per (role, won) and per role, from reference rows."""

    def __init__(self, rows, *, role_only=False):
        self.values = {}
        self.role_only = role_only  # True: ignore match outcome (used by the outcome-direction validation check)
        for row in rows:
            for metrics in COMPONENTS.values():
                for metric, _ in metrics[1]:
                    v = row.get(metric)
                    if v is None:
                        continue
                    if isinstance(row.get("won"), bool):
                        self.values.setdefault((row["role"], row["won"], metric), []).append(v)
                    self.values.setdefault((row["role"], "any", metric), []).append(v)
        for values in self.values.values():
            values.sort()

    def percentile(self, role, won, metric, value):
        """Mid-rank percentile (0-100) and the cohort used; None if no cohort is large enough."""
        keys = (((role, won, metric), "role_outcome"),) if isinstance(won, bool) and not self.role_only else ()
        for key, level in keys + (((role, "any", metric), "role"),):
            values = self.values.get(key) or []
            if len(values) >= MIN_COHORT:
                below, equal = bisect_left(values, value), bisect_right(values, value) - bisect_left(values, value)
                return 100 * (below + equal / 2) / len(values), level, len(values)
        return None


def score_row(row, reference, weights=None):
    weights = weights or {k: w for k, (w, _) in COMPONENTS.items()}
    components = {}
    for name, (_, metrics) in COMPONENTS.items():
        parts, cohort = [], []
        for metric, higher in metrics:
            value = row.get(metric)
            if value is None:
                continue
            result = reference.percentile(row["role"], row["won"], metric, value)
            if result is None:
                continue
            pct, level, n = result
            parts.append(pct if higher else 100 - pct)
            cohort.append((level, n))
        if parts:
            n = min(c[1] for c in cohort)
            components[name] = {"score": mean(parts), "metrics": len(parts), "cohort": cohort[0][0], "cohort_n": n,
                                "provisional": n < SOLID_COHORT}
    available = {k: v for k, v in components.items() if weights.get(k)}
    coverage = sum(weights[k] for k in available)
    composite = None
    if len(available) >= 4 and coverage >= 0.6 - 1e-9:
        composite = sum(weights[k] * v["score"] for k, v in available.items()) / coverage
    return {"components": components, "coverage": coverage, "composite": composite,
            "provisional": composite is not None and (coverage < 0.85 or any(v["provisional"] for v in available.values()))}


def _kendall(a, b):
    pairs = concordant = 0
    n = len(a)
    for i in range(n):
        for j in range(i + 1, n):
            x, y = a[i] - a[j], b[i] - b[j]
            if x == 0 or y == 0:
                continue
            pairs += 1
            concordant += (x > 0) == (y > 0)
    return None if not pairs else (2 * concordant - pairs) / pairs  # tau-a over untied pairs


def validate(matches, reference, *, sample=300):
    """Design section 6 checks on the reference data. ``matches`` is a list of 10-row lists.

    Gating checks (all must pass): enough data, weight sensitivity, and outcome direction. Role and outcome balance and
    the constructed cases are reported as *sanity* checks only: with role x outcome cohorts the first two hold by
    construction, and the constructed cases are built from cohort quantiles, so neither is evidence for the model."""
    base_w = {k: w for k, (w, _) in COMPONENTS.items()}
    scored = [[(r, score_row(r, reference)) for r in rows] for rows in matches[:sample]]
    checks = [{"check": "enough_data", "gating": True, "value": len(matches), "ok": len(matches) >= MIN_REFERENCE_MATCHES,
               "rule": f"at least {MIN_REFERENCE_MATCHES} other eligible matches as reference"}]
    # Weight sensitivity: +-5 points on each weight keeps the within-match ordering (mean Kendall tau >= 0.8).
    taus = []
    for rows in scored:
        base = [s["composite"] for _, s in rows]
        if any(v is None for v in base):
            continue
        for name in base_w:
            for delta in (-0.05, 0.05):
                w = dict(base_w)
                w[name] = max(0.0, w[name] + delta)
                total = sum(w.values())
                w = {k: v / total for k, v in w.items()}
                perturbed = [score_row(r, reference, w)["composite"] for r, _ in rows]
                if any(v is None for v in perturbed):
                    continue  # coverage fell below the threshold under this perturbation: not comparable
                tau = _kendall(base, perturbed)
                if tau is not None:
                    taus.append(tau)
    tau = mean(taus) if taus else None
    checks.append({"check": "weight_sensitivity", "gating": True, "value": tau, "ok": tau is not None and tau >= 0.8,
                   "rule": "mean Kendall tau (untied pairs) >= 0.8 under +-5 point weight changes"})
    # Outcome direction: scored against role-only cohorts (outcome ignored), players on winning teams should on average
    # contribute more than players on losing teams. This can fail if the components measure nothing related to play.
    role_only = Reference([r for rows in matches for r in rows], role_only=True)
    plain = [(r, score_row(r, role_only)["composite"]) for rows in matches[:sample] for r in rows]
    won = [c for r, c in plain if c is not None and r.get("won") is True]
    lost = [c for r, c in plain if c is not None and r.get("won") is False]
    direction = mean(won) - mean(lost) if len(won) >= 50 and len(lost) >= 50 else None
    checks.append({"check": "outcome_direction", "gating": True, "value": direction, "ok": direction is not None and direction >= 3,
                   "rule": "against role-only cohorts, winners average at least 3 points above losers"})
    flat = [(r, s) for rows in scored for r, s in rows if s["composite"] is not None]
    by_role = {}
    for r, s in flat:
        by_role.setdefault(r["role"], []).append(s["composite"])
    role_means = {k: mean(v) for k, v in by_role.items() if len(v) >= 20}
    spread = max(role_means.values()) - min(role_means.values()) if len(role_means) >= 5 else None
    checks.append({"check": "role_balance", "gating": False, "value": spread, "ok": spread is not None and spread <= 8,
                   "rule": "sanity: role means within 8 points (holds by construction with within-role cohorts)", "detail": role_means})
    wins = [s["composite"] for r, s in flat if r["won"] is True]
    losses = [s["composite"] for r, s in flat if r["won"] is False]
    gap = abs(mean(wins) - mean(losses)) if len(wins) >= 20 and len(losses) >= 20 else None
    checks.append({"check": "outcome_balance", "gating": False, "value": gap, "ok": gap is not None and gap <= 8,
                   "rule": "sanity: winners and losers within 8 points (holds by construction with within-outcome cohorts)"})
    checks.append({**_constructed(reference), "gating": False})
    return {"method": METHOD_VERSION, "passed": all(c["ok"] for c in checks if c["gating"]), "checks": checks,
            "matches": len(scored), "rows": len(flat)}


def _quantile(reference, role, metric, q):
    values = reference.values.get((role, "any", metric)) or []
    return values[min(len(values) - 1, int(q * len(values)))] if len(values) >= MIN_COHORT else None


def _profile(reference, role, won, levels):
    row = {"role": role, "won": won}
    for metric, q in levels.items():
        row[metric] = _quantile(reference, role, metric, q)
    return row


def _constructed(reference):
    """A support with strong objective, vision and conversion must outscore a farm-heavy, low-impact carry; a
    low-death, low-participation player must not score highly."""
    hi, lo, mid = 0.85, 0.15, 0.5
    support = _profile(reference, "UTILITY", True, {
        "damage_share": mid, "kill_participation": hi, "cc_per_min": hi, "conversion": hi, "deaths_per_10": mid,
        "dead_share": mid, "building_share": mid, "objective_share": hi, "vision_per_min": hi,
        "wards_killed_per_min": hi, "control_wards_per_min": hi, "gold_diff_10": mid, "cs_diff_10": mid, "xp_diff_10": mid})
    carry = _profile(reference, "BOTTOM", True, {
        "damage_share": mid, "kill_participation": lo, "cc_per_min": lo, "conversion": lo, "deaths_per_10": mid,
        "dead_share": mid, "building_share": lo, "objective_share": lo, "vision_per_min": lo,
        "wards_killed_per_min": lo, "control_wards_per_min": lo, "gold_diff_10": hi, "cs_diff_10": hi, "xp_diff_10": hi})
    passive = _profile(reference, "MIDDLE", False, {
        "damage_share": lo, "kill_participation": 0.05, "cc_per_min": lo, "conversion": lo, "deaths_per_10": 0.02,
        "dead_share": 0.02, "building_share": lo, "objective_share": lo, "vision_per_min": mid,
        "wards_killed_per_min": mid, "control_wards_per_min": mid, "gold_diff_10": mid, "cs_diff_10": mid, "xp_diff_10": mid})
    s, c, p = (score_row(r, reference)["composite"] for r in (support, carry, passive))
    ok = None not in (s, c, p) and s > c and p <= 50
    return {"check": "constructed_cases", "ok": ok, "value": {"support": s, "farm_heavy_carry": c, "low_death_passive": p},
            "rule": "sanity: support built from high cohort quantiles > carry built from low ones; passive player <= 50"}


def models(summaries, cache=None):
    """Validation result and lane-adjustment model over all stored matches, cached on the exact set of matches.

    Both describe the account's data as a whole (the target match is one of hundreds); per-match scoring below still
    uses a reference without the target match, and the adjustment leaves the target match out of champion effects."""
    usable = [s for s in summaries if s.get("contribution")]
    key = hash(tuple(sorted((s.get("match_id"), s.get("started_ms"), len(s["contribution"])) for s in usable)))
    if cache is not None and cache.get("key") == key:
        return cache["value"]
    from riftlab import opponent_adjust
    matches = [s["contribution"] for s in usable]
    reference = Reference([r for rows in matches for r in rows])
    value = {"validation": validate(matches, reference),
             "adjust": opponent_adjust.fit([(s.get("started_ms"), s["contribution"], s.get("participant_id")) for s in usable]),
             "index": {s.get("match_id"): i for i, s in enumerate(usable)}}
    if cache is not None:
        cache.clear()
        cache.update(key=key, value=value)
    return value


def contribution_view(match_id, summaries, *, validation_cache=None):
    """Contribution for every player of one stored match, relative to all other stored matches."""
    from riftlab import opponent_adjust
    target, others = None, []
    for row in summaries:
        rows = row.get("contribution") or []
        if row.get("match_id") == match_id:
            target = rows
        elif rows:
            others.append(rows)
    if not target:
        return {"available": False, "reason": "Contribution is computed for Summoner's Rift games of 15 minutes or more with all ten roles known."}
    reference = Reference([r for rows in others for r in rows])
    fitted = models(summaries, validation_cache)
    validation, adjust_model, match_index = fitted["validation"], fitted["adjust"], fitted["index"].get(match_id)
    players = []
    for row in target:
        scored = score_row(row, reference)
        lane_opp = [q for q in target if q["team_id"] != row["team_id"] and q.get("role") == row.get("role")]
        adjusted = opponent_adjust.adjust(row, lane_opp[0].get("champion") if len(lane_opp) == 1 else None, adjust_model, match_index)
        players.append({"participant_id": row["participant_id"], "team_id": row["team_id"], "role": row["role"],
                        "gold_share": row["gold_share"], "components": scored["components"],
                        "coverage": scored["coverage"],
                        "composite": scored["composite"] if validation["passed"] else None,
                        "provisional": scored["provisional"],
                        "lane": {"gold_diff_10": row.get("gold_diff_10"), "cs_diff_10": row.get("cs_diff_10"),
                                 "jungle_for_10": row.get("jungle_for_10"), "jungle_against_10": row.get("jungle_against_10"),
                                 "adjusted": adjusted}})
    return {"available": True, "method": METHOD_VERSION, "reference_matches": len(others),
            "composite_enabled": validation["passed"], "validation": validation, "players": players,
            "opponent_adjustment": opponent_adjust.public(adjust_model),
            "labels": LABELS, "explain": EXPLAIN,
            "weights": {k: w for k, (w, _) in COMPONENTS.items()},
            "note": ("Percentiles against players in the same role and with the same result in the other matches "
                     "stored for this account. Describes this match only; it is not a skill rating, rank or "
                     "prediction, and it does not measure causal impact.")}
