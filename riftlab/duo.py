from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from math import isfinite
from statistics import mean
import time

from riftlab.duo_observations import coordination, observations, personal_games, team_shares
from riftlab.duo_statistics import (
    COMPONENT_WEIGHTS, MODEL_VERSION, consistency_metrics, control_matches, impact_metrics, score_components,
    score_rating, shared_results,
)
from riftlab.duo_store import appearances, flex_groups, matches_with_partner, owner_key, visible_partners
from riftlab.exports import raw_payload
from riftlab.identity import visible_riot_id


@dataclass(frozen=True)
class DuoFilters:
    queue: str | None = None
    last: int | None = None
    days: int | None = None
    current_season: bool = False
    since_ms: int | None = None
    until_ms: int | None = None
    as_of_ms: int | None = None
    min_games: int = 5
    confirmed_only: bool = False
    favorites_only: bool = False
    role_pair: tuple[str, str] | None = None
    champion_pair: tuple[str, str] | None = None
    prior_strength: float = 10
    weights: dict = field(default_factory=lambda: COMPONENT_WEIGHTS.copy())

    def __post_init__(self):
        if not 0 < self.prior_strength <= 1000:
            raise ValueError("Prior strength must be above zero and at most 1000 games.")
        if (set(self.weights) != set(COMPONENT_WEIGHTS) or any(not isfinite(weight) or weight < 0
                for weight in self.weights.values()) or not isfinite(sum(self.weights.values()))
                or sum(self.weights.values()) <= 0):
            raise ValueError("Component weights must be finite and nonnegative with a positive total.")


def matching_pair(game, partner, filters):
    if filters.role_pair and (game["role"], partner["partner_role"]) != filters.role_pair:
        return False
    if filters.champion_pair:
        current = (game["champion_name"], partner["partner_champion"])
        if any(value is None for value in current) or tuple(value.casefold() for value in current) != filters.champion_pair:
            return False
    return True


def summarize_observations(rows):
    observations = defaultdict(list)
    for row in rows:
        for key, value in row.items():
            if value is not None:
                observations[key].append(value)
    return {key: {"mean": mean(values), "n": len(values)} for key, values in sorted(observations.items())}


def trend(shared, window):
    dated = [game for game in shared if game["started_ms"] is not None][:window]
    outcomes = [game["won"] for game in dated if game["won"] is not None]
    return {"window": window, "games": len(dated), "result_n": len(outcomes),
            "win_rate": mean(outcomes) if outcomes else None}


def sessions(shared, metrics):
    games = reversed([game for game in shared if game["started_ms"] is not None])
    sessions = []
    previous_end = None
    for game in games:
        started = game["started_ms"]
        if previous_end is None or started - previous_end > 90 * 60_000:
            sessions.append([])
        sessions[-1].append(game)
        previous_end = started + (game["duration_seconds"] or 0) * 1000
    summary = []
    for session in sessions:
        stats = summarize_observations(metrics[game["match_id"]] for game in session)
        summary.append({"started_ms": session[0]["started_ms"], **trend(list(reversed(session)), len(session)),
                        "deaths_per_10m": stats.get("deaths_per_10m")})
    return summary


def pairing_rows(shared, shared_partners, controls, metrics, strength, *, by_role):
    groups = defaultdict(list)
    for game in shared:
        partner = shared_partners[game["match_id"]]
        left, right = ((game["role"], partner["partner_role"]) if by_role
                       else (game["champion_name"], partner["partner_champion"]))
        roles = {game["role"], partner["partner_role"]}
        pairing = "adc_support" if roles == {"BOTTOM", "UTILITY"} else "unknown" if None in roles else "other"
        if left and right:
            groups[left, right, pairing].append(game)
    rows = []
    fields = ("personal_role", "partner_role") if by_role else ("personal_champion", "partner_champion")
    for (left, right, pairing), games in sorted(groups.items()):
        impact = impact_metrics(games, controls, metrics)
        rows.append({
            "queue_id": games[0]["queue_id"], fields[0]: left, fields[1]: right, "pairing_type": pairing,
            **shared_results(games, controls, strength),
            "deathless_first_10m": summarize_observations(metrics[game["match_id"]] for game in games)
            .get("deathless_first_10m"),
            "cs_per_minute_impact": impact["cs_per_minute"],
            "gold_diff_at_15m_impact": impact["gold_diff_at_15m"],
            "deaths_per_10m_impact": impact["deaths_per_10m"],
            "bot_lane_games": len(games) if pairing == "adc_support" else 0,
        })
    return rows


def measure_partner(token, profile, shared, shared_partners, controls, metrics, joint, filters):
    results = shared_results(shared, controls, filters.prior_strength)
    impact = impact_metrics(shared, controls, metrics)
    coord = summarize_observations(joint[token].get(game["match_id"], {}) for game in shared)
    consistency = consistency_metrics(shared, controls, metrics)
    role_pairs = pairing_rows(shared, shared_partners, controls, metrics, filters.prior_strength, by_role=True)
    champion_pairs = pairing_rows(shared, shared_partners, controls, metrics, filters.prior_strength, by_role=False)
    components = score_components(results, impact, coord, consistency, role_pairs)
    return {
        "partner_id": token, "queue_id": shared[0]["queue_id"],
        "riot_id": profile["riot_id"],
        **{name: profile[name] for name in ("confirmed", "friend", "favorite")},
        "last_shared_ms": next((game["started_ms"] for game in shared if game["started_ms"] is not None), None),
        "results": results, "impact": impact, "coordination": coord, "consistency": consistency,
        "components": components, "rating": score_rating(components, filters.weights, results),
        "control_tiers": results["control_tiers"],
        "trends": [trend(shared, size) for size in (5, 10, 20)],
        "sessions": sessions(shared, metrics), "role_pairs": role_pairs, "champion_pairs": champion_pairs,
        "history": [{
            "match_id": game["match_id"], "started_ms": game["started_ms"], "queue_id": game["queue_id"],
            "patch": game["patch"], "won": game["won"], "personal_champion": game["champion_name"],
            "personal_role": game["role"], **shared_partners[game["match_id"]],
            **metrics[game["match_id"]], **joint[token].get(game["match_id"], {}),
        } for game in shared],
    }


def analyze(archive, filters=None):
    filters = filters or DuoFilters()
    db, owner = archive.db, owner_key(archive)
    as_of = filters.as_of_ms if filters.as_of_ms is not None else int(time.time() * 1000)
    games = personal_games(db, owner, queue=filters.queue, days=filters.days, last=filters.last,
                           current_season=filters.current_season, since_ms=filters.since_ms,
                           until_ms=filters.until_ms, as_of_ms=as_of)
    by_id = {game["match_id"]: game for game in games}
    catalog = visible_partners(db, owner)
    recorded = appearances(db, owner, by_id)
    cohorts = {}
    needed = {}
    for token, matches in recorded.items():
        profile = catalog[token]
        if (filters.confirmed_only and not profile["confirmed"]) or (filters.favorites_only and not profile["favorite"]):
            continue
        by_queue = defaultdict(list)
        for match_id, partner in matches.items():
            game = by_id[match_id]
            if matching_pair(game, partner, filters):
                by_queue[game["queue_id"]].append(game)
        for queue, shared in by_queue.items():
            if len(shared) < filters.min_games:
                continue
            shared.sort(key=lambda game: (game["started_ms"] or 0, game["match_id"]), reverse=True)
            present = matches_with_partner(db, owner, token)
            controls = control_matches(shared, [game for game in games if game["queue_id"] == queue
                                                and game["match_id"] not in present])
            cohorts[token, queue] = shared, controls
            needed.update((game["match_id"], None) for game in shared)
            for tiers in controls.values():
                for _, baseline in tiers:
                    needed.update((game["match_id"], None) for game in baseline)

    shared_by_match = defaultdict(list)
    for (token, _), (shared, _) in cohorts.items():
        for game in shared:
            shared_by_match[game["match_id"]].append((token, recorded[token][game["match_id"]]))
    metrics, joint = {}, defaultdict(dict)
    for match_id in needed:
        game = by_id[match_id]
        metrics[match_id], timeline = observations(db, game)
        names = {}
        if shared_by_match[match_id]:
            payload = raw_payload(db, match_id, "detail")
            names = {player["participantId"]: visible_riot_id(player) for player in payload["info"]["participants"]}
        for token, partner in shared_by_match[match_id]:
            partner["archived_riot_id"] = names.get(partner["partner_participant_id"])
            shares = team_shares(payload, game["team_id"], partner["partner_participant_id"], "partner_")
            for key in ("gold_share", "damage_share"):  # combined per game, so both halves cover the same games
                own, theirs = metrics[match_id].get(key), shares["partner_" + key]
                shares["pair_" + key] = own + theirs if own is not None and theirs is not None else None
            joint[token][match_id] = {**coordination(game, partner, timeline), **shares}
    partners = [
        measure_partner(token, catalog[token], shared, recorded[token], controls, metrics, joint, filters)
        for (token, _), (shared, controls) in cohorts.items()
    ]

    def order(partner):
        rating = partner["rating"]
        score = rating["score"]
        return (partner["queue_id"], -rating["coverage"], tuple(rating["components"]), score is None,
                -(score or 0), -partner["results"]["games"], partner["partner_id"])

    partners.sort(key=order)
    places = Counter()
    for partner in partners:
        rating = partner["rating"]
        group = (partner["queue_id"], tuple(rating["components"]))
        places[group] += 1
        rating["rank_within_coverage_group"] = places[group] if rating["score"] is not None else None
        rating["observed_compatibility_index"] = rating.pop("score")
    flex = defaultdict(set)
    for token, matches in recorded.items():
        for match_id in matches:
            if by_id[match_id]["queue_id"] == 440:
                flex[match_id].add(token)
    groups = flex_groups(flex, {match_id: game["started_ms"] for match_id, game in by_id.items()})
    for group in groups:
        group["riot_ids"] = [catalog[token]["riot_id"] for token in group["member_ids"]]
    return {"model_version": MODEL_VERSION, "settings": {**asdict(filters), "as_of_ms": as_of},
            "generated_at_ms": int(time.time() * 1000), "personal_matches": len(games),
            "eligible_partner_count": len({partner["partner_id"] for partner in partners}),
            "partners": partners, "recurring_flex_groups": groups}
