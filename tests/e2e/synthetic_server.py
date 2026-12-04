"""Synthetic RiftLab server for the M4 Electron tests: the real FastAPI app on a real uvicorn socket, SQLite, and
nothing but synthetic archives and synthetic users.

    python tests/e2e/synthetic_server.py --dir D --port P [--cert C --key K] [--compat-revision N]

The first run builds the world in D and writes D/world.json (synthetic ids, the synthetic password and one synthetic
invitation for the registration test). Later runs with the same D reuse the database, so sessions survive a server
restart exactly like production. Binds 127.0.0.1 only.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))          # tests/ (World helpers)
sys.path.insert(0, str(HERE.parent.parent))   # repository root (riftlab package)

from test_server_m3 import PASSWORD, World, _friend_settings  # noqa: E402

from riftlab.server.archive_import import import_archive  # noqa: E402
from riftlab.server.auth import operator  # noqa: E402
from riftlab.server.db import Database, migrate  # noqa: E402
from riftlab.server.fixtures import build, friend_view, settings_for  # noqa: E402


def setup(directory: Path):
    social, friend = directory / "social.sqlite3", directory / "friend.sqlite3"
    assert build(social, matches=36, social=True)["valid"]
    assert friend_view(social, friend, 0)["valid"]
    database = Database(f"sqlite:///{(directory / 'server.sqlite3').as_posix()}")
    migrate.upgrade(database)
    assert import_archive(social, database, directory / "work", settings=settings_for(social))["status"] == "verified"
    assert import_archive(friend, database, directory / "work", settings=_friend_settings(friend))["status"] == "verified"
    world = World(database)
    alpha, alice = world.bootstrap()
    world.member(alice, alpha, "bob")
    bravo, carol = world.second_group()
    owner = operator.attach_account(database, group_ref=alpha, riot_id=settings_for(social).riot_id)["account"]
    friend_in_alpha = operator.attach_account(database, group_ref=alpha, riot_id="Synthetic Friend1#TEST")["account"]
    friend_in_bravo = operator.attach_account(database, group_ref=bravo, riot_id="Synthetic Friend1#TEST")["account"]
    invitation = world.invite(alice, alpha)["invitation"]
    (directory / "riftlab.toml").write_text(  # configuration for the desktop's local (standalone) backend
        f'riot_id = "{settings_for(social).riot_id}"\ndatabase = "{social.as_posix()}"\n', encoding="utf-8")
    facts = {"alpha": alpha, "bravo": bravo, "owner": owner, "friend": friend_in_alpha, "friend_bravo": friend_in_bravo,
             "owner_riot_id": settings_for(social).riot_id, "friend_riot_id": "Synthetic Friend1#TEST",
             "password": PASSWORD, "invitation": invitation, "users": ["alice", "bob", "carol"]}
    (directory / "world.json").write_text(json.dumps(facts, indent=2), encoding="utf-8")
    world.client.close()
    database.dispose()


def serve(directory: Path, port: int, cert: str | None, key: str | None, revision: int | None):
    import uvicorn

    import riftlab.server as server_package
    if revision is not None:
        server_package.API_REVISION = revision  # simulate an incompatible server
    database = Database(f"sqlite:///{(directory / 'server.sqlite3').as_posix()}")
    world = World(database)
    config = uvicorn.Config(world.app, host="127.0.0.1", port=port, log_level="warning", access_log=False,
                            ssl_certfile=cert, ssl_keyfile=key)
    uvicorn.Server(config).run()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--cert")
    parser.add_argument("--key")
    parser.add_argument("--compat-revision", type=int)
    args = parser.parse_args()
    args.dir.mkdir(parents=True, exist_ok=True)
    if not (args.dir / "world.json").exists():
        setup(args.dir)
    serve(args.dir, args.port, args.cert, args.key, args.compat_revision)
