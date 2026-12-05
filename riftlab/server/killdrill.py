"""Worker crash drill (staging only, synthetic data): kill the worker with SIGKILL in the middle of a backfill and
prove that synchronization recovers by itself without losing or duplicating work.

Run on a fresh staging database with ``STAGING_MOCK_MATCHES=300`` in staging.env (the synthetic owner then has a
backfill long enough to be killed mid-run). Two phases in the staging tools container, with the kill done by the host
in between::

    riftlab-server kill-drill start                 # starts a 150-match backfill, waits until 5 new matches are in
    docker kill -s KILL <worker>; docker compose up -d worker
    riftlab-server kill-drill finish --account <id> --before <n> --since <timestamp>

``finish`` waits for the backfill to complete and checks: the interrupted job was recovered (not left ``running``),
no sync job failed, the backfill continued past where it was killed, at most the interrupted download was fetched
again, nothing was stored twice, and the API stayed ready. Riot is never contacted (collection mode ``mock``).
"""

from __future__ import annotations

import time

import httpx
from sqlalchemy import func, select

from riftlab.server.auth import operator
from riftlab.server.auth.passwords import Hasher
from riftlab.server.db import schema, utcnow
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
    jobs = schema.jobs
    with database.read() as connection:
        rows = connection.execute(
            select(jobs.c.id, jobs.c.kind, jobs.c.state, jobs.c.attempts, jobs.c.error)
            .where(jobs.c.kind.like("sync_%"), jobs.c.created_at >= since)
        ).mappings().all()
    return rows


def _backfill_job(database, account, since):
    jobs, requests, accounts = schema.jobs, schema.sync_requests, schema.league_accounts
    with database.read() as connection:
        return connection.execute(
            select(jobs.c.state, jobs.c.attempts)
            .join(requests, requests.c.job_id == jobs.c.id)
            .join(accounts, accounts.c.id == requests.c.account_id)
            .where(accounts.c.public_id == account, requests.c.kind == "backfill", requests.c.created_at >= since)
            .order_by(requests.c.id)
            .limit(1)
        ).mappings().first()


def start(database, base_url, mock_url="http://mock-riot:8099", *, timeout=300):
    c = Checker(database, base_url)
    mock = httpx.Client(base_url=mock_url, timeout=30)
    mock.post("/_mock/clear", json={}).raise_for_status()
    admin, _ = _admin(c, database, Hasher(1))
    # Its own group: tracking fixture friends in the staging group would change the M4 checks.
    group = operator.create_group(database, name=f"Kill drill {c.run}", admin_username=STAGING_ADMIN)["group"]
    account = _accounts(database, group)[0]  # the synthetic owner plays in every mock match: the longest backfill
    base = f"/v1/groups/{group}/accounts/{account}/sync"
    # Backfill depth is cumulative per account: ask for BACKFILL more than earlier runs already reached.
    with database.read() as connection:
        offset = connection.execute(select(schema.sync_accounts.c.backfill_offset)
                                    .select_from(schema.sync_accounts.join(schema.league_accounts,
                                                 schema.sync_accounts.c.account_id == schema.league_accounts.c.id))
                                    .where(schema.league_accounts.c.public_id == account)).scalar() or 0
    depth = offset + BACKFILL
    c.call("PATCH", base + "/settings", admin,
           json={"enabled": True, "periodic": False, "backfill_max_matches": depth}).raise_for_status()
    initial = _progress(database, account).get("backfill_imported") or 0
    started = utcnow()
    response = c.call("POST", base + "/backfill", admin, json={"matches": depth})
    response.raise_for_status()
    deadline = time.monotonic() + timeout
    while True:
        progress = _progress(database, account)
        job = _backfill_job(database, account, started)
        importing = (progress.get("backfill_imported") or 0) >= initial + 5 and job and job["state"] == "running"
        if importing or not job or job["state"] not in ("queued", "running") or time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    return {"ok": bool(importing), "account": account,
            "since": started.timestamp(), "before": progress.get("backfill_imported"), "progress": progress,
            "mock": mock.get("/_mock/stats").json().get("max_served_per_resource")}


def finish(database, base_url, account, before, since, mock_url="http://mock-riot:8099", *, timeout=900):
    from datetime import datetime, timezone

    c = Checker(database, base_url)
    mock = httpx.Client(base_url=mock_url, timeout=30)
    started = datetime.fromtimestamp(since, timezone.utc)
    deadline = time.monotonic() + timeout
    backfill = _backfill_job(database, account, started)
    while backfill and backfill["state"] in ("queued", "running") and time.monotonic() < deadline:
        time.sleep(2)
        backfill = _backfill_job(database, account, started)
    progress = _progress(database, account)
    jobs = _sync_jobs(database, started)
    stats = mock.get("/_mock/stats").json()
    c.check("backfill completed after the worker was killed",
            backfill and backfill["state"] == "done" and progress.get("backfill_state") in ("complete", "limit"),
            progress)
    c.check("backfill continued past the point of the kill", (progress.get("backfill_imported") or 0) > before,
            f"{before} -> {progress.get('backfill_imported')}")
    # The backfill runs as a chain of jobs (backfill pages, timelines, derivation); whichever one the kill
    # interrupted is retried (attempts >= 2) and finishes.
    retried = [j for j in jobs if j["attempts"] >= 2]
    c.check("the interrupted synchronization job was recovered and retried",
            bool(retried) and all(j["state"] == "done" for j in retried),
            [(j["kind"], j["state"], j["attempts"]) for j in retried] or "no retried job")
    c.check("no synchronization job failed", not any(j["state"] == "failed" for j in jobs),
            [(j["kind"], j["error"]) for j in jobs if j["state"] == "failed"][:5])
    # The download in flight at the kill was never stored, so the retry may fetch that one resource again; nothing
    # else is fetched twice and nothing is stored twice.
    c.check("mock observed match downloads; at most the interrupted one was fetched again",
            stats.get("requests", {}).get("detail", 0) > 0 and stats.get("max_served_per_resource", 99) <= 2, stats)
    p = schema.participants
    with database.read() as connection:
        duplicates = connection.execute(select(func.count()).select_from(
            select(p.c.match_id, p.c.puuid).group_by(p.c.match_id, p.c.puuid).having(func.count() > 1).subquery())).scalar()
        incomplete = connection.execute(select(func.count()).select_from(
            select(p.c.match_id).group_by(p.c.match_id).having(func.count() != 10).subquery())).scalar()
    c.check("nothing stored twice and every stored match complete", duplicates == 0 and incomplete == 0,
            {"duplicate_participants": duplicates, "incomplete_matches": incomplete})
    c.check("API ready after the drill", c.call("GET", "/v1/ready").status_code == 200)
    return {"ok": all(r["ok"] for r in c.results), "passed": sum(r["ok"] for r in c.results), "total": len(c.results),
            "results": c.results, "progress": progress, "jobs": len(jobs)}
