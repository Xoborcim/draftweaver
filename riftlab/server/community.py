"""Community directory (v1.0 requirement D): every registered member of one group, plus tracked external players.

Authorization is the group's: any active member may read it; nothing crosses groups. Cards are built from the same
derived match summaries as every other view (``DesktopViews._derived``), so the figures equal the per-account
analytics. Accounts a verified owner withheld from the group are never shown. A card never carries a PUUID, password,
session, device, note, training goal or server setting: only display fields and counts.

Group-level figures count every match once, however many members played in it (``match_id`` dedupe).
"""

from __future__ import annotations

from collections import Counter, defaultdict

from sqlalchemy import select

from riftlab.server.auth import AuthError
from riftlab.server.auth.groups import Access
from riftlab.server.db import schema

RECENT = 20                     # recent form: the last 20 eligible games
SR_QUEUES = {400, 420, 430, 440, 490}
ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
MIN_ROLE_GAMES = 3              # a role is "primary" only with at least this many games
FEED = 30


def _iso_ms(value):
    return int(value) if value else None


class Community:
    def __init__(self, database, views, sync=None):
        self.database, self.views, self.sync = database, views, sync

    # ------------------------------------------------------------------------------------------------ directory
    def directory(self, access: Access, group_ref):
        grant = access.group(group_ref)
        m, u, links, ga, a = (schema.auth_memberships, schema.auth_users, schema.league_account_links,
                              schema.group_league_accounts, schema.league_accounts)
        with self.database.read() as connection:
            members = connection.execute(
                select(u.c.id, u.c.public_id, u.c.display_name, u.c.username, m.c.role, m.c.created_at)
                .select_from(m.join(u, u.c.id == m.c.user_id))
                .where(m.c.group_id == grant.id, m.c.status == "active", u.c.status == "active")
                .order_by(u.c.display_name)).mappings().all()
            tracked = connection.execute(
                select(a.c.id, a.c.public_id, a.c.riot_id, a.c.region)
                .select_from(ga.join(a, a.c.id == ga.c.account_id))
                .where(ga.c.group_id == grant.id, ga.c.status == "tracked", ga.c.withheld.is_(False))
                .order_by(a.c.riot_id)).mappings().all()
            owned = connection.execute(
                select(links.c.account_id, links.c.user_id, links.c.is_main)
                .where(links.c.status == "verified", links.c.account_id.in_([row["id"] for row in tracked] or [-1]))
            ).mappings().all()
            states = dict(connection.execute(select(schema.sync_accounts.c.account_id, schema.sync_accounts.c.state)
                                              .where(schema.sync_accounts.c.account_id.in_(
                                                  [row["id"] for row in tracked] or [-1]))).all())
        member_ids = {row["id"] for row in members}
        owner_of = {row["account_id"]: (row["user_id"], row["is_main"]) for row in owned if row["user_id"] in member_ids}
        cards, summaries = {}, {}
        for account in tracked:
            card, rows = self._account_card(access, grant.public_id, account, states.get(account["id"]))
            cards[account["id"]], summaries[account["id"]] = card, rows
        by_user = defaultdict(list)
        for account_id, (user_id, main) in owner_of.items():
            by_user[user_id].append((not main, cards[account_id]["riot_id"], account_id))
        result_members = []
        for row in sorted(members, key=lambda r: (r["display_name"] or r["username"]).casefold()):
            accounts = [cards[account_id] | {"main": not not_main} for not_main, _, account_id in sorted(by_user[row["id"]])]
            rows = [s for _, _, account_id in sorted(by_user[row["id"]]) for s in summaries[account_id]]
            result_members.append({
                "id": row["public_id"], "display_name": row["display_name"] or row["username"], "role": row["role"],
                "you": row["id"] == access.principal.user_id, "joined_at": row["created_at"].isoformat() if row["created_at"] else None,
                "accounts": accounts, "summary": _summary(rows)})
        external = [cards[row["id"]] for row in tracked if row["id"] not in owner_of]
        return {"group": grant.public_id, "members": result_members, "external": external,
                "overview": self._overview(members, owner_of, summaries, cards)}

    def _account_card(self, access, group_ref, account, sync_state):
        card = {"id": account["public_id"], "riot_id": account["riot_id"], "region": account["region"],
                "sync_state": sync_state or "never", "rank": None}
        try:
            grant, settings = self.views.p._grant(access, group_ref, account["public_id"])
            rows, _, _ = self.views._derived(access, grant, settings)
        except AuthError as error:
            if error.code not in ("no_data", "archive_ambiguous"):
                raise
            return card | _summary([]), []
        ranks = self.views.p.ranks(access, group_ref, account["public_id"], limit=4)["data"]
        if ranks:
            card["rank"] = {"queue_id": ranks[0]["queue_id"], "tier": ranks[0]["tier"], "division": ranks[0]["division"],
                            "observed_at_ms": ranks[0]["observed_at_ms"], "source": "official Riot observation"}
        return card | _summary(rows), rows

    def _overview(self, members, owner_of, summaries, cards):
        """Group activity with every shared match counted once."""
        name = {row["id"]: row["display_name"] or row["username"] for row in members}
        seen = {}
        for account_id, rows in summaries.items():
            user = owner_of.get(account_id, (None, False))[0]
            label = name.get(user) or cards[account_id]["riot_id"]
            for row in rows:
                entry = seen.setdefault(row["match_id"], {"match_id": row["match_id"], "started_ms": row.get("started_ms"),
                                                          "queue_id": row.get("queue_id"), "players": [],
                                                          "account": cards[account_id]["id"]})
                entry["players"].append({"name": label, "member": user is not None, "champion_name": row.get("champion_name"),
                                         "champion_id": row.get("champion_id"), "role": row.get("role"), "won": row.get("won"),
                                         "team_id": row.get("team_id")})
        matches = sorted(seen.values(), key=lambda m: -(m["started_ms"] or 0))
        shared = [m for m in matches if len(m["players"]) > 1]
        roles, pools = Counter(), defaultdict(set)
        for m in matches:
            for p in m["players"]:
                if p["role"] in ROLES:
                    roles[p["role"]] += 1
                if p["champion_name"]:
                    pools[p["champion_name"]].add(p["name"])
        pairs = Counter()
        pair_wins = Counter()
        for m in shared:  # teammates only: players on the same team of the same match
            teams = defaultdict(list)
            for p in m["players"]:
                teams[p["team_id"]].append(p)
            for players in teams.values():
                names = sorted({p["name"] for p in players})
                won = next((p["won"] for p in players if p["won"] is not None), None)
                for i, left in enumerate(names):
                    for right in names[i + 1:]:
                        pairs[(left, right)] += 1
                        pair_wins[(left, right)] += bool(won)
        return {"matches": len(matches), "shared_matches": len(shared), "recent": matches[:FEED],
                "role_games": dict(roles),
                "common_champions": sorted(({"champion_name": champ, "players": sorted(who)} for champ, who in pools.items()
                                            if len(who) > 1), key=lambda c: (-len(c["players"]), c["champion_name"]))[:12],
                "pairs": [{"players": list(pair), "games": games, "wins": pair_wins[pair]}
                          for pair, games in pairs.most_common(10)]}


def _summary(rows):
    """Card figures from derived summaries. Counts only; nothing estimated."""
    eligible = sorted((r for r in rows if r.get("eligible", True) and r.get("won") is not None),
                      key=lambda r: -(r.get("started_ms") or 0))
    recent = eligible[:RECENT]
    champions = Counter(r.get("champion_name") for r in eligible if r.get("champion_name"))
    champion_ids = {r.get("champion_name"): r.get("champion_id") for r in eligible}
    roles = Counter(r.get("role") for r in eligible if r.get("role") in ROLES and r.get("queue_id") in SR_QUEUES)
    ranked_roles = [role for role, games in roles.most_common() if games >= MIN_ROLE_GAMES]
    latest = max(rows, key=lambda r: r.get("started_ms") or 0) if rows else None
    return {
        "matches": len(rows),
        "recent": {"games": len(recent), "wins": sum(1 for r in recent if r["won"])} if recent else None,
        "champions": [{"champion_name": c, "champion_id": champion_ids.get(c), "games": n} for c, n in champions.most_common(3)],
        "roles": {"primary": ranked_roles[0] if ranked_roles else None,
                  "secondary": ranked_roles[1] if len(ranked_roles) > 1 else None,
                  "games": dict(roles)},
        "latest_ms": _iso_ms(latest.get("started_ms")) if latest else None,
        "profile_icon": latest.get("profile_icon") if latest else None,
    }
