"""Opponent- and context-adjusted laning (v1.0 H), from match and timeline data only.

No rank of anyone is used or estimated. The question is narrow: how much of a player's gold and CS difference to their
lane opponent at 10:00 is explained by observable context they did not control?

* **Champion matchup:** each champion's average lane difference in that role, shrunk toward zero with ``PRIOR`` games,
  own champion minus opponent champion. Champion averages never include the owner's own rows (otherwise the owner's
  laning would be "adjusted away" as a champion effect) and never include the match being scored (leave-one-match-out),
  so a row's own outcome never enters its own feature.
* **Jungle involvement:** takedowns before 10:00 on the lane opponent with the player's jungler involved, and on the
  player with the enemy jungler involved (timeline kill events).

A linear model per target with role intercepts is fitted on the earlier ``TRAIN_SHARE`` of **matches** by start time
and evaluated on the later matches. It is used only if it beats the role-average baseline out of sample by at least
``MIN_GAIN`` in R² with at least ``MIN_TEST_MATCHES`` held-out matches. Otherwise the raw differences are shown with
the reason. The adjusted value is the raw difference minus the part the context predicts.
"""

from __future__ import annotations

from statistics import mean

TARGETS = ("gold_diff_10", "cs_diff_10")
LANE_ROLES = ("TOP", "MIDDLE", "BOTTOM", "UTILITY")
TRAIN_SHARE = 0.7
PRIOR = 20
MIN_TEST_MATCHES, MIN_GAIN = 30, 0.02
METHOD = "oa-2"


def _rows(matches):
    """matches: [(started_ms, rows, owner_participant_id or None)] -> lane rows with opponent champion and match key."""
    out = []
    for index, (started, rows, owner) in enumerate(matches):
        for r in rows:
            if r.get("role") not in LANE_ROLES or r.get("jungle_for_10") is None or r.get("jungle_against_10") is None:
                continue
            opp = [q for q in rows if q["team_id"] != r["team_id"] and q.get("role") == r["role"]]
            if len(opp) != 1:
                continue
            out.append({**r, "opponent_champion": opp[0].get("champion"), "started_ms": started or 0, "match": index,
                        "owner": owner is not None and r["participant_id"] == owner})
    return out


def _sums(rows, target):
    """(role, champion) -> {match: [total, n]} over non-owner rows, so a match's contribution can be removed."""
    sums = {}
    for r in rows:
        if r.get(target) is None or not r.get("champion") or r["owner"]:
            continue
        per = sums.setdefault((r["role"], r["champion"]), {})
        cell = per.setdefault(r["match"], [0.0, 0])
        cell[0] += r[target]
        cell[1] += 1
    return {k: {"by_match": v, "total": sum(c[0] for c in v.values()), "n": sum(c[1] for c in v.values())} for k, v in sums.items()}


def _effect(sums, role, champion, exclude_match):
    cell = sums.get((role, champion))
    if not cell:
        return 0.0
    own = cell["by_match"].get(exclude_match, (0.0, 0))
    return (cell["total"] - own[0]) / (cell["n"] - own[1] + PRIOR)  # leave-one-match-out, shrunk toward 0


def _features(r, sums):
    matchup = _effect(sums, r["role"], r.get("champion"), r["match"]) - _effect(sums, r["role"], r.get("opponent_champion"), r["match"])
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
    """matches: [(started_ms, rows, owner_participant_id)]. Fit and evaluate both targets (split by match)."""
    order = sorted(range(len(matches)), key=lambda i: matches[i][0] or 0)
    cut = int(len(order) * TRAIN_SHARE)
    train_matches, test_matches = set(order[:cut]), set(order[cut:])
    rows = _rows(matches)
    train = [r for r in rows if r["match"] in train_matches]
    test = [r for r in rows if r["match"] in test_matches]
    model = {"method": METHOD, "rows": len(rows), "train_matches": len(train_matches), "test_matches": len(test_matches),
             "targets": {}}
    for target in TARGETS:
        tr = [r for r in train if r.get(target) is not None]
        te = [r for r in test if r.get(target) is not None]
        entry = {"usable": False, "test_rows": len(te), "test_matches": len({r["match"] for r in te})}
        if len(tr) >= 50 and te:
            sums = _sums(tr, target)  # test rows are scored with training-only champion effects
            coef = _solve([_features(r, sums) for r in tr], [r[target] for r in tr])
            role_mean = {role: mean([r[target] for r in tr if r["role"] == role] or [0.0]) for role in LANE_ROLES}
            y = [r[target] for r in te]
            pred = [sum(c * f for c, f in zip(coef, _features(r, sums))) for r in te]
            base = [role_mean[r["role"]] for r in te]
            r2_model, r2_base = _r2(y, pred), _r2(y, base)
            entry.update(r2_model=r2_model, r2_baseline=r2_base, gain=r2_model - r2_base,
                         coefficients={"matchup": coef[len(LANE_ROLES)], "jungle_for": coef[len(LANE_ROLES) + 1],
                                       "jungle_against": coef[len(LANE_ROLES) + 2]})
            entry["usable"] = entry["test_matches"] >= MIN_TEST_MATCHES and entry["gain"] >= MIN_GAIN
            # Refit on every match for use; features stay leave-one-match-out and exclude the owner's rows.
            everything = [r for r in rows if r.get(target) is not None]
            all_sums = _sums(everything, target)
            entry["_sums"] = all_sums
            entry["_coef"] = _solve([_features(r, all_sums) for r in everything], [r[target] for r in everything])
            entry["_role_mean"] = {role: mean([r[target] for r in everything if r["role"] == role] or [0.0]) for role in LANE_ROLES}
        entry["reason"] = ("passed" if entry["usable"] else
                           f"needs at least {MIN_TEST_MATCHES} held-out matches" if entry["test_matches"] < MIN_TEST_MATCHES else
                           f"held-out R² gain over the role average below {MIN_GAIN}")
        model["targets"][target] = entry
    return model


def adjust(row, opponent_champion, model, match_index=None):
    """Adjusted lane differences for one player row (None where the model is not usable or inputs are missing).
    ``match_index`` is the row's match position in the fitted list (its own match is left out of champion effects)."""
    out = {}
    r = {**row, "opponent_champion": opponent_champion, "match": match_index}
    for target, entry in model["targets"].items():
        if (not entry.get("usable") or row.get(target) is None or row.get("jungle_for_10") is None
                or row.get("jungle_against_10") is None or row.get("role") not in LANE_ROLES):
            out[target] = None
            continue
        predicted = sum(c * f for c, f in zip(entry["_coef"], _features(r, entry["_sums"])))
        out[target] = row[target] - (predicted - entry["_role_mean"][row["role"]])
    return out


def public(model):
    """The model's evaluation without internal tables (for API responses)."""
    return {**{k: v for k, v in model.items() if k != "targets"},
            "targets": {t: {k: v for k, v in e.items() if not k.startswith("_")} for t, e in model["targets"].items()}}
