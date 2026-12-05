"""Recurring strengths and weaknesses across a player's own games (v1.0 requirements A, L).

Evidence rules, so the coaching never rests on a small sample:

* Only eligible Summoner's Rift games (no remakes, no ARAM or Arena) count, for one role at a time when a role is
  given; the most recent ``WINDOW`` games are used.
* A *pattern* is a yes/no fact per game (for example "died before 10:00"). It is reported as recurring only when it
  has at least ``MIN_GAMES`` measurable games and the lower bound of the 95% Wilson interval of its rate is above
  ``RECURRING`` (a third of games). Its observed rate, interval and game count are always returned.
* Each finding names the goal it maps to in the local training system, with a target set a realistic step from the
  player's own recent value (never a population "ideal").
* *Change* compares the last ``RECENT`` games with the ``BASELINE`` games before them. It is labelled a likely real
  change only when the 95% interval of the difference excludes zero; otherwise it is "within normal variation".

Nothing here is a skill rating or a rank estimate: every figure describes the player's own stored games.
"""

from __future__ import annotations

from math import sqrt
from statistics import mean, median, stdev

SR_QUEUES = {400, 420, 430, 440, 490}
WINDOW = 40
MIN_GAMES = 10
RECURRING = 1 / 3
RECENT, BASELINE = 10, 20
Z = 1.96


def wilson(successes, n):
    if n == 0:
        return None
    p = successes / n
    centre = (p + Z * Z / (2 * n)) / (1 + Z * Z / n)
    half = Z * sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / (1 + Z * Z / n)
    return {"rate": p, "low": max(0.0, centre - half), "high": min(1.0, centre + half), "n": n, "count": successes}


def _facts(row):
    return row.get("facts") or {}


def _cs_drop(row):
    """Mid-game farming relative to early farming: CS per minute 15→25 divided by CS per minute 0→15."""
    cs = _facts(row).get("cs_at") or {}
    early, late = cs.get("15"), cs.get("25")
    if early is None or late is None or early <= 0:
        return None
    return ((late - early) / 10) / (early / 15)


def _lead_lost(row):
    gold = _facts(row).get("gold_diff_at_10")
    if gold is None or gold <= 500 or row.get("won") is None:
        return None  # only games with a clear lane lead are measurable
    return row["won"] is False


# key, text, predicate (True = pattern present, None = not measurable), goal suggestion
PATTERNS = (
    ("early_deaths", "Dying before 10:00",
     lambda r: None if _facts(r).get("early_deaths") is None else _facts(r)["early_deaths"] > 0,
     "deathless_before_10_rate"),
    ("lane_cs_deficit", "Behind your lane opponent by 10+ CS at 10:00",
     lambda r: None if _facts(r).get("cs_diff_at_10") is None else _facts(r)["cs_diff_at_10"] <= -10, "cs_10"),
    ("lane_gold_deficit", "Behind your lane opponent by 500+ gold at 10:00",
     lambda r: None if _facts(r).get("gold_diff_at_10") is None else _facts(r)["gold_diff_at_10"] <= -500, "cs_10"),
    ("midgame_cs_decline", "Farming drops by more than a quarter after 15:00",
     lambda r: None if _cs_drop(r) is None else _cs_drop(r) < 0.75, "cs_per_minute"),
    ("midgame_deaths", "Three or more deaths per 10 minutes between 14:00 and 25:00",
     lambda r: None if not _facts(r).get("mid_minutes") or _facts(r).get("mid_deaths") is None
     else _facts(r)["mid_deaths"] * 10 / _facts(r)["mid_minutes"] >= 3, "mid_deaths_per_10"),
    ("lead_not_converted", "Losing after a 500+ gold lane lead at 10:00", _lead_lost, None),
)

METRICS = (  # numeric trends: key, label, getter, higher is better
    ("cs_min", "CS per minute", lambda r: r.get("cs_min"), True),
    ("deaths", "Deaths", lambda r: r.get("deaths"), False),
    ("cs_10", "CS at 10:00", lambda r: (_facts(r).get("cs_at") or {}).get("10"), True),
    ("gold_diff_at_10", "Gold difference at 10:00", lambda r: _facts(r).get("gold_diff_at_10"), True),
    ("kill_participation", "Kill participation", lambda r: r.get("kill_participation"), True),
    ("vision_per_min", "Vision score per minute",
     lambda r: r["vision_score"] / (r["duration_s"] / 60) if r.get("vision_score") is not None and r.get("duration_s") else None, True),
)


def _games(summaries, role=None, queue=None):
    rows = [r for r in summaries if r.get("eligible", True) and r.get("queue_id") in SR_QUEUES
            and (role is None or r.get("role") == role) and (queue is None or r.get("queue_id") == queue)]
    return sorted(rows, key=lambda r: -(r.get("started_ms") or 0))


def _goal(goal, rows):
    """A realistic next target from the player's own recent values (one step, not an ideal)."""
    if goal == "deathless_before_10_rate":
        known = [r for r in rows if _facts(r).get("early_deaths") is not None]
        if not known:
            return None
        current = sum(_facts(r)["early_deaths"] == 0 for r in known) / len(known)
        return {"goal": goal, "current": round(current, 2), "target": round(min(0.9, current + 0.15), 2)}
    if goal == "cs_10":
        values = sorted(v for r in rows if (v := (_facts(r).get("cs_at") or {}).get("10")) is not None)
        if len(values) < MIN_GAMES:
            return None
        return {"goal": goal, "current": median(values), "target": values[int(len(values) * 0.75)]}
    if goal == "cs_per_minute":
        values = sorted(r["cs_min"] for r in rows if r.get("cs_min") is not None)
        if len(values) < MIN_GAMES:
            return None
        return {"goal": goal, "current": round(median(values), 1), "target": round(values[int(len(values) * 0.75)], 1)}
    if goal == "mid_deaths_per_10":
        values = sorted(_facts(r)["mid_deaths"] * 10 / _facts(r)["mid_minutes"] for r in rows
                        if _facts(r).get("mid_minutes") and _facts(r).get("mid_deaths") is not None)
        if len(values) < MIN_GAMES:
            return None
        return {"goal": goal, "current": round(median(values), 1), "target": round(max(1.0, values[int(len(values) * 0.25)]), 1)}
    return None


def _t975(df):
    """Two-sided 95% t critical value (table for small df, normal limit beyond)."""
    table = {1: 12.71, 2: 4.30, 3: 3.18, 4: 2.78, 5: 2.57, 6: 2.45, 7: 2.36, 8: 2.31, 9: 2.26, 10: 2.23, 12: 2.18,
             15: 2.13, 20: 2.09, 25: 2.06, 30: 2.04, 40: 2.02, 60: 2.00, 120: 1.98}
    for limit in sorted(table):
        if df <= limit:
            return table[limit]
    return Z


def _change(label, key, getter, better, rows):
    recent = [v for r in rows[:RECENT] if (v := getter(r)) is not None]
    before = [v for r in rows[RECENT:RECENT + BASELINE] if (v := getter(r)) is not None]
    if len(recent) < 5 or len(before) < MIN_GAMES:
        return {"metric": key, "label": label, "state": "insufficient", "recent_n": len(recent), "baseline_n": len(before)}
    diff = mean(recent) - mean(before)
    va, vb = stdev(recent) ** 2 / len(recent), stdev(before) ** 2 / len(before)
    se = sqrt(va + vb) or 1e-9
    # Welch's t interval: Welch–Satterthwaite degrees of freedom and a t critical value (z understates the width
    # with 10 recent games and would call noise a change too often).
    df = (va + vb) ** 2 / ((va ** 2 / (len(recent) - 1)) + (vb ** 2 / (len(before) - 1))) if va + vb else 1e9
    t = _t975(df)
    low, high = diff - t * se, diff + t * se
    real = low > 0 or high < 0
    improved = (diff > 0) == better
    return {"metric": key, "label": label, "recent": mean(recent), "baseline": mean(before), "difference": diff,
            "low": low, "high": high, "recent_n": len(recent), "baseline_n": len(before),
            "state": ("improved" if improved else "declined") if real else "within_normal_variation"}


# Resource efficiency (v1.0 A): what the player does with the resources they receive, compared with the players in
# the same role in the same matches (their opponents and, in other games, other teams' players; never the owner).
EFFICIENCY = (
    ("gold_per_min", "Gold per minute", lambda r: r.get("gold_per_min")),
    ("damage_per_1k_gold", "Champion damage per 1,000 gold", lambda r: r.get("damage_per_1k_gold")),
    ("gold_share", "Share of team gold", lambda r: r.get("gold_share")),
    ("damage_share", "Share of team champion damage", lambda r: r.get("damage_share")),
    ("damage_to_gold_share", "Damage share ÷ gold share",
     lambda r: r["damage_share"] / r["gold_share"] if r.get("damage_share") is not None and r.get("gold_share") else None),
)
EFFICIENCY_MIN_BASELINE = 30


def _mean_interval(values):
    if len(values) < 2:
        return None
    m, half = mean(values), _t975(len(values) - 1) * stdev(values) / sqrt(len(values))
    return {"low": m - half, "high": m + half}


def efficiency(summaries, *, role=None, queue=None):
    """Own values over the recent window with a 95% t interval, next to the same-role players in the same matches.
    'above'/'below' only when the interval excludes that baseline; otherwise 'typical'."""
    window = _games(summaries, role, queue)[:WINDOW]
    out = []
    for key, label, getter in EFFICIENCY:
        own, base = [], []
        for s in window:
            rows = s.get("contribution") or []
            mine = next((r for r in rows if r.get("participant_id") == s.get("participant_id")), None)
            if not mine or mine.get("role") is None:
                continue
            if (v := getter(mine)) is not None:
                own.append(v)
            base += [v for r in rows if r is not mine and r.get("role") == mine["role"] and (v := getter(r)) is not None]
        interval = _mean_interval(own)
        baseline = mean(base) if len(base) >= EFFICIENCY_MIN_BASELINE else None
        state = ("insufficient" if len(own) < MIN_GAMES or interval is None or baseline is None else
                 "above" if interval["low"] > baseline else "below" if interval["high"] < baseline else "typical")
        out.append({"metric": key, "label": label, "n": len(own), "mean": mean(own) if own else None,
                    "interval": interval, "baseline": baseline, "baseline_n": len(base), "state": state})
    return {"games": len(window), "metrics": out,
            "note": ("Compared with the players in your role in the same stored matches. A higher share of resources "
                     "is not better in itself; damage per gold and damage share relative to gold share show what "
                     "the resources turned into. Above or below is said only when the 95% interval of your recent "
                     "average excludes the comparison average (at least 30 comparison rows, treated as fixed).")}


def insights(summaries, *, role=None, queue=None):
    rows = _games(summaries, role, queue)
    window = rows[:WINDOW]
    patterns, strengths = [], []
    for key, text, predicate, goal in PATTERNS:
        values = [v for r in window if (v := predicate(r)) is not None]
        interval = wilson(sum(values), len(values))
        entry = {"pattern": key, "label": text, "games": len(values), "interval": interval,
                 "recurring": bool(interval and len(values) >= MIN_GAMES and interval["low"] > RECURRING),
                 "rare": bool(interval and len(values) >= MIN_GAMES and interval["high"] < 0.15)}
        if entry["recurring"] and goal:
            entry["suggested_goal"] = _goal(goal, window)
        patterns.append(entry)
        if entry["rare"]:
            strengths.append({"pattern": key, "text": f"Rarely: {text.lower()} ({interval['count']} of {len(values)} games)."})
    return {
        "games": len(window), "role": role, "queue": queue, "window": WINDOW, "minimum_games": MIN_GAMES,
        "enough_data": len(window) >= MIN_GAMES,
        "weaknesses": [p for p in patterns if p["recurring"]],
        "strengths": strengths,
        "patterns": patterns,
        "changes": [_change(label, key, getter, better, rows) for key, label, getter, better in METRICS],
        "efficiency": efficiency(summaries, role=role, queue=queue),
        "method": ("Recurring = at least 10 measurable games and a 95% Wilson lower bound above one third. Changes "
                   "compare your last 10 games with the 20 before; 'likely real' only when the 95% Welch "
                   "t interval of the difference excludes zero."),
    }
