"""M5 staging acceptance checks: automatic match synchronization through the real API, worker and mock Riot service.

Runs in the staging tools container (``riftlab-server m5-check``) after the M3 and M4 checks. The worker collects from
the ``mock-riot`` container on the internal network; no request leaves the host and no real Riot key exists. Covers:
authorization (member, verified owner, administrator, outsider, anonymous), refresh and deduplication of overlapping
requests, simulated completed games (post-game priority, delayed Match-V5 availability, matching by start time),
backfill that yields to urgent work, 429 / network / corrupted-payload simulations, delayed timelines that are not
failures, safe diagnostics with no key or identifiers, and timings (queue latency, import duration, API responsiveness
during synchronization). Every identity is synthetic and unique to the run; the run's users are removed at the end.
"""

from __future__ import annotations

import time

import httpx
from sqlalchemy import select

from riftlab.server import fixtures
from riftlab.server.auth import operator
from riftlab.server.auth.passwords import Hasher
from riftlab.server.db import schema
from riftlab.server.m3check import Checker, _cleanup, _percentiles
from riftlab.server.m4check import _admin

DONE = ("done", "failed", "cancelled")
FORBIDDEN_TEXT = ("RGAPI", "mock-token", fixtures.OWNER_PUUID, "riot_api_key", "X-Riot-Token")


def run(database, base_url, mock_url="http://mock-riot:8099", *, timeout=420):
    c = Checker(database, base_url)
    mock = httpx.Client(base_url=mock_url, timeout=30)
    started = time.time()
    timings: dict = {}

    compat = c.call("GET", "/v1/compat").json()
    c.check("compat: API revision 3 or later", compat.get("revision", 0) >= 3, compat)
    c.check("mock Riot service reachable on the internal network", mock.get("/_mock/stats").status_code == 200)
    mock.post("/_mock/clear", json={})

    # --- identities and accounts -------------------------------------------------------------------------------
    admin, group = _admin(c, database, Hasher(1))
    prefix = f"m5c{c.run}"
    owner, friend, friend2 = _accounts(database, group)
    member_body, _ = c.user(admin, group, prefix + "m")
    member = member_body["access_token"]
    plain_body, _ = c.user(admin, group, prefix + "p")
    plain = plain_body["access_token"]
    outsider_name = prefix + "o"
    outsider = c.user(admin, group, outsider_name)[0]["access_token"]
    other = operator.create_group(database, name=f"Staging M5 Other {c.run}", admin_username=outsider_name)["group"]
    outsider_id = c.call("GET", "/v1/me", outsider).json()["id"]
    c.call("DELETE", f"/v1/groups/{group}/members/{outsider_id}", outsider)
    claim = c.call("POST", "/v1/me/accounts", member, json={"group": group, "account": owner}).json()
    c.call("POST", f"/v1/groups/{group}/claims/{claim.get('id')}/verify", admin)
    base = lambda account: f"/v1/groups/{group}/accounts/{account}/sync"
    for account in (owner, friend, friend2):  # known starting settings (an earlier run may have changed them)
        c.call("PATCH", base(account) + "/settings", admin, json={"enabled": True, "periodic": True,
                                                                   "members_may_refresh": False, "backfill_max_matches": 200})

    # --- authorization ------------------------------------------------------------------------------------------
    status = c.call("GET", base(owner), member)
    c.check("member reads sync status", status.status_code == 200, status.status_code)
    body = status.json() if status.status_code == 200 else {}
    c.check("collection mode is mock (no real Riot)", body.get("collection") == "mock", body.get("collection"))
    c.check("verified owner may refresh and report games", body.get("permissions", {}).get("refresh") is True
            and body.get("permissions", {}).get("post_game") is True, body.get("permissions"))
    c.check("member status hides administrator settings", "settings" not in body)
    c.check("outsider cannot see the account", c.call("GET", base(owner), outsider).status_code == 404)
    c.check("anonymous refused", c.call("GET", base(owner)).status_code == 401)
    c.check("other group's admin cannot refresh it", c.call("POST", base(owner) + "/refresh", outsider).status_code == 404)
    c.check("plain member cannot refresh a friend's account", c.call("POST", base(friend) + "/refresh", plain).status_code == 403)
    c.check("member cannot change settings", c.call("PATCH", base(owner) + "/settings", member, json={"periodic": False}).status_code == 403)
    c.check("member cannot start a backfill", c.call("POST", base(owner) + "/backfill", member, json={"matches": 10}).status_code == 403)
    c.check("member cannot read the queue overview", c.call("GET", f"/v1/groups/{group}/sync/overview", member).status_code == 403)
    c.check("no unrestricted collection endpoint", all(c.call(m, p, admin).status_code in (404, 405) for m, p in (
        ("GET", "/v1/riot/lol/match/v5/matches/ST1_1"), ("POST", "/v1/sync/collect"), ("GET", "/v1/sync/budget"))))
    c.check("Riot ID lookup is not offered", c.call("GET", "/v1/sync/lookup?riot_id=Someone%23EUW", admin).status_code in (404, 405))

    # --- refresh, overlapping requests, shared matches ---------------------------------------------------------
    before = mock.get("/_mock/stats").json()
    t0 = time.perf_counter()
    first = c.call("POST", base(owner) + "/refresh", member)
    again = c.call("POST", base(owner) + "/refresh", admin)
    c.check("refresh accepted", first.status_code == 202, first.text[:200])
    c.check("overlapping refresh joins the same job", again.status_code == 202 and again.json().get("joined_existing") is True, again.text[:200])
    friends = [c.call("POST", base(account) + "/refresh", admin) for account in (friend, friend2)]
    health = _sample_health(c, seconds=8)
    results = [_wait(c, admin if i else member, r.json().get("request"), timeout)
               for i, r in enumerate([first, *friends]) if r.status_code == 202]
    timings["refresh_three_accounts_seconds"] = round(time.perf_counter() - t0, 2)
    timings["api_health_during_sync"] = health
    c.check("all refreshes finished", all(r.get("state") == "done" for r in results), [r.get("state") for r in results])
    after = mock.get("/_mock/stats").json()
    c.check("each match detail and timeline downloaded at most once", after["max_served_per_resource"] <= 1, after)
    timings["riot_requests_first_refresh"] = {k: after["requests"].get(k, 0) - before["requests"].get(k, 0) for k in after["requests"]}
    owner_status = c.call("GET", base(owner), member).json()
    c.check("coverage reported", (owner_status.get("coverage") or {}).get("discovered", 0) > 0, owner_status.get("coverage"))
    c.check("state idle after refresh", owner_status.get("state") == "idle", owner_status.get("state"))
    repeat = c.call("POST", base(owner) + "/refresh", member).json()
    _wait(c, member, repeat.get("request"), timeout)
    c.check("a second refresh downloads nothing new", mock.get("/_mock/stats").json()["max_served_per_resource"] <= 1)

    # --- simulated completed game: post-game priority over a running backfill -----------------------------------
    c.call("PATCH", base(friend) + "/settings", admin, json={"backfill_max_matches": 200})
    backfill = c.call("POST", base(friend) + "/backfill", admin, json={"matches": 120})
    c.check("administrator starts a backfill", backfill.status_code == 202, backfill.text[:200])
    number = int(time.time()) % 100_000
    start_ms = int(time.time() * 1000) - 31 * 60_000
    game = mock.post("/_mock/game", json={"number": number, "friends": [0], "delay": 20, "started_ms": start_ms,
                                          "duration": 1800}).json()["match_id"]
    report = lambda token, account=owner: c.call("POST", "/v1/sync/post-game", token, json={
        "group": group, "account": account, "game_start_ms": start_ms, "duration_s": 1800})
    c.check("only the verified owner reports a finished game", report(admin).status_code == 403 and report(plain).status_code == 403)
    t0 = time.perf_counter()
    posted = report(member)
    c.check("post-game accepted", posted.status_code == 202, posted.text[:200])
    c.check("repeated post-game report joins the same job", report(member).json().get("joined_existing") is True)
    done = _wait(c, member, posted.json().get("request"), timeout)
    timings["post_game_to_verified_seconds"] = round(time.perf_counter() - t0, 2)
    c.check("post-game import verified the new match", done.get("result", {}).get("status") == "verified"
            and done.get("result", {}).get("match_id") == game, done)
    bf = c.call("GET", base(friend), admin).json()
    c.check("backfill did not block the completed game", bf.get("backfill", {}).get("state") in ("running", "paused", "limit", "complete", "queued", "none"), bf.get("backfill"))
    detail = c.call("GET", f"/v1/groups/{group}/accounts/{owner}/views/matches/{game}", member)
    c.check("the new game opens in the match view", detail.status_code == 200, detail.status_code)
    shared = c.call("GET", f"/v1/groups/{group}/accounts/{friend}/views/matches/{game}", admin)
    c.check("the same match is available for the friend in it", shared.status_code == 200, shared.status_code)

    # --- failure simulations -----------------------------------------------------------------------------------
    # Failures back off for real (15 s, then 60 s, with jitter), so the counts stay small to keep the run short.
    for label, fault in (("429 with Retry-After", {"method": "detail", "status": 429, "retry_after": 2, "limit_type": "application", "count": 2}),
                         ("network resets", {"method": "detail", "network": True, "count": 2}),
                         ("corrupted payload", {"method": "detail", "corrupt": True, "count": 1}),
                         ("Riot 503", {"method": "detail", "status": 503, "count": 1})):
        number += 1
        mock.post("/_mock/game", json={"number": number, "started_ms": int(time.time() * 1000) - 40 * 60_000, "duration": 1700})
        mock.post("/_mock/fault", json=fault)
        request = c.call("POST", base(owner) + "/refresh", member).json().get("request")
        result = _wait(c, member, request, timeout)
        stats = mock.get("/_mock/stats").json()
        c.check(f"{label}: retried and completed", result.get("state") == "done", result)
        c.check(f"{label}: nothing downloaded twice", stats["max_served_per_resource"] <= 1, stats)
        mock.post("/_mock/clear", json={})
    number += 1
    mock.post("/_mock/game", json={"number": number, "timeline_delay": None, "started_ms": int(time.time() * 1000) - 50 * 60_000})
    _wait(c, member, c.call("POST", base(owner) + "/refresh", member).json().get("request"), timeout)
    late = c.call("GET", base(owner), member).json()
    c.check("unpublished timeline is 'not yet available', not a failure", (late.get("timelines") or {}).get("not_yet_available", 0) >= 1
            and late.get("state") != "failed" and not late.get("error"), (late.get("timelines"), late.get("state"), late.get("error")))

    # --- diagnostics and privacy --------------------------------------------------------------------------------
    overview = c.call("GET", f"/v1/groups/{group}/sync/overview", admin)
    c.check("administrator reads queue and budget diagnostics", overview.status_code == 200 and "rate_budget" in overview.json())
    texts = [overview.text, c.call("GET", base(owner), member).text, c.call("GET", "/v1/sync/requests", member).text]
    c.check("no key, token or PUUID in sync responses", not any(s in text for text in texts for s in FORBIDDEN_TEXT))
    other_requests = c.call("GET", "/v1/sync/requests", plain).json().get("requests", [])
    c.check("members see only their own requests", other_requests == [], len(other_requests))
    c.check("another user's request is not readable", c.call("GET", f"/v1/sync/requests/{first.json().get('request')}", plain).status_code == 404)
    with database.read() as connection:
        rows = connection.execute(select(schema.matches.c.match_id)).scalars().all()
    c.check("matches stored once", len(rows) == len(set(rows)))
    timings["mock_stats"] = mock.get("/_mock/stats").json()

    c.check("synthetic check users removed and disabled", _cleanup(c, database, admin, group, prefix))
    c.http.close()
    mock.close()
    return {"ok": all(r["ok"] for r in c.results), "run": c.run, "passed": sum(r["ok"] for r in c.results),
            "failed": [r for r in c.results if not r["ok"]], "checks": c.results, "timings": timings,
            "seconds": round(time.time() - started, 1), "other_group": other}


def _accounts(database, group):
    """The mock's synthetic owner and two friends, registered in the archive and tracked by the staging group."""
    now = time.time()
    people = [(fixtures.OWNER_PUUID, fixtures.OWNER_RIOT_ID)] + [(puuid, f"{name}#TEST") for name, puuid in fixtures.FRIENDS[:2]]
    with database.transaction() as connection:
        database.insert_ignore(connection, schema.accounts, [
            {"puuid": puuid, "region": "americas", "riot_id": riot_id, "platform": "NA1", "resolved_at": now}
            for puuid, riot_id in people])
    return [operator.attach_account(database, group_ref=group, puuid=puuid)["account"] for puuid, _ in people]


def _wait(c, token, request, timeout):
    deadline = time.monotonic() + timeout
    body = {}
    while request and time.monotonic() < deadline:
        body = c.call("GET", f"/v1/sync/requests/{request}", token).json()
        if body.get("state") in DONE:
            return body
        time.sleep(1.0)
    return {**body, "state": body.get("state", "missing") + " (timed out)"}


def _sample_health(c, seconds):
    """API latency while the worker synchronizes (the API must stay responsive)."""
    samples, stop = [], time.monotonic() + seconds
    while time.monotonic() < stop:
        begin = time.perf_counter()
        c.call("GET", "/v1/health")
        samples.append(time.perf_counter() - begin)
        time.sleep(0.2)
    return _percentiles(samples)
