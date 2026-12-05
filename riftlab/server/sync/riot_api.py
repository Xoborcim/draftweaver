"""The worker's Riot client. The only code that may hold the Riot API key.

* **Modes** (``RIFTLAB_RIOT_COLLECTION``): ``disabled`` (default; every call refuses), ``mock`` (synthetic Riot
  service at ``RIFTLAB_RIOT_MOCK_URL``; refused in the production environment; sends a placeholder token, never the
  real key) and ``live`` (real Riot). ``live`` additionally needs the operator's activation record in
  ``server_settings`` (``riftlab-server sync activate-live``). Without it the client refuses, so a configuration
  change alone never starts real collection.
* **Transport**: httpx with certificate verification always on (never configurable), no redirects, no proxy
  environment, bounded timeouts and a response-size cap. The key travels only in the ``X-Riot-Token`` header and
  is never logged, stored, returned or put in an exception message.
* **Budget**: every request first reserves a slot in the shared ``Budget``. Short waits are slept; longer ones raise
  ``RateLimited`` so the job is deferred without holding a worker thread.
* **Failures are classified** so jobs react correctly: ``NetworkFailure`` (connection, TLS, timeout, truncated body),
  ``RateLimited`` (429 / budget), ``RiotUnavailable`` (5xx, 408), ``NotFound`` (404: not yet available or gone),
  ``IntegrityFailure`` (payload that is not what was asked for), ``RiotAuthFailure`` (401/403: key problem; pauses
  collection instead of retrying).
"""

from __future__ import annotations

import logging
import math
import re
import time
from urllib.parse import quote, urlsplit

import httpx
from sqlalchemy import select

from riftlab.riot import retry_after
from riftlab.server.db import schema
from riftlab.server.sync.limiter import Budget

# httpx logs every request URL at INFO. Match-V5 URLs contain PUUIDs, so those loggers stay at WARNING (the worker
# logs its own redacted events instead).
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

ROUTES = ("americas", "europe", "asia", "sea")
MATCH_ID = re.compile(r"^[A-Z0-9]{2,6}_[0-9]{1,15}$")
PUUID = re.compile(r"^[A-Za-z0-9_-]{40,100}$")
MAX_BYTES = {"ids": 64 * 1024, "detail": 4 * 1024 * 1024, "timeline": 24 * 1024 * 1024, "account": 16 * 1024}
# Riot ID parts: no separators, path or control characters; generous lengths (Riot: name 3-16, tag 3-5).
RIOT_NAME = re.compile(r"^[^#/\\?%\x00-\x1f]{1,32}$")
RIOT_TAG = re.compile(r"^[^#/\\?%\x00-\x1f\s]{1,5}$")
ACTIVATION_KEY = "riot_collection_live"
MOCK_TOKEN = "mock-token-not-a-riot-key"
SHORT_WAIT = 2.0


class CollectionDisabled(RuntimeError):
    kind = "collection_disabled"


class RiotFailure(RuntimeError):
    kind = "riot_failure"

    def __init__(self, message, *, retry_after=None, status=None):
        super().__init__(message)
        self.retry_after, self.status = retry_after, status


class NetworkFailure(RiotFailure):
    kind = "network"


class RateLimited(RiotFailure):
    kind = "rate_limited"


class RiotUnavailable(RiotFailure):
    kind = "riot_unavailable"


class NotFound(RiotFailure):
    kind = "not_found"


class IntegrityFailure(RiotFailure):
    kind = "integrity"


class RiotAuthFailure(RiotFailure):
    kind = "riot_auth"


def activation(database):
    with database.read() as connection:
        return connection.execute(select(schema.server_settings.c.value)
                                  .where(schema.server_settings.c.key == ACTIVATION_KEY)).scalar()


def collection_mode(config, database):
    """``disabled`` | ``mock`` | ``live`` | ``live_not_activated`` | ``mock_refused`` (safe to show to admins)."""
    mode = config.riot_collection
    if mode == "mock":
        return "mock_refused" if config.environment == "production" or not config.riot_mock_url else "mock"
    if mode == "live":
        return "live" if activation(database) else "live_not_activated"
    return "disabled"


class RiotApi:
    def __init__(self, config, database, *, budget: Budget | None = None, transport=None, clock=time.time,
                 sleep=time.sleep):
        self.database, self.clock, self.sleep = database, clock, sleep
        self.mode = collection_mode(config, database)
        if self.mode not in ("mock", "live"):
            raise CollectionDisabled(f"Riot collection is not active ({self.mode}).")
        self.budget = budget or Budget.from_config(database, config, clock=clock)
        if self.mode == "mock":
            parts = urlsplit(config.riot_mock_url)
            if parts.scheme not in ("http", "https") or not parts.hostname or parts.hostname.endswith("riotgames.com"):
                raise CollectionDisabled("The mock Riot URL must name the synthetic service, never Riot.")
            self._base = lambda routing: config.riot_mock_url.rstrip("/") + f"/{routing}"
            token = MOCK_TOKEN
        else:
            token = config.riot_api_key()  # raises unless this process is the worker
            if not token:
                raise CollectionDisabled("Live collection is activated but no Riot key is configured.")
            self._base = lambda routing: f"https://{routing}.api.riotgames.com"
        # verify=True is the httpx default and is deliberately not configurable.
        self.http = httpx.Client(transport=transport, timeout=httpx.Timeout(30.0, connect=10.0),
                                 follow_redirects=False, trust_env=False, verify=True,
                                 headers={"X-Riot-Token": token, "Accept": "application/json",
                                          "User-Agent": "RiftLab-server"})

    def close(self):
        self.http.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    # ------------------------------------------------------------------------------------------------ core
    def _reserve(self, routing, method, priority):
        while True:
            wait = self.budget.acquire(routing, method, priority)
            if wait <= 0:
                return
            if wait > SHORT_WAIT:
                raise RateLimited(f"{method}: shared Riot budget is used up for {math.ceil(wait)} s.", retry_after=wait)
            self.sleep(wait)

    def _get(self, routing, method, path, *, params=None, priority=3):
        if routing not in ROUTES:
            raise IntegrityFailure("Unsupported Riot routing value.")
        self._reserve(routing, method, priority)
        try:
            with self.http.stream("GET", self._base(routing) + path, params=params) as response:
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BYTES[method]:
                        raise IntegrityFailure(f"{method}: response exceeds the size limit.")
                status, headers = response.status_code, response.headers
        except httpx.TimeoutException:
            raise NetworkFailure(f"{method}: Riot did not answer in time.") from None
        except (httpx.TransportError, httpx.DecodingError) as error:  # connect/TLS/protocol (truncation) failures
            raise NetworkFailure(f"{method}: network failure ({type(error).__name__}).") from None
        self.budget.observe(routing, method, headers)
        if status == 200:
            return bytes(body)
        delay = retry_after(headers.get("Retry-After"), self.clock(), None) if headers.get("Retry-After") else None
        if status == 429:
            waited = self.budget.penalize(routing, method, delay, headers.get("X-Rate-Limit-Type"))
            raise RateLimited(f"{method}: Riot rate limit (HTTP 429).", retry_after=waited, status=429)
        if status == 404:
            raise NotFound(f"{method}: not available (HTTP 404).", status=404)
        if status in (401, 403):
            raise RiotAuthFailure(f"{method}: Riot refused the key (HTTP {status}).", status=status)
        if status == 408 or 500 <= status < 600:
            if delay is not None:
                self.budget.penalize(routing, method, delay, headers.get("X-Rate-Limit-Type"), reason="riot_unavailable")
            raise RiotUnavailable(f"{method}: Riot is temporarily unavailable (HTTP {status}).", retry_after=delay,
                                  status=status)
        raise IntegrityFailure(f"{method}: unexpected HTTP {status}.", status=status)

    # ------------------------------------------------------------------------------------------------ endpoints
    def match_ids(self, routing, puuid, *, start=0, count=20, start_time=None, priority=3):
        if not PUUID.match(puuid or "") or not 0 <= start <= 10000 or not 1 <= count <= 100:
            raise IntegrityFailure("ids: invalid request parameters.")
        params = {"start": start, "count": count}
        if start_time is not None:
            params["startTime"] = int(start_time)
        raw = self._get(routing, "ids", f"/lol/match/v5/matches/by-puuid/{quote(puuid, safe='')}/ids",
                        params=params, priority=priority)
        try:
            import json
            ids = json.loads(raw)
        except ValueError:
            raise IntegrityFailure("ids: response is not JSON.") from None
        if not isinstance(ids, list) or len(ids) > count or not all(isinstance(i, str) and MATCH_ID.match(i) for i in ids) \
                or len(set(ids)) != len(ids):
            raise IntegrityFailure("ids: response is not a list of match IDs.")
        return ids

    def account_by_riot_id(self, routing, game_name, tag_line, *, priority=2):
        """Account-V1: the PUUID and canonical Riot ID for ``game_name#tag_line``. Used once per account, when an
        operator approves tracking a group member's account. Returns None when Riot has no such account."""
        if not RIOT_NAME.match(game_name or "") or not RIOT_TAG.match(tag_line or ""):
            raise IntegrityFailure("account: invalid Riot ID.")
        try:
            raw = self._get(routing, "account", f"/riot/account/v1/accounts/by-riot-id/{quote(game_name, safe='')}/"
                                                 f"{quote(tag_line, safe='')}", priority=priority)
        except NotFound:
            return None
        try:
            import json
            body = json.loads(raw)
        except ValueError:
            raise IntegrityFailure("account: response is not JSON.") from None
        if not isinstance(body, dict) or not PUUID.match(str(body.get("puuid", ""))) \
                or not isinstance(body.get("gameName"), str) or not isinstance(body.get("tagLine"), str):
            raise IntegrityFailure("account: unexpected response.")
        return {"puuid": body["puuid"], "riot_id": f"{body['gameName']}#{body['tagLine']}"}

    def detail(self, routing, match_id, *, priority=3):
        if not MATCH_ID.match(match_id):
            raise IntegrityFailure("detail: invalid match ID.")
        return self._get(routing, "detail", f"/lol/match/v5/matches/{quote(match_id, safe='')}", priority=priority)

    def timeline(self, routing, match_id, *, priority=3):
        if not MATCH_ID.match(match_id):
            raise IntegrityFailure("timeline: invalid match ID.")
        return self._get(routing, "timeline", f"/lol/match/v5/matches/{quote(match_id, safe='')}/timeline",
                         priority=priority)
