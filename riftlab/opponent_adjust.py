"""Opponent- and context-adjusted laning (v1.0 H), from match and timeline data only.

No rank of anyone is used or estimated. The question is narrow: how much of a player's gold and CS difference to their
lane opponent at 10:00 is explained by observable context they did not control?

* **Champion matchup:** each champion's average lane difference in this role across the *training* games (shrunk
  toward zero with ``PRIOR`` games), own champion minus opponent champion.
* **Jungle involvement:** takedowns before 10:00 on the lane opponent with the player's jungler involved, and on the
  player with the enemy jungler involved (timeline kill events).

A linear model per target (gold and CS difference) with role intercepts is fitted on the earlier ``TRAIN_SHARE`` of
games by start time and evaluated on the later games. It is **used only if** it beats the role-average baseline out of
sample by at least ``MIN_GAIN`` in R² with at least ``MIN_TEST`` held-out rows. Otherwise the raw differences are
shown and the evaluation says why. The adjusted value is the raw difference minus the part the context predicts.
"""

from __future__ import annotations

from statistics import mean

TARGETS = ("gold_diff_10", "cs_diff_10")
LANE_ROLES = ("TOP", "MIDDLE", "BOTTOM", "UTILITY")
TRAIN_SHARE = 0.7
PRIOR = 20
MIN_TEST, MIN_GAIN = 100, 0.02
METHOD = "oa-1"


def _rows(matches):
    """matches: [(started_ms, rows)] -> lane rows with a target, the opponent's champion and jungle counts."""
    out = []
    for started, rows in matches:
        for r in rows:
            if r.get("role") not in LANE_ROLES or r.get("jungle_for_10") is None:
                continue
            opp = [q for q in rows if q["team_id"] != r["team_id"] and q.get("role") == r["role"]]
            if len(opp) != 1:
                continue
            out.append({**r, "opponent_champion": opp[0].get("champion"), "started_ms": started or 0})
    return out


def _champion_effects(train, target):
    sums = {}
    for r in train:
        if r.get(target) is None or not r.get("champion"):
            continue
        s = sums.setdefault((r["role"], r["champion"]), [0.0, 0])
        s[0] += r[target]
        s[1] += 1
    return {k: total / (n + PRIOR) for k, (total, n) in sums.items()}  # shrunk toward 0


def _features(r, effects):
    matchup = effects.get((r["role"], r.get("champion")), 0.0) - effects.get((r["role"], r.get("opponent_champion")), 0.0)
    return [1.0 if r["role"] == role else 0.0 for role in LANE_ROLES] + [matchup, r["jungle_for_10"], r["jungle_against_10"]]


def _solve(x, y, ridge=1e-6):
    """Least squares via normal equations (small k) with a tiny ridge for stability."""
    k = len(x[0])
    a = [[sum(row[i] * row[j] for row in x) + (ridge if i == j else 0.0) for j in range(k)] for i in range(k)]
    b = [sum(row[i] * yy for row, yy in zip(x, y)) for i in range(k)]
    for col in range(k):  # Gauss-Jordan
        pivot = max(range(col, k), key=lambda r: abs(a[r][col]))
        a[col], a[pivot], b[col], b[pivot] = a[pivot], a[col], b[pivot], b[col]
        if abs(a[col][col]) < 1e-12:
            continue
        for r in range(k):
            if r != col:
                f = a[r][col] / a[col][col]
                a[r] = [v - f * w for v, w in zip(a[r], a[col])]
                b[r] -= f * b[col]
    return [b[i] / a[i][i] if abs(a[i][i]) > 1e-12 else 0.0 for i in range(k)]


def _r2(y, pred):
    m = mean(y)
    total = sum((v - m) ** 2 for v in y)
    return 1 - sum((v - p) ** 2 for v, p in zip(y, pred)) / total if total else 0.0


def fit(matches):
    """Fit and evaluate both targets. Returns a model dict with per-target coefficients and evaluation."""
    rows = sorted(_rows(matches), key=lambda r: r["started_ms"])
    cut = int(len(rows) * TRAIN_SHARE)
    train, test = rows[:cut], rows[cut:]
    model = {"method": METHOD, "rows": len(rows), "train": len(train), "test": len(test), "targets": {}}
    for target in TARGETS:
        tr = [r for r in train if r.get(target) is not None]
        te = [r for r in test if r.get(target) is not None]
        entry = {"usable": False, "test_rows": len(te)}
        if len(tr) >= 50 and len(te) >= 1:
            effects = _champion_effects(tr, target)
            coef = _solve([_features(r, effects) for r in tr], [r[target] for r in tr])
            role_mean = {role: mean([r[target] for r in tr if r["role"] == role] or [0.0]) for role in LANE_ROLES}
            y = [r[target] for r in te]
            pred = [sum(c * f for c, f in zip(coef, _features(r, effects))) for r in te]
            base = [role_mean[r["role"]] for r in te]
            r2_model, r2_base = _r2(y, pred), _r2(y, base)
            entry.update(r2_model=r2_model, r2_baseline=r2_base, gain=r2_model - r2_base,
                         coefficients={"matchup": coef[len(LANE_ROLES)], "jungle_for": coef[len(LANE_ROLES) + 1],
                                       "jungle_against": coef[len(LANE_ROLES) + 2]})
            entry["usable"] = len(te) >= MIN_TEST and entry["gain"] >= MIN_GAIN
            # Refit on all rows for use (evaluation above is the out-of-sample evidence).
            everything = [r for r in rows if r.get(target) is not None]
            all_effects = _champion_effects(everything, target)
            entry["_effects"], entry["_coef"] = all_effects, _solve([_features(r, all_effects) for r in everything],
                                                                     [r[target] for r in everything])
            entry["_role_mean"] = {role: mean([r[target] for r in everything if r["role"] == role] or [0.0]) for role in LANE_ROLES}
        entry["reason"] = ("passed" if entry["usable"] else
                           f"needs at least {MIN_TEST} held-out rows" if len(te) < MIN_TEST else
                           f"held-out R² gain over the role average below {MIN_GAIN}")
        model["targets"][target] = entry
    return model


def adjust(row, opponent_champion, model):
    """Adjusted lane differences for one player row (None where the model is not usable or inputs are missing)."""
    out = {}
    r = {**row, "opponent_champion": opponent_champion}
    for target, entry in model["targets"].items():
        if not entry.get("usable") or row.get(target) is None or row.get("jungle_for_10") is None or row.get("role") not in LANE_ROLES:
            out[target] = None
            continue
        predicted = sum(c * f for c, f in zip(entry["_coef"], _features(r, entry["_effects"])))
        out[target] = row[target] - (predicted - entry["_role_mean"][row["role"]])
    return out


def public(model):
    """The model's evaluation without internal tables (for API responses)."""
    return {**{k: v for k, v in model.items() if k != "targets"},
            "targets": {t: {k: v for k, v in e.items() if not k.startswith("_")} for t, e in model["targets"].items()}}
