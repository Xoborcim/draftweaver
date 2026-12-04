"""``riftlab-server`` command line: services, migrations, health, worker ping and the import dry run."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

from sqlalchemy import select


def main(argv=None):
    parser = argparse.ArgumentParser(prog="riftlab-server", description="Self-hosted RiftLab server")
    commands = parser.add_subparsers(dest="command", required=True)
    api = commands.add_parser("api", help="Run the HTTP API")
    api.add_argument("--host", default="0.0.0.0", help="Bind address inside the container (publish only to the tailnet)")
    api.add_argument("--port", type=int, default=8443)
    commands.add_parser("worker", help="Run the background worker")
    commands.add_parser("migrate", help="Apply server database migrations")
    commands.add_parser("health", help="Exit 0 if the API answers /v1/health locally")
    worker_check = commands.add_parser("worker-check", help="Exit 0 if a worker heartbeat is fresh")
    worker_check.add_argument("--max-age", type=float, default=None)
    ping = commands.add_parser("ping-worker", help="Queue a ping job and wait for the worker to answer")
    ping.add_argument("--timeout", type=float, default=60)
    dry = commands.add_parser("import-dry-run", help="Verified import of a desktop SQLite archive into this database")
    dry.add_argument("source", type=Path)
    dry.add_argument("--workdir", type=Path, required=True)
    dry.add_argument("--report", type=Path)
    dry.add_argument("--riot-id", help="Owner Riot ID inside the archive (default: the configured desktop owner)")
    dry.add_argument("--fixture", action="store_true",
                     help="Synthetic archive: do not require the production regression thresholds")
    commands.add_parser("secrets-check", help="Report which secret files are present (never their values)")
    fixture = commands.add_parser("fixture", help="Create a synthetic archive (fake identities, no network)")
    fixture.add_argument("path", type=Path)
    fixture.add_argument("--matches", type=int, default=24)
    egress = commands.add_parser("egress-check", help="Exit 0 if outbound internet (Riot) is NOT reachable")
    egress.add_argument("--host", action="append", default=None)
    commands.add_parser("resources", help="Print host load, memory and bulk-work admission")
    pre = commands.add_parser("preflight", help="Check identity, secret access and writable directories for a role")
    pre.add_argument("--role", required=True, choices=["migrate", "api", "worker", "tools"])
    jobs = commands.add_parser("jobs", help="Inspect and manage queued jobs")
    job_commands = jobs.add_subparsers(dest="jobs_command", required=True)
    enqueue = job_commands.add_parser("enqueue")
    enqueue.add_argument("kind")
    enqueue.add_argument("--priority", type=int, default=5)
    enqueue.add_argument("--payload", default="{}")
    for name in ("show", "cancel"):
        job_commands.add_parser(name).add_argument("id", type=int)
    wait = job_commands.add_parser("wait")
    wait.add_argument("id", type=int)
    wait.add_argument("--state", action="append", required=True)
    wait.add_argument("--timeout", type=float, default=60)
    job_commands.add_parser("list").add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)

    import os
    from riftlab.server import preflight
    secrets_dir = Path(os.environ.get("RIFTLAB_SECRETS_DIR", "/run/secrets"))
    if args.command == "preflight":
        result = preflight.run(args.role, secrets_dir)
        print(json.dumps(result))
        return 0 if result["ok"] else 78
    if args.command in ("api", "worker", "migrate"):
        result = preflight.run(args.command, secrets_dir)
        if not result["ok"]:  # fail before touching secrets or the database, with actionable messages
            print(json.dumps({"level": "ERROR", "service": args.command, "message": "preflight failed",
                              "problems": result["problems"], "uid": result.get("uid"), "gid": result.get("gid")}),
                  file=sys.stderr)
            return 78

    from riftlab.server.config import ServerConfig
    from riftlab.server.logs import configure, event
    role = {"api": "api", "worker": "worker"}.get(args.command, "cli")
    config = ServerConfig.from_env(role)
    log = configure(role, config.log_level)

    if args.command == "api":
        import uvicorn
        from riftlab.server.app import create_server_app
        uvicorn.run(create_server_app(config), host=args.host, port=args.port, log_config=None, access_log=False)
        return 0
    if args.command == "worker":
        from riftlab.server.worker import Worker
        worker = Worker(config)
        worker.install_signal_handlers()
        worker.run()
        return 0
    if args.command == "health":
        import httpx
        try:
            return 0 if httpx.get("http://127.0.0.1:8443/v1/health", timeout=3).status_code == 200 else 1
        except httpx.HTTPError:
            return 1

    if args.command == "fixture":
        from riftlab.server.fixtures import build
        print(json.dumps(build(args.path, matches=args.matches)))
        return 0
    if args.command == "egress-check":
        import socket
        reached = []
        for host in args.host or ["americas.api.riotgames.com", "ddragon.leagueoflegends.com", "1.1.1.1"]:
            try:
                with socket.create_connection((host, 443), timeout=4):
                    reached.append(host)
            except OSError:
                pass
        print(json.dumps({"egress_blocked": not reached, "reached": reached}))
        return 0 if not reached else 1
    if args.command == "resources":
        from riftlab.server import resources
        allowed, reason = resources.bulk_allowed(config)
        print(json.dumps({**resources.snapshot(), "bulk_allowed": allowed, "reason": reason,
                          "concurrency": config.concurrency, "maintenance_window": config.maintenance_window or None}))
        return 0

    from riftlab.server.db import Database, migrate, schema, utcnow
    database = Database(config.database_url)
    try:
        if args.command == "migrate":
            revision = migrate.upgrade(database)
            event(log, "migrations applied", revision=revision, database=config.redacted_url())
            return 0
        if args.command == "worker-check":
            limit = args.max_age or config.worker_stale_seconds
            with database.read() as connection:
                beats = connection.execute(select(schema.worker_heartbeat.c.beat_at)).scalars().all()
            now = utcnow()
            fresh = [b for b in beats if (now - (b if b.tzinfo else b.replace(tzinfo=now.tzinfo))).total_seconds() <= limit]
            return 0 if fresh else 1
        if args.command == "ping-worker":
            nonce = str(time.time_ns())
            with database.transaction() as connection:
                job_id = database.enqueue(connection, "ping", {"nonce": nonce}, priority=0)
            deadline = time.monotonic() + args.timeout
            while time.monotonic() < deadline:
                with database.read() as connection:
                    job = connection.execute(select(schema.jobs).where(schema.jobs.c.id == job_id)).mappings().one()
                if job["state"] in ("done", "failed"):
                    ok = job["state"] == "done" and (job["result"] or {}).get("echo") == nonce
                    print(json.dumps({"job": job_id, "state": job["state"], "worker": (job["result"] or {}).get("worker_id"),
                                      "round_trip_ok": ok}))
                    return 0 if ok else 1
                time.sleep(0.5)
            print(json.dumps({"job": job_id, "state": "timeout"}))
            return 1
        if args.command == "import-dry-run":
            from riftlab.server.importer import dry_run
            from riftlab.config import Settings
            settings = Settings(riot_id=args.riot_id) if args.riot_id else None
            report = dry_run(args.source, database, args.workdir, settings=settings, require_regression_pass=not args.fixture,
                             progress=lambda message: event(log, message))
            text = json.dumps(report, indent=2, default=str)
            if args.report:
                args.report.write_text(text, encoding="utf-8")
            print(text)
            return 0 if report["status"] == "verified" else 2
        if args.command == "jobs":
            from riftlab.server.worker import cancel
            show = lambda job: {key: (value.isoformat() if hasattr(value, "isoformat") else value) for key, value in job.items()}
            if args.jobs_command == "enqueue":
                with database.transaction() as connection:
                    print(json.dumps({"id": database.enqueue(connection, args.kind, json.loads(args.payload), priority=args.priority)}))
                return 0
            if args.jobs_command == "cancel":
                cancel(database, args.id)
            if args.jobs_command == "list":
                with database.read() as connection:
                    rows = connection.execute(select(schema.jobs).order_by(schema.jobs.c.id.desc()).limit(args.limit)).mappings().all()
                print(json.dumps([show(dict(row)) for row in rows]))
                return 0
            deadline = time.monotonic() + (args.timeout if args.jobs_command == "wait" else 0)
            while True:
                with database.read() as connection:
                    job = connection.execute(select(schema.jobs).where(schema.jobs.c.id == args.id)).mappings().one_or_none()
                if job is None:
                    print(json.dumps({"error": "unknown job"}))
                    return 1
                if args.jobs_command != "wait" or job["state"] in args.state or time.monotonic() > deadline:
                    print(json.dumps(show(dict(job))))
                    return 0 if args.jobs_command != "wait" or job["state"] in args.state else 1
                time.sleep(0.5)
        if args.command == "secrets-check":
            from riftlab.server.config import SECRET_NAMES
            print(json.dumps({name: (config.secrets_dir / name).is_file() for name in sorted(SECRET_NAMES)}))
            return 0
    finally:
        database.dispose()
    return 1


if __name__ == "__main__":
    sys.exit(main())
