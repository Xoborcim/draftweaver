"""M4 staging acceptance checks: the connected-desktop API surface through the real API container.

Runs in the staging tools container (``riftlab-server m4-check``) after the M3 checks. Covers the version handshake,
the desktop views (authorization for anonymous / member / outsider, no PUUIDs or private desktop data, explorer
bounds), refresh failure reasons, admin-approved ownership labelling, and a timing sample of the views. Every identity
is synthetic and unique to the run (``m4c<run>…``); passwords and tokens stay in this process's memory and are never
printed. The run's users are removed and disabled at the end.
"""

from __future__ import annotations

import time

from riftlab.server.auth import operator
from riftlab.server.auth.passwords import Hasher
from riftlab.server.m3check import (STAGING_ADMIN, STAGING_GROUP, Checker, _attach, _bootstrapped, _cleanup, _password,
                                    _percentiles)

VIEWS = ("analytics", "analytics?queue=420", "explorer?limit=50", "records", "sessions?ranked=true", "activity", "search?q=Jhin",
         "status", "team/members/self?queue=420")


def run(database, base_url):
    c = Checker(database, base_url)
    started = time.time()
    hasher = Hasher(1)

    # --- version handshake --------------------------------------------------------------------------------------
    compat = c.call("GET", "/v1/compat")
    body = compat.json() if compat.status_code == 200 else {}
    c.check("compat is public", compat.status_code == 200, compat.status_code)
    c.check("compat reveals only the API contract", set(body) == {"service", "api", "revision", "minimum_desktop"}, body)
    c.check("compat: API 1, revision 2 or later", body.get("api") == 1 and body.get("revision", 0) >= 2, body)
    c.check("compat reveals no package version", "0.8.0.dev" not in compat.text and "version" not in compat.text, compat.text)

    # --- identities ---------------------------------------------------------------------------------------------
    admin, group = _admin(c, database, hasher)
    prefix = f"m4c{c.run}"
    member_body, member_password = c.user(admin, group, prefix + "m")
    member = member_body.get("access_token")
    outsider_name = prefix + "o"
    outsider_body, _ = c.user(admin, group, outsider_name)
    other = operator.create_group(database, name=f"Staging M4 Other {c.run}", admin_username=outsider_name)["group"]
    outsider = outsider_body["access_token"]
    outsider_id = c.call("GET", "/v1/me", outsider).json()["id"]
    c.call("DELETE", f"/v1/groups/{group}/members/{outsider_id}", outsider)
    owner = _attach(database, group, "Staging Owner#TEST")
    friend_elsewhere = _attach(database, other, "Synthetic Friend1#TEST")
    base = f"/v1/groups/{group}/accounts/{owner}/views"

    # --- desktop views: authorization, timing, content ----------------------------------------------------------
    first, cached, texts = {}, {}, []
    for view in VIEWS:
        name = view.split("?")[0]
        begin = time.perf_counter()
        response = c.call("GET", f"{base}/{view}", member)
        first[name] = round(time.perf_counter() - begin, 3)
        c.check(f"member reads view {name}", response.status_code == 200, response.status_code)
        texts.append(response.text)
        begin = time.perf_counter()
        c.call("GET", f"{base}/{view}", member)
        cached[name] = round(time.perf_counter() - begin, 3)
        denied = c.call("GET", f"{base}/{view}", outsider)
        c.check(f"outsider denied view {name}", denied.status_code == 404 and "data" not in denied.json(), denied.status_code)
        c.check(f"anonymous refused view {name}", c.call("GET", f"{base}/{view}").status_code == 401)
    page = c.call("GET", f"{base}/explorer?limit=5", member).json().get("data", {})
    matches = [row["match_id"] for row in page.get("matches", [])]
    if matches:
        detail = c.call("GET", f"{base}/matches/{matches[0]}", member)
        c.check("member reads match detail view", detail.status_code == 200, detail.status_code)
        texts.append(detail.text)
        coaching = detail.json().get("data", {}).get("coaching") or {}
        c.check("match view carries no private training data", coaching.get("training", {}) in ({}, None), coaching.get("training"))
        champion = page["matches"][0]["champion_name"]
        c.check("member reads champion view", c.call("GET", f"{base}/champions/{champion}", member).status_code == 200)
        only = c.call("GET", f"{base}/explorer?ids={','.join(matches[:2])}", member).json().get("data", {})
        c.check("explorer id filter", sorted(r["match_id"] for r in only.get("matches", [])) == sorted(matches[:2]))
    else:
        c.check("member reads match detail view", False, "no matches for the staging owner")
    c.check("views contain no PUUIDs", not any('"puuid"' in text for text in texts))
    private = [(index, word) for index, text in enumerate(texts) for word in ('"bookmarks"', '"goal_versions"', '"notes": [{')
               if word in text]
    c.check("views contain no private desktop data", not private, private)
    c.check("explorer rejects out-of-bounds requests",
            all(c.call("GET", f"{base}/explorer?{bad}", member).status_code == 400
                for bad in ("limit=201", "offset=-1", "ids=" + ",".join(["NA1_1"] * 201), "result=draw")))
    c.check("cross-group account refused in views",
            c.call("GET", f"/v1/groups/{group}/accounts/{friend_elsewhere}/views/analytics", member).status_code == 404)
    explore = c.call("POST", f"{base}/team/explore", outsider, json={"members": ["self", "a", "b", "c", "d"], "queue": 440})
    c.check("outsider denied team explorer", explore.status_code == 404)

    # --- refresh failure reasons (only the token holder learns why) ------------------------------------------------
    reasons = _refresh_reasons(c, prefix, admin, group)
    for reason, observed in reasons.items():
        c.check(f"refresh reports {reason}", observed == reason, observed)

    # --- ownership labelling ----------------------------------------------------------------------------------------
    claim = c.call("POST", "/v1/me/accounts", member, json={"group": group, "account": owner})
    claim_id = claim.json().get("id") if claim.status_code in (200, 201) else None
    if claim_id:
        c.call("POST", f"/v1/groups/{group}/claims/{claim_id}/verify", admin)
        mine = {r["id"]: r for r in c.call("GET", "/v1/me/accounts", member).json()["accounts"]}
        listed = {r["id"]: r for r in c.call("GET", f"/v1/groups/{group}/accounts", admin).json()["accounts"]}
        c.check("approved ownership is labelled admin_approved", mine.get(claim_id, {}).get("verification") == "admin_approved"
                and listed.get(owner, {}).get("verification") == "admin_approved", (mine.get(claim_id), listed.get(owner)))
        c.check("nothing claims Riot verification", "riot_verified" not in c.call("GET", f"/v1/groups/{group}/accounts", admin).text)
        c.call("DELETE", f"/v1/groups/{group}/claims/{claim_id}", admin)
    else:
        c.check("approved ownership is labelled admin_approved", False, claim.status_code)

    c.check("synthetic check users removed and disabled", _cleanup(c, database, admin, group, prefix))
    c.http.close()
    return {"ok": all(r["ok"] for r in c.results), "run": c.run, "passed": sum(r["ok"] for r in c.results),
            "failed": [r for r in c.results if not r["ok"]], "checks": c.results, "seconds": round(time.time() - started, 1),
            "view_seconds": {"first": first, "cached": cached, "first_summary": _percentiles(list(first.values())),
                             "cached_summary": _percentiles(list(cached.values()))}}


def _admin(c, database, hasher):
    """The synthetic staging admin, with a fresh password set through the operator path (as the M3 check does)."""
    password = _password()
    c.secrets.append(password)
    if not _bootstrapped(database):
        operator.bootstrap(database, group_name=STAGING_GROUP, username=STAGING_ADMIN, password=password, hasher=hasher)
    else:
        temporary = _password()
        c.secrets.append(temporary)
        operator.reset_password(database, username=STAGING_ADMIN, password=temporary, hasher=hasher)
        _, body = c.login(STAGING_ADMIN, temporary)
        c.call("POST", "/v1/me/password", body.get("access_token"), json={"current_password": temporary, "new_password": password})
    _, body = c.login(STAGING_ADMIN, password)
    admin = body.get("access_token")
    return admin, c.call("GET", "/v1/groups", admin).json()["groups"][0]["id"]


def _refresh_reasons(c, prefix, admin, group):
    body, password = c.user(admin, group, prefix + "r")
    name = prefix + "r"
    refresh = lambda token: c.call("POST", "/v1/auth/refresh", json={"refresh_token": token}).json().get("error", {}).get("reason")
    observed = {}
    _, first = c.login(name, password)
    rotated = c.call("POST", "/v1/auth/refresh", json={"refresh_token": first.get("refresh_token")})
    c.secrets += [rotated.json().get("access_token", ""), rotated.json().get("refresh_token", "")]
    observed["refresh_replay"] = refresh(first.get("refresh_token"))
    _, session = c.login(name, password)
    c.call("POST", "/v1/auth/logout", session.get("access_token"))
    observed["session_revoked"] = refresh(session.get("refresh_token"))
    _, device = c.login(name, password)
    c.call("DELETE", f"/v1/me/devices/{device.get('device_id')}", body.get("access_token"))
    observed["device_revoked"] = refresh(device.get("refresh_token"))
    _, changing = c.login(name, password)
    _, fresh = c.login(name, password)
    new_password = _password()
    c.secrets.append(new_password)
    c.call("POST", "/v1/me/password", fresh.get("access_token"), json={"current_password": password, "new_password": new_password})
    observed["password_changed"] = refresh(changing.get("refresh_token"))
    return observed


def desktop_fixture(database, base_url):
    """A synthetic user and group for driving the real desktop against staging through an SSH tunnel.

    Creates ``m4d<run>`` (admin of its own group "Staging Desktop <run>", tracking the synthetic owner and friend
    accounts) and returns its generated password for the test harness. Staging is synthetic-only; run
    ``m4-desktop-cleanup`` afterwards to disable the user and remove the group's members.
    """
    c = Checker(database, base_url)
    admin, group = _admin(c, database, Hasher(1))
    name = f"m4d{c.run}"
    body, password = c.user(admin, group, name)
    desk = operator.create_group(database, name=f"Staging Desktop {c.run}", admin_username=name)["group"]
    me = c.call("GET", "/v1/me", body["access_token"]).json()["id"]
    c.call("DELETE", f"/v1/groups/{group}/members/{me}", body["access_token"])
    owner = _attach(database, desk, "Staging Owner#TEST")
    friend = _attach(database, desk, "Synthetic Friend1#TEST")
    c.http.close()
    return {"username": name, "password": password, "alpha": desk, "owner": owner, "friend": friend,
            "owner_riot_id": "Staging Owner#TEST", "friend_riot_id": "Synthetic Friend1#TEST", "invitation": "rli_unused"}


def desktop_cleanup(database, username):
    if not username.startswith("m4d"):
        raise ValueError("only m4d… desktop fixture users can be cleaned up here")
    operator.set_user_status(database, username=username, status="disabled")
    return {"disabled": username}
