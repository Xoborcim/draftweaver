"""Worker crash drill (staging only, synthetic data): kill the worker with SIGKILL in the middle of a backfill and
prove that synchronization recovers by itself without losing or duplicating work.

Two phases in the staging tools container, with the kill done by the host in between::

    riftlab-server kill-drill start                 # starts a 150-match backfill, waits until it is importing
    docker kill -s KILL <worker>; docker compose up -d worker
    riftlab-server kill-drill finish --account <id> --before <n>

``finish`` waits for the backfill to complete and checks: the interrupted job was recovered (not left ``running``),
no sync job failed, the backfill continued past where it was killed, nothing was downloaded twice from the mock Riot
service, and the API stayed ready. Riot is never contacted (collection mode ``mock``).
"""

from __future__ import annotations

import time

import httpx
from sqlalchemy import select

from riftlab.server.auth.passwords import Hasher
from riftlab.server.db import schema
from riftlab.server.auth import operator
from riftlab.server.m3check import STAGING_ADMIN, Checker
from riftlab.server.m4check import _admin
from riftlab.server.m5check import _accounts

BACKFILL = 150


def _progress(database, account):
    with database.read() as connection:
        row = connection.execute(
            select(schema.sync_accounts.c.state, schema.sync_accounts.c.backfill_state, schema.sync_accounts.c.backfill_imported)
            .select_from(schema.sync_accounts.join(schema.league_accounts,
                                                   schema.sync_accounts.c.account_id == schema.league_accounts.c.id))
            .where(schema.league_accounts.c.public_id == account)).first()
    return dict(row._mapping) if row else {}


def _sync_jobs(database, since):
    with database.read() as connection:
        rows = connection.execute(select(schema.job_queue.c.id, schema.job_queue.c.kind, schema.job_queue.c.state,
                                         schema.job_queue.c.attempts, schema.job_queue.c.error)
                                  .where(schema.job_queue.c.kind.like("sync_%"), schema.job_queue.c.created_at >= since)).all()
    return [dict(row._mapping) for row in rows]


def start(database, base_url, mock_url="http://mock-riot:8099", *, timeout=300):
    c = Checker(database, base_url)
    mock = httpx.Client(base_url=mock_url, timeout=30)
    mock.post("/_mock/clear", json={})
    admin, _ = _admin(c, database, Hasher(1))
    # Its own group: tracking the fixture friends in the staging group would change what the M4 checks expect.
    group = operator.create_group(database, name=f"Kill drill {c.run}", admin_username=STAGING_ADMIN)["group"]
    account = _accounts(database, group)[2]
    base = f"/v1/groups/{group}/accounts/{account}/sync"
    c.call("PATCH", base + "/settings", admin, json={"enabled": True, "periodic": False, "backfill_max_matches": 200})
    started = time.time()
    response = c.call("POST", base + "/backfill", admin, json={"matches": BACKFILL})
    deadline = time.monotonic() + timeout
    progress = _progress(database, account)
    while time.monotonic() < deadline and (progress.get("backfill_imported") or 0) < 5:
        time.sleep(0.5)
        progress = _progress(database, account)
    return {"ok": response.status_code == 202 and (progress.get("backfill_imported") or 0) >= 5, "account": account,
            "since": started, "before": progress.get("backfill_imported"), "progress": progress,
            "mock": mock.get("/_mock/stats").json().get("max_served_per_resource")}


def finish(database, base_url, account, before, since, mock_url="http://mock-riot:8099", *, timeout=900):
    from datetime import datetime, timezone

    c = Checker(database, base_url)
    mock = httpx.Client(base_url=mock_url, timeout=30)
    deadline = time.monotonic() + timeout
    progress = _progress(database, account)
    while time.monotonic() < deadline and progress.get("backfill_state") not in ("complete", "limit"):
        time.sleep(2)
        progress = _progress(database, account)
    while time.monotonic() < deadline and any(j["state"] in ("queued", "running") for j in _sync_jobs(database, datetime.fromtimestamp(since, timezone.utc))):
        time.sleep(2)
    jobs = _sync_jobs(database, datetime.fromtimestamp(since, timezone.utc))
    stats = mock.get("/_mock/stats").json()
    c.check("backfill completed after the worker was killed", progress.get("backfill_state") in ("complete", "limit"), progress)
    c.check("backfill continued past the point of the kill", (progress.get("backfill_imported") or 0) > before,
            f"{before} -> {progress.get('backfill_imported')}")
    c.check("the interrupted job was recovered and retried (none left running)",
            any(j["attempts"] >= 2 for j in jobs) and not any(j["state"] == "running" for j in jobs),
            [(j["kind"], j["state"], j["attempts"]) for j in jobs][:12])
    c.check("no synchronization job failed", not any(j["state"] == "failed" for j in jobs),
            [(j["kind"], j["error"]) for j in jobs if j["state"] == "failed"][:5])
    c.check("nothing downloaded twice from the Riot service", stats.get("max_served_per_resource", 99) <= 1, stats)
    c.check("API ready after the drill", c.call("GET", "/v1/ready").status_code == 200)
    return {"ok": all(r["ok"] for r in c.results), "passed": sum(r["ok"] for r in c.results), "total": len(c.results),
            "results": c.results, "progress": progress, "jobs": len(jobs)}
