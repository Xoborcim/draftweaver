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
    commands.add_parser("secrets-check", help="Report which secret files are present (never their values)")
    args = parser.parse_args(argv)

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
            report = dry_run(args.source, database, args.workdir, progress=lambda message: event(log, message))
            text = json.dumps(report, indent=2, default=str)
            if args.report:
                args.report.write_text(text, encoding="utf-8")
            print(text)
            return 0 if report["status"] == "verified" else 2
        if args.command == "secrets-check":
            from riftlab.server.config import SECRET_NAMES
            print(json.dumps({name: (config.secrets_dir / name).is_file() for name in sorted(SECRET_NAMES)}))
            return 0
    finally:
        database.dispose()
    return 1


if __name__ == "__main__":
    sys.exit(main())
