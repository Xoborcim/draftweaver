"""Role performance profiles (v1.0 G): what this account's stored games show in each of the five roles.

Observed performance, not general skill. For each role:

* experience (games, share of games, first and last game) and the champion pool;
* win rate with a 95% Wilson interval;
* per-metric means with a 95% t interval, a **shrunk estimate** pulled toward the role baseline (all players in that
  role in the same stored matches) with weight n / (n + ``PRIOR``), and the baseline itself, so a 4-game role is not
  read as a strength or weakness;
* contribution component percentiles (``riftlab.contribution``) averaged over the role's games, with consistency
  (spread) of the per-game composite when the composite passed validation;
* a recent-versus-earlier change (``riftlab.insights`` method) where there are enough games.

A role is "established" with at least ``MIN_GAMES`` games; below that every figure is shown but labelled limited.
"""

from __future__ import annotations

from math import sqrt
from statistics import mean, pstdev, stdev

from riftlab import contribution as rcs
from riftlab.insights import _change, _t975, wilson

ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
SR_QUEUES = {400, 420, 430, 440, 490, 700}
MIN_GAMES = 10
PRIOR = 10  # games of weight given to the role baseline when shrinking

# key, label, getter on a summary (own row), getter on a contribution row (baseline), higher is better
METRICS = (
    ("cs_min", "CS per minute", lambda s: s.get("cs_min"), None, True),
    ("deaths_per_10", "Deaths per 10 min", lambda s: s["deaths"] * 600 / s["duration_s"] if s.get("deaths") is not None and s.get("duration_s") else None,
     lambda r: r.get("deaths_per_10"), False),
    ("kill_participation", "Kill participation", lambda s: s.get("kill_participation"), lambda r: r.get("kill_participation"), True),
    ("damage_share", "Team damage share", lambda s: s.get("damage_share"), lambda r: r.get("damage_share"), True),
    ("gold_share", "Team gold share", lambda s: s.get("gold_share"), lambda r: r.get("gold_share"), None),
    ("gold_diff_10", "Gold vs lane opponent at 10:00", lambda s: (_own_row(s) or {}).get("gold_diff_10"), lambda r: r.get("gold_diff_10"), True),
    ("cs_diff_10", "CS vs lane opponent at 10:00", lambda s: (_own_row(s) or {}).get("cs_diff_10"), lambda r: r.get("cs_diff_10"), True),
    ("vision_per_min", "Vision score per minute",
     lambda s: s["vision_score"] * 60 / s["duration_s"] if s.get("vision_score") is not None and s.get("duration_s") else None,
     lambda r: r.get("vision_per_min"), True),
)


def _interval(values):
    n = len(values)
    if n < 2:
        return None
    m, sd = mean(values), stdev(values)
    half = _t975(n - 1) * sd / sqrt(n)
    return {"low": m - half, "high": m + half}


def _own_row(summary):
    rows = summary.get("contribution") or []
    return next((r for r in rows if r["participant_id"] == summary.get("participant_id")), None)


def profiles(summaries, *, validation=None, cache=None):
    games = [s for s in summaries if s.get("eligible", True) and s.get("queue_id") in SR_QUEUES and s.get("role") in ROLES]
    games.sort(key=lambda s: -(s.get("started_ms") or 0))
    # Baselines and reference cohorts use the *other* nine players of each match: the owner's own rows are excluded
    # so the owner is never compared with themselves.
    all_rows = [r for s in games for r in (s.get("contribution") or []) if r["participant_id"] != s.get("participant_id")]
    reference = rcs.Reference(all_rows) if all_rows else None
    if validation is None and reference is not None:
        validation = rcs.models(summaries, cache)["validation"]
    composite_ok = bool(validation and validation.get("passed"))
    out = []
    for role in ROLES:
        mine = [s for s in games if s["role"] == role]
        baseline_rows = [r for r in all_rows if r["role"] == role]
        entry = {"role": role, "games": len(mine), "share": len(mine) / len(games) if games else 0,
                 "established": len(mine) >= MIN_GAMES,
                 "first_ms": min((s.get("started_ms") or 0 for s in mine), default=None),
                 "last_ms": max((s.get("started_ms") or 0 for s in mine), default=None)}
        wins = [s["won"] for s in mine if s.get("won") is not None]
        entry["win_rate"] = wilson(sum(wins), len(wins))
        pool = {}
        for s in mine:
            p = pool.setdefault(s.get("champion_name"), {"champion_name": s.get("champion_name"), "champion_id": s.get("champion_id"), "games": 0, "wins": 0})
            p["games"] += 1
            p["wins"] += 1 if s.get("won") else 0
        entry["champions"] = sorted(pool.values(), key=lambda p: (-p["games"], p["champion_name"] or ""))[:6]
        entry["pool_size"] = len(pool)
        metrics = []
        for key, label, own, base, better in METRICS:
            values = [v for s in mine if (v := own(s)) is not None]
            base_values = [v for r in baseline_rows if (v := base(r)) is not None] if base else []
            baseline = mean(base_values) if len(base_values) >= rcs.MIN_COHORT else None
            row = {"metric": key, "label": label, "n": len(values), "higher_is_better": better,
                   "mean": mean(values) if values else None, "interval": _interval(values), "baseline": baseline,
                   "baseline_n": len(base_values)}
            if values and baseline is not None:
                row["shrunk"] = (len(values) * row["mean"] + PRIOR * baseline) / (len(values) + PRIOR)
            metrics.append(row)
        entry["metrics"] = metrics
        components, composites = {}, []
        if reference is not None:
            for s in mine:
                row = _own_row(s)
                if not row:
                    continue
                scored = rcs.score_row(row, reference)
                for name, c in scored["components"].items():
                    components.setdefault(name, []).append(c["score"])
                if scored["composite"] is not None:
                    composites.append(scored["composite"])
        entry["contribution"] = {
            "components": {k: {"mean": mean(v), "n": len(v), "interval": _interval(v)} for k, v in components.items()},
            "composite": ({"mean": mean(composites), "n": len(composites), "interval": _interval(composites),
                           "spread": pstdev(composites) if len(composites) >= 2 else None} if composite_ok and composites else None),
        }
        entry["changes"] = [_change(label, key, own, better, mine) for key, label, own, _, better in METRICS
                            if key in ("cs_min", "deaths_per_10", "kill_participation", "damage_share") and better is not None]
        out.append(entry)
    return {"games": len(games), "roles": out, "minimum_games": MIN_GAMES, "prior_games": PRIOR,
            "composite_enabled": composite_ok, "labels": rcs.LABELS,
            "note": ("Observed in the games stored for this account; not a measure of general skill. Shrunk values pull "
                     f"each role's average toward the typical value for that role in the same matches, with the weight "
                     f"of {PRIOR} games, so small samples are not over-read.")}
