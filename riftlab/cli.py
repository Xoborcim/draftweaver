import argparse
from contextlib import closing
from pathlib import Path
import json
import sqlite3
import sys

from pydantic import ValidationError

from riftlab.archive import Archive
from riftlab.config import credentials, load_settings
from riftlab.db import connect, migrate, sync_lock
from riftlab.riot import RiotClient, RiotError
from riftlab.sync import Collector, RECENT_QUEUES


def positive_integer(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive number")
    return number


def parser():
    cli = argparse.ArgumentParser(prog="riftlab", description="Local Riot match archive")
    cli.add_argument("--config", type=Path)
    cli.add_argument("--database", type=Path)
    cli.add_argument("--prompt-key", action="store_true", help="Read the API key from a hidden prompt")
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("resolve", help="Resolve the configured Riot ID")
    discover = commands.add_parser("discover", help="Discover all match IDs without fetching match bodies")
    discover.add_argument("--restart", action="store_true", help="Rescan while retaining archived data")
    discover.add_argument("--max-pages", type=positive_integer)
    for label, description in (("recent", "Sync up to 50 matches in the selected queues"), ("backfill", "Sync ranked priority and full history")):
        command = commands.add_parser(label, help=description)
        command.add_argument("--retry-gaps", action="store_true", help="Retry unavailable and invalid resources")
        if label == "backfill":
            command.add_argument("--restart-discovery", action="store_true")
        else:
            command.add_argument("--queue", choices=RECENT_QUEUES, default="ranked")
    commands.add_parser("status", help="Report current account coverage")
    commands.add_parser("validate", help="Verify raw archive and normalized row integrity")
    live = commands.add_parser("validate-live", help="Check real Riot account, recent collection and discovery resume")
    live.add_argument("--queue", choices=RECENT_QUEUES, default="ranked")
    export = commands.add_parser("export", help="Write local analytics files from a saved archive")
    export.add_argument("--output-dir", type=Path, default=Path("exports"))
    export.add_argument("--timeline-csv", action="store_true",
                        help="Also export ranked timeline snapshots and events as CSV")
    export.add_argument("--anonymize", action="store_true", help="Omit visible Riot IDs")
    serve = commands.add_parser("serve", help="Run the local read-only coverage API")
    serve.add_argument("--port", type=positive_integer, default=8765)
    from riftlab.duo_cli import add_commands
    from riftlab.team_cli import add_commands as add_team_commands

    add_commands(commands.add_parser("duo", help="Analyze historical teammate compatibility"), positive_integer)
    add_team_commands(commands.add_parser("team", help="Track and compare accounts in the global archive"), positive_integer)
    commands.add_parser("credential", help="Set the Riot key in Windows Credential Manager")
    return cli


def print_result(result):
    print(json.dumps(result, indent=2))


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.config is not None and not args.config.is_file():
            raise ValueError("The specified configuration file does not exist.")
        settings = load_settings(args.config or Path("riftlab.toml"), args.database)
        path = settings.database
        if args.command == "credential":
            from riftlab.win_credentials import prompt_window

            return prompt_window()
        if args.command == "team":
            from riftlab.team_cli import run

            print_result(run(args, settings))
            return 0
        if args.command == "duo":
            from riftlab.duo_cli import run

            print_result(run(args, settings))
            return 0
        if args.command == "serve":
            from riftlab.api import create_app
            import uvicorn

            migrate(path)
            uvicorn.run(create_app(settings), host="127.0.0.1", port=args.port)
            return 0
        if args.command in ("status", "validate", "export"):
            if not path.is_file():
                if args.command == "status":
                    print_result({"account": settings.riot_id, "resolved": False, "discovered": 0})
                    return 0
                raise ValueError("Archive not found. Run resolve or recent first.")
            with closing(connect(path, read_only=True)) as db:
                archive = Archive(db, settings)
                if args.command == "export":
                    from riftlab.exports import write_exports

                    result = write_exports(archive, args.output_dir, timeline_csv=args.timeline_csv,
                                           anonymize=args.anonymize)
                else:
                    result = archive.coverage() if args.command == "status" else archive.validate()
                print_result(result)
                return 0 if result.get("valid", True) else 1
        secret = credentials(args.prompt_key)
        with sync_lock(path):
            migrate(path)
            with closing(connect(path)) as db, RiotClient(db, settings.region, secret) as riot:
                archive = Archive(db, settings)
                sync = Collector(archive, riot)
                if args.command == "validate-live":
                    from riftlab.live_validation import validate_live

                    result = validate_live(sync, queue=args.queue)
                    print_result(result)
                    return 0 if result["valid"] else 1
                if args.command == "resolve":
                    sync.resolve()
                else:
                    puuid = sync.puuid()
                    if args.command == "discover":
                        sync.discover(puuid, restart=args.restart, max_pages=args.max_pages)
                    elif args.command == "recent":
                        recent_ids = sync.recent(puuid, retry_gaps=args.retry_gaps, queue=args.queue)
                        result = archive.coverage()
                        queues = {}
                        for match_id in recent_ids:
                            row = db.execute("SELECT queue_id FROM matches WHERE match_id=?", (match_id,)).fetchone()
                            key = str(row[0]) if row else "unknown"
                            queues[key] = queues.get(key, 0) + 1
                        result["recent_selection"] = {"queue": args.queue, "matches": len(recent_ids), "queues": queues}
                        print_result(result)
                        return 0
                    else:
                        sync.backfill(puuid, retry_gaps=args.retry_gaps, restart=args.restart_discovery,
                                      progress=lambda text: print(text, file=sys.stderr, flush=True))
                print_result(archive.coverage())
        return 0
    except KeyboardInterrupt:
        print("Interrupted. Committed checkpoints are saved.", file=sys.stderr)
        return 130
    except ValidationError:
        print("RiftLab received invalid settings or an unexpected Riot response schema.", file=sys.stderr)
    except (RiotError, sqlite3.Error, OSError, ValueError, RuntimeError, ModuleNotFoundError, EOFError, Warning) as exc:
        print(f"RiftLab: {exc}", file=sys.stderr)
    return 1
