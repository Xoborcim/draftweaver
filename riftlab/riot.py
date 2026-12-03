import math
import json
import sqlite3
import time
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import httpx

from riftlab.config import Credentials
from riftlab.models import Account, Ids


class RiotError(RuntimeError):
    pass


class InvalidCredentials(RiotError):
    pass


class RateLimited(RiotError):
    pass


def windows(value):
    for token in value.split(","):
        left, separator, right = token.strip().partition(":")
        if separator and left.isascii() and left.isdecimal() and right.isascii() and right.isdecimal():
            amount, period = int(left), int(right)
            if 0 <= amount <= 10**9 and 0 < period <= 86400:
                yield period, amount


def retry_after(value, now, fallback):
    try:
        delta = float(value)
    except (ValueError, TypeError):
        try:
            delta = parsedate_to_datetime(value).timestamp() - now
        except (ValueError, TypeError, OverflowError, OSError, AttributeError):
            return fallback
    return max(0.0, delta) if math.isfinite(delta) else fallback


class RiotClient:
    def __init__(self, db: sqlite3.Connection, region: str, secret: Credentials, *,
                 transport=None, clock=time.time, sleep=time.sleep, attempts=4, wait_limit=120):
        if region not in ("americas", "europe", "asia", "sea"):
            raise ValueError("Unsupported Riot route.")
        self.db, self.region = db, region
        self.clock, self.sleep, self.attempts, self.wait_limit = clock, sleep, attempts, wait_limit
        self.http = httpx.Client(base_url=f"https://{region}.api.riotgames.com", transport=transport,
                                 timeout=30, follow_redirects=False, trust_env=False,
                                 headers={"X-Riot-Token": secret.key.get_secret_value(), "Accept": "application/json"})

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.http.close()

    def _cooldown(self, until):
        with self.db:
            self.db.execute(
                "INSERT INTO api_cooldowns VALUES (?,?) ON CONFLICT(region) DO UPDATE SET until=max(until,excluded.until)",
                (self.region, until),
            )

    def _request_slot(self, method):
        while True:
            now = self.clock()
            cooldown = self.db.execute("SELECT until FROM api_cooldowns WHERE region=?", (self.region,)).fetchone()
            ready = max(now, cooldown[0] if cooldown else now)
            rules = {("*", 1): 20, ("*", 120): 100}
            for scope, period, capacity in self.db.execute(
                "SELECT scope,period,capacity FROM api_limits WHERE region=? AND scope IN ('*',?)", (self.region, method)
            ):
                rules[scope, period] = min(capacity, rules.get((scope, period), capacity))
            for (scope, period), capacity in rules.items():
                offset = capacity - 1
                row = self.db.execute(
                    "SELECT stamp FROM api_requests WHERE region=? AND stamp>? AND (?='*' OR method=?) "
                    "ORDER BY stamp DESC,id DESC LIMIT 1 OFFSET ?",
                    (self.region, now-period, scope, scope, offset),
                ).fetchone()
                if row:
                    ready = max(ready, row[0]+period+0.01)
            if ready > now:
                if ready-now > self.wait_limit:
                    raise RateLimited(f"Riot retry window has {math.ceil(ready-now)} seconds remaining. Checkpoints are saved.")
                self.sleep(ready-now)
                continue
            with self.db:
                self.db.execute("DELETE FROM api_requests WHERE stamp<=?", (now-86400,))
                self.db.execute("INSERT INTO api_requests(region,method,stamp) VALUES (?,?,?)", (self.region, method, now))
            return

    def _observe_limits(self, headers, method):
        now = self.clock()
        for label, scope in (("App", "*"), ("Method", method)):
            capacities = dict(windows(headers.get(f"X-{label}-Rate-Limit", "")))
            seen = dict(windows(headers.get(f"X-{label}-Rate-Limit-Count", "")))
            for period, capacity in capacities.items():
                if not capacity:
                    continue
                with self.db:
                    self.db.execute("INSERT INTO api_limits VALUES (?,?,?,?) ON CONFLICT(region,scope,period) "
                                    "DO UPDATE SET capacity=excluded.capacity", (self.region, scope, period, capacity))
                if seen.get(period, 0) >= capacity:
                    local = self.db.execute(
                        "SELECT count(*) FROM api_requests WHERE region=? AND stamp>? AND (?='*' OR method=?)",
                        (self.region, now-period, scope, scope),
                    ).fetchone()[0]
                    if local < capacity:
                        self._cooldown(now+period)

    def _get(self, method, path, *, params=None, allow_missing=False):
        for attempt in range(self.attempts):
            self._request_slot(method)
            try:
                response = self.http.get(path, params=params)
            except httpx.RequestError:
                if attempt == self.attempts-1:
                    raise RiotError(f"{method}: network request failed. Checkpoints are saved.") from None
                self.sleep(2**attempt)
                continue
            status = response.status_code
            self._observe_limits(response.headers, method)
            if status == 200:
                return response.content
            if status in (401, 403):
                raise InvalidCredentials(f"{method}: Riot returned HTTP {status}. Check key validity and access.")
            if status == 404 and allow_missing:
                return None
            if status == 429:
                delay = max(0.1, retry_after(response.headers.get("Retry-After"), self.clock(), 120))
                self._cooldown(self.clock()+delay)
                if attempt == self.attempts-1 or delay > self.wait_limit:
                    raise RateLimited(f"{method}: Riot rate limit. Retry in {math.ceil(delay)} seconds or later.")
                continue
            if status == 408 or 500 <= status < 600:
                delay = retry_after(response.headers.get("Retry-After"), self.clock(), 2**attempt)
                if response.headers.get("Retry-After"):
                    self._cooldown(self.clock()+delay)
                if attempt < self.attempts-1 and delay <= self.wait_limit:
                    self.sleep(delay)
                    continue
            raise RiotError(f"{method}: Riot returned HTTP {status}. Checkpoints are saved.")
        raise RiotError(f"{method}: retry budget exhausted.")

    def account(self, riot_id):
        name, tag = riot_id.rsplit("#", 1)
        payload = self._get("account", f"/riot/account/v1/accounts/by-riot-id/{quote(name, safe='')}/{quote(tag, safe='')}")
        return Account.model_validate_json(payload)

    def account_by_puuid(self, puuid):
        payload = self._get("account", f"/riot/account/v1/accounts/by-puuid/{quote(puuid, safe='')}")
        return Account.model_validate_json(payload)

    def rank_entries(self, platform, puuid):
        allowed = {"BR1","EUN1","EUW1","JP1","KR","LA1","LA2","ME1","NA1","OC1","RU","SG2","TR1","TW2","VN2"}
        if platform not in allowed:
            raise RiotError("Unsupported ranked platform route.")
        endpoint = f"https://{platform.lower()}.api.riotgames.com/lol/league/v4/entries/by-puuid/{quote(puuid, safe='')}"
        try:
            entries = json.loads(self._get("league-ranks", endpoint))
        except ValueError:
            raise RiotError("Invalid League-V4 response.") from None
        if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
            raise RiotError("Invalid League-V4 response.")
        return entries

    def ids(self, puuid, *, offset=0, count=100, end_time=None, match_type=None, queue=None):
        params = {"start": offset, "count": count}
        if end_time is not None:
            params["endTime"] = end_time
        if match_type is not None:
            params["type"] = match_type
        if queue is not None:
            params["queue"] = queue
        payload = self._get("ids", f"/lol/match/v5/matches/by-puuid/{quote(puuid, safe='')}/ids", params=params)
        ids = Ids.validate_json(payload, strict=True)
        if len(ids) > count:
            raise RiotError("ids: Riot returned more IDs than requested.")
        return ids

    def detail(self, match_id):
        return self._get("detail", f"/lol/match/v5/matches/{quote(match_id, safe='')}", allow_missing=True)

    def timeline(self, match_id):
        return self._get("timeline", f"/lol/match/v5/matches/{quote(match_id, safe='')}/timeline", allow_missing=True)
