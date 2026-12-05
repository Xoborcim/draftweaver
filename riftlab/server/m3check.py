"""M3 staging acceptance checks: identity, sessions, groups and protected analytics through the real API.

Runs in the staging tools container (``riftlab-server m3-check``): operator steps use the database directly (as the
operator CLI does), everything a user does goes over HTTP to the API container. Every identity is synthetic and
unique to the run (``m3c<run>…``); passwords and tokens exist only in this process's memory and are never printed.
Ends with a concurrency sample (logins and analytics) for the performance record.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import secrets
import statistics
import time

import httpx
from sqlalchemy import select, update

from riftlab.server.auth import operator
from riftlab.server.auth.passwords import Hasher
from riftlab.server.db import schema, utcnow

STAGING_ADMIN, STAGING_GROUP = "staging-admin", "Staging Group"


def _password():
    return "m3-" + secrets.token_urlsafe(18)


class Checker:
    def __init__(self, database, base_url):
        self.database = database
        self.http = httpx.Client(base_url=base_url, timeout=60)
        self.results, self.secrets = [], []
        self.run = secrets.token_hex(3)

    def check(self, name, ok, detail=""):
        self.results.append({"check": name, "ok": bool(ok), "detail": str(detail)[:300]})
        return ok

    def call(self, method, path, token=None, **kwargs):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.http.request(method, path, headers=headers, **kwargs)

    def login(self, username, password):
        response = self.call("POST", "/v1/auth/login", json={"username": username, "password": password,
                                                             "device": {"label": "m3-check", "platform": "linux"}})
        body = response.json() if response.status_code == 200 else {}
        self.secrets += [body.get("access_token", ""), body.get("refresh_token", "")]
        return response, body

    def user(self, admin, group, name):
        invitation = self.call("POST", f"/v1/groups/{group}/invitations", admin, json={"label": "m3-check"}).json()
        password = _password()
        self.secrets += [invitation["invitation"], password]
        response = self.call("POST", "/v1/auth/register", json={
            "invitation": invitation["invitation"], "username": name, "display_name": name, "password": password,
            "device": {"label": "m3-check", "platform": "linux"}})
        body = response.json()
        self.secrets += [body.get("access_token", ""), body.get("refresh_token", "")]
        return body, password


def run(database, base_url, *, users=6):
    c = Checker(database, base_url)
    started = time.time()
    hasher = Hasher(1)

    # --- public probes -----------------------------------------------------------------------------------------
    health, ready = c.call("GET", "/v1/health"), c.call("GET", "/v1/ready")
    c.check("health reveals only a status", health.json() == {"status": "ok"}, health.text)
    c.check("stack ready", ready.status_code == 200, ready.text)
    c.check("ready reveals no version", set(ready.json()) == {"status", "checks"} and "version" not in ready.text, ready.text)
    c.check("no docs or OpenAPI", all(c.call("GET", path).status_code == 404 for path in ("/docs", "/openapi.json")))
    c.check("anonymous requests are refused", c.call("GET", "/v1/groups").status_code == 401)

    # --- bootstrap (idempotent; reruns reset the synthetic admin's password through the operator path) -----------
    admin_password = _password()
    c.secrets.append(admin_password)
    result, _ = operator.bootstrap(database, group_name=STAGING_GROUP, username=STAGING_ADMIN, password=admin_password,
                                   hasher=hasher) if not _bootstrapped(database) else ({"status": "rerun"}, None)
    if result["status"] == "rerun":
        temporary = _password()
        c.secrets.append(temporary)
        operator.reset_password(database, username=STAGING_ADMIN, password=temporary, hasher=hasher)
        response, body = c.login(STAGING_ADMIN, temporary)
        blocked = c.call("GET", "/v1/groups", body.get("access_token"))
        c.check("operator reset forces a password change", blocked.status_code == 403, blocked.text)
        changed = c.call("POST", "/v1/me/password", body.get("access_token"),
                         json={"current_password": temporary, "new_password": admin_password})
        c.check("password change after reset", changed.status_code == 200, changed.text)
    again, _ = operator.bootstrap(database, group_name=STAGING_GROUP, username=STAGING_ADMIN, password=_password(),
                                  hasher=hasher)
    c.check("bootstrap is idempotent", again["status"] == "already_bootstrapped", again)
    try:
        operator.bootstrap(database, group_name=STAGING_GROUP, username="intruder", password=_password(), hasher=hasher)
        c.check("bootstrap refuses replacement", False)
    except operator.OperatorError as error:
        c.check("bootstrap refuses replacement", error.exit_code == 3)
    _, admin_body = c.login(STAGING_ADMIN, admin_password)
    admin = admin_body.get("access_token")
    group = c.call("GET", "/v1/groups", admin).json()["groups"][0]["id"]

    # --- invitations and registration ----------------------------------------------------------------------------
    prefix = f"m3c{c.run}"
    member_body, member_password = c.user(admin, group, prefix + "m")
    member = member_body.get("access_token")
    c.check("invited member registers as member", c.call("GET", "/v1/groups", member).json()["groups"][0]["role"] == "member")
    invitation = c.call("POST", f"/v1/groups/{group}/invitations", admin, json={}).json()
    c.secrets.append(invitation["invitation"])
    dup = c.call("POST", "/v1/auth/register", json={"invitation": invitation["invitation"], "username": prefix + "m",
                                                     "display_name": "dup", "password": _password()})
    c.check("duplicate username refused", dup.status_code == 409, dup.text)

    def redeem(index):
        password = _password()
        c.secrets.append(password)
        return c.call("POST", "/v1/auth/register", json={"invitation": invitation["invitation"],
                                                         "username": f"{prefix}r{index}", "display_name": "racer",
                                                         "password": password}).status_code
    with ThreadPoolExecutor(6) as pool:
        statuses = list(pool.map(redeem, range(6)))
    c.check("concurrent redemption admits exactly one", statuses.count(201) == 1 and set(statuses) <= {201, 400}, statuses)
    revoked = c.call("POST", f"/v1/groups/{group}/invitations", admin, json={}).json()
    c.secrets.append(revoked["invitation"])
    c.call("DELETE", f"/v1/groups/{group}/invitations/{revoked['id']}", admin)
    c.check("revoked invitation refused", c.call("POST", "/v1/auth/register", json={
        "invitation": revoked["invitation"], "username": prefix + "x", "display_name": "x",
        "password": _password()}).status_code == 400)
    expiring = c.call("POST", f"/v1/groups/{group}/invitations", admin, json={}).json()
    c.secrets.append(expiring["invitation"])
    with database.transaction() as connection:
        inv = schema.auth_invitations
        connection.execute(update(inv).where(inv.c.public_id == expiring["id"]).values(expires_at=utcnow()))
    c.check("expired invitation refused", c.call("POST", "/v1/auth/register", json={
        "invitation": expiring["invitation"], "username": prefix + "y", "display_name": "y",
        "password": _password()}).status_code == 400)

    # --- login failures and rate limiting -----------------------------------------------------------------------
    _early_in_window()
    failures = [c.call("POST", "/v1/auth/login", json={"username": prefix + "m", "password": "wrong-" + _password()})
                .status_code for _ in range(5)]
    limited = c.call("POST", "/v1/auth/login", json={"username": prefix + "m", "password": member_password})
    c.check("invalid credentials are generic 401", failures == [401] * 5, failures)
    c.check("login rate limit (5/min per username)", limited.status_code == 429 and "retry-after" in limited.headers,
            limited.status_code)

    # --- sessions -----------------------------------------------------------------------------------------------
    first = member_body
    rotated = c.call("POST", "/v1/auth/refresh", json={"refresh_token": first["refresh_token"]}).json()
    c.secrets += [rotated.get("access_token", ""), rotated.get("refresh_token", "")]
    c.check("refresh rotates", c.call("GET", "/v1/me", rotated.get("access_token")).status_code == 200
            and c.call("GET", "/v1/me", first["access_token"]).status_code == 401)
    replay = c.call("POST", "/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    c.check("refresh replay revokes the family", replay.status_code == 401
            and c.call("GET", "/v1/me", rotated.get("access_token")).status_code == 401)
    second_body, second_password = c.user(admin, group, prefix + "d")
    response, other_device = c.login(prefix + "d", second_password)
    if not c.check("second device login", response.status_code == 200, response.status_code):
        return _finish(c, started, {}, {})
    devices = c.call("GET", "/v1/me/devices", other_device["access_token"]).json()["devices"]
    target = next(device["id"] for device in devices if not device["current"])
    c.call("DELETE", f"/v1/me/devices/{target}", other_device["access_token"])
    c.check("device revocation", c.call("GET", "/v1/me", second_body["access_token"]).status_code == 401
            and c.call("GET", "/v1/me", other_device["access_token"]).status_code == 200)
    new_password = _password()
    c.secrets.append(new_password)
    c.call("POST", "/v1/me/password", other_device["access_token"],
           json={"current_password": second_password, "new_password": new_password})
    c.check("password change revokes sessions", c.call("GET", "/v1/me", other_device["access_token"]).status_code == 401)

    # --- groups, accounts and analytics -------------------------------------------------------------------------
    outsider_admin = prefix + "o"
    outsider_body, _ = c.user(admin, group, outsider_admin)
    other = operator.create_group(database, name=f"Staging Other {c.run}", admin_username=outsider_admin)["group"]
    outsider = outsider_body["access_token"]
    me = c.call("GET", "/v1/me", outsider).json()["id"]
    c.call("DELETE", f"/v1/groups/{group}/members/{me}", outsider)
    owner = _attach(database, group, "Staging Owner#TEST")
    _attach(database, other, "Synthetic Friend1#TEST")
    member = _fresh_member(c, admin, group, prefix + "a")
    base = f"/v1/groups/{group}/accounts/{owner}"
    timings = {}
    for name in ("overview", "champions", "roles", "rolling", "sessions", "laning", "economy", "deaths", "records",
                 "matches", "ranks", "duo", "team", "matchups?champion=Jhin"):
        start = time.perf_counter()
        response = c.call("GET", f"{base}/{name}", member)
        timings[name] = round(time.perf_counter() - start, 3)
        c.check(f"member reads {name.split('?')[0]}", response.status_code == 200, response.status_code)
        denied = c.call("GET", f"{base}/{name}", outsider)
        c.check(f"outsider denied {name.split('?')[0]}", denied.status_code == 404 and "data" not in denied.json())
    c.check("cached result served after authorization", c.call("GET", base + "/overview", member).json()["cache"] == "hit")
    c.check("cross-group account id refused",
            c.call("GET", f"/v1/groups/{other}/accounts/{owner}/overview", outsider).status_code == 404)
    c.check("member cannot administer", c.call("POST", f"/v1/groups/{group}/invitations", member, json={}).status_code == 403)
    c.check("other group's admin cannot administer this group",
            c.call("GET", f"/v1/groups/{group}/members", outsider).status_code == 404)
    me_admin = c.call("GET", "/v1/me", admin).json()["id"]
    c.check("final admin cannot leave", c.call("DELETE", f"/v1/groups/{group}/members/{me_admin}", admin).status_code == 409)
    removed = _fresh_member(c, admin, group, prefix + "z")
    removed_id = c.call("GET", "/v1/me", removed).json()["id"]
    c.call("DELETE", f"/v1/groups/{group}/members/{removed_id}", admin)
    c.check("removed member's token loses access", c.call("GET", base + "/overview", removed).status_code == 404)

    # --- audit redaction ----------------------------------------------------------------------------------------
    text = _auth_text(database)
    leaked = [value[:6] for value in c.secrets if value and value in text]
    c.check("no password, token or invitation stored in clear", not leaked, leaked)
    events = c.call("GET", f"/v1/groups/{group}/audit?limit=100", admin).json()["events"]
    c.check("group audit visible to admin without client references",
            events and all("client_ref" not in event for event in events))
    c.check("member cannot read audit", c.call("GET", f"/v1/groups/{group}/audit", member).status_code == 403)

    # --- performance sample -------------------------------------------------------------------------------------
    perf = _performance(c, admin, group, base, prefix, users)
    c.check("synthetic check users removed and disabled", _cleanup(c, database, admin, group, prefix))
    return _finish(c, started, timings, perf)


def _early_in_window(window=60, margin=20):
    """Fixed windows: start a rate-limit probe early in a window so it cannot straddle a boundary."""
    remaining = window - time.time() % window
    if remaining < margin:
        time.sleep(remaining + 0.5)


def _cleanup(c, database, admin, group, prefix):
    """Remove this run's synthetic users from the staging group and disable them (keeps reruns within limits)."""
    ok = True
    for member in c.call("GET", f"/v1/groups/{group}/members?limit=100", admin).json().get("members", []):
        if member["username"].startswith(prefix):
            ok &= c.call("DELETE", f"/v1/groups/{group}/members/{member['id']}", admin).status_code == 204
    u = schema.auth_users
    with database.read() as connection:
        names = connection.execute(select(u.c.username).where(u.c.username.like(prefix + "%"),
                                                              u.c.status == "active")).scalars().all()
    for name in names:
        operator.set_user_status(database, username=name, status="disabled")
    return ok


def _finish(c, started, timings, perf):
    c.http.close()
    return {"ok": all(result["ok"] for result in c.results), "run": c.run, "passed": sum(r["ok"] for r in c.results),
            "failed": [r for r in c.results if not r["ok"]], "checks": c.results, "analytics_seconds": timings,
            "performance": perf, "seconds": round(time.time() - started, 1)}


def _bootstrapped(database):
    with database.read() as connection:
        return connection.execute(select(schema.server_settings.c.value).where(
            schema.server_settings.c.key == operator.BOOTSTRAP_KEY)).scalar() is not None


def _attach(database, group, riot_id):
    try:
        return operator.attach_account(database, group_ref=group, riot_id=riot_id)["account"]
    except operator.OperatorError:  # staging without that archive account: a synthetic placeholder
        # Its own Riot ID: reusing the fixture's would make that Riot ID ambiguous on every later run (409).
        token = secrets.token_hex(8)
        name, _, tag = riot_id.rpartition("#")
        return operator.attach_account(database, group_ref=group, riot_id=f"{name} {token[:4]}#{tag}", synthetic=True,
                                       puuid="SYNTHETIC-" + token)["account"]


def _fresh_member(c, admin, group, name):
    body, _ = c.user(admin, group, name)
    return body["access_token"]


def _auth_text(database):
    parts = []
    with database.read() as connection:
        for name in schema.M3_TABLES:
            for row in connection.execute(select(schema.metadata.tables[name])):
                parts.append(json.dumps(list(row), default=str))
    return "\n".join(parts)


def _percentiles(values):
    values = sorted(values)
    if not values:
        return {}
    return {"n": len(values), "p50": round(statistics.median(values), 3),
            "p95": round(values[min(len(values) - 1, int(len(values) * 0.95))], 3), "max": round(values[-1], 3)}


def _performance(c, admin, group, base, prefix, users):
    accounts = []
    for index in range(users):
        body, password = c.user(admin, group, f"{prefix}p{index}")
        accounts.append((f"{prefix}p{index}", password, body["access_token"]))

    def login(account):
        start = time.perf_counter()
        response, body = c.login(account[0], account[1])
        return time.perf_counter() - start, response.status_code

    def read(account, path):
        start = time.perf_counter()
        status = c.call("GET", base + path, account[2]).status_code
        return time.perf_counter() - start, status

    hasher = Hasher(1)
    encoded = hasher.hash("benchmark password 123")
    samples = []
    for _ in range(5):  # this container's CPU share, not the API's; the login sample includes the API's limit
        begin = time.perf_counter()
        hasher.verify(encoded, "benchmark password 123")
        samples.append(time.perf_counter() - begin)
    start = time.perf_counter()
    with ThreadPoolExecutor(users) as pool:
        logins = list(pool.map(login, accounts))
    login_wall = time.perf_counter() - start
    paths = ["/overview", "/matches?limit=50", "/champions", "/duo", "/team", "/records"]
    start = time.perf_counter()
    with ThreadPoolExecutor(users) as pool:
        reads = list(pool.map(lambda job: read(*job), [(account, path) for account in accounts for path in paths]))
    read_wall = time.perf_counter() - start
    return {"concurrent_users": users, "argon2id_verify_tools_container": _percentiles(samples),
            "logins": {**_percentiles([t for t, _ in logins]), "wall_seconds": round(login_wall, 3),
                       "statuses": sorted({s for _, s in logins})},
            "analytics_reads": {**_percentiles([t for t, _ in reads]), "wall_seconds": round(read_wall, 3),
                                "statuses": sorted({s for _, s in reads})}}
