"""Post-game report for a live session. Uses recorded samples, events, milestones and the historical archive."""

from __future__ import annotations

from statistics import mean

from riftlab.live_milestones import CHECKPOINT_WINDOW_S, death_times, sample_at

PHASE_BOUNDS = (("early", 0, 840), ("mid", 840, 1500), ("late", 1500, None))


def killer_kind(name):
    if not isinstance(name, str):
        return "unknown"
    lowered = name.casefold()
    if lowered.startswith("turret") or "_turret" in lowered:
        return "structure"
    if "minion" in lowered:
        return "minions"
    if lowered.startswith("sru_") or "monster" in lowered:
        return "monster"
    return "enemy champion"


def time_dead(samples):
    """Seconds observed dead: sum of gaps after samples flagged dead, each gap capped at 3 s (approximate)."""
    flagged = [s for s in samples if s.get("is_dead") is not None]
    if not flagged:
        return None
    total = 0.0
    for current, following in zip(flagged, flagged[1:]):
        if current["is_dead"]:
            total += min(3.0, following["t"] - current["t"])
    return round(total)


def phase_farming(samples, end_time, granularity):
    rows = []
    for name, start, finish in PHASE_BOUNDS:
        finish = finish if finish is not None else end_time
        if finish is None or (end_time is not None and end_time <= start):
            continue
        finish = min(finish, end_time) if end_time is not None else finish
        first, last = sample_at(samples, start, window=15), sample_at(samples, finish, window=CHECKPOINT_WINDOW_S)
        if first is None or last is None or None in (first.get("cs"), last.get("cs")) or last["t"] <= first["t"]:
            rows.append({"phase": name, "cs_per_min": None, "reason": "phase boundary not observed"})
            continue
        minutes = (last["t"] - first["t"]) / 60
        gained = last["cs"] - first["cs"]
        rows.append({"phase": name, "cs_per_min": round(gained / minutes, 2), "minutes": round(minutes, 1),
                     "uncertainty": round((granularity - 1) / minutes, 2) if granularity > 1 else 0})
    return rows


def averages(rows):
    def avg(key, transform=lambda row, value: value):
        values = [transform(row, row.get(key)) for row in rows if row.get(key) is not None]
        return {"value": round(mean(values), 2) if values else None, "n": len(values)}
    return {"cs_min": avg("cs_min"), "deaths": avg("deaths"), "kills": avg("kills"),
            "cs_at_10": {"value": round(mean(v), 1) if (v := [r["facts"]["cs_at"].get("10") for r in rows
                                                              if (r.get("facts") or {}).get("cs_at", {}).get("10") is not None]) else None,
                         "n": len(v)}}


def build_report(store, session_id, *, summaries=None, training=None):
    session = store.session(session_id)
    if session is None:
        return None
    samples = store.samples(session_id)
    events = store.events(session_id)
    milestones = store.milestones(session_id)
    granularity = session.get("granularity") or 1
    deaths_events = [{"t": e["t"], "killer": killer_kind(e["data"].get("KillerName")),
                      "assisted": len(e["data"].get("Assisters") or [])} for e in events
                     if e["name"] == "ChampionKill" and e["data"].get("VictimName") and session.get("riot_id")
                     and e["data"]["VictimName"].casefold() in (session["riot_id"].casefold(), session["riot_id"].split("#")[0].casefold())]
    exact, approximate = death_times([{"t": d["t"]} for d in deaths_events], samples)
    end = session.get("end_game_time") or (samples[-1]["t"] if samples else None)
    final = session.get("final") or ({k: samples[-1].get(k) for k in ("cs", "kills", "deaths", "assists", "gold", "level")}
                                     if samples else {})
    checkpoints = []
    for minute in (5, 10, 15, 20, 25, 30):
        if end is not None and end < minute * 60:
            break
        observation = sample_at(samples, minute * 60)
        checkpoints.append({"minute": minute, "cs": observation["cs"] if observation else None,
                            "range": [observation["cs"], observation["cs"] + granularity - 1] if observation and observation.get("cs") is not None else None,
                            "observed_at": observation["t"] if observation else None})
    step = max(1, len(samples) // 240)
    series = [{"t": s["t"], "cs": s.get("cs"), "gold": s.get("gold"), "level": s.get("level")} for s in samples[::step]]
    report = {
        "session": {key: session.get(key) for key in ("id", "state", "reason", "champion", "champion_display", "role",
                                                       "game_mode", "map_number", "practice", "result", "start_wall_ms",
                                                       "end_game_time", "match_id", "goals_source", "block_id", "attempts")},
        "final": {**final, "cs_per_min": round(final["cs"] / (end / 60), 2) if final.get("cs") is not None and end else None,
                  "cs_granularity": granularity, "time_dead_s": time_dead(samples)},
        "milestones": milestones, "checkpoints": checkpoints,
        "phases": phase_farming(samples, end, granularity), "series": series,
        "deaths": [{**d, "phase": "early" if d["t"] < 840 else "mid" if d["t"] < 1500 else "late"} for d in deaths_events]
        + [{"t": t, "killer": "unknown", "approximate": True,
            "phase": "early" if t < 840 else "mid" if t < 1500 else "late"} for t in approximate],
        "samples_recorded": len(samples), "events_recorded": len(events),
        "notes": store.notes(session_id), "reconciliation": session.get("reconciliation"),
    }
    if summaries is not None and session.get("champion"):
        role = session.get("role")
        eligible = [row for row in summaries if row.get("eligible") and row.get("map_id") == 11]
        same_champion = [row for row in eligible if (row.get("champion_name") or "").casefold() == session["champion"].casefold()
                         and (not role or row.get("role") == role) and row["match_id"] != session.get("match_id")]
        recent = [row for row in eligible if (not role or row.get("role") == role) and row["match_id"] != session.get("match_id")][:20]
        best = lambda key: max((row.get(key) for row in eligible if row.get(key) is not None and (not role or row.get("role") == role)
                                and (key != "cs_min" or (row.get("duration_s") or 0) >= 900)), default=None)
        report["history"] = {"champion": averages(same_champion), "recent": averages(recent),
                             "records": {"cs_min": best("cs_min"), "kills": best("kills")},
                             "role": role}
    if training is not None and session.get("role"):
        block = next((b for b in training.get("blocks") or () if b["role"] == session["role"] and not b.get("closed_ms")), None)
        if block:
            report["training_block"] = {"id": block["id"], "name": block["name"], "target_games": block["target_games"],
                                        "completed_games": (block.get("progress") or {}).get("completed_games"),
                                        "includes_this_match": session.get("match_id") in {
                                            m["match_id"] for m in (block.get("progress") or {}).get("matches") or ()}}
    return report
