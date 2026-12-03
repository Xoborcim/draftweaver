from contextlib import closing
import json
from pathlib import Path

from riftlab.archive import Archive
from riftlab.config import Settings, credentials
from riftlab.db import connect, migrate, sync_lock
from riftlab.riot import RiotClient
from riftlab.sync import Collector
from riftlab.team import (ROLES, explore, group_analysis, member_archive, members, pair_profile,
                          profile, refresh_ranks, register, set_roles, write_team_export)


def add_commands(parser, positive_integer):
    commands = parser.add_subparsers(dest="team_command", required=True)
    commands.add_parser("list")
    friend = commands.add_parser("register")
    friend.add_argument("riot_id")
    friend.add_argument("--platform")
    friend.add_argument("--region")
    sync = commands.add_parser("sync")
    sync.add_argument("friend")
    sync.add_argument("--max-matches", type=positive_integer)
    sync.add_argument("--retry-gaps", action="store_true")
    roles = commands.add_parser("roles")
    roles.add_argument("friend")
    roles.add_argument("--lock", nargs="*", choices=ROLES, default=[])
    roles.add_argument("--exclude", nargs="*", choices=ROLES, default=[])
    roles.add_argument("--prefer", nargs="*", choices=ROLES, default=[])
    ranks = commands.add_parser("refresh-rank")
    ranks.add_argument("friend")
    inspect = commands.add_parser("profile")
    inspect.add_argument("friend")
    inspect.add_argument("--with", dest="with_friends", nargs="*", default=["self"])
    inspect.add_argument("--mode", choices=("all", "with", "without"), default="all")
    team = commands.add_parser("explore")
    team.add_argument("friends", nargs=5)
    team.add_argument("--weights", type=Path)
    groups = commands.add_parser("groups")
    pairs = commands.add_parser("pairs")
    pairs.add_argument("friends", nargs=2)
    export = commands.add_parser("export")
    export.add_argument("--output-dir", type=Path, default=Path("exports/team"))
    export.add_argument("--anonymize", action="store_true")
    for command, default in ((inspect, 420), (team, 440), (groups, 440), (pairs, 440), (export, 440)):
        command.add_argument("--queue", type=int, choices=(420, 440), default=default)
        command.add_argument("--days", type=positive_integer)


def run(args, settings):
    if not settings.database.is_file():
        raise ValueError("Resolve and sync the owner account first.")
    action = args.team_command
    if action in ("register", "sync", "roles", "refresh-rank"):
        with sync_lock(settings.database):
            migrate(settings.database)
            with closing(connect(settings.database)) as db:
                archive = Archive(db, settings)
                if action == "roles":
                    set_roles(archive, args.friend, args.lock, args.exclude, args.prefer)
                    return members(archive)[args.friend]
                secret = credentials(args.prompt_key)
                if action == "register":
                    friend_settings = Settings(riot_id=args.riot_id, platform=args.platform or settings.platform,
                                               region=args.region or settings.region, database=settings.database)
                    with RiotClient(db, friend_settings.region, secret) as riot:
                        return register(archive, Archive(db, friend_settings), riot.account(friend_settings.riot_id))
                catalog = members(archive, private=True)
                if args.friend not in catalog:
                    raise ValueError("Unknown tracked account.")
                member = catalog[args.friend]
                scoped = member_archive(archive, member)
                with RiotClient(db, member["region"], secret) as riot:
                    if action == "refresh-rank":
                        return refresh_ranks(archive, args.friend, riot)
                    collector = Collector(scoped, riot)
                    collector.backfill(member["puuid"], max_matches=args.max_matches, retry_gaps=args.retry_gaps)
                return scoped.coverage()
    with closing(connect(settings.database, read_only=True)) as db:
        archive = Archive(db, settings)
        if action == "list":
            return list(members(archive).values())
        if action == "profile":
            return profile(archive, args.friend, with_ids=args.with_friends, queue=args.queue, days=args.days,
                           mode=args.mode)
        if action == "groups":
            return group_analysis(archive, args.queue, args.days)
        if action == "pairs":
            return pair_profile(archive, *args.friends, queue=args.queue, days=args.days)
        if action == "export":
            return write_team_export(archive, args.output_dir, queue=args.queue, days=args.days, anonymize=args.anonymize)
        weights = json.loads(args.weights.read_text(encoding="utf-8")) if args.weights else None
        return explore(archive, args.friends, queue=args.queue, days=args.days, weights=weights)
