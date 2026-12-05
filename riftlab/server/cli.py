"""``riftlab-server`` command line: services, migrations, health, worker ping, archive import, analytics and backups."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

from sqlalchemy import delete, func, select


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
    dry = commands.add_parser("import-dry-run", help="Verified rehearsal import of a desktop SQLite archive into a temporary database")
    dry.add_argument("source", type=Path)
    dry.add_argument("--workdir", type=Path, required=True)
    dry.add_argument("--report", type=Path)
    dry.add_argument("--riot-id", help="Owner Riot ID inside the archive (default: the configured desktop owner)")
    dry.add_argument("--fixture", action="store_true",
                     help="Synthetic archive: do not require the production regression thresholds")
    canon = commands.add_parser("archive-check", help="Check that normalized rows derive from each match's canonical "
                                                      "raw version; --repair re-derives inconsistent matches")
    canon.add_argument("--repair", action="store_true")
    imp = commands.add_parser("import", help="Central import of a desktop SQLite archive (idempotent, resumable)")
    imp.add_argument("source", type=Path)
    imp.add_argument("--workdir", type=Path, required=True)
    imp.add_argument("--report", type=Path)
    imp.add_argument("--riot-id", help="Owner Riot ID inside the archive (default: the configured desktop owner)")
    imp.add_argument("--chunk-rows", type=int, default=2000)
    for name, text in (("derive", "Derive new or changed per-match summaries for an owner (incremental)"),
                       ("analytics", "Compute or fetch a cached analytics result for an owner")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("--riot-id", required=True)
        sub.add_argument("--region", default="americas")
        sub.add_argument("--platform", default="NA1")
        if name == "derive":
            sub.add_argument("--batch", type=int, default=25)
            sub.add_argument("--limit", type=int)
        else:
            sub.add_argument("--kind", default="analytics")
            sub.add_argument("--params", default="{}")
            sub.add_argument("--show", action="store_true", help="Print the result (default: only a digest)")
    bk = commands.add_parser("backup", help="Encrypted recovery points: create, verify, restore (isolated), prune")
    bk_commands = bk.add_subparsers(dest="backup_command", required=True)
    bk_create = bk_commands.add_parser("create")
    bk_create.add_argument("--no-restore-check", action="store_true")
    bk_create.add_argument("--no-prune", action="store_true")
    bk_create.add_argument("--protect", metavar="REASON", help="Keep this point out of retention (pre-migration, milestone)")
    bk_commands.add_parser("list")
    bk_protect = bk_commands.add_parser("protect", help="Exclude a verified recovery point from retention")
    bk_protect.add_argument("name")
    bk_protect.add_argument("--reason", required=True)
    bk_unprotect = bk_commands.add_parser("unprotect", help="Return a protected point to ordinary retention")
    bk_unprotect.add_argument("name")
    bk_unprotect.add_argument("--confirm", required=True, help="The recovery point's exact name")
    bk_commands.add_parser("verify").add_argument("name")
    bk_restore = bk_commands.add_parser("restore", help="Decrypt and restore into a NEW database (never the live one)")
    bk_restore.add_argument("name")
    bk_restore.add_argument("--gnupg-home", type=Path, required=True, help="Keyring holding the private key")
    bk_restore.add_argument("--keep", action="store_true", help="Leave the restored database for inspection")
    bk_commands.add_parser("prune")
    acc = commands.add_parser("m2-acceptance", help="Run the M2 staging acceptance checks on synthetic data")
    acc.add_argument("--workdir", type=Path, required=True)
    acc.add_argument("--matches", type=int, default=120)
    acc.add_argument("--report", type=Path)
    acc.add_argument("--ephemeral-key", action="store_true",
                     help="Development only: make a throwaway key pair and also decrypt and restore here")
    commands.add_parser("secrets-check", help="Report which secret files are present (never their values)")
    fixture = commands.add_parser("fixture", help="Create a synthetic archive (fake identities, no network)")
    fixture.add_argument("path", type=Path)
    fixture.add_argument("--matches", type=int, default=24)
    fixture.add_argument("--social", action="store_true", help="Add Duo Lab, Team Lab, ranks, scans and a private note")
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
    auth = commands.add_parser("auth", help="Operator identity tasks (local only; never reachable over the API)")
    auth_commands = auth.add_subparsers(dest="auth_command", required=True)
    boot = auth_commands.add_parser("bootstrap", help="Create the first group and its admin (idempotent)")
    boot.add_argument("--group", required=True)
    boot.add_argument("--username", required=True)
    boot.add_argument("--display-name")
    boot.add_argument("--password-stdin", action="store_true", help="Read the password from standard input")
    group = auth_commands.add_parser("create-group", help="Create another isolated group with an existing admin")
    group.add_argument("--name", required=True)
    group.add_argument("--admin", required=True)
    reset = auth_commands.add_parser("reset-password", help="Operator-authorized reset (revokes every session)")
    reset.add_argument("--username", required=True)
    reset.add_argument("--password-stdin", action="store_true")
    status = auth_commands.add_parser("set-user-status", help="Disable (revokes sessions) or re-enable a user")
    status.add_argument("--username", required=True)
    status.add_argument("--status", required=True, choices=["active", "disabled"])
    recover = auth_commands.add_parser("recover-admin", help="Make an existing member a group admin (recovery)")
    recover.add_argument("--group", required=True)
    recover.add_argument("--username", required=True)
    attach = auth_commands.add_parser("attach-account", help="Track an archive account in a group (local data only)")
    attach.add_argument("--group", required=True)
    attach.add_argument("--riot-id")
    attach.add_argument("--puuid", help="Disambiguates Riot IDs; never printed")
    attach.add_argument("--region", default="americas")
    attach.add_argument("--platform", default="NA1")
    attach.add_argument("--synthetic", action="store_true", help="Staging: an account without archive rows")
    approve = auth_commands.add_parser("approve-request", help="Approve a group admin's account request")
    approve.add_argument("--group", required=True)
    approve.add_argument("--account", required=True)
    approve.add_argument("--puuid")
    approve.add_argument("--synthetic", action="store_true")
    auth_commands.add_parser("refresh-names", help="Record Riot ID renames seen in the archive")
    prune = auth_commands.add_parser("prune", help="Delete old sessions, audit events and rate-limit windows")
    prune.add_argument("--audit-days", type=int, default=180)
    prune.add_argument("--session-days", type=int, default=30)
    auth_commands.add_parser("users", help="List users and memberships (no secrets)")
    audit_log = auth_commands.add_parser("audit", help="Recent audit events (operator view)")
    audit_log.add_argument("--limit", type=int, default=50)
    m3 = commands.add_parser("m3-check", help="Run the M3 staging auth checks against the API (synthetic identities)")
    m3.add_argument("--base-url", default="http://api:8443")
    m3.add_argument("--report", type=Path)
    m3.add_argument("--users", type=int, default=6, help="Concurrent synthetic users for the performance sample")
    fixture = commands.add_parser("m4-desktop-fixture", help="Create a synthetic user and group for desktop tests (staging only)")
    fixture.add_argument("--base-url", default="http://api:8443")
    cleanup = commands.add_parser("m4-desktop-cleanup", help="Disable an m4d… desktop fixture user")
    cleanup.add_argument("username")
    m4 = commands.add_parser("m4-check", help="Run the M4 connected-desktop API checks (synthetic identities)")
    m4.add_argument("--base-url", default="http://api:8443")
    m4.add_argument("--report", type=Path)
    m5 = commands.add_parser("m5-check", help="Run the M5 synchronization checks against the API and mock Riot (synthetic)")
    m5.add_argument("--base-url", default="http://api:8443")
    m5.add_argument("--mock-url", default="http://mock-riot:8099")
    m5.add_argument("--report", type=Path)
    kd = commands.add_parser("kill-drill", help="Staging only: worker SIGKILL drill during a backfill (synthetic)")
    kd.add_argument("phase", choices=("start", "finish"))
    kd.add_argument("--base-url", default="http://api:8443")
    kd.add_argument("--mock-url", default="http://mock-riot:8099")
    kd.add_argument("--account")
    kd.add_argument("--before", type=int, default=0)
    kd.add_argument("--since", type=float, default=0.0)
    sy = commands.add_parser("sync", help="M5 match synchronization: status and the live-collection switch (operator only)")
    sy_commands = sy.add_subparsers(dest="sync_command", required=True)
    sy_commands.add_parser("status", help="Collection mode, queue and Riot budget (no key, no identifiers)")
    live_on = sy_commands.add_parser("activate-live", help="Allow real Riot collection (requires RIFTLAB_RIOT_COLLECTION=live)")
    live_on.add_argument("--approved-by", required=True, help="Who approved activation (recorded in the audit log)")
    live_on.add_argument("--yes", action="store_true", help="Confirm; without it nothing changes")
    sy_commands.add_parser("deactivate-live", help="Stop real Riot collection immediately (queued jobs wait, nothing is lost)")
    resolve = sy_commands.add_parser("resolve-request", help="Approve a group admin's Riot ID request: the worker looks it up "
                                     "with Riot (Account-V1) and starts tracking it (needs active collection)")
    resolve.add_argument("--group", required=True)
    target = resolve.add_mutually_exclusive_group(required=True)
    target.add_argument("--riot-id", help="The requested Riot ID (Name#TAG, any case)")
    target.add_argument("--account", help="The request id")
    mock = commands.add_parser("mock-riot", help="Serve the synthetic Riot API for staging (never real data, never a real key)")
    mock.add_argument("--host", default="0.0.0.0")
    mock.add_argument("--port", type=int, default=8099)
    mock.add_argument("--matches", type=int, default=24)
    mock.add_argument("--seed", type=int, default=7)
    mock.add_argument("--enforce-limits", action="store_true", help="Answer 429 like Riot when the configured limits are exceeded")
    args = parser.parse_args(argv)

    if args.command == "mock-riot":  # no database, no secrets
        import uvicorn
        from riftlab.server.sync.mock_riot import MockRiot
        server = MockRiot(matches=args.matches, seed=args.seed, social=True, enforce_limits=args.enforce_limits)
        uvicorn.run(server.asgi_app(), host=args.host, port=args.port, log_level="warning", access_log=False)
        return 0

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
        print(json.dumps(build(args.path, matches=args.matches, social=args.social)))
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
        if args.command == "sync":
            return _sync_command(args, config, database)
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
            from riftlab.server.backup import temporary_database
            # A rehearsal never writes the configured database: it loads into a new temporary one, dropped afterwards.
            with temporary_database(config.database_url, args.workdir, "riftlab_dryrun") as (target, name):
                report = dry_run(args.source, target, args.workdir, settings=settings,
                                 require_regression_pass=not args.fixture, progress=lambda message: event(log, message))
            report["target_database"] = f"temporary {name} (dropped)"
            text = json.dumps(report, indent=2, default=str)
            if args.report:
                args.report.write_text(text, encoding="utf-8")
            print(text)
            return 0 if report["status"] == "verified" else 2
        if args.command == "archive-check":
            from riftlab.server.archive_import import repair_canonical
            report = repair_canonical(database, apply=args.repair, progress=lambda message: event(log, message))
            print(json.dumps(report, indent=2, default=str))
            remaining = report["inconsistent_after"] if report["applied"] else report["inconsistent_matches"]
            return 0 if not remaining else 2
        if args.command == "import":
            from riftlab.server.archive_import import import_archive
            from riftlab.config import Settings
            settings = Settings(riot_id=args.riot_id) if args.riot_id else None
            report = import_archive(args.source, database, args.workdir, settings=settings, chunk_rows=args.chunk_rows,
                                    progress=lambda message: event(log, message))
            text = json.dumps(report, indent=2, default=str)
            if args.report:
                args.report.write_text(text, encoding="utf-8")
            print(text)
            return 0 if report["status"] == "verified" else 2
        if args.command in ("derive", "analytics"):
            from riftlab.server.analytics_service import ServerDerivedCache, cached, owner_settings
            settings = owner_settings(args.riot_id, args.region, args.platform)
            if args.command == "derive":
                print(json.dumps(ServerDerivedCache(database).refresh(settings, batch=args.batch, limit=args.limit)))
                return 0
            started = time.monotonic()
            result, hit = cached(database, settings, args.kind, json.loads(args.params))
            import hashlib
            text = json.dumps(result, sort_keys=True, default=str)
            print(text if args.show else json.dumps({"kind": args.kind, "cache_hit": hit, "found": result is not None,
                                                     "seconds": round(time.monotonic() - started, 3),
                                                     "sha256": hashlib.sha256(text.encode()).hexdigest()}))
            return 0 if result is not None else 1
        if args.command == "backup":
            from riftlab.server import backup as backups
            if config.backup_dir is None:
                print(json.dumps({"error": "RIFTLAB_BACKUP_DIR is not configured"}))
                return 78
            if args.backup_command == "create":
                if config.backup_public_key is None:
                    print(json.dumps({"error": "RIFTLAB_BACKUP_PUBLIC_KEY is not configured"}))
                    return 78
                manifest = backups.create(config.database_url, config.backup_dir, config.environment,
                                          config.backup_public_key, workdir=config.work_dir,
                                          restore_check=not args.no_restore_check, protect=args.protect)
                pruned = None if args.no_prune else backups.prune(config.backup_dir, config.environment)
                print(json.dumps({"recovery_point": manifest["name"], "restore_check": manifest.get("restore_check"),
                                  "protected": args.protect is not None, "pruned": pruned}, default=str))
                return 0
            if args.backup_command == "list":
                print(json.dumps([{"name": point["path"].name, "complete": point["complete"],
                                   "time": point["time"].isoformat(), "protected": point["protected"],
                                   "protection": backups.protection(point["path"])}
                                  for point in backups.recovery_points(config.backup_dir, config.environment)]))
                return 0
            if args.backup_command == "prune":
                print(json.dumps(backups.prune(config.backup_dir, config.environment)))
                return 0
            path = config.backup_dir / Path(args.name).name
            if args.backup_command in ("protect", "unprotect"):
                if not path.is_dir():
                    print(json.dumps({"error": f"no recovery point named {path.name}"}))
                    return 2
                try:
                    result = (backups.protect(path, args.reason) if args.backup_command == "protect"
                              else backups.unprotect(path, args.confirm))
                except backups.BackupError as error:
                    print(json.dumps({"error": str(error)}))
                    return 2
                print(json.dumps(result))
                return 0
            if args.backup_command == "verify":
                result = backups.verify(path)
                print(json.dumps({"ok": result["ok"], "problems": result["problems"]}))
                return 0 if result["ok"] else 2
            report = backups.restore(path, config.database_url, gnupg_home=args.gnupg_home, workdir=config.work_dir)
            report["raw_payload_mismatches"] = backups.raw_payload_check(config.database_url, report["restored_database"])
            if not args.keep:
                backups.drop_database(config.database_url, report["restored_database"])
                report["restored_database_dropped"] = True
            print(json.dumps(report))
            return 0 if report["identical_to_manifest"] and not report["raw_payload_mismatches"] else 2
        if args.command == "m2-acceptance":
            if not config.staging and config.environment != "development":
                print(json.dumps({"error": "m2-acceptance writes synthetic data; staging or development only"}))
                return 78
            from riftlab.server import acceptance
            if args.ephemeral_key and config.environment != "development":
                print(json.dumps({"error": "--ephemeral-key is for development; staging uses the operator public key"}))
                return 78
            result = acceptance.run_isolated(config, args.workdir, matches=args.matches, ephemeral_key=args.ephemeral_key,
                                             log=lambda message: event(log, message))
            text = json.dumps(result, indent=2, default=str)
            if args.report:
                args.report.write_text(text, encoding="utf-8")
            print(text)
            return 0 if result["ok"] else 2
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
        if args.command == "auth":
            return _auth(args, database)
        if args.command == "m3-check":
            from riftlab.server import m3check
            report = m3check.run(database, args.base_url, users=args.users)
            text_ = json.dumps(report, indent=1, default=str)
            if args.report:
                args.report.write_text(text_, encoding="utf-8")
            print(text_)
            return 0 if report["ok"] else 1
        if args.command == "m4-desktop-fixture":
            from riftlab.server import m4check
            print(json.dumps(m4check.desktop_fixture(database, args.base_url)))
            return 0
        if args.command == "m4-desktop-cleanup":
            from riftlab.server import m4check
            print(json.dumps(m4check.desktop_cleanup(database, args.username)))
            return 0
        if args.command == "m4-check":
            from riftlab.server import m4check
            report = m4check.run(database, args.base_url)
            text_ = json.dumps(report, indent=1, default=str)
            if args.report:
                args.report.write_text(text_, encoding="utf-8")
            print(text_)
            return 0 if report["ok"] else 1
        if args.command == "m5-check":
            from riftlab.server import m5check
            report = m5check.run(database, args.base_url, args.mock_url)
            text_ = json.dumps(report, indent=1, default=str)
            if args.report:
                args.report.write_text(text_, encoding="utf-8")
            print(text_)
            return 0 if report["ok"] else 1
        if args.command == "kill-drill":
            from riftlab.server import killdrill
            if config.riot_collection != "mock":
                print("kill-drill runs only against the synthetic Riot service (collection mode mock)", file=sys.stderr)
                return 2
            report = (killdrill.start(database, args.base_url, args.mock_url) if args.phase == "start" else
                      killdrill.finish(database, args.base_url, args.account, args.before, args.since, args.mock_url))
            print(json.dumps(report, default=str))
            return 0 if report["ok"] else 1
        if args.command == "secrets-check":
            from riftlab.server.config import SECRET_NAMES
            print(json.dumps({name: (config.secrets_dir / name).is_file() for name in sorted(SECRET_NAMES)}))
            return 0
    finally:
        database.dispose()
    return 1


def _read_password(enabled):
    if not enabled:
        return None
    value = sys.stdin.readline().rstrip("\r\n")
    if not value:
        raise SystemExit("No password on standard input.")
    return value


def _auth(args, database):
    """Operator identity commands. Generated passwords are printed once to stdout and never logged."""
    from riftlab.server.auth import operator
    from riftlab.server.auth.passwords import Hasher
    command = args.auth_command
    try:
        if command == "bootstrap":
            result, generated = operator.bootstrap(database, group_name=args.group, username=args.username,
                                                   display_name=args.display_name,
                                                   password=_read_password(args.password_stdin), hasher=Hasher(1))
        elif command == "reset-password":
            result, generated = operator.reset_password(database, username=args.username,
                                                        password=_read_password(args.password_stdin), hasher=Hasher(1))
        else:
            generated = None
            result = {
                "create-group": lambda: operator.create_group(database, name=args.name, admin_username=args.admin),
                "set-user-status": lambda: operator.set_user_status(database, username=args.username, status=args.status),
                "recover-admin": lambda: operator.recover_admin(database, group_ref=args.group, username=args.username),
                "attach-account": lambda: operator.attach_account(
                    database, group_ref=args.group, riot_id=args.riot_id, puuid=args.puuid, region=args.region,
                    platform=args.platform, synthetic=args.synthetic),
                "approve-request": lambda: operator.approve_request(database, group_ref=args.group,
                                                                    account_ref=args.account, puuid=args.puuid,
                                                                    synthetic=args.synthetic),
                "refresh-names": lambda: operator.refresh_names(database),
                "prune": lambda: operator.prune(database, audit_days=args.audit_days, session_days=args.session_days),
                "users": lambda: operator.users(database),
                "audit": lambda: operator.recent_audit(database, limit=args.limit),
            }[command]()
    except operator.OperatorError as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return error.exit_code
    print(json.dumps(result, default=str))
    if generated:
        print(f"One-time password (shown once; change it at first login): {generated}")
    return 0



def _sync_command(args, config, database):
    """Operator controls for M5 collection. Activation is a deliberate, audited step separate from configuration:
    ``RIFTLAB_RIOT_COLLECTION=live`` alone never makes a Riot request."""
    from riftlab.server.auth import audit
    from riftlab.server.db import schema, utcnow
    from riftlab.server.sync import riot_api
    from riftlab.server.sync.limiter import Budget
    if args.sync_command == "status":
        with database.read() as connection:
            queue = connection.execute(select(schema.jobs.c.kind, schema.jobs.c.state, func.count())
                                       .where(schema.jobs.c.kind.like("sync_%"),
                                              schema.jobs.c.state.in_(("queued", "running")))
                                       .group_by(schema.jobs.c.kind, schema.jobs.c.state)).all()
        print(json.dumps({"configured": config.riot_collection, "mode": riot_api.collection_mode(config, database),
                          "activated": bool(riot_api.activation(database)),
                          "queue": [{"kind": k, "state": s, "count": n} for k, s, n in queue],
                          "budget": Budget.from_config(database, config).diagnostics()}, default=str))
        return 0
    if args.sync_command == "activate-live":
        if config.riot_collection != "live":
            print(json.dumps({"activated": False, "reason": "RIFTLAB_RIOT_COLLECTION is not 'live'"}))
            return 2
        if config.environment != "production":
            print(json.dumps({"activated": False, "reason": "live collection is only activated in production"}))
            return 2
        if not args.yes:
            print(json.dumps({"activated": False, "reason": "add --yes to confirm"}))
            return 2
        with database.transaction() as connection:
            database.upsert(connection, schema.server_settings, {
                "key": riot_api.ACTIVATION_KEY, "value": {"at": utcnow().isoformat(), "approved_by": args.approved_by}},
                keys=("key",))
            audit.record(connection, "sync.live_activated", details={"approved_by": args.approved_by})
        print(json.dumps({"activated": True, "mode": riot_api.collection_mode(config, database)}))
        return 0
    if args.sync_command == "resolve-request":
        mode = riot_api.collection_mode(config, database)
        if mode not in ("live", "mock"):
            print(json.dumps({"queued": False, "reason": f"Riot collection is not active ({mode})"}))
            return 2
        a, ga, g = schema.league_accounts, schema.group_league_accounts, schema.auth_groups
        with database.transaction() as connection:
            rows = [r for r in connection.execute(
                select(a.c.id, a.c.public_id, a.c.riot_id, ga.c.group_id)
                .select_from(ga.join(a, a.c.id == ga.c.account_id).join(g, g.c.id == ga.c.group_id))
                .where(g.c.public_id == args.group, ga.c.status == "requested")).all()
                    if (args.account and r.public_id == args.account)
                    or (args.riot_id and (r.riot_id or "").casefold() == args.riot_id.strip().casefold())]
            row = rows[0] if len(rows) == 1 else None
            if row is None:
                print(json.dumps({"queued": False, "reason": "no single pending request in this group matches"}))
                return 2
            job_id, created = database.enqueue(connection, "resolve_account", {"group_id": row.group_id, "account_id": row.id},
                                               priority=2, dedupe_key=f"resolve:{row.id}")
            audit.record(connection, "account.resolve_requested", group=row.group_id, target_kind="account",
                         target_ref=row.public_id, details={"via": "cli"})
        print(json.dumps({"queued": True, "job": job_id, "created": created}))
        return 0
    if args.sync_command == "deactivate-live":
        with database.transaction() as connection:
            connection.execute(delete(schema.server_settings).where(
                schema.server_settings.c.key == riot_api.ACTIVATION_KEY))
            audit.record(connection, "sync.live_deactivated")
        print(json.dumps({"activated": False, "mode": riot_api.collection_mode(config, database)}))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
