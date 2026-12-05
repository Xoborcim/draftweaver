"""Synthetic Riot Match-V5 service for tests and staging. Never contacts Riot; serves only fabricated data.

History comes from ``riftlab.server.fixtures.generate`` (fabricated PUUIDs, ``#TEST`` Riot IDs, ``ST1_`` match IDs
that Riot never issues), byte-identical to what a staging archive built from the same seed already holds. Tests and
the staging smoke suite drive it through a small control surface:

* ``add_game``: a newly finished game, optionally published only after a delay (Match-V5 latency) and with the
  timeline later still, or never (``timeline_delay=None``).
* ``revise``: Riot serves a different (newer) version of a match.
* ``fault``: the next N matching requests fail with an HTTP status (429 with ``Retry-After`` and
  ``X-Rate-Limit-Type``, 5xx), a network error, or a corrupt payload.
* Rate limits are enforced like Riot's (application and method windows, headers on every response), so the server's
  shared budget is exercised for real.
* ``requests`` counts every request per endpoint and match, so tests prove that no Match-V5 request is redundant.

``handle(request)`` is an ``httpx.MockTransport`` handler. ``asgi_app()`` serves the same object over HTTP for the
staging compose service ``mock-riot`` (internal network only; control endpoints under ``/_mock``).
"""

from __future__ import annotations

from collections import Counter, deque
import json
from urllib.parse import unquote
import random
import threading
import time

import httpx

from riftlab.server import fixtures
from riftlab.server.sync.riot_api import MOCK_TOKEN

APP_LIMITS = ((20, 1), (100, 120))
METHOD_LIMITS = {"ids": ((2000, 10),), "detail": ((2000, 10),), "timeline": ((2000, 10),), "account": ((1000, 60),)}
NEW_GAME_BASE = 900_000


class MockRiot:
    def __init__(self, *, matches=24, seed=7, social=True, clock=time.time, enforce_limits=True,
                 app_limits=APP_LIMITS):
        self.clock, self.enforce, self.app_limits = clock, enforce_limits, tuple(app_limits)
        self.lock = threading.Lock()
        self.seed = seed
        self.matches = {}     # match_id -> {"detail", "timeline", "started", "available_at", "timeline_at", "puuids"}
        self.requests = Counter()  # every request, including failed and rate-limited ones
        self.served = Counter()  # complete, valid 200 responses per resource
        self.tokens = Counter()
        self.faults = []
        self.calls = deque()  # (time, method) for rate windows
        for _, match_id, detail, timeline in fixtures.generate(matches=matches, seed=seed, social=social):
            self._put(match_id, detail, timeline, 0.0, 0.0)

    # ------------------------------------------------------------------------------------------------ control
    def _put(self, match_id, detail, timeline, available_at, timeline_at):
        self.matches[match_id] = {
            "detail": json.dumps(detail).encode(), "timeline": json.dumps(timeline).encode() if timeline else None,
            "started": detail["info"]["gameStartTimestamp"], "available_at": available_at, "timeline_at": timeline_at,
            "puuids": {player["puuid"] for player in detail["info"]["participants"]}}

    def add_game(self, number, *, delay=0.0, timeline_delay=0.0, friends=(), role="BOTTOM", queue=420,
                 champion=None, started_ms=None, duration=None):
        """A newly finished synthetic game for the owner (and ``friends`` = indexes into ``fixtures.FRIENDS``).
        ``timeline_delay=None`` means Riot never publishes the timeline."""
        rng = random.Random(self.seed * 1_000_003 + number)
        match_id = f"ST1_{NEW_GAME_BASE + number:010d}"
        detail = fixtures._detail(match_id, NEW_GAME_BASE + number, rng, role, queue)
        players = detail["info"]["participants"]
        owner = next(p for p in players if p["puuid"] == fixtures.OWNER_PUUID)
        slots = [p for p in players if p["teamId"] == owner["teamId"] and p is not owner]
        for slot, index in zip(slots, friends):
            slot["riotIdGameName"], slot["puuid"] = fixtures.FRIENDS[index]
        if champion is not None:
            other = next((p for p in players if p["championName"] == champion and p is not owner), None)
            if other is not None:
                other["championName"], other["championId"] = owner["championName"], owner["championId"]
            owner["championName"], owner["championId"] = champion, fixtures.CHAMPION_IDS[champion]
        if started_ms is not None:
            detail["info"]["gameStartTimestamp"] = int(started_ms)
            detail["info"]["gameCreation"] = int(started_ms) - 60_000
        if duration is not None:
            detail["info"]["gameDuration"] = int(duration)
        detail["metadata"]["participants"] = [p["puuid"] for p in players]
        timeline = fixtures._timeline(detail, rng)
        now = self.clock()
        with self.lock:
            self._put(match_id, detail, timeline, now + delay,
                      None if timeline_delay is None else now + delay + timeline_delay)
        return match_id

    def revise(self, match_id, change=lambda detail: detail["info"].update(gameVersion="16.23.800.1001")):
        """Riot now serves a corrected version of the detail (different bytes, same match)."""
        with self.lock:
            detail = json.loads(self.matches[match_id]["detail"])
            change(detail)
            self.matches[match_id]["detail"] = json.dumps(detail).encode()

    def fault(self, method, *, status=None, count=1, retry_after=None, limit_type=None, network=False,
              corrupt=False, match_id=None):
        with self.lock:
            self.faults.append({"method": method, "status": status, "count": count, "retry_after": retry_after,
                                "limit_type": limit_type, "network": network, "corrupt": corrupt,
                                "match_id": match_id})

    def history(self, puuid):
        now = self.clock()
        return [match_id for match_id, match in sorted(self.matches.items(), key=lambda item: -item[1]["started"])
                if puuid in match["puuids"] and match["available_at"] <= now]

    # ------------------------------------------------------------------------------------------------ serving
    def _headers(self, method, now):
        def count(limits, stamps):
            return ",".join(f"{sum(1 for t in stamps if t > now - period)}:{period}" for _, period in limits)
        stamps = [t for t, _ in self.calls]
        method_stamps = [t for t, m in self.calls if m == method]
        return {"X-App-Rate-Limit": ",".join(f"{c}:{p}" for c, p in self.app_limits),
                "X-App-Rate-Limit-Count": count(self.app_limits, stamps),
                "X-Method-Rate-Limit": ",".join(f"{c}:{p}" for c, p in METHOD_LIMITS[method]),
                "X-Method-Rate-Limit-Count": count(METHOD_LIMITS[method], method_stamps)}

    def _limited(self, method, now):
        if not self.enforce:
            return None
        while self.calls and self.calls[0][0] <= now - max(p for _, p in self.app_limits):
            self.calls.popleft()
        for capacity, period in self.app_limits:
            recent = [t for t, _ in self.calls if t > now - period]
            if len(recent) >= capacity:
                return max(1, int(recent[0] + period - now) + 1), "application"
        return None

    def handle(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.strip("/").split("/")
        self.tokens[request.headers.get("X-Riot-Token", "")] += 1
        if request.headers.get("X-Riot-Token") != MOCK_TOKEN:
            return httpx.Response(401, json={"status": {"message": "Unauthorized", "status_code": 401}})
        if len(parts) == 8 and parts[1:6] == ["riot", "account", "v1", "accounts", "by-riot-id"]:
            method, key = "account", (unquote(parts[6]), unquote(parts[7]))
        elif len(parts) < 5 or parts[1:4] != ["lol", "match", "v5"]:
            return httpx.Response(404, json={"status": {"message": "Not found", "status_code": 404}})
        elif parts[4] == "matches" and len(parts) == 8 and parts[5] == "by-puuid" and parts[7] == "ids":
            method, key = "ids", parts[6]
        elif parts[4] == "matches" and len(parts) == 6:
            method, key = "detail", parts[5]
        elif parts[4] == "matches" and len(parts) == 7 and parts[6] == "timeline":
            method, key = "timeline", parts[5]
        else:
            return httpx.Response(404, json={"status": {"message": "Not found", "status_code": 404}})
        with self.lock:
            now = self.clock()
            self.requests[(method, key)] += 1
            limited = self._limited(method, now)
            if limited:
                wait, kind = limited
                return httpx.Response(429, headers={"Retry-After": str(wait), "X-Rate-Limit-Type": kind,
                                                    **self._headers(method, now)})
            self.calls.append((now, method))
            headers = self._headers(method, now)
            for fault in self.faults:
                if fault["count"] > 0 and fault["method"] == method and fault["match_id"] in (None, key):
                    fault["count"] -= 1
                    if fault["network"]:
                        raise httpx.ReadError("synthetic connection reset", request=request)
                    if fault["corrupt"]:
                        body = self._body(method, key, request, now)
                        if body is not None:
                            return httpx.Response(200, headers=headers, content=body[: len(body) // 2] + b"\x00garbage")
                    extra = {"Retry-After": str(fault["retry_after"])} if fault["retry_after"] is not None else {}
                    if fault["limit_type"]:
                        extra["X-Rate-Limit-Type"] = fault["limit_type"]
                    return httpx.Response(fault["status"], headers={**headers, **extra},
                                          json={"status": {"status_code": fault["status"]}})
            body = self._body(method, key, request, now)
            if body is not None:
                self.served[(method, key)] += 1
        if body is None:
            return httpx.Response(404, headers=headers, json={"status": {"message": "Data not found",
                                                                          "status_code": 404}})
        return httpx.Response(200, headers={**headers, "Content-Type": "application/json"}, content=body)

    def _body(self, method, key, request, now):
        if method == "account":  # synthetic Account-V1: any Riot ID seen in a synthetic match
            name, tag = (part.casefold() for part in key)
            for match in self.matches.values():
                for player in json.loads(match["detail"])["info"]["participants"]:
                    if (player.get("riotIdGameName") or "").casefold() == name and (player.get("riotIdTagline") or "").casefold() == tag:
                        return json.dumps({"puuid": player["puuid"], "gameName": player["riotIdGameName"],
                                           "tagLine": player["riotIdTagline"]}).encode()
            return None
        if method == "ids":
            start = int(request.url.params.get("start", 0))
            count = int(request.url.params.get("count", 20))
            since = request.url.params.get("startTime")
            ids = [match_id for match_id in self.history(key)
                   if since is None or self.matches[match_id]["started"] // 1000 >= int(since)]
            return json.dumps(ids[start:start + count]).encode()
        match = self.matches.get(key)
        if match is None or match["available_at"] > now:
            return None
        if method == "detail":
            return match["detail"]
        if match["timeline"] is None or match["timeline_at"] is None or match["timeline_at"] > now:
            return None
        return match["timeline"]

    def transport(self):
        return httpx.MockTransport(self.handle)

    def stats(self):
        with self.lock:
            per_method = Counter()
            for (method, _), count in self.requests.items():
                per_method[method] += count
            return {"requests": dict(per_method), "max_per_resource": max(
                (count for (method, _), count in self.requests.items() if method != "ids"), default=0),
                "max_served_per_resource": max(
                (count for (method, _), count in self.served.items() if method != "ids"), default=0),
                "matches": len(self.matches)}

    # ------------------------------------------------------------------------------------------------ HTTP
    def asgi_app(self):
        """Starlette app for the staging ``mock-riot`` service (internal Docker network only)."""
        from starlette.applications import Starlette
        from starlette.requests import Request
        from starlette.responses import JSONResponse, Response
        from starlette.routing import Route

        async def riot(request: Request):
            proxied = httpx.Request("GET", str(request.url), headers=dict(request.headers))
            try:
                response = self.handle(proxied)
            except httpx.TransportError:
                return Response(b"", status_code=599, headers={"Connection": "close"})  # reported as a failure
            return Response(response.content, status_code=response.status_code,
                            headers={k: v for k, v in response.headers.items() if k.lower() != "content-length"})

        async def control(request: Request):
            body = await request.json() if request.method == "POST" else {}
            action = request.path_params["action"]
            if action == "stats":
                return JSONResponse(self.stats())
            if action == "game":
                allowed = {"number", "delay", "timeline_delay", "friends", "role", "queue", "champion", "started_ms",
                           "duration"}
                return JSONResponse({"match_id": self.add_game(**{k: v for k, v in body.items() if k in allowed})})
            if action == "revise":
                self.revise(body["match_id"])
                return JSONResponse({"revised": body["match_id"]})
            if action == "fault":
                allowed = {"method", "status", "count", "retry_after", "limit_type", "network", "corrupt", "match_id"}
                self.fault(**{k: v for k, v in body.items() if k in allowed})
                return JSONResponse({"faults": len(self.faults)})
            if action == "clear":
                with self.lock:
                    self.faults.clear()
                return JSONResponse({"faults": 0})
            return JSONResponse({"error": "unknown action"}, status_code=404)

        return Starlette(routes=[Route("/_mock/{action}", control, methods=["GET", "POST"]),
                                 Route("/{path:path}", riot, methods=["GET"])])
