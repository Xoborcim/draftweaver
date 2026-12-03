import argparse
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from riftlab.db import connect, migrate, sync_lock
from riftlab.report import LANES


def midnight(value):
    return int(datetime.combine(value, time.min, tzinfo=timezone.utc).timestamp() * 1000)


def add_commands(command, positive_integer):
    actions = command.add_subparsers(dest="duo_command", required=True)
    actions.add_parser("discover", help="Index historical teammates from local match details")
    preferences = actions.add_parser("preference", help="Read or edit private partner preferences")
    preferences.add_argument("partner_id")
    for key in ("confirmed", "friend", "favorite", "hidden", "excluded"):
        preferences.add_argument(f"--{key}", default=argparse.SUPPRESS, action=argparse.BooleanOptionalAction)
    for key in ("communication", "teamwork", "enjoyment"):
        preferences.add_argument(f"--{key}", type=int, choices=range(1, 6), default=argparse.SUPPRESS)
    preferences.add_argument("--notes", default=argparse.SUPPRESS)
    for name in ("analyze", "rank", "compare", "export"):
        action = actions.add_parser(name)
        period = action.add_mutually_exclusive_group()
        period.add_argument("--days", type=int, choices=(30, 90, 180))
        period.add_argument("--last", type=int, choices=(10, 20, 50, 100))
        period.add_argument("--current-season", action="store_true")
        period.add_argument("--view", choices=("recent", "historical"), help="Recent uses the last 90 days")
        action.add_argument("--from-date", type=date.fromisoformat)
        action.add_argument("--to-date", type=date.fromisoformat)
        action.add_argument("--queue", choices=("420", "440", "normal", "all"), default="all")
        action.add_argument("--min-games", type=positive_integer, default=5)
        action.add_argument("--confirmed-only", action="store_true")
        action.add_argument("--favorites-only", action="store_true")
        action.add_argument("--role-pair", nargs=2, type=str.upper, choices=sorted(LANES))
        action.add_argument("--champion-pair", nargs=2, type=str.casefold)
        action.add_argument("--prior-strength", type=float, default=10)
        action.add_argument("--weights", type=Path, help="JSON file containing the five component weights")
        if name == "analyze":
            action.add_argument("--save", action="store_true", help="Store a rating snapshot in the archive")
        if name == "compare":
            action.add_argument("--partner", help="Filter to one pseudonymous partner ID")
        if name == "export":
            action.add_argument("--output-dir", type=Path, default=Path("exports/duo"))
            identity = action.add_mutually_exclusive_group()
            identity.add_argument("--anonymize", action="store_true")
            identity.add_argument("--include-riot-ids", action="store_true", help=argparse.SUPPRESS)
            action.add_argument("--snapshot", help="Reuse the exact filters from a saved analysis")


def run(args, settings):
    from riftlab.archive import Archive
    from riftlab.duo import DuoFilters, analyze
    from riftlab.duo_export import export_duo
    from riftlab.duo_statistics import COMPONENT_WEIGHTS
    from riftlab.duo_store import PREFERENCES, change_preferences, discover_teammates, owner_key, save_snapshot

    path = settings.database
    if not path.is_file():
        raise ValueError("Archive not found. Sync your Riot matches before using Duo Lab.")
    action = args.duo_command
    if action == "discover":
        with sync_lock(path):
            migrate(path)
            with closing(connect(path)) as db:
                return discover_teammates(Archive(db, settings))
    if action == "preference":
        changes = {key: getattr(args, key) for key in PREFERENCES if hasattr(args, key)}
        if changes:
            with sync_lock(path), closing(connect(path)) as db:
                change_preferences(Archive(db, settings), args.partner_id, changes)
            return {"partner_id": args.partner_id, "updated_fields": list(changes)}
        with closing(connect(path, read_only=True)) as db:
            owner = owner_key(Archive(db, settings))
            preference = db.execute(
                "SELECT confirmed, friend, favorite, hidden, excluded, communication, teamwork, enjoyment, notes "
                "FROM teammate_accounts t LEFT JOIN teammate_preferences p USING(partner_id) "
                "WHERE t.owner_puuid=? AND t.region=? AND t.partner_id=?", (*owner, args.partner_id),
            ).fetchone()
            if preference is None:
                raise ValueError("Unknown partner ID for this account.")
            return {"partner_id": args.partner_id, **dict(preference)}

    weights = COMPONENT_WEIGHTS if args.weights is None else json.loads(args.weights.read_text(encoding="utf-8"))
    if not isinstance(weights, dict) or any(type(value) not in (int, float) for value in weights.values()):
        raise ValueError("Weights must be a JSON object with numeric component weights.")
    if (args.from_date or args.to_date) and (args.days or args.last or args.current_season or args.view):
        raise ValueError("Date bounds cannot be combined with another period filter.")
    if args.from_date and args.to_date and args.from_date > args.to_date:
        raise ValueError("The start date must precede or equal the end date.")
    filters = DuoFilters(
        queue=None if args.queue == "all" else args.queue, last=args.last,
        days=90 if args.view == "recent" else args.days,
        since_ms=midnight(args.from_date) if args.from_date else None,
        until_ms=midnight(args.to_date + timedelta(days=1)) if args.to_date else None,
        current_season=args.current_season, min_games=args.min_games, confirmed_only=args.confirmed_only,
        favorites_only=args.favorites_only, role_pair=tuple(args.role_pair) if args.role_pair else None,
        champion_pair=tuple(args.champion_pair) if args.champion_pair else None,
        prior_strength=args.prior_strength, weights=weights,
    )
    try:
        with closing(connect(path, read_only=True)) as db:
            archive = Archive(db, settings)
            snapshot = getattr(args, "snapshot", None)
            if snapshot:
                if (args.queue != "all" or args.min_games != 5 or args.weights or args.prior_strength != 10
                        or args.days or args.last or args.view or args.current_season or args.from_date or args.to_date
                        or args.confirmed_only or args.favorites_only or args.role_pair or args.champion_pair):
                    raise ValueError("Use either --snapshot or explicit export filters.")
                saved = db.execute("SELECT settings_json FROM duo_rating_snapshots WHERE snapshot_id=? "
                                   "AND owner_puuid=? AND region=?", (snapshot, *owner_key(archive))).fetchone()
                if not saved:
                    raise ValueError("Unknown saved analysis for this account.")
                options = json.loads(saved[0])
                for field in ("role_pair", "champion_pair"):
                    if options.get(field):
                        options[field] = tuple(options[field])
                filters = DuoFilters(**options)
            result = analyze(archive, filters)
            if action == "export":
                return export_duo(result, args.output_dir, anonymize=args.anonymize)
    except sqlite3.OperationalError as exc:
        if "no such table: teammate_" in str(exc):
            raise ValueError("Duo Lab is not indexed. Run riftlab duo discover first.") from None
        raise
    if getattr(args, "save", False):
        with sync_lock(path), closing(connect(path)) as db:
            result["snapshot_id"] = save_snapshot(Archive(db, settings), result)
    if action == "rank":
        fields = ("partner_id", "riot_id", "queue_id", "confirmed", "friend", "favorite", "last_shared_ms", "results", "rating")
        result["partners"] = [{key: partner[key] for key in fields} for partner in result["partners"]]
    if action == "compare":
        fields = ("partner_id", "riot_id", "queue_id", "control_tiers", "impact", "coordination", "consistency")
        result["partners"] = [{key: partner[key] for key in fields} for partner in result["partners"]
                              if args.partner in (None, partner["partner_id"])]
    return result

