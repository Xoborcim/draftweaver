"""Client for Riot's local Live Client Data API (https://127.0.0.1:2999/liveclientdata/).

The game serves this API over HTTPS with a certificate issued by Riot's "LoL Game Engineering Certificate
Authority" (https://static.developer.riotgames.com/docs/lol/riotgames.pem, bundled in ``certs/``). This module
builds one dedicated SSL context that trusts only that CA, requires a valid chain, and is used only for the fixed
loopback origin. Hostname matching is relaxed for this context alone because the game's leaf certificate is not
guaranteed to name the ``127.0.0.1`` literal; the chain must still verify against Riot's game CA. No global TLS setting
is changed and no Riot API key is involved.

Responses are validated into small typed records. Unknown or malformed fields become ``None`` rather than errors.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import ssl
import time

import httpx


LIVE_ORIGIN = "https://127.0.0.1:2999"
CA_FILE = Path(__file__).with_name("certs") / "riotgames.pem"
SIMULATOR_ENV = "RIFTLAB_LIVE_SIMULATOR"
LOOPBACK = re.compile(r"http://127\.0\.0\.1:\d{2,5}\Z")


class LiveUnavailable(Exception):
    """No game is reachable (connection refused, timeout or loading screen)."""


class LiveSchemaError(Exception):
    """The game answered with data that does not match the documented shape."""


def riot_context():
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=str(CA_FILE))
    context.check_hostname = False  # Scoped to this context and the fixed loopback origin; chain is still required.
    context.verify_mode = ssl.CERT_REQUIRED
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # Python 3.13 enables VERIFY_X509_STRICT by default; Riot's local certificates lack an Authority Key Identifier, so
    # the strict RFC 5280 profile rejects every real client. Only that profile check is relaxed, for this context:
    # the chain must still lead to Riot's root certificate.
    context.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    return context


def _num(value, kind=float):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return kind(value)


def _text(value, limit=120):
    return value[:limit] if isinstance(value, str) and value.isprintable() else None


def champion_key(raw_name, display_name=None):
    """Internal champion key from rawChampionName ('game_character_displayname_Kaisa' → 'Kaisa')."""
    if isinstance(raw_name, str) and raw_name.startswith("game_character_displayname_"):
        return raw_name.removeprefix("game_character_displayname_")
    return re.sub(r"[^A-Za-z]", "", display_name) if isinstance(display_name, str) else None


def same_name(left, right):
    norm = lambda value: re.sub(r"\s+", "", value).casefold() if isinstance(value, str) else None
    return left is not None and norm(left) == norm(right)


@dataclass(frozen=True)
class GameStats:
    game_time: float
    mode: str | None
    map_number: int | None
    map_name: str | None


@dataclass(frozen=True)
class PlayerRow:
    riot_id: str | None
    game_name: str | None
    summoner_name: str | None
    champion: str | None
    champion_display: str | None
    position: str | None
    team: str | None
    level: int | None
    is_dead: bool | None
    respawn_timer: float | None
    kills: int | None
    deaths: int | None
    assists: int | None
    creep_score: int | None
    ward_score: float | None
    items: tuple = ()
    is_bot: bool | None = None

    def names(self):
        return {name for name in (self.riot_id, self.game_name, self.summoner_name) if name}


@dataclass(frozen=True)
class ActivePlayer:
    riot_id: str | None
    game_name: str | None
    summoner_name: str | None
    level: int | None
    current_gold: float | None


@dataclass(frozen=True)
class LiveEvent:
    event_id: int
    name: str
    time: float
    data: dict = field(default_factory=dict)


def parse_gamestats(body):
    if not isinstance(body, dict):
        raise LiveSchemaError("gamestats is not an object")
    game_time = _num(body.get("gameTime"))
    if game_time is None or game_time < 0:
        raise LiveSchemaError("gamestats.gameTime missing")
    return GameStats(game_time, _text(body.get("gameMode"), 40), _num(body.get("mapNumber"), int),
                     _text(body.get("mapName"), 60))


def parse_active(body):
    if not isinstance(body, dict):
        raise LiveSchemaError("activeplayer is not an object")
    riot_id = _text(body.get("riotId"))
    if riot_id is None:
        name, tag = _text(body.get("riotIdGameName")), _text(body.get("riotIdTagLine"))
        riot_id = f"{name}#{tag}" if name and tag else None
    if riot_id is None and _text(body.get("summonerName")) is None:
        raise LiveSchemaError("activeplayer has no identity (spectator mode or loading)")
    return ActivePlayer(riot_id, _text(body.get("riotIdGameName")), _text(body.get("summonerName")),
                        _num(body.get("level"), int), _num(body.get("currentGold")))


def parse_player(row):
    if not isinstance(row, dict):
        return None
    scores = row.get("scores") if isinstance(row.get("scores"), dict) else {}
    items = tuple(sorted(
        (_num(item.get("slot"), int), _num(item.get("itemID"), int), _num(item.get("count"), int))
        for item in row.get("items") or () if isinstance(item, dict) and _num(item.get("itemID"), int)
    )) if isinstance(row.get("items"), list) else ()
    position = _text(row.get("position"), 20)
    return PlayerRow(
        riot_id=_text(row.get("riotId")), game_name=_text(row.get("riotIdGameName")),
        summoner_name=_text(row.get("summonerName")),
        champion=champion_key(row.get("rawChampionName"), row.get("championName")),
        champion_display=_text(row.get("championName"), 40),
        position=position if position in ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY") else None,
        team=_text(row.get("team"), 10), level=_num(row.get("level"), int),
        is_dead=row.get("isDead") if isinstance(row.get("isDead"), bool) else None,
        respawn_timer=_num(row.get("respawnTimer")),
        kills=_num(scores.get("kills"), int), deaths=_num(scores.get("deaths"), int),
        assists=_num(scores.get("assists"), int), creep_score=_num(scores.get("creepScore"), int),
        ward_score=_num(scores.get("wardScore")), items=items,
        is_bot=row.get("isBot") if isinstance(row.get("isBot"), bool) else None,
    )


def parse_events(body):
    rows = body.get("Events") if isinstance(body, dict) else None
    if not isinstance(rows, list):
        raise LiveSchemaError("eventdata.Events missing")
    events = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        event_id, name, at = _num(row.get("EventID"), int), _text(row.get("EventName"), 40), _num(row.get("EventTime"))
        if event_id is None or name is None or at is None:
            continue
        keep = {key: value for key, value in row.items() if key not in ("EventID", "EventName", "EventTime")
                and (isinstance(value, (str, int, float, bool)) or (isinstance(value, list) and len(value) <= 10))}
        events.append(LiveEvent(event_id, name, at, keep))
    return events


class LiveClient:
    """Narrow, rate-conscious access to the documented endpoints. One instance per collector thread."""

    def __init__(self, *, transport=None, timeout=1.5, origin=None):
        simulator = os.environ.get(SIMULATOR_ENV)
        if origin is None and simulator:
            if not LOOPBACK.fullmatch(simulator):
                raise ValueError("The live simulator must be a plain-HTTP 127.0.0.1 address.")
            origin = simulator
        self.origin = origin or LIVE_ORIGIN
        verify = riot_context() if self.origin == LIVE_ORIGIN and transport is None else True
        self._client = httpx.Client(base_url=self.origin + "/liveclientdata", transport=transport, verify=verify,
                                    timeout=httpx.Timeout(timeout, connect=min(timeout, 1.0)),
                                    follow_redirects=False, trust_env=False)
        self.requests = 0
        self.last_latency_ms = None

    def close(self):
        self._client.close()

    def _get(self, path, params=None):
        started = time.perf_counter()
        try:
            response = self._client.get(path, params=params)
        except (httpx.TransportError, ssl.SSLError) as error:
            raise LiveUnavailable(type(error).__name__) from None
        finally:
            self.requests += 1
            self.last_latency_ms = (time.perf_counter() - started) * 1000
        if response.status_code in (404, 503):
            raise LiveUnavailable(f"HTTP {response.status_code}")  # loading screen or no game data yet
        if response.status_code != 200:
            raise LiveSchemaError(f"HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError:
            raise LiveSchemaError("invalid JSON") from None

    def gamestats(self):
        return parse_gamestats(self._get("/gamestats"))

    def active_player(self):
        return parse_active(self._get("/activeplayer"))

    def players(self):
        body = self._get("/playerlist")
        if not isinstance(body, list):
            raise LiveSchemaError("playerlist is not a list")
        return [row for row in map(parse_player, body) if row is not None]

    def events(self, after=None):
        return parse_events(self._get("/eventdata", {"eventID": after} if after is not None else None))
