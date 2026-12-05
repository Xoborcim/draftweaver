"""M3 security tests: identity, sessions, invitations, groups, authorization, audit, caching and migration.

Every database test runs on SQLite and on an isolated embedded PostgreSQL. All identities are synthetic. Argon2id
runs with small test parameters except in the test that checks the production parameters.
"""

from __future__ import annotations

from datetime import timedelta
import io
import json
import logging
from pathlib import Path
import shutil
import tempfile
import threading

from argon2 import Type
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, inspect, select, text

from riftlab.server.app import create_server_app
from riftlab.server.archive_import import import_archive
from riftlab.server.auth import operator
from riftlab.server.auth.passwords import PARAMETERS, Hasher
from riftlab.server.auth.ratelimit import LIMITS, RateLimiter
from riftlab.server.config import ServerConfig
from riftlab.server.db import Database, migrate, schema, utcnow
from riftlab.server.fixtures import OWNER_PUUID, build, friend_view, settings_for
from riftlab.server.logs import configure, event

from conftest import new_database_url

PEPPER = "test-pepper-" + "0123456789abcdef" * 3
FAST = {"time_cost": 1, "memory_cost": 1024, "parallelism": 1, "hash_len": 32, "salt_len": 16, "type": Type.ID}
GENEROUS = {name: (10_000, seconds) for name, (_, seconds) in LIMITS.items()}
PASSWORD = "correct horse battery 42"
DEVICE = {"label": "Synthetic desktop", "platform": "windows"}


def make_config(database, **extra):
    return ServerConfig(role="api", database_url=database.engine.url.render_as_string(hide_password=False),
                        secrets_dir=Path(tempfile.mkdtemp()), data_dir=Path(tempfile.gettempdir()), **extra)


class World:
    """An API client plus helpers that create synthetic users and groups through the real flows."""

    def __init__(self, database, *, limits=None, **config):
        self.database = database
        self.limiter = RateLimiter(database, limits=GENEROUS if limits is None else limits)
        self.app = create_server_app(make_config(database, **config), database, pepper=PEPPER, limiter=self.limiter,
                                     hasher=Hasher(2, parameters=FAST))
        self.client = TestClient(self.app)
        self.hasher = Hasher(1, parameters=FAST)

    def call(self, method, path, token=None, **kwargs):
        headers = kwargs.pop("headers", {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return self.client.request(method, path, headers=headers, **kwargs)

    def bootstrap(self, group="Alpha Group", username="alice"):
        result, _ = operator.bootstrap(self.database, group_name=group, username=username, password=PASSWORD,
                                       hasher=self.hasher)
        return result["group"], self.login(username)

    def login(self, username, password=PASSWORD, **extra):
        response = self.call("POST", "/v1/auth/login", json={"username": username, "password": password,
                                                             "device": DEVICE, **extra})
        assert response.status_code == 200, response.text
        return response.json()["access_token"]

    def tokens(self, username, password=PASSWORD):
        response = self.call("POST", "/v1/auth/login", json={"username": username, "password": password, "device": DEVICE})
        assert response.status_code == 200, response.text
        return response.json()

    def invite(self, admin_token, group):
        response = self.call("POST", f"/v1/groups/{group}/invitations", admin_token, json={"label": "friend"})
        assert response.status_code == 201, response.text
        return response.json()

    def register(self, invitation, username, password=PASSWORD):
        return self.call("POST", "/v1/auth/register", json={"invitation": invitation, "username": username,
                                                            "display_name": username.title(), "password": password,
                                                            "device": DEVICE})

    def member(self, admin_token, group, username):
        response = self.register(self.invite(admin_token, group)["invitation"], username)
        assert response.status_code == 201, response.text
        return response.json()["access_token"]

    def second_group(self, name="Bravo Group", admin="carol"):
        """Another isolated group with its own admin (operator-created, as in production)."""
        user_group, token = self.bootstrap() if not self._bootstrapped() else (None, None)
        alpha_admin = token or self.login("alice")
        alpha = self.group_of(alpha_admin)
        admin_token = self.member(alpha_admin, alpha, admin)  # a user must exist; then leave alpha
        result = operator.create_group(self.database, name=name, admin_username=admin)
        me = self.call("GET", "/v1/me", admin_token).json()["id"]
        assert self.call("DELETE", f"/v1/groups/{alpha}/members/{me}", admin_token).status_code == 204
        return result["group"], admin_token

    def _bootstrapped(self):
        with self.database.read() as connection:
            return connection.execute(select(schema.server_settings.c.value).where(
                schema.server_settings.c.key == operator.BOOTSTRAP_KEY)).scalar() is not None

    def group_of(self, token):
        return self.call("GET", "/v1/groups", token).json()["groups"][0]["id"]

    def user_id(self, token):
        return self.call("GET", "/v1/me", token).json()["id"]


@pytest.fixture
def world(database):
    w = World(database)
    yield w
    w.client.close()


def route_paths(app):
    """Every served path, including routes of included routers (FastAPI wraps them in newer versions)."""
    paths = set()
    for route in app.routes:
        if hasattr(route, "path"):
            paths.add(route.path)
        elif hasattr(route, "original_router"):
            prefix = getattr(route.original_router, "prefix", "")
            paths |= {route_.path if route_.path.startswith(prefix) else prefix + route_.path
                      for route_ in route.original_router.routes}
    return paths


def rows(database, table):
    with database.read() as connection:
        return [dict(row) for row in connection.execute(select(table)).mappings()]


def dump_text(database):
    """Every value of every table as text: used to prove secrets are not stored."""
    parts = []
    with database.read() as connection:
        for table in schema.metadata.sorted_tables:
            for row in connection.execute(select(table)):
                parts.append(json.dumps([bytes(v).hex() if isinstance(v, (bytes, memoryview)) else v for v in row],
                                        default=str))
    return "\n".join(parts)


# ============================================================================================== bootstrap

def test_bootstrap_is_idempotent_refuses_replacement_and_ships_no_default_credentials(database):
    hasher = Hasher(1, parameters=FAST)
    result, generated = operator.bootstrap(database, group_name="Alpha Group", username="Alice", hasher=hasher)
    assert result["status"] == "bootstrapped" and result["password_change_required"] and len(generated) == 24
    again, none = operator.bootstrap(database, group_name="Alpha Group", username="alice", password="ignored-password-1",
                                     hasher=hasher)
    assert again == {"status": "already_bootstrapped", "group": result["group"], "username": "alice"} and none is None
    for kwargs in ({"group_name": "Alpha Group", "username": "mallory"}, {"group_name": "Other", "username": "alice"}):
        with pytest.raises(operator.OperatorError) as refused:
            operator.bootstrap(database, password=PASSWORD, hasher=hasher, **kwargs)
        assert refused.value.exit_code == 3
    users = rows(database, schema.auth_users)
    assert len(users) == 1 and users[0]["password_hash"].startswith("$argon2id$") and generated not in dump_text(database)
    # The idempotent rerun did not change the password.
    assert hasher.verify(users[0]["password_hash"], generated)
    with pytest.raises(operator.OperatorError):
        operator.bootstrap(database, group_name="X", username="no", password=PASSWORD, hasher=hasher)  # invalid name
    source = "\n".join(path.read_text(encoding="utf-8") for path in
                       (Path(operator.__file__).parent).glob("*.py"))
    assert "admin:admin" not in source and "default_password" not in source


def test_generated_password_forces_a_change_before_any_group_access(world):
    _, generated = operator.bootstrap(world.database, group_name="Alpha Group", username="alice", hasher=world.hasher)
    token = world.login("alice", generated)
    assert world.call("GET", "/v1/me", token).json()["password_change_required"] is True
    blocked = world.call("GET", "/v1/groups", token)
    assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "password_change_required"
    changed = world.call("POST", "/v1/me/password", token, json={"current_password": generated, "new_password": PASSWORD})
    assert changed.status_code == 200 and changed.json()["sessions_revoked"] >= 1
    assert world.call("GET", "/v1/me", token).status_code == 401  # every session ended, including this one
    fresh = world.login("alice")
    assert world.call("GET", "/v1/groups", fresh).status_code == 200


# ============================================================================================== registration

def test_invitation_registration_single_use_expiry_revocation_and_member_role(world):
    group, admin = world.bootstrap()
    issued = world.invite(admin, group)
    token = issued["invitation"]
    assert token.startswith("rli_") and issued["role"] == "member"
    stored = rows(world.database, schema.auth_invitations)
    assert token not in dump_text(world.database) and len(stored[0]["token_hash"]) == 64
    assert "invitation" not in json.dumps(world.call("GET", f"/v1/groups/{group}/invitations", admin).json()).replace(
        '"invitations"', "")
    taken = world.register(token, "alice")  # duplicate username: refused and the invitation stays unused
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "username_unavailable"
    assert world.register(token, "ALICE").status_code == 409  # usernames are case-insensitive
    ok = world.register(token, "bob")
    assert ok.status_code == 201
    bob = ok.json()["access_token"]
    assert world.call("GET", "/v1/groups", bob).json()["groups"] == [{"id": group, "name": "Alpha Group", "role": "member"}]
    reused = world.register(token, "bob2")
    assert reused.status_code == 400 and reused.json()["error"]["code"] == "invalid_invitation"
    revoked = world.invite(admin, group)
    assert world.call("DELETE", f"/v1/groups/{group}/invitations/{revoked['id']}", admin).status_code == 204
    assert world.register(revoked["invitation"], "dave").status_code == 400
    expired = world.invite(admin, group)
    with world.database.transaction() as connection:
        inv = schema.auth_invitations
        connection.execute(inv.update().where(inv.c.public_id == expired["id"]).values(
            expires_at=utcnow() - timedelta(seconds=1)))
    assert world.register(expired["invitation"], "erin").status_code == 400
    for bogus in ("", "rli_short", "rla_" + "A" * 43, "rli_" + "A" * 43):
        assert world.register(bogus, "frank").status_code == 400
    states = {row["state"] for row in world.call("GET", f"/v1/groups/{group}/invitations", admin).json()["invitations"]}
    assert states == {"redeemed", "revoked", "expired"}
    # An invitation cannot carry a role (extra fields are rejected), so it cannot grant admin.
    assert world.call("POST", f"/v1/groups/{group}/invitations", admin, json={"role": "admin"}).status_code == 400
    events = {row["event"] for row in rows(world.database, schema.auth_audit_events)}
    assert {"invitation.created", "invitation.redeemed", "invitation.revoked", "invitation.rejected",
            "register.succeeded"} <= events


def test_registration_validates_username_display_name_and_password(world):
    group, admin = world.bootstrap()
    token = world.invite(admin, group)["invitation"]
    for username, password in (("ab", PASSWORD), ("bad name", PASSWORD), ("bob", "short"), ("bob", "bob-is-my-password"),
                               ("bob", "aaaaaaaaaaaaaaa"), ("bob", "passwordpassword")):
        response = world.register(token, username, password)
        assert response.status_code == 400, (username, password)
        assert password not in response.text
    assert world.register(token, "bob").status_code == 201


def test_concurrent_redemption_admits_exactly_one_user(database):
    w = World(database)
    group, admin = w.bootstrap()
    token = w.invite(admin, group)["invitation"]
    auth = w.app.state.auth
    results, barrier = [], threading.Barrier(6)

    def redeem(index):
        barrier.wait()
        try:
            auth.register(token, f"racer{index}", "Racer", PASSWORD, DEVICE, auth.client(f"10.0.0.{index}"))
            results.append("ok")
        except Exception as error:  # noqa: BLE001 - collect the generic failure codes
            results.append(getattr(error, "code", type(error).__name__))
    threads = [threading.Thread(target=redeem, args=(index,)) for index in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count("ok") == 1 and set(results) <= {"ok", "invalid_invitation"}, results
    with database.read() as connection:
        members = connection.execute(select(func.count()).select_from(schema.auth_memberships)).scalar()
        users = connection.execute(select(func.count()).select_from(schema.auth_users)).scalar()
    assert members == 2 and users == 2
    w.client.close()


def test_group_member_limit_is_enforced(world):
    group, admin = world.bootstrap()
    assert world.call("PATCH", f"/v1/groups/{group}", admin, json={"max_members": 2}).status_code == 200
    world.member(admin, group, "bob")
    full = world.register(world.invite(admin, group)["invitation"], "carol")
    assert full.status_code == 409 and full.json()["error"]["code"] == "group_full"


# ============================================================================================== login

def test_invalid_credentials_are_generic(world):
    world.bootstrap()
    wrong = world.call("POST", "/v1/auth/login", json={"username": "alice", "password": "wrong password 123"})
    unknown = world.call("POST", "/v1/auth/login", json={"username": "nobody", "password": "wrong password 123"})
    malformed = world.call("POST", "/v1/auth/login", json={"username": "x y", "password": "wrong password 123"})
    assert wrong.status_code == unknown.status_code == malformed.status_code == 401
    assert wrong.json() == unknown.json() == malformed.json() == {
        "error": {"code": "invalid_credentials", "message": "Invalid username or password."}}
    missing = world.call("POST", "/v1/auth/login", json={"username": "alice"})
    assert missing.status_code == 400 and "password" in missing.json()["error"]["message"]


def test_login_rate_limiting_per_username_and_per_client(database):
    w = World(database, limits={**GENEROUS, "login_user_min": (5, 60), "login_user_hour": (20, 3600),
                                "login_client": (12, 60)})
    w.bootstrap()
    from riftlab.server.m3check import _early_in_window
    _early_in_window()  # fixed windows: do not straddle a minute boundary
    for _ in range(5):
        assert w.call("POST", "/v1/auth/login", json={"username": "alice", "password": "wrong password 1"}).status_code == 401
    limited = w.call("POST", "/v1/auth/login", json={"username": "alice", "password": PASSWORD})
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) >= 1
    assert limited.json()["error"]["code"] == "rate_limited"
    # Other usernames are not locked by alice's failures, but the client budget (12/min) runs out.
    statuses = [w.call("POST", "/v1/auth/login", json={"username": f"user{n}", "password": "wrong password 1"}).status_code
                for n in range(8)]
    assert statuses[:5] == [401] * 5 and 429 in statuses
    events = [row["event"] for row in rows(database, schema.auth_audit_events)]
    assert "login.rate_limited" in events and events.count("login.failed") >= 5
    w.client.close()


# ============================================================================================== sessions

def test_access_expiry_refresh_rotation_and_replay_detection(world, monkeypatch):
    world.bootstrap()
    first = world.tokens("alice")
    assert first["access_token"].startswith("rla_") and first["refresh_token"].startswith("rlr_")
    assert first["expires_in"] == 900 and first["refresh_expires_in"] == 30 * 86400
    rotated = world.call("POST", "/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert rotated.status_code == 200
    second = rotated.json()
    assert world.call("GET", "/v1/me", first["access_token"]).status_code == 401  # rotated away
    assert world.call("GET", "/v1/me", second["access_token"]).status_code == 200
    replay = world.call("POST", "/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert replay.status_code == 401 and replay.json()["error"]["code"] == "invalid_token"
    # Replay revoked the whole family: the legitimate newer tokens stop working too.
    assert world.call("GET", "/v1/me", second["access_token"]).status_code == 401
    assert world.call("POST", "/v1/auth/refresh", json={"refresh_token": second["refresh_token"]}).status_code == 401
    assert "session.refresh_replay" in {row["event"] for row in rows(world.database, schema.auth_audit_events)}
    # Expiry: access after 15 minutes, refresh after 30 days.
    import riftlab.server.auth.service as service
    third = world.tokens("alice")
    real = service.utcnow
    monkeypatch.setattr(service, "utcnow", lambda: real() + timedelta(minutes=16))
    assert world.call("GET", "/v1/me", third["access_token"]).status_code == 401
    fourth = world.call("POST", "/v1/auth/refresh", json={"refresh_token": third["refresh_token"]})
    assert fourth.status_code == 200
    monkeypatch.setattr(service, "utcnow", lambda: real() + timedelta(days=31))
    assert world.call("POST", "/v1/auth/refresh", json={"refresh_token": fourth.json()["refresh_token"]}).status_code == 401


def test_concurrent_refresh_with_one_token_ends_the_session(world):
    world.bootstrap()
    pair = world.tokens("alice")
    auth = world.app.state.auth
    outcomes, barrier = [], threading.Barrier(4)

    def refresh():
        barrier.wait()
        try:
            auth.refresh(pair["refresh_token"], auth.client("127.0.0.1"))
            outcomes.append("ok")
        except Exception as error:  # noqa: BLE001
            outcomes.append(getattr(error, "code", type(error).__name__))
    threads = [threading.Thread(target=refresh) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count("ok") <= 1 and set(outcomes) <= {"ok", "invalid_token"}, outcomes
    with world.database.read() as connection:
        live = connection.execute(select(func.count()).select_from(schema.auth_sessions).where(
            schema.auth_sessions.c.revoked_at.is_(None), schema.auth_sessions.c.rotated_at.is_(None))).scalar()
    assert live == 1  # only the bootstrap login remains: the replay ended this family for everyone


def test_logout_devices_listing_and_revocation(world):
    group, admin = world.bootstrap()
    laptop = world.tokens("alice")
    desk = world.tokens("alice")
    listed = world.call("GET", "/v1/me/devices", desk["access_token"]).json()["devices"]
    assert len(listed) == 3 and sum(device["current"] for device in listed) == 1
    assert world.call("DELETE", f"/v1/me/devices/{laptop['device_id']}", desk["access_token"]).status_code == 204
    assert world.call("GET", "/v1/me", laptop["access_token"]).status_code == 401
    assert world.call("POST", "/v1/auth/refresh", json={"refresh_token": laptop["refresh_token"]}).status_code == 401
    # Re-login on a known device id reuses it; a revoked or foreign device id creates a new device instead.
    again = world.call("POST", "/v1/auth/login", json={"username": "alice", "password": PASSWORD,
                                                       "device_id": desk["device_id"], "device": DEVICE}).json()
    assert again["device_id"] == desk["device_id"]
    bob = world.member(admin, group, "bob")
    assert world.call("DELETE", f"/v1/me/devices/{desk['device_id']}", bob).status_code == 404  # not bob's
    assert world.call("GET", "/v1/me", desk["access_token"]).status_code == 200
    kept = world.call("POST", "/v1/me/devices/revoke-all", desk["access_token"], json={"keep_current": True})
    assert kept.status_code == 200 and world.call("GET", "/v1/me", admin).status_code == 401
    assert world.call("GET", "/v1/me", desk["access_token"]).status_code == 200
    assert world.call("POST", "/v1/auth/logout", desk["access_token"]).status_code == 204
    assert world.call("GET", "/v1/me", desk["access_token"]).status_code == 401
    assert world.call("GET", "/v1/me", again["access_token"]).status_code == 200  # its own login on the same device
    assert world.call("GET", "/v1/me").status_code == 401
    assert world.call("GET", "/v1/me", headers={"Authorization": "Basic YWxpY2U6eA=="}).status_code == 401


def test_password_change_requires_current_password_and_revokes_every_session(world):
    group, admin = world.bootstrap()
    other = world.tokens("alice")
    wrong = world.call("POST", "/v1/me/password", admin, json={"current_password": "not my password", "new_password": "a new password 77"})
    assert wrong.status_code == 401
    weak = world.call("POST", "/v1/me/password", admin, json={"current_password": PASSWORD, "new_password": "short"})
    assert weak.status_code == 400
    ok = world.call("POST", "/v1/me/password", admin, json={"current_password": PASSWORD, "new_password": "a new password 77"})
    assert ok.status_code == 200
    for token in (admin, other["access_token"]):
        assert world.call("GET", "/v1/me", token).status_code == 401
    assert world.call("POST", "/v1/auth/refresh", json={"refresh_token": other["refresh_token"]}).status_code == 401
    assert world.call("POST", "/v1/auth/login", json={"username": "alice", "password": PASSWORD}).status_code == 401
    world.login("alice", "a new password 77")


def test_operator_reset_disable_and_recovery(world):
    group, admin = world.bootstrap()
    bob = world.member(admin, group, "bob")
    result, temporary = operator.reset_password(world.database, username="bob", hasher=world.hasher)
    assert result["sessions_revoked"] == 1 and world.call("GET", "/v1/me", bob).status_code == 401
    reset = world.login("bob", temporary)
    assert world.call("GET", "/v1/groups", reset).status_code == 403
    operator.set_user_status(world.database, username="bob", status="disabled")
    assert world.call("GET", "/v1/me", reset).status_code == 401
    assert world.call("POST", "/v1/auth/login", json={"username": "bob", "password": temporary}).status_code == 401
    operator.set_user_status(world.database, username="bob", status="active")
    with pytest.raises(operator.OperatorError):
        operator.recover_admin(world.database, group_ref=group, username="nobody")
    recovered = operator.recover_admin(world.database, group_ref=group, username="bob")
    assert recovered == {"group": group, "admin": "bob"}
    events = {row["event"] for row in rows(world.database, schema.auth_audit_events)}
    assert {"password.reset_by_operator", "user.disabled", "admin.recovered"} <= events


# ============================================================================================== groups

def test_suspended_removed_members_lose_access_with_existing_tokens(world):
    group, admin = world.bootstrap()
    bob = world.member(admin, group, "bob")
    bob_id = world.user_id(bob)
    assert world.call("GET", f"/v1/groups/{group}/members", bob).status_code == 200
    assert world.call("PATCH", f"/v1/groups/{group}/members/{bob_id}", admin, json={"status": "suspended"}).status_code == 200
    assert world.call("GET", f"/v1/groups/{group}", bob).status_code == 404
    assert world.call("GET", "/v1/groups", bob).json()["groups"] == []
    assert world.call("PATCH", f"/v1/groups/{group}/members/{bob_id}", admin, json={"status": "active"}).status_code == 200
    assert world.call("GET", f"/v1/groups/{group}", bob).status_code == 200
    assert world.call("DELETE", f"/v1/groups/{group}/members/{bob_id}", admin).status_code == 204
    assert world.call("GET", f"/v1/groups/{group}", bob).status_code == 404
    assert world.call("GET", f"/v1/groups/{group}/members", bob).status_code == 404
    assert world.call("GET", "/v1/me", bob).status_code == 200  # still a user, but no group access
    names = [member["username"] for member in world.call("GET", f"/v1/groups/{group}/members", admin).json()["members"]]
    assert names == ["alice"]


def test_final_admin_protection(world):
    group, admin = world.bootstrap()
    me = world.user_id(admin)
    for body in ({"role": "member"}, {"status": "suspended"}):
        refused = world.call("PATCH", f"/v1/groups/{group}/members/{me}", admin, json=body)
        assert refused.status_code == 409, body
    assert world.call("DELETE", f"/v1/groups/{group}/members/{me}", admin).status_code == 409
    bob = world.member(admin, group, "bob")
    bob_id = world.user_id(bob)
    assert world.call("PATCH", f"/v1/groups/{group}/members/{bob_id}", admin, json={"role": "admin"}).status_code == 200
    assert world.call("PATCH", f"/v1/groups/{group}/members/{me}", admin, json={"role": "member"}).status_code == 200
    assert world.call("PATCH", f"/v1/groups/{group}/members/{bob_id}", bob, json={"role": "member"}).status_code == 409


def test_members_cannot_escalate_and_admins_are_limited_to_their_group(world):
    group, admin = world.bootstrap()
    bob = world.member(admin, group, "bob")
    bob_id = world.user_id(bob)
    attempts = [("PATCH", f"/v1/groups/{group}/members/{bob_id}", {"role": "admin"}),
                ("POST", f"/v1/groups/{group}/invitations", {}), ("GET", f"/v1/groups/{group}/invitations", None),
                ("PATCH", f"/v1/groups/{group}", {"max_members": 50}), ("GET", f"/v1/groups/{group}/audit", None),
                ("GET", f"/v1/groups/{group}/claims", None), ("GET", f"/v1/groups/{group}/sync-status", None),
                ("POST", f"/v1/groups/{group}/accounts", {"riot_id": "x#y", "region": "americas", "platform": "NA1"}),
                ("DELETE", f"/v1/groups/{group}/members/{world.user_id(admin)}", None)]
    for method, path, body in attempts:
        response = world.call(method, path, bob, json=body) if body is not None else world.call(method, path, bob)
        assert response.status_code == 403, (method, path, response.text)
    assert world.call("GET", "/v1/groups", bob).json()["groups"][0]["role"] == "member"
    assert "access.denied" in {row["event"] for row in rows(world.database, schema.auth_audit_events)}
    # Unknown fields cannot smuggle privileges, and there is no operator surface in the API.
    assert world.call("PATCH", "/v1/me", bob, json={"display_name": "Bob", "role": "admin"}).status_code == 400
    assert world.call("PATCH", f"/v1/groups/{group}", admin, json={"operator": True}).status_code == 400
    paths = route_paths(world.app)
    assert "/v1/groups/{group_id}/accounts/{account_id}/overview" in paths
    assert not any(word in path for path in paths for word in ("backup", "migrate", "shell", "sql", "riot", "import",
                                                               "repair", "secret", "operator", "file"))
    bravo, carol = world.second_group()
    for method, path, body in [("GET", f"/v1/groups/{group}/members", None), ("POST", f"/v1/groups/{group}/invitations", {}),
                               ("PATCH", f"/v1/groups/{group}/members/{bob_id}", {"role": "member"})]:
        response = world.call(method, path, carol, json=body) if body is not None else world.call(method, path, carol)
        assert response.status_code == 404, (method, path)
    for method, path in [("GET", f"/v1/groups/{bravo}/members"), ("POST", f"/v1/groups/{bravo}/invitations")]:
        assert world.call(method, path, admin, json={}).status_code == 404


# ============================================================================================== audit and logs

def test_audit_redaction_and_group_scoped_audit_access(world, caplog):
    stream = io.StringIO()
    configure("api", "DEBUG", stream)
    group, admin = world.bootstrap()
    invitation = world.invite(admin, group)["invitation"]
    bob_tokens = world.register(invitation, "bob").json()
    world.call("POST", "/v1/auth/login", json={"username": "bob", "password": "wrong password for bob"})
    world.call("POST", "/v1/auth/login", json={"username": "ghost", "password": "ghost password 99"})
    world.call("POST", "/v1/auth/refresh", json={"refresh_token": bob_tokens["refresh_token"]})
    world.call("POST", "/v1/auth/refresh", json={"refresh_token": bob_tokens["refresh_token"]})  # replay
    event(logging.getLogger("riftlab.api"), "token in a message " + bob_tokens["access_token"],
          authorization="Bearer " + bob_tokens["access_token"], invitation=invitation)
    secrets_ = [PASSWORD, "wrong password for bob", "ghost password 99", invitation, bob_tokens["access_token"],
                bob_tokens["refresh_token"], "testclient", "ghost"]
    stored = json.dumps(rows(world.database, schema.auth_audit_events), default=str)
    logged = stream.getvalue() + caplog.text
    for secret in secrets_:
        assert secret not in stored, secret
    for secret in secrets_[:7]:
        assert secret not in logged, secret
    assert "[riftlab-token]" in logged or "Bearer [token]" in logged
    events = world.call("GET", f"/v1/groups/{group}/audit", admin).json()["events"]
    assert events and all("client_ref" not in entry for entry in events)
    assert {"invitation.created", "invitation.redeemed"} <= {entry["event"] for entry in events}
    bob = world.login("bob")
    assert world.call("GET", f"/v1/groups/{group}/audit", bob).status_code == 403
    logging.getLogger().handlers.clear()


def test_logs_redact_riftlab_tokens():
    from riftlab.server.logs import sanitize
    text_ = sanitize("access rla_" + "a" * 43 + " refresh rlr_" + "b" * 43 + " invite rli_" + "c" * 43)
    assert "aaaa" not in text_ and "bbbb" not in text_ and "cccc" not in text_ and text_.count("[riftlab-token]") == 3


# ============================================================================================== probes and bounds

def test_public_probes_reveal_no_server_information(world):
    health = world.call("GET", "/v1/health")
    assert health.json() == {"status": "ok"}
    ready = world.call("GET", "/v1/ready").json()
    assert set(ready) == {"status", "checks"} and "version" not in json.dumps(ready)
    for path in ("/docs", "/openapi.json", "/redoc", "/v1/matches", "/v1/riot/lol/match/v5/matches/NA1_1", "/v1/admin"):
        response = world.call("GET", path)
        assert response.status_code == 404 and response.json()["error"]["code"] == "not_found"
    assert world.call("GET", "/v1/me").headers["cache-control"] == "no-store"


def test_request_bounds_and_validation_never_echo_values(world):
    group, admin = world.bootstrap()
    huge = world.call("POST", "/v1/auth/login", content=b"{" + b" " * 20_000 + b"}",
                      headers={"content-type": "application/json"})
    assert huge.status_code == 413
    secret = "my secret password value"
    bad = world.call("POST", "/v1/auth/login", json={"username": ["x"], "password": secret})
    assert bad.status_code == 400 and secret not in bad.text
    for query in ("limit=0", "limit=101", "offset=-1", "offset=100001"):
        assert world.call("GET", f"/v1/groups/{group}/members?{query}", admin).status_code == 400, query


def test_trusted_proxy_and_https_requirement(database):
    plain = World(database, trusted_proxies=("testclient",), require_https=True)
    operator.bootstrap(database, group_name="Alpha Group", username="alice", password=PASSWORD, hasher=plain.hasher)
    assert plain.call("GET", "/v1/health").status_code == 200
    refused = plain.call("POST", "/v1/auth/login", json={"username": "alice", "password": PASSWORD})
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "https_required"
    ok = plain.call("POST", "/v1/auth/login", json={"username": "alice", "password": PASSWORD},
                    headers={"x-forwarded-proto": "https", "x-forwarded-for": "198.51.100.7"})
    assert ok.status_code == 200
    expected = plain.app.state.auth.client("198.51.100.7").ref
    assert rows(database, schema.auth_audit_events)[-1]["client_ref"] == expected
    plain.client.close()


def test_argon2id_production_parameters_and_bounded_hashing():
    assert PARAMETERS["type"] is Type.ID and PARAMETERS["memory_cost"] == 65536 and PARAMETERS["time_cost"] == 3
    hasher = Hasher(1)
    encoded = hasher.hash(PASSWORD)
    assert encoded.startswith("$argon2id$v=19$m=65536,t=3,p=1$")
    assert hasher.verify(encoded, PASSWORD) and not hasher.verify(encoded, "nope") and not hasher.verify(None, PASSWORD)
    assert not hasher.needs_rehash(encoded) and Hasher(1, parameters=FAST).needs_rehash(encoded)
    blocked = Hasher(1, wait_seconds=0.05, parameters=FAST)
    blocked._slots.acquire()
    with pytest.raises(Exception) as error:
        blocked.hash(PASSWORD)
    assert getattr(error.value, "code", None) == "busy"


def test_weaker_hashes_are_upgraded_at_login(world):
    group, admin = world.bootstrap()
    world.app.state.auth.hasher = Hasher(1, parameters={**FAST, "time_cost": 2})
    world.login("alice")
    assert "t=2" in rows(world.database, schema.auth_users)[0]["password_hash"]


# ============================================================================================== M3 migration

def test_populated_m2_database_upgrades_to_s0003_without_exposing_archives(kind_db, social_fixture, tmp_path):
    from alembic import command
    db = kind_db
    with db.transaction() as connection:
        command.upgrade(migrate._config(connection), "s0002_central_archive")
    report = import_archive(social_fixture, db, tmp_path / "w", settings=settings_for(social_fixture))
    assert report["status"] == "verified"
    with db.read() as connection:
        before = {name: connection.execute(select(func.count()).select_from(table)).scalar()
                  for name, table in schema.metadata.tables.items() if name not in schema.M3_TABLES + schema.M5_TABLES}
    assert migrate.upgrade(db) == migrate.head()
    assert migrate.upgrade(db) == migrate.head()  # idempotent
    with db.read() as connection:
        after = {name: connection.execute(select(func.count()).select_from(table)).scalar()
                 for name, table in schema.metadata.tables.items() if name not in schema.M3_TABLES + schema.M5_TABLES}
        m3 = {name: connection.execute(select(func.count()).select_from(schema.metadata.tables[name])).scalar()
              for name in schema.M3_TABLES}
    assert after == before and before["archive_matches"] > 0 and not any(m3.values())
    assert set(schema.M3_TABLES) <= set(inspect(db.engine).get_table_names())
    w = World(db)
    group, admin = w.bootstrap()
    assert w.call("GET", f"/v1/groups/{group}/accounts", admin).json()["accounts"] == []
    with db.read() as connection:
        owner = connection.execute(select(schema.accounts.c.riot_id)).scalars().all()
    assert owner  # archives exist, yet no API path names them before the operator attaches one
    w.client.close()


@pytest.fixture(params=["sqlite", "postgresql"])
def kind_db(request, tmp_path):
    db = Database(new_database_url(request.param, tmp_path, request))
    yield db
    db.dispose()


@pytest.fixture(scope="session")
def social_fixture(tmp_path_factory):
    path = tmp_path_factory.mktemp("m3fixture") / "social.sqlite3"
    assert build(path, matches=36, social=True)["valid"]
    return path


@pytest.fixture(scope="session")
def friend_fixture(social_fixture, tmp_path_factory):
    path = tmp_path_factory.mktemp("m3friend") / "friend.sqlite3"
    assert friend_view(social_fixture, path, 0)["valid"]
    return path


# ============================================================================================== protected analytics

class Analytic:
    """Module-wide world with imported synthetic archives and two isolated groups.

    alpha: alice (admin), bob (member); tracks the synthetic owner archive.
    bravo: carol (admin), dave (member); tracks synthetic friend 1's archive.
    """

    def __init__(self, database, social, friend, work):
        for path in (social, friend):
            assert import_archive(path, database, work, settings=settings_for(path) if path == social else
                                  _friend_settings(path))["status"] == "verified"
        self.w = World(database)
        self.alpha, self.alice = self.w.bootstrap()
        self.bob = self.w.member(self.alice, self.alpha, "bob")
        self.bravo, self.carol = self.w.second_group()
        self.dave = self.w.member(self.carol, self.bravo, "dave")
        self.owner = operator.attach_account(database, group_ref=self.alpha, riot_id="Staging Owner#TEST")["account"]
        self.friend = operator.attach_account(database, group_ref=self.bravo, riot_id="Synthetic Friend1#TEST")["account"]
        self.database = database

    def tokens(self):
        return {"anonymous": None, "member": self.bob, "admin": self.alice, "outsider": self.dave}


def _friend_settings(path):
    from riftlab.config import Settings
    return Settings(riot_id="Synthetic Friend1#TEST", database=path)


@pytest.fixture(scope="module", params=["sqlite", "postgresql"])
def analytic(request, tmp_path_factory, social_fixture, friend_fixture):
    tmp = tmp_path_factory.mktemp("m3analytics")
    database = Database(new_database_url(request.param, tmp, request))
    migrate.upgrade(database)
    world = Analytic(database, social_fixture, friend_fixture, tmp / "work")
    yield world
    world.w.client.close()
    database.dispose()


SECTIONS = ("overview", "champions", "roles", "rolling", "sessions", "laning", "economy", "deaths", "records",
            "matches", "ranks", "duo", "team", "matchups?champion=Jhin")


def matrix(a):
    g, acc = a.alpha, a.owner
    base = f"/v1/groups/{g}"
    rows_ = [("GET", "/v1/me", None, (401, 200, 200, 200)),
             ("GET", "/v1/groups", None, (401, 200, 200, 200)),
             ("GET", base, None, (401, 200, 200, 404)),
             ("GET", base + "/members", None, (401, 200, 200, 404)),
             ("GET", base + "/accounts", None, (401, 200, 200, 404)),
             ("GET", base + "/invitations", None, (401, 403, 200, 404)),
             ("POST", base + "/invitations", {"label": "matrix"}, (401, 403, 201, 404)),
             ("PATCH", base, {"invitation_ttl_hours": 168}, (401, 403, 200, 404)),
             ("GET", base + "/claims", None, (401, 403, 200, 404)),
             ("GET", base + "/audit", None, (401, 403, 200, 404)),
             ("GET", base + "/sync-status", None, (401, 403, 200, 404)),
             ("GET", "/v1/me/devices", None, (401, 200, 200, 200)),
             ("GET", "/v1/me/accounts", None, (401, 200, 200, 200))]
    rows_ += [("GET", f"{base}/accounts/{acc}/{name}", None, (401, 200, 200, 404)) for name in SECTIONS]
    return rows_


def test_access_control_matrix(analytic):
    """Anonymous, member, admin and a member of an unrelated group, on every M3 endpoint family."""
    roles = ("anonymous", "member", "admin", "outsider")
    tokens = analytic.tokens()
    failures = []
    for method, path, body, expected in matrix(analytic):
        for role, status in zip(roles, expected):
            kwargs = {"json": body} if body is not None else {}
            response = analytic.w.call(method, path, tokens[role], **kwargs)
            if response.status_code != status:
                failures.append((role, method, path, response.status_code, status))
            if role in ("anonymous", "outsider") and status >= 400:
                assert "data" not in response.json(), path
    assert not failures, failures


def test_cross_group_isolation_and_idor(analytic):
    a, call = analytic, analytic.w.call
    # Outsider tries alpha's account through its own group, and bravo's account through alpha.
    assert call("GET", f"/v1/groups/{a.bravo}/accounts/{a.owner}/overview", a.dave).status_code == 404
    assert call("GET", f"/v1/groups/{a.alpha}/accounts/{a.friend}/overview", a.bob).status_code == 404
    assert call("GET", f"/v1/groups/{a.alpha}/accounts/{a.friend}/overview", a.alice).status_code == 404
    # Positive case for bravo, so the 404s above are isolation, not breakage.
    assert call("GET", f"/v1/groups/{a.bravo}/accounts/{a.friend}/overview", a.dave).status_code == 200
    assert call("GET", f"/v1/groups/{a.bravo}/accounts/{a.friend}/ranks", a.dave).json()["data"]
    # Claims and admin actions cannot cross groups.
    assert call("POST", "/v1/me/accounts", a.dave, json={"group": a.bravo, "account": a.owner}).status_code == 404
    assert call("POST", "/v1/me/accounts", a.dave, json={"group": a.alpha, "account": a.owner}).status_code == 404
    invitation = a.w.invite(a.alice, a.alpha)["id"]
    assert call("DELETE", f"/v1/groups/{a.bravo}/invitations/{invitation}", a.carol).status_code == 404
    assert call("DELETE", f"/v1/groups/{a.alpha}/invitations/{invitation}", a.carol).status_code == 404
    assert call("DELETE", f"/v1/groups/{a.bravo}/accounts/{a.owner}", a.carol).status_code == 404
    bob_id = a.w.user_id(a.bob)
    assert call("PATCH", f"/v1/groups/{a.bravo}/members/{bob_id}", a.carol, json={"status": "suspended"}).status_code == 404
    # Guessed and malformed ids behave exactly like unknown ones.
    for bogus in ("1", "0", "../../etc", a.owner + "x", "%27%20OR%201=1--"):
        assert call("GET", f"/v1/groups/{a.alpha}/accounts/{bogus}/overview", a.bob).status_code == 404
        assert call("GET", f"/v1/groups/{bogus}/members", a.bob).status_code == 404
    # Accounts listed per group never include the other group's account.
    assert [entry["id"] for entry in call("GET", f"/v1/groups/{a.alpha}/accounts", a.bob).json()["accounts"]] == [a.owner]
    assert [entry["id"] for entry in call("GET", f"/v1/groups/{a.bravo}/accounts", a.dave).json()["accounts"]] == [a.friend]


def test_analytics_endpoints_return_the_unchanged_m2_results(analytic):
    from riftlab.analytics import Filters, analytics, match_history
    from riftlab.server.analytics_service import owner_settings
    from riftlab.server.compat import server_archive
    a, call = analytic, analytic.w.call
    with a.database.read() as connection:
        archive = server_archive(connection, owner_settings("Staging Owner#TEST"))
        expected = json.loads(json.dumps(analytics(archive, Filters(queue=420)), default=str))
        history = json.loads(json.dumps(match_history(archive, Filters()), default=str))
    base = f"/v1/groups/{a.alpha}/accounts/{a.owner}"
    overview = call("GET", base + "/overview?queue=420", a.bob).json()
    assert overview["data"]["summary"] == expected["summary"] and overview["filters"] == {"queue": 420}
    assert overview["account"] == {"id": a.owner, "riot_id": "Staging Owner#TEST", "region": "americas"}
    for name, keys in (("champions", ("champions",)), ("roles", ("roles",)), ("rolling", ("rolling",)),
                       ("sessions", ("sessions",)), ("laning", ("checkpoints", "leads")),
                       ("economy", ("phases", "checkpoints")), ("records", ("records",))):
        body = call("GET", f"{base}/{name}?queue=420", a.bob).json()
        assert body["cache"] == "hit", name  # one computation serves every section
        assert {key: body["data"][key] for key in keys} == {key: expected[key] for key in keys}, name
    deaths = call("GET", base + "/deaths?queue=420", a.bob).json()["data"]
    assert deaths["first_death"] == expected["first_death"]
    assert deaths["heatmap"]["total_points"] == len(expected["heatmap"]["points"])
    first = call("GET", base + "/matches?limit=10", a.bob).json()
    assert first["data"] == history[:10] and first["page"]["total"] == len(history) and first["page"]["next_offset"] == 10
    second = call("GET", base + "/matches?limit=10&offset=10", a.bob).json()
    assert second["data"] == history[10:20]
    detail = call("GET", f"{base}/matches/{history[0]['match_id']}", a.bob)
    assert detail.status_code == 200 and OWNER_PUUID not in detail.text and '"puuid"' not in detail.text
    assert call("GET", f"{base}/matches/NA1_999999999", a.bob).status_code == 404
    assert call("GET", f"{base}/matches/not-a-match", a.bob).status_code == 404
    duo = call("GET", base + "/duo", a.bob)
    assert duo.status_code == 200 and '"puuid"' not in duo.text and "F1" * 39 not in duo.text
    matchups = call("GET", base + "/matchups?champion=Jhin", a.bob).json()
    assert "matchups" in matchups["data"]
    for bad in ("queue=12345", "role=CARRY", "patch=latest", "since_ms=2&until_ms=1", "champion=" + "x" * 40,
                "limit=1000"):
        assert call("GET", f"{base}/matches?{bad}", a.bob).status_code == 400, bad
    assert call("GET", base + "/duo?queue=900", a.bob).status_code == 400
    assert call("GET", base + "/team?queue=1", a.bob).status_code == 400


def test_cached_results_are_served_only_after_authorization(analytic):
    a, call = analytic, analytic.w.call
    path = f"/v1/groups/{a.alpha}/accounts/{a.owner}/overview?queue=440"
    assert call("GET", path, a.bob).json()["cache"] == "miss"
    assert call("GET", path, a.alice).json()["cache"] == "hit"
    with a.database.read() as connection:
        cached = connection.execute(select(func.count()).select_from(schema.analytics_cache)).scalar()
    assert cached >= 1
    for token in (a.dave, a.carol, None):
        response = call("GET", path, token)
        assert response.status_code in (401, 404) and "data" not in response.json()
    eve = a.w.member(a.alice, a.alpha, "eve")
    assert call("GET", path, eve).json()["cache"] == "hit"
    assert call("DELETE", f"/v1/groups/{a.alpha}/members/{a.w.user_id(eve)}", a.alice).status_code == 204
    assert call("GET", path, eve).status_code == 404  # warm cache, removed member: nothing
    a.w.call("PATCH", f"/v1/groups/{a.alpha}/members/{a.w.user_id(a.bob)}", a.alice, json={"status": "suspended"})
    assert call("GET", path, a.bob).status_code == 404
    a.w.call("PATCH", f"/v1/groups/{a.alpha}/members/{a.w.user_id(a.bob)}", a.alice, json={"status": "active"})
    assert call("GET", path, a.bob).status_code == 200


def test_claims_do_not_prove_ownership_and_verified_owners_control_sharing(analytic):
    a, call = analytic, analytic.w.call
    bob_claim = call("POST", "/v1/me/accounts", a.bob, json={"group": a.alpha, "account": a.owner}).json()
    alice_claim = call("POST", "/v1/me/accounts", a.alice, json={"group": a.alpha, "account": a.owner}).json()
    assert bob_claim["status"] == alice_claim["status"] == "claimed"
    listed = {entry["id"]: entry for entry in call("GET", f"/v1/groups/{a.alpha}/accounts", a.alice).json()["accounts"]}
    assert listed[a.owner]["ownership"] == "claimed" and listed[a.owner]["claims"] == 2 and listed[a.owner]["owner"] is None
    # A claim changes nothing about visibility: bob sees exactly what he saw before, nothing "self"-only.
    before = call("GET", f"/v1/groups/{a.alpha}/accounts/{a.owner}/overview", a.bob).json()["data"]
    assert call("PUT", f"/v1/me/accounts/{bob_claim['id']}/sharing", a.bob, json={"shared": False}).status_code == 403
    assert call("POST", f"/v1/groups/{a.alpha}/claims/{bob_claim['id']}/verify", a.bob).status_code == 403
    assert call("POST", f"/v1/groups/{a.alpha}/claims/{bob_claim['id']}/verify", a.alice).json()["status"] == "verified"
    second = call("POST", f"/v1/groups/{a.alpha}/claims/{alice_claim['id']}/verify", a.alice)
    assert second.status_code == 409  # at most one verified owner
    assert call("PUT", f"/v1/me/accounts/{bob_claim['id']}/main", a.bob).status_code == 204
    mine = call("GET", "/v1/me/accounts", a.bob).json()["accounts"]
    assert [entry["main"] for entry in mine if entry["id"] == bob_claim["id"]] == [True]
    assert call("PUT", f"/v1/me/accounts/{bob_claim['id']}/main", a.alice).status_code == 404  # not hers
    # The verified owner withholds the account: the group stops seeing it; sharing again restores it.
    assert call("PUT", f"/v1/me/accounts/{bob_claim['id']}/sharing", a.bob, json={"shared": False}).status_code == 200
    assert call("GET", f"/v1/groups/{a.alpha}/accounts/{a.owner}/overview", a.alice).status_code == 404
    assert [entry["withheld"] for entry in call("GET", f"/v1/groups/{a.alpha}/accounts", a.alice).json()["accounts"]] == [True]
    assert call("GET", f"/v1/groups/{a.alpha}/accounts", a.bob).json()["accounts"] == []
    assert call("PUT", f"/v1/me/accounts/{bob_claim['id']}/sharing", a.bob, json={"shared": True}).status_code == 200
    assert call("GET", f"/v1/groups/{a.alpha}/accounts/{a.owner}/overview", a.bob).json()["data"] == before
    # History is kept when links end.
    assert call("DELETE", f"/v1/me/accounts/{alice_claim['id']}", a.alice).status_code == 204
    assert call("DELETE", f"/v1/groups/{a.alpha}/claims/{bob_claim['id']}", a.alice).status_code == 204
    ended = rows(a.database, schema.league_account_links)
    assert {row["status"] for row in ended} == {"ended"} and all(row["ended_at"] for row in ended)
    events = {row["event"] for row in rows(a.database, schema.auth_audit_events)}
    assert {"account.claimed", "account.verified", "account.main_set", "account.withheld", "account.shared",
            "account.claim_ended", "account.attached", "account.tracked"} <= events


def test_team_lab_reveals_only_teammates_tracked_in_the_same_group(analytic):
    a, call = analytic, analytic.w.call
    path = f"/v1/groups/{a.alpha}/accounts/{a.owner}/team"
    hidden = call("GET", path, a.bob).json()
    assert [member["member_id"] for member in hidden["data"]["members"]] == ["self"] and hidden["hidden_members"] >= 1
    assert "Synthetic Friend1#TEST" not in json.dumps(hidden)
    friend = operator.attach_account(a.database, group_ref=a.alpha, riot_id="Synthetic Friend1#TEST")["account"]
    shown = call("GET", path, a.bob).json()
    names = {member["riot_id"] for member in shown["data"]["members"]}
    assert "Synthetic Friend1#TEST" in names and '"puuid"' not in json.dumps(shown)
    member_id = next(member["member_id"] for member in shown["data"]["members"] if member["riot_id"] == "Synthetic Friend1#TEST")
    assert call("GET", path + f"?member={member_id}", a.bob).status_code == 200
    hidden_id = "friend-" + "0" * 32
    assert call("GET", path + f"?member={hidden_id}", a.bob).status_code == 404
    assert call("DELETE", f"/v1/groups/{a.alpha}/accounts/{friend}", a.alice).status_code == 204
    assert call("GET", path + f"?member={member_id}", a.bob).status_code == 404
    assert "Synthetic Friend1#TEST" not in json.dumps(call("GET", path, a.bob).json())
    # The other group's view of its own account is unaffected.
    assert call("GET", f"/v1/groups/{a.bravo}/accounts/{a.friend}/overview", a.dave).status_code == 200


def test_members_link_their_own_account_by_riot_id(analytic):
    a, call = analytic, analytic.w.call
    link = lambda token, riot_id, group=None: call("POST", "/v1/me/accounts/link", token, json={
        "group": group or a.bravo, "riot_id": riot_id, "region": "americas", "platform": "NA1"})
    mine = lambda: {c["riot_id"].casefold(): c for c in call("GET", "/v1/me/accounts", a.dave).json()["accounts"]
                    if c["status"] != "ended"}

    # A Riot ID the group does not track yet: a pending request claimed by the member, no data, no PUUID.
    first = link(a.dave, "Dave Main#TEST")
    assert first.status_code == 201, first.text
    body = first.json()
    assert body["status"] == "claimed" and body["account_status"] == "requested"
    assert link(a.dave, "dave main#test").json()["id"] == body["id"]          # idempotent, case-insensitive
    assert body["account"] not in [x["id"] for x in call("GET", f"/v1/groups/{a.bravo}/accounts", a.dave).json()["accounts"]]
    admin_view = {x["id"]: x for x in call("GET", f"/v1/groups/{a.bravo}/accounts", a.carol).json()["accounts"]}
    assert admin_view[body["account"]]["status"] == "requested" and admin_view[body["account"]]["ownership"] == "claimed"
    assert mine()["dave main#test"]["account_status"] == "requested"
    claim = next(c for c in call("GET", f"/v1/groups/{a.bravo}/claims", a.carol).json()["claims"] if c["id"] == body["id"])
    assert claim["account_status"] == "requested"
    refused = call("POST", f"/v1/groups/{a.bravo}/claims/{body['id']}/verify", a.carol)
    assert refused.status_code == 409                                            # approve only once it is tracked

    # Validation and isolation: no Riot ID shape, no foreign group.
    assert link(a.dave, "no tag here").status_code == 400
    assert link(a.dave, "Dave#").status_code == 400
    assert link(a.bob, "Bob Main#TEST").status_code == 404                     # bob is not in bravo

    # The operator resolves the request; the member's claim follows to the tracked account.
    resolved = operator.approve_request(a.database, group_ref=a.bravo, account_ref=body["account"],
                                        puuid="SYNTHETIC-DAVE", synthetic=True)
    after = mine()["dave main#test"]
    assert after["account"] == resolved["account"] and after["account_status"] == "tracked" and after["id"] == body["id"]
    assert call("POST", f"/v1/groups/{a.bravo}/claims/{body['id']}/verify", a.carol).json()["status"] == "verified"
    assert mine()["dave main#test"]["verification"] == "admin_approved"

    # An account the group already tracks: a plain claim, no new request.
    tracked = link(a.dave, "Synthetic Friend1#TEST").json()
    assert tracked["account"] == a.friend and tracked["account_status"] == "tracked" and tracked["status"] == "claimed"

    # A request that resolves to an account already known to the server (merge): the claim moves with it.
    merge = link(a.dave, "Staging Owner#TEST").json()
    assert merge["account_status"] == "requested" and merge["account"] != a.owner
    operator.approve_request(a.database, group_ref=a.bravo, account_ref=merge["account"])
    assert mine()["staging owner#test"]["account"] == a.owner

    # Clean up the module-wide world.
    for claim_id in (body["id"], tracked["id"], merge["id"]):
        assert call("DELETE", f"/v1/me/accounts/{claim_id}", a.dave).status_code == 204
    assert call("DELETE", f"/v1/groups/{a.bravo}/accounts/{a.owner}", a.carol).status_code == 204
    assert call("DELETE", f"/v1/groups/{a.bravo}/accounts/{resolved['account']}", a.carol).status_code == 204


def test_requests_need_operator_approval_and_renames_keep_history(analytic):
    a, call = analytic, analytic.w.call
    request = call("POST", f"/v1/groups/{a.alpha}/accounts", a.alice,
                   json={"riot_id": "Synthetic Friend2#TEST", "region": "americas", "platform": "NA1"})
    assert request.status_code == 201 and request.json()["status"] == "requested"
    requested = request.json()["id"]
    assert call("GET", f"/v1/groups/{a.alpha}/accounts/{requested}/overview", a.alice).status_code == 404
    assert requested not in [entry["id"] for entry in call("GET", f"/v1/groups/{a.alpha}/accounts", a.bob).json()["accounts"]]
    synthetic = operator.approve_request(a.database, group_ref=a.alpha, account_ref=requested, puuid="SYNTHETIC-F2",
                                         synthetic=True)
    assert synthetic["source"] == "synthetic"
    no_data = call("GET", f"/v1/groups/{a.alpha}/accounts/{synthetic['account']}/overview", a.bob)
    assert no_data.status_code == 404 and no_data.json()["error"]["code"] == "no_data"
    with a.database.transaction() as connection:
        connection.execute(schema.accounts.update().where(schema.accounts.c.riot_id == "Staging Owner#TEST")
                           .values(riot_id="Renamed Owner#TEST"))
    assert operator.refresh_names(a.database)["renamed"] == 1
    names = [row["riot_id"] for row in rows(a.database, schema.league_account_names)
             if row["riot_id"] in ("Staging Owner#TEST", "Renamed Owner#TEST")]
    assert sorted(names) == ["Renamed Owner#TEST", "Staging Owner#TEST"]
    renamed = call("GET", f"/v1/groups/{a.alpha}/accounts/{a.owner}/overview", a.bob).json()
    assert renamed["account"]["riot_id"] == "Renamed Owner#TEST"
    with a.database.transaction() as connection:
        connection.execute(schema.accounts.update().where(schema.accounts.c.riot_id == "Renamed Owner#TEST")
                           .values(riot_id="Staging Owner#TEST"))
    operator.refresh_names(a.database)
