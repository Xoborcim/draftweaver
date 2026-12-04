"""M4 server additions: desktop compatibility probe, desktop views, refresh failure reasons.

The desktop views must (1) apply exactly the M3 authorization, (2) return what the standalone desktop backend returns
for the same archive (same functions, same filters), and (3) never carry private desktop data or PUUIDs."""

from datetime import timedelta
import json

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import update

from riftlab.server import API_GENERATION, API_REVISION, MINIMUM_DESKTOP, SERVER_VERSION
from riftlab.server.auth import operator
from riftlab.server.auth.ratelimit import LIMITS
from riftlab.server.auth.service import REFRESH_REASONS, utcnow
from riftlab.server.db import schema
from riftlab.server.fixtures import settings_for
from tests.test_server_m3 import (DEVICE, PASSWORD, analytic, friend_fixture, social_fixture,  # noqa: F401
                                  world)

VIEWS = ("analytics?queue=420", "explorer?limit=10", "records", "sessions", "activity", "search?q=jhin", "status",
         "champions/Jhin", "team/members/self")


def base(a, group=None, account=None):
    return f"/v1/groups/{group or a.alpha}/accounts/{account or a.owner}/views"


# ---------------------------------------------------------------------------------------------- compatibility
def test_compat_probe_is_public_and_reveals_no_software_version(world):
    response = world.call("GET", "/v1/compat")
    assert response.status_code == 200
    body = response.json()
    assert body == {"service": "riftlab", "api": API_GENERATION, "revision": API_REVISION,
                    "minimum_desktop": MINIMUM_DESKTOP}
    assert SERVER_VERSION not in response.text and API_REVISION >= 2


def test_compat_probe_honours_the_https_requirement(database):
    from tests.test_server_m3 import World
    w = World(database, require_https=True, trusted_proxies=("testclient",))
    assert w.call("GET", "/v1/compat").json()["error"]["code"] == "https_required"
    assert w.call("GET", "/v1/compat", headers={"x-forwarded-proto": "https"}).status_code == 200
    w.client.close()


def test_analytics_budget_fits_a_desktop_screen():
    assert LIMITS["analytics_user"] == (120, 60)


# ---------------------------------------------------------------------------------------------- authorization
def test_view_access_matrix(analytic):
    roles = {"anonymous": 401, "member": 200, "admin": 200, "outsider": 404}
    tokens = analytic.tokens()
    match_id = analytic.w.call("GET", base(analytic) + "/explorer?limit=1", analytic.bob).json()["data"]["matches"][0]["match_id"]
    failures = []
    for view in (*VIEWS, f"matches/{match_id}"):
        for role, status in roles.items():
            response = analytic.w.call("GET", f"{base(analytic)}/{view}", tokens[role])
            if response.status_code != status:
                failures.append((role, view, response.status_code, response.text[:120]))
            elif status >= 400:
                assert "data" not in response.json()
    explore = {"members": ["self", "a", "b", "c", "d"], "queue": 440}
    for role, status in (("anonymous", 401), ("outsider", 404)):
        response = analytic.w.call("POST", base(analytic) + "/team/explore", tokens[role], json=explore)
        if response.status_code != status:
            failures.append((role, "team/explore", response.status_code))
    assert not failures, failures


def test_views_are_isolated_between_groups_and_after_caching(analytic):
    a, call = analytic, analytic.w.call
    for view in VIEWS:  # a member warms every cache first
        assert call("GET", f"{base(a)}/{view}", a.bob).status_code == 200, view
    for view in VIEWS:
        for path in (f"{base(a)}/{view}", f"{base(a, a.bravo, a.owner)}/{view}", f"{base(a, a.alpha, a.friend)}/{view}"):
            response = call("GET", path, a.dave if a.bravo not in path or a.owner in path else a.bob)
            assert response.status_code == 404 and "data" not in response.json(), (path, response.status_code)
    for bogus in ("1", "../x", a.owner + "x"):
        assert call("GET", f"{base(a, account=bogus)}/analytics", a.bob).status_code == 404


def test_views_never_return_puuids_private_desktop_data_or_raw_payloads(analytic):
    a, call = analytic, analytic.w.call
    match_id = call("GET", base(a) + "/explorer?limit=1", a.bob).json()["data"]["matches"][0]["match_id"]
    text = "".join(call("GET", f"{base(a)}/{view}", a.bob).text for view in (*VIEWS, f"matches/{match_id}"))
    assert '"puuid"' not in text and "F1" * 39 not in text and "body_gzip" not in text
    detail = call("GET", f"{base(a)}/matches/{match_id}", a.bob).json()["data"]
    assert detail["bookmarked"] is False and "notes" not in detail
    assert detail["coaching"]["goals"] == [] and detail["coaching"]["block"] is None  # no private training on the server
    page = call("GET", base(a) + "/explorer?limit=50", a.bob).json()["data"]
    assert all(row["bookmarked"] is False for row in page["matches"]) and page["facets"]["blocks"] == []


# ---------------------------------------------------------------------------------------------- parity with standalone
def _normalize(value):
    """Drop salted player keys (each installation salts its own) and render JSON-equal."""
    if isinstance(value, dict):
        if value and all(isinstance(k, str) and k.startswith("pl-") for k in value):  # keyed by salted player key
            return sorted(json.dumps(_normalize(v), sort_keys=True) for v in value.values())
        return {k: _normalize(v) for k, v in value.items() if k not in ("player_key", "partner_key")}
    if isinstance(value, list):
        return [_normalize(v) for v in value]
    return value


@pytest.fixture(scope="module")
def local_backend(social_fixture, tmp_path_factory):  # noqa: F811
    from riftlab.desktop_server import create_desktop_app
    state = tmp_path_factory.mktemp("m4local")
    token = "b" * 64
    app = create_desktop_app(settings_for(social_fixture), token, state / "training.sqlite3", state_dir=state)
    with TestClient(app) as client:
        client.headers["x-riftlab-session"] = token
        yield client


PARITY = [("/analytics?queue=420", "analytics?queue=420", None),
          ("/analytics?queue=420&role=BOTTOM", "analytics?queue=420&role=BOTTOM", None),
          ("/analytics", "analytics", None),
          ("/records", "records", None),
          ("/records?role=BOTTOM&queue=420", "records?role=BOTTOM&queue=420", None),
          ("/sessions?ranked=true", "sessions?ranked=true", None),
          ("/sessions?ranked=false", "sessions?ranked=false", None),
          ("/activity", "activity", None),
          ("/matches?limit=50", "explorer?limit=50", lambda d: {k: v for k, v in d.items() if k != "facets"}),
          ("/matches?limit=20&offset=10&queue=420&result=win", "explorer?limit=20&offset=10&queue=420&result=win", None),
          ("/champions/Jhin", "champions/Jhin", lambda d: {k: v for k, v in d.items() if k != "favorite"})]


def test_remote_views_match_the_standalone_desktop_backend(analytic, local_backend):
    a, call = analytic, analytic.w.call
    for local_path, view, shape in PARITY:
        local = local_backend.get(local_path)
        remote = call("GET", f"{base(a)}/{view}", a.bob)
        assert local.status_code == 200 and remote.status_code == 200, (view, local.text[:200], remote.text[:200])
        expected, actual = _normalize(local.json()), _normalize(remote.json()["data"])
        if shape:
            expected, actual = shape(expected), shape(actual)
        for side in (expected, actual):  # training blocks are private desktop data
            side.get("facets", {}).pop("blocks", None)
        if "matches" in expected and isinstance(expected["matches"], list):  # friends depend on the tracked set
            for row in (*expected["matches"], *actual["matches"]):
                row.pop("friends", None)
                # Training milestones come from the desktop's private training goals; the server has none.
                assert row.pop("milestones", None) is None or row in expected["matches"]
        assert actual == expected, view
    # Match Explorer facets: identical apart from training blocks, which are private to the desktop.
    local_facets = local_backend.get("/matches?limit=1").json()["facets"]
    remote_facets = call("GET", base(a) + "/explorer?limit=1", a.bob).json()["data"]["facets"]
    assert {k: v for k, v in remote_facets.items() if k != "blocks"} == {k: v for k, v in local_facets.items() if k != "blocks"}


def test_match_detail_view_matches_the_standalone_desktop_backend(analytic, local_backend):
    a, call = analytic, analytic.w.call
    ids = [row["match_id"] for row in local_backend.get("/matches?limit=3").json()["matches"]]
    for match_id in ids:
        local = local_backend.get(f"/matches/{match_id}").json()
        remote = call("GET", f"{base(a)}/matches/{match_id}", a.bob).json()["data"]
        assert remote["neighbors"] == local["neighbors"]
        assert _normalize(remote["summary"]) == _normalize(local["summary"])
        assert remote["coaching"]["benchmarks"] == local["coaching"]["benchmarks"]
        assert remote["coaching"]["records"] == local["coaching"]["records"]
        assert [p.get("riot_id") for p in remote["participants"]] == [p.get("riot_id") for p in local["participants"]]
        assert [p.get("games_together") for p in remote["participants"]] == [p.get("games_together") for p in local["participants"]]


# ---------------------------------------------------------------------------------------------- explorer and team
def test_explorer_bounds_and_bookmark_id_filter(analytic):
    a, call = analytic, analytic.w.call
    page = call("GET", base(a) + "/explorer?limit=5", a.bob).json()["data"]
    chosen = [row["match_id"] for row in page["matches"][:3]]
    only = call("GET", base(a) + "/explorer?limit=50&ids=" + ",".join(chosen), a.bob).json()["data"]
    assert sorted(row["match_id"] for row in only["matches"]) == sorted(chosen) and only["total"] == 3
    for bad in ("ids=" + ",".join(["NA1_1"] * 201), "ids=not-an-id", "limit=201", "offset=-1", "result=draw",
                "teammate=XYZ", "teammate_champion=" + "x" * 40, "queue=12345", "q=" + "x" * 61):
        assert call("GET", base(a) + "/explorer?" + bad, a.bob).status_code == 400, bad
    other = call("GET", f"{base(a, a.bravo, a.friend)}/explorer?limit=1", a.dave).json()["data"]["matches"][0]["match_id"]
    if other not in {row["match_id"] for row in call("GET", base(a) + "/explorer?limit=200", a.bob).json()["data"]["matches"]}:
        assert call("GET", f"{base(a)}/matches/{other}", a.bob).status_code == 404


def test_team_views_reveal_only_members_tracked_in_the_same_group(analytic):
    a, call = analytic, analytic.w.call
    team = call("GET", f"/v1/groups/{a.alpha}/accounts/{a.owner}/team", a.bob).json()
    hidden_id = "friend-" + "0" * 32
    assert call("GET", base(a) + "/team/members/self?queue=440&mode=all", a.bob).status_code == 200
    assert call("GET", base(a) + f"/team/members/{hidden_id}", a.bob).status_code == 404
    assert call("GET", base(a) + f"/team/pairs?left=self&right={hidden_id}", a.bob).status_code == 404
    assert call("GET", base(a) + "/team/members/self?mode=sideways", a.bob).status_code == 400
    explore = {"members": ["self", hidden_id, "x1", "x2", "x3"], "queue": 440}
    assert call("POST", base(a) + "/team/explore", a.bob, json=explore).status_code == 404
    assert call("POST", base(a) + "/team/explore", a.bob, json={"members": ["self"], "queue": 440}).status_code == 400
    friend = operator.attach_account(a.database, group_ref=a.alpha, riot_id="Synthetic Friend1#TEST")["account"]
    try:
        shown = call("GET", f"/v1/groups/{a.alpha}/accounts/{a.owner}/team", a.bob).json()["data"]["members"]
        member = next(m["member_id"] for m in shown if m["riot_id"] == "Synthetic Friend1#TEST")
        assert call("GET", base(a) + f"/team/members/{member}?queue=440&mode=with&cohort=self", a.bob).status_code == 200
        pairs = call("GET", base(a) + f"/team/pairs?left=self&right={member}&queue=440", a.bob)
        assert pairs.status_code == 200 and "pairings" in pairs.json()["data"] and '"puuid"' not in pairs.text
    finally:
        assert call("DELETE", f"/v1/groups/{a.alpha}/accounts/{friend}", a.alice).status_code == 204
    assert call("GET", base(a) + f"/team/members/{member}", a.bob).status_code == 404
    assert team["hidden_members"] >= 1


# ---------------------------------------------------------------------------------------------- refresh reasons
def _refresh(world, token):
    return world.call("POST", "/v1/auth/refresh", json={"refresh_token": token})


def test_refresh_failures_tell_the_token_holder_why(world, monkeypatch):
    group, admin = world.bootstrap()
    first = world.tokens("alice")
    assert "reason" not in _refresh(world, "rlr_" + "x" * 43).json()["error"]  # unknown token: generic only
    rotated = _refresh(world, first["refresh_token"]).json()
    replay = _refresh(world, first["refresh_token"]).json()["error"]
    assert replay["code"] == "invalid_token" and replay["reason"] == "refresh_replay"
    assert _refresh(world, rotated["refresh_token"]).json()["error"]["reason"] == "refresh_replay"

    session = world.tokens("alice")
    world.call("POST", "/v1/auth/logout", session["access_token"])
    assert _refresh(world, session["refresh_token"]).json()["error"]["reason"] == "session_revoked"

    other = world.tokens("alice")
    device = other["device_id"]
    assert world.call("DELETE", f"/v1/me/devices/{device}", admin).status_code == 204
    assert _refresh(world, other["refresh_token"]).json()["error"]["reason"] == "device_revoked"

    stale = world.tokens("alice")
    with world.database.transaction() as connection:
        connection.execute(update(schema.auth_sessions).values(refresh_expires_at=utcnow() - timedelta(seconds=1)))
    assert _refresh(world, stale["refresh_token"]).json()["error"]["reason"] == "session_expired"

    changing = world.tokens("alice")
    fresh = world.tokens("alice")
    new_password = PASSWORD + " changed"
    assert world.call("POST", "/v1/me/password", fresh["access_token"],
                      json={"current_password": PASSWORD, "new_password": new_password}).status_code == 200
    assert _refresh(world, changing["refresh_token"]).json()["error"]["reason"] == "password_changed"

    bob_token = world.member(world.login("alice", new_password), group, "bob")
    bob = world.tokens("bob")
    operator.set_user_status(world.database, username="bob", status="disabled")
    assert _refresh(world, bob["refresh_token"]).json()["error"]["reason"] == "account_suspended"
    assert bob_token
    assert set(REFRESH_REASONS) == {"session_expired", "session_revoked", "device_revoked", "password_changed",
                                    "refresh_replay", "account_suspended"}


def test_admin_approved_ownership_is_never_presented_as_riot_verified(analytic):
    """An administrator's approval is labelled "admin_approved" wherever ownership appears; nothing says Riot verified it."""
    a, call = analytic, analytic.w.call
    claim = call("POST", "/v1/me/accounts", a.bob, json={"group": a.alpha, "account": a.owner})
    assert claim.status_code == 201, claim.text
    mine = {row["id"]: row for row in call("GET", "/v1/me/accounts", a.bob).json()["accounts"]}
    assert mine[claim.json()["id"]]["status"] == "claimed" and mine[claim.json()["id"]]["verification"] is None
    listed = {row["id"]: row for row in call("GET", f"/v1/groups/{a.alpha}/accounts", a.bob).json()["accounts"]}
    assert listed[a.owner]["ownership"] == "claimed" and listed[a.owner]["verification"] is None
    approved = call("POST", f"/v1/groups/{a.alpha}/claims/{claim.json()['id']}/verify", a.alice)
    assert approved.status_code == 200, approved.text
    texts = []
    for token, path in ((a.bob, "/v1/me/accounts"), (a.bob, f"/v1/groups/{a.alpha}/accounts"), (a.alice, f"/v1/groups/{a.alpha}/accounts"),
                        (a.alice, f"/v1/groups/{a.alpha}/claims")):
        response = call("GET", path, token)
        assert response.status_code == 200
        texts.append(response.text)
    mine = {row["id"]: row for row in json.loads(texts[0])["accounts"]}
    assert mine[claim.json()["id"]]["verification"] == "admin_approved"
    for text in texts[1:3]:
        row = {r["id"]: r for r in json.loads(text)["accounts"]}[a.owner]
        assert row["ownership"] == "verified" and row["verification"] == "admin_approved" and row["owner"] == "bob"
    assert not any("riot_verified" in text or "riot-verified" in text.lower() for text in texts)
    assert call("DELETE", f"/v1/groups/{a.alpha}/claims/{claim.json()['id']}", a.alice).status_code == 204  # leave the world as found
