"""Read champion select from the League client on this PC, for Draft Buddy (v1.0 K).

Riot confirmed to the owner that Draft Buddy may follow a live champion select. This module reads only the local
League client's champ-select session over its loopback API and returns the minimum Draft Buddy needs: phase, side,
the user's assigned role, champions picked by both teams and bans. No summoner names, PUUIDs or chat are returned.

The client's lockfile (``LeagueClient:pid:port:password:https``) holds a per-session password. It is read on each
request, used only for the loopback call and never returned, logged or stored. TLS is verified against Riot's root
certificate (``certs/riotgames.pem``), as for the in-game Live Client Data API.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path
import ssl

import httpx

from riftlab.live_client import riot_context

LEAGUE_DIR_ENV = "RIFTLAB_LEAGUE_DIR"
DEFAULT_DIRS = (r"C:\Riot Games\League of Legends", r"D:\Riot Games\League of Legends",
                r"C:\Program Files\Riot Games\League of Legends", r"C:\Program Files (x86)\Riot Games\League of Legends")
ROLES = {"top": "TOP", "jungle": "JUNGLE", "middle": "MIDDLE", "bottom": "BOTTOM", "utility": "UTILITY"}
MAX_BYTES = 512 * 1024


class ClientError(Exception):
    """The League client answered unexpectedly (bad TLS, bad shape, too large)."""


def lockfile_path(env=os.environ):
    dirs = [env[LEAGUE_DIR_ENV]] if env.get(LEAGUE_DIR_ENV) else list(DEFAULT_DIRS)
    for folder in dirs:
        path = Path(folder) / "lockfile"
        if path.is_file():
            return path
    return None


def parse_lockfile(text):
    """(port, password) from 'LeagueClient:pid:port:password:https', or None if it is not that shape."""
    parts = text.strip().split(":")
    if len(parts) != 5 or parts[4] != "https" or not parts[2].isdigit() or not (1 <= int(parts[2]) <= 65535) or not parts[3]:
        return None
    return int(parts[2]), parts[3]


class LcuReader:
    """One reader per desktop backend. ``transport`` is for tests (an httpx mock transport)."""

    def __init__(self, *, find_lockfile=lockfile_path, transport=None, verify=None, timeout=1.5):
        self._find, self._transport, self._verify, self._timeout = find_lockfile, transport, verify, timeout
        self._names: dict[int, str] = {}
        self._names_for: int | None = None

    def _get(self, port, password, path):
        auth = base64.b64encode(f"riot:{password}".encode()).decode()
        verify = self._verify if self._verify is not None else (False if self._transport else riot_context())
        with httpx.Client(base_url=f"https://127.0.0.1:{port}", transport=self._transport, verify=verify,
                          timeout=httpx.Timeout(self._timeout, connect=min(self._timeout, 1.0)),
                          headers={"Authorization": f"Basic {auth}", "Accept": "application/json"}) as client:
            response = client.get(path)
        if response.status_code == 404:
            return None
        if response.status_code != 200 or len(response.content) > MAX_BYTES:
            raise ClientError(f"HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError as error:
            raise ClientError("not JSON") from error

    def _champion_names(self, port, password):
        if self._names_for != port or not self._names:
            rows = self._get(port, password, "/lol-game-data/assets/v1/champion-summary.json") or []
            if not isinstance(rows, list):
                raise ClientError("champion summary shape")
            self._names = {row["id"]: row["alias"] for row in rows
                           if isinstance(row, dict) and isinstance(row.get("id"), int) and row["id"] > 0
                           and isinstance(row.get("alias"), str) and row["alias"].isalnum()}
            self._names_for = port
        return self._names

    def read(self):
        path = self._find()
        if path is None:
            return {"state": "not_running"}
        try:
            parsed = parse_lockfile(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return {"state": "not_running"}
        if parsed is None:
            return {"state": "not_running"}
        port, password = parsed
        try:
            session = self._get(port, password, "/lol-champ-select/v1/session")
            if session is None:
                return {"state": "no_champ_select"}
            names = self._champion_names(port, password)
            if not names:  # without names every pick would be dropped; say so instead of showing an empty board
                return {"state": "error", "message": "The League client has not provided champion names yet; try again in a moment."}
            return {"state": "active", **summarize(session, names)}
        except (httpx.TransportError, ssl.SSLError) as error:
            if "CERTIFICATE" in str(error).upper() or isinstance(error, ssl.SSLError):
                return {"state": "error", "message": "The League client's certificate could not be verified."}
            return {"state": "not_running"}
        except (ClientError, AttributeError, KeyError, TypeError, ValueError):
            return {"state": "error", "message": "The League client answered in an unexpected way."}


def _id(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _by_role(players, name):
    """{ROLE: champion} for players with a known, not yet taken role; the rest go to a list without roles."""
    by_role, unassigned = {}, []
    for player in players:
        champion = name(player.get("championId"))
        role = ROLES.get(str(player.get("assignedPosition") or "").lower())
        if not champion:
            continue
        if role and role not in by_role:
            by_role[role] = champion
        else:
            unassigned.append(champion)
    return by_role, unassigned


def summarize(session, names):
    """Minimal draft state from a champ-select session. Unknown champion IDs are skipped, never guessed."""
    if not isinstance(session, dict):
        raise ClientError("session shape")
    mine = [p for p in session.get("myTeam") or [] if isinstance(p, dict)]
    theirs = [p for p in session.get("theirTeam") or [] if isinstance(p, dict)]
    local = session.get("localPlayerCellId")
    me = next((p for p in mine if p.get("cellId") == local), None)
    team = me.get("team") if me else None
    if team not in (1, 2):
        team = 1 if isinstance(local, int) and 0 <= local <= 4 else 2 if isinstance(local, int) and 5 <= local <= 9 else None
    name = lambda value: names.get(_id(value)) if _id(value) else None

    allies, ally_unassigned = _by_role(mine, name)
    enemies, enemy_unassigned = _by_role(theirs, name)
    # Enemy lanes are hidden by the client; a locked-in enemy pick may also show only in the actions list.
    my_cells = {p.get("cellId") for p in mine}
    shown = set(enemies.values()) | set(enemy_unassigned) | set(allies.values()) | set(ally_unassigned)
    for group in session.get("actions") or []:
        for action in group if isinstance(group, list) else []:
            if (isinstance(action, dict) and action.get("type") == "pick" and action.get("completed")
                    and isinstance(action.get("actorCellId"), int) and action["actorCellId"] not in my_cells):
                champion = name(action.get("championId"))
                if champion and champion not in shown:
                    enemy_unassigned.append(champion)
                    shown.add(champion)

    bans = []
    raw_bans = session.get("bans") if isinstance(session.get("bans"), dict) else {}
    for value in [*(raw_bans.get("myTeamBans") or []), *(raw_bans.get("theirTeamBans") or [])]:
        if name(value) and name(value) not in bans:
            bans.append(name(value))
    for group in session.get("actions") or []:
        for action in group if isinstance(group, list) else []:
            if isinstance(action, dict) and action.get("type") == "ban" and action.get("completed") and name(action.get("championId")):
                if name(action["championId"]) not in bans:
                    bans.append(name(action["championId"]))

    timer = session.get("timer") if isinstance(session.get("timer"), dict) else {}
    return {"phase": timer.get("phase") if isinstance(timer.get("phase"), str) else None,
            "side": {1: "blue", 2: "red"}.get(team), "my_role": ROLES.get(str((me or {}).get("assignedPosition") or "").lower()),
            "allies": allies, "ally_unassigned": ally_unassigned, "enemies": enemies, "enemy_unassigned": enemy_unassigned,
            "bans": bans[:10]}
