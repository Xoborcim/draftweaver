"""v1.0 Community directory: member visibility, external players, group isolation, shared-match dedupe, parity."""

import pytest

from riftlab.server import fixtures
from test_sync_m5 import Sync


@pytest.fixture
def env(database):
    env = Sync(database, friends=2)
    env.refresh(env.owner)
    env.refresh(env.refs[1])
    env.refresh(env.refs[2])
    env.drain()
    yield env
    env.world.client.close()


def directory(env, token=None):
    response = env.call("GET", f"/v1/groups/{env.group}/community", token)
    assert response.status_code == 200, response.text
    return response.json()


def test_every_registered_member_appears_with_or_without_league_data(env):
    owner_token = env.verify_owner(env.owner, "bob")
    env.world.member(env.admin, env.group, "dana")  # registered, no League account at all
    body = directory(env, owner_token)
    names = [m["display_name"].casefold() for m in body["members"]]
    assert names == ["alice", "bob", "dana"], "every active member, sorted case-insensitively"
    bob, dana = body["members"][1], body["members"][2]
    assert bob["you"] is True and [a["id"] for a in bob["accounts"]] == [env.owner]
    assert bob["summary"]["matches"] > 0 and bob["summary"]["recent"]["games"] <= 20
    assert bob["accounts"][0]["sync_state"] == "idle"
    assert dana["accounts"] == [] and dana["summary"]["matches"] == 0 and dana["summary"]["recent"] is None
    # accounts without a member are external players, shown separately and never as members
    assert sorted(a["id"] for a in body["external"]) == sorted(env.refs[1:])


def test_card_figures_equal_the_per_account_analytics(env):
    body = directory(env)
    card = next(a for a in body["external"] if a["id"] == env.refs[1])
    status = env.call("GET", f"/v1/groups/{env.group}/accounts/{env.refs[1]}/views/status").json()["data"]
    assert card["matches"] == status["matches"]
    roles = card["roles"]
    assert roles["primary"] is None or roles["games"][roles["primary"]] >= max(roles["games"].values())


def test_shared_matches_are_counted_once_in_group_figures(env):
    body = directory(env)
    total = sum(a["matches"] for a in body["external"]) + sum(m["summary"]["matches"] for m in body["members"])
    overview = body["overview"]
    assert overview["shared_matches"] > 0, "the social fixture puts friends in the owner's games"
    assert overview["matches"] < total, "a match with several tracked players is one match"
    ids = [m["match_id"] for m in overview["recent"]]
    assert len(ids) == len(set(ids))
    assert all(len(m["players"]) >= 1 for m in overview["recent"])
    for pair in overview["pairs"]:
        assert 0 <= pair["wins"] <= pair["games"]


def test_group_isolation_and_no_sensitive_fields(env):
    outsider = env.world.member(env.admin, env.group, "erin")
    other = env.world.create_group("Other", "erin") if hasattr(env.world, "create_group") else None
    env.call("GET", f"/v1/groups/{env.group}/members")  # warm
    assert env.call("GET", f"/v1/groups/{env.group}/community").status_code == 200
    assert env.world.client.get(f"/v1/groups/{env.group}/community").status_code == 401
    members = env.call("GET", f"/v1/groups/{env.group}/members").json()["members"]
    erin = next(m for m in members if m["username"] == "erin")
    env.call("DELETE", f"/v1/groups/{env.group}/members/{erin['id']}")
    assert env.call("GET", f"/v1/groups/{env.group}/community", outsider).status_code in (401, 404)
    text = env.call("GET", f"/v1/groups/{env.group}/community").text
    for forbidden in (fixtures.OWNER_PUUID, "password", "token", "device", "notes", "training", "puuid", "secret"):
        assert forbidden not in text.lower() if forbidden.islower() else forbidden not in text


def test_withheld_accounts_are_not_shown(env):
    token = env.verify_owner(env.owner, "bob")
    claim = next(a for a in env.call("GET", "/v1/me/accounts", token).json()["accounts"] if a["account"] == env.owner)
    assert env.call("PUT", f"/v1/me/accounts/{claim['id']}/sharing", token, json={"shared": False}).status_code == 200
    body = directory(env)
    assert env.owner not in [a["id"] for m in body["members"] for a in m["accounts"]] + [a["id"] for a in body["external"]]
    bob = next(m for m in body["members"] if m["display_name"].casefold() == "bob")
    assert bob["accounts"] == []
