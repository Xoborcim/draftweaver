"""Live training milestone engine.

All times are game-clock seconds (Live Client ``gameTime``), never wall-clock time. A milestone moves from
``pending`` to exactly one decided state and is never reopened:

* ``achieved`` / ``missed`` — decided from recorded observations.
* ``uncertain`` — observations exist but cannot decide (for example coarse CS reporting straddles the target, or a
  sampling gap covers the checkpoint). Uncertain milestones are re-decided only by post-game reconciliation with
  the official Match-V5 timeline.
* ``void`` — not applicable (remake, unsupported mode, game ended before the checkpoint).

Checkpoint and interval milestones decide as soon as the outcome is certain (25 CS reached at 4:40 is achieved at
4:40; a death at 7:12 misses "deathless first 10 minutes" immediately, and a death at 12:00 cannot affect it).
Final-match milestones (CS per minute, total deaths, phase farming, personal records) are decided only after the
game ends.
"""

from __future__ import annotations

from dataclasses import dataclass

CHECKPOINT_WINDOW_S = 5.0     # a checkpoint observation must be recorded within 5 s before the checkpoint
PHASES = {"early": (0, 14 * 60), "mid": (14 * 60, 25 * 60)}
REMAKE_BEFORE_S = 300

# Default training goals per lane (editable; saved goal versions replace them). Laners farm minions, junglers farm
# camps (lower counts), supports have no CS goals. ``deathless_before_10_rate`` is the share of games without a death
# before 10:00 over a training block.
LANE_TARGETS = {
    "TOP": {"cs_5": 28, "cs_10": 65, "cs_15": 105, "cs_20": 140, "cs_25": 170, "cs_30": 200,
            "cs_per_minute": 6.8, "deaths_per_game": 5, "deathless_before_10_rate": 0.5, "mid_deaths_per_10": 2},
    "JUNGLE": {"cs_5": 22, "cs_10": 50, "cs_15": 85, "cs_20": 115, "cs_25": 140, "cs_30": 165,
               "cs_per_minute": 5.5, "deaths_per_game": 5, "deathless_before_10_rate": 0.5, "mid_deaths_per_10": 2},
    "MIDDLE": {"cs_5": 28, "cs_10": 65, "cs_15": 105, "cs_20": 140, "cs_25": 170, "cs_30": 200,
               "cs_per_minute": 6.8, "deaths_per_game": 5, "deathless_before_10_rate": 0.5, "mid_deaths_per_10": 2},
    "BOTTOM": {"cs_5": 25, "cs_10": 60, "cs_15": 100, "cs_20": 135, "cs_25": 165, "cs_30": 195,
               "cs_per_minute": 6.5, "deaths_per_game": 6, "deathless_before_10_rate": 0.45, "mid_deaths_per_10": 2},
    "UTILITY": {"deaths_per_game": 6, "deathless_before_10_rate": 0.45, "mid_deaths_per_10": 2},
}
# Live presets (used only when a lane has no saved goal version): in a single game the deathless goal is all or nothing.
PRESETS = {role: {**{k: v for k, v in goals.items() if k != "mid_deaths_per_10"}, "deathless_before_10_rate": 1}
           for role, goals in LANE_TARGETS.items()}
LABELS = {
    "cs_per_minute": "CS per minute", "deaths_per_game": "Final deaths", "deathless_before_10_rate": "Deathless first 10:00",
    "mid_deaths_per_10": "Mid-game deaths per 10 min", "early_cs_per_minute": "Early-game CS per minute (0–14)",
    "mid_cs_per_minute": "Mid-game CS per minute (14–25)", "record_cs_per_minute": "Personal record: CS per minute",
    "record_kills": "Personal record: kills",
}


@dataclass(frozen=True)
class Definition:
    key: str
    label: str
    kind: str          # checkpoint | interval | final | phase | record
    target: float | None
    at: float | None = None  # decision time in game seconds for checkpoint/interval/phase


def definitions(goals: dict, *, farming=True, records: dict | None = None):
    result = []
    for key, target in sorted(goals.items()):
        if key.startswith("cs_") and key[3:].isdigit():
            if farming:
                minute = int(key[3:])
                result.append(Definition(key, f"{target:g} CS by {minute}:00", "checkpoint", float(target), minute * 60.0))
        elif key == "deathless_before_10_rate" and target:
            result.append(Definition("deathless_10", LABELS[key], "interval", None, 600.0))
        elif key == "cs_per_minute" and farming:
            result.append(Definition(key, f"{target:g} CS per minute", "final", float(target)))
        elif key == "deaths_per_game":
            result.append(Definition(key, f"{target:g} or fewer deaths", "final", float(target)))
        elif key == "mid_deaths_per_10":
            result.append(Definition(key, LABELS[key] + f" below {target:g}", "final", float(target)))
        elif key in ("early_cs_per_minute", "mid_cs_per_minute") and farming:
            phase = key.split("_")[0]
            result.append(Definition(key, LABELS[key] + f" ≥ {target:g}", "phase", float(target), float(PHASES[phase][1])))
    for key, best in (records or {}).items():
        if best is not None and (farming or key != "record_cs_per_minute"):
            result.append(Definition(key, LABELS.get(key, key), "record", float(best)))
    return result


CONSERVATIVE_BAND = 10   # worst-case band used while precision is unverified; a bound, not an assumption
COARSE_EVIDENCE = 10     # increases needed before a session's readings are called "consistent with steps of 10"


def cs_precision(values):
    """Classify live CS reporting precision from the ordered CS readings of one session.

    * ``unit_observed`` — a reading that is not a multiple of 10 proves single-CS precision for this session.
    * ``coarse_observed`` — at least 10 increases, every reading a multiple of 10 (consistent with steps of 10).
    * ``unverified`` — not enough evidence either way.

    Milestones use an exact value only for ``unit_observed``; otherwise they use a conservative 10-CS band so that
    nothing is decided with false precision. None of these states is "verified" for the game client in general.
    """
    readings = [v for v in values if v is not None]
    increases = sum(b > a for a, b in zip(readings, readings[1:]))
    if any(v % 10 for v in readings):
        return {"status": "unit_observed", "band": 1, "increases": increases}
    if increases >= COARSE_EVIDENCE:
        return {"status": "coarse_observed", "band": CONSERVATIVE_BAND, "increases": increases}
    return {"status": "unverified", "band": CONSERVATIVE_BAND, "increases": increases}


def cs_bounds(cs, granularity):
    """Live creep score can be reported in coarse steps. Return the [low, high] range consistent with a report."""
    return (cs, cs + max(1, granularity) - 1) if cs is not None else (None, None)


def decide_threshold(low, high, target, *, higher_is_better=True):
    if low is None:
        return "uncertain"
    if higher_is_better:
        return "achieved" if low >= target else "missed" if high < target else "uncertain"
    return "achieved" if high <= target else "missed" if low > target else "uncertain"


def sample_at(samples, at, window=CHECKPOINT_WINDOW_S):
    """Latest sample at or before ``at`` and no older than ``window`` seconds, else None."""
    best = None
    for sample in samples:
        if sample["t"] > at:
            break
        best = sample
    return best if best is not None and at - best["t"] <= window else None


def death_times(deaths, samples):
    """Death times from ChampionKill events; sampled deaths-count increases fill gaps as approximate times."""
    times = sorted(death["t"] for death in deaths)
    approximate = []
    previous = None
    for sample in samples:
        count = sample.get("deaths")
        if count is None:
            continue
        if previous is not None and count > previous[1]:
            known = sum(previous[0] < t <= sample["t"] for t in times)
            for _ in range(count - previous[1] - known):
                approximate.append(sample["t"])  # upper bound: the death happened at or before this sample
        previous = (sample["t"], count)
    return times, approximate


def evaluate(defs, current: dict, samples, deaths, *, now, ended=False, end_time=None, result=None,
             granularity=1, final_stats=None):
    """Return {key: (state, observed, detail)} for milestones whose state changes. ``current`` maps key → state."""
    changes = {}
    remake = ended and end_time is not None and end_time < REMAKE_BEFORE_S
    exact, approximate = death_times(deaths, samples)
    for definition in defs:
        state = current.get(definition.key, "pending")
        if state != "pending":
            continue
        if remake:
            changes[definition.key] = ("void", None, {"reason": "remake"})
            continue
        if definition.kind == "checkpoint":
            reached = next((s for s in samples if s["t"] <= definition.at and s.get("cs") is not None
                            and s["cs"] >= definition.target), None)
            if reached is not None:
                changes[definition.key] = ("achieved", reached["cs"], {"at": reached["t"]})
            elif now >= definition.at:
                observation = sample_at(samples, definition.at)
                if observation is None or observation.get("cs") is None:
                    changes[definition.key] = ("uncertain", None, {"reason": "no observation within 5 s of the checkpoint"})
                else:
                    low, high = cs_bounds(observation["cs"], granularity)
                    outcome = decide_threshold(low, high, definition.target)
                    changes[definition.key] = (outcome, observation["cs"], {"at": observation["t"], "range": [low, high]})
            elif ended:
                changes[definition.key] = ("void", None, {"reason": "game ended before the checkpoint"})
        elif definition.kind == "interval":
            early = [t for t in exact if t < definition.at]
            early_approx = [t for t in approximate if t <= definition.at]
            if early or early_approx:
                changes[definition.key] = ("missed", len(early) + len(early_approx), {"first_death": min(early + early_approx)})
            elif now >= definition.at:
                covered = sample_at(samples, definition.at, window=CHECKPOINT_WINDOW_S) is not None
                deaths_then = (sample_at(samples, definition.at, window=10**9) or {}).get("deaths")
                if covered and deaths_then == 0:
                    changes[definition.key] = ("achieved", 0, {"at": definition.at})
                elif deaths_then and deaths_then > 0:
                    changes[definition.key] = ("missed", deaths_then, {})
                else:
                    changes[definition.key] = ("uncertain", None, {"reason": "no observation at 10:00"})
            elif ended:
                changes[definition.key] = ("void", None, {"reason": "game ended before 10:00"})
        elif definition.kind == "phase":
            start, finish = PHASES[definition.key.split("_")[0]]
            if now < finish and not ended:
                continue
            first, last = sample_at(samples, start, window=15), sample_at(samples, finish, window=CHECKPOINT_WINDOW_S)
            if ended and (end_time or 0) < finish:
                changes[definition.key] = ("void", None, {"reason": "game ended before the phase finished"})
            elif first is None or last is None or first.get("cs") is None or last.get("cs") is None:
                changes[definition.key] = ("uncertain", None, {"reason": "phase boundary not observed"})
            else:
                minutes = (last["t"] - max(first["t"], start)) / 60
                low = (last["cs"] - (first["cs"] + granularity - 1)) / minutes
                high = (last["cs"] + granularity - 1 - first["cs"]) / minutes
                changes[definition.key] = (decide_threshold(low, high, definition.target), round((low + high) / 2, 2),
                                           {"range": [round(low, 2), round(high, 2)]})
        elif definition.kind in ("final", "record") and ended:
            stats = final_stats or {}
            minutes = (end_time or 0) / 60
            if definition.key in ("cs_per_minute", "record_cs_per_minute"):
                cs = stats.get("cs")
                if cs is None or minutes <= 0:
                    changes[definition.key] = ("uncertain", None, {"reason": "final CS unavailable"})
                    continue
                low, high = cs / minutes, (cs + granularity - 1) / minutes
                if definition.kind == "record":
                    outcome = "achieved" if low > definition.target else "missed" if high <= definition.target else "uncertain"
                else:
                    outcome = decide_threshold(low, high, definition.target)
                changes[definition.key] = (outcome, round(low, 2), {"range": [round(low, 2), round(high, 2)]})
            elif definition.key == "deaths_per_game":
                count = stats.get("deaths")
                changes[definition.key] = ("uncertain", None, {}) if count is None else \
                    ("achieved" if count <= definition.target else "missed", count, {})
            elif definition.key == "mid_deaths_per_10":
                start, finish = PHASES["mid"]
                exposure = (min(end_time or 0, finish) - start) / 60
                if exposure <= 0:
                    changes[definition.key] = ("void", None, {"reason": "game ended before 14:00"})
                    continue
                count = sum(start <= t < finish for t in exact)
                rate = count * 10 / exposure
                changes[definition.key] = ("achieved" if rate < definition.target else "missed", round(rate, 2),
                                           {"deaths": count, "minutes": round(exposure, 1)})
            elif definition.key == "record_kills":
                kills = stats.get("kills")
                changes[definition.key] = ("uncertain", None, {}) if kills is None else \
                    ("achieved" if kills > definition.target else "missed", kills, {})
    return changes


def progress(defs, samples, *, now, granularity=1, deaths=()):
    """Non-awarding live progress for display (current value versus target)."""
    last = samples[-1] if samples else {}
    minutes = now / 60
    cs = last.get("cs")
    rows = {}
    for definition in defs:
        if definition.kind == "checkpoint":
            rows[definition.key] = {"current": cs, "target": definition.target, "remaining_s": max(0, definition.at - now)}
        elif definition.key == "cs_per_minute":
            rows[definition.key] = {"current": round(cs / minutes, 2) if cs is not None and now >= 60 else None,
                                    "target": definition.target, "provisional": True}
        elif definition.key == "deaths_per_game":
            rows[definition.key] = {"current": last.get("deaths"), "target": definition.target, "provisional": True}
        elif definition.key == "deathless_10":
            rows[definition.key] = {"current": last.get("deaths") if now < 600 else None, "remaining_s": max(0, 600 - now)}
    return rows
