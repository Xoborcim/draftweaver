"""Scripted stand-in for the Live Client Data API, for tests and development only.

It never contacts the real game. Responses follow the documented endpoint shapes. Run it with::

    python -m riftlab.live_simulator --port 2998 --speed 30

then start the desktop with ``RIFTLAB_LIVE_SIMULATOR=http://127.0.0.1:2998``. Data from the simulator is synthetic.
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import time
from urllib.parse import parse_qs, urlparse

import httpx


class FakeGame:
    """Deterministic game script driven by an explicit game clock (seconds)."""

    def __init__(self, *, riot_id="134340#Mog", champion="Jhin", position="BOTTOM", mode="CLASSIC", map_number=11,
                 cs_per_min=7.0, cs_step=10, deaths=(420.0, 900.0), end_at=1800.0, result="Win", available=True):
        self.riot_id, self.champion, self.position, self.mode, self.map_number = riot_id, champion, position, mode, map_number
        self.cs_per_min, self.cs_step, self.death_times, self.end_at, self.result = cs_per_min, cs_step, deaths, end_at, result
        self.t = 0.0
        self.available = available
        self.loading = False
        self.requests = 0

    def cs(self):
        raw = max(0.0, (self.t - 90) / 60 * self.cs_per_min)
        return int(raw // self.cs_step * self.cs_step)

    def deaths(self):
        return sum(t <= self.t for t in self.death_times)

    def events(self):
        name = self.riot_id.split("#")[0]
        rows = [{"EventID": 0, "EventName": "GameStart", "EventTime": 0.02}]
        if self.t >= 65:
            rows.append({"EventID": 1, "EventName": "MinionsSpawning", "EventTime": 65.0})
        for index, at in enumerate(self.death_times):
            if at <= self.t:
                rows.append({"EventID": 10 + index, "EventName": "ChampionKill", "EventTime": at, "KillerName": "Enemy",
                             "VictimName": name, "Assisters": []})
        rows.append({"EventID": 5, "EventName": "ChampionKill", "EventTime": 300.0, "KillerName": name,
                     "VictimName": "Enemy", "Assisters": []}) if self.t >= 300 else None
        if self.end_at is not None and self.t >= self.end_at:
            rows.append({"EventID": 99, "EventName": "GameEnd", "EventTime": self.end_at, "Result": self.result})
        return sorted(rows, key=lambda row: row["EventID"])

    def respond(self, path, query):
        self.requests += 1
        if not self.available:
            raise ConnectionRefusedError
        if self.loading:
            return 404, {"errorCode": "RESOURCE_NOT_FOUND"}
        name, tag = self.riot_id.split("#")
        if path.endswith("/gamestats"):
            return 200, {"gameMode": self.mode, "gameTime": self.t, "mapName": "Map11", "mapNumber": self.map_number,
                         "mapTerrain": "Default"}
        if path.endswith("/activeplayer"):
            return 200, {"riotId": self.riot_id, "riotIdGameName": name, "riotIdTagLine": tag, "summonerName": name,
                         "level": 1 + int(self.t // 120), "currentGold": round(500 + self.t * 2.1, 1)}
        if path.endswith("/playerlist"):
            me = {"riotId": self.riot_id, "riotIdGameName": name, "riotIdTagLine": tag, "summonerName": name,
                  "championName": self.champion, "rawChampionName": "game_character_displayname_" + self.champion,
                  "position": self.position, "team": "ORDER", "level": 1 + int(self.t // 120),
                  "isDead": any(at <= self.t < at + 20 for at in self.death_times), "respawnTimer": 0.0, "isBot": False,
                  "scores": {"kills": int(self.t >= 300), "deaths": self.deaths(), "assists": 2, "creepScore": self.cs(),
                             "wardScore": 5.0}, "items": [{"itemID": 1055, "slot": 0, "count": 1}]}
            other = {**me, "riotId": "Enemy#NA1", "riotIdGameName": "Enemy", "summonerName": "Enemy", "team": "CHAOS",
                     "championName": "Caitlyn", "rawChampionName": "game_character_displayname_Caitlyn"}
            return 200, [me, other]
        if path.endswith("/eventdata"):
            after = int(query.get("eventID", ["-1"])[0])
            return 200, {"Events": [row for row in self.events() if row["EventID"] >= after]}
        return 404, {"errorCode": "RESOURCE_NOT_FOUND"}

    def transport(self):
        def handler(request):
            try:
                status, body = self.respond(request.url.path, parse_qs(request.url.query.decode()))
            except ConnectionRefusedError:
                raise httpx.ConnectError("connection refused", request=request)
            return httpx.Response(status, json=body)
        return httpx.MockTransport(handler)


def serve(port, speed, game):
    started = time.monotonic()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            game.t = min((time.monotonic() - started) * speed, (game.end_at or 1e9) + 60)
            parsed = urlparse(self.path)
            try:
                status, body = game.respond(parsed.path, parse_qs(parsed.query))
            except ConnectionRefusedError:
                self.send_error(503)
                return
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Simulated Live Client on http://127.0.0.1:{port} at {speed}× speed (synthetic data)", flush=True)
    server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=2998)
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--riot-id", default="134340#Mog")
    parser.add_argument("--champion", default="Jhin")
    parser.add_argument("--position", default="BOTTOM")
    parser.add_argument("--end-at", type=float, default=1800.0)
    args = parser.parse_args()
    serve(args.port, args.speed, FakeGame(riot_id=args.riot_id, champion=args.champion, position=args.position,
                                          end_at=args.end_at))


if __name__ == "__main__":
    main()
