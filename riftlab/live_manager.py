"""Runs the live collector on a background thread inside the desktop backend, behind explicit feature gates."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import threading
import time

from riftlab.archive import Archive
from riftlab.coaching import connect_training
from riftlab.db import connect, migrate, sync_lock
from riftlab.live_client import LiveClient
from riftlab.live_milestones import PRESETS
from riftlab.live_reconcile import make_reconciler
from riftlab.live_session import LiveService
from riftlab.live_store import LiveStore

GATE_TEXT = {
    "collector_enabled": "Development gate: RiftLab reads the local Live Client Data API while a game is running.",
    "realtime_overlay": "Compliance gate: show your own live CS, CS/min and K/D/A in the overlay during a game.",
    "realtime_milestones": "Compliance gate: show predetermined training milestones and achievements during a game.",
}


def goals_from_training(training_path):
    def provider(role):
        import json
        with closing(connect_training(training_path)) as db:
            block = db.execute("SELECT b.id, v.goals FROM training_blocks b JOIN goal_versions v ON v.id=b.version_id "
                               "WHERE b.role=? AND b.closed_ms IS NULL", (role,)).fetchone()
            if block and json.loads(block["goals"]):
                return json.loads(block["goals"]), "training block", block["id"]
            version = db.execute("SELECT goals FROM goal_versions WHERE role=? ORDER BY id DESC LIMIT 1", (role,)).fetchone()
            if version and json.loads(version["goals"]):
                return json.loads(version["goals"]), "saved goal version", None
        return dict(PRESETS.get(role, {})), ("built-in preset" if role in PRESETS else None), None
    return provider


class LiveManager:
    def __init__(self, settings, state_dir, *, records_provider=None, client_factory=LiveClient, read_key=None,
                 on_linked=None):
        self.settings = settings
        self.store = LiveStore(state_dir / "live.sqlite3")
        self.training_path = state_dir / "training.sqlite3"
        self.records_provider = records_provider
        self.client_factory = client_factory
        self.read_key = read_key
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = None
        self.service = None
        self.ticks = 0
        self.tick_ms = []
        self.reconciler = make_reconciler(settings=settings, store=self.store,
                                          connect=lambda: connect(settings.database, read_only=True),
                                          fetch_recent=self.fetch_recent if read_key else None, on_linked=on_linked)
        self._service()
        if self.store.settings()["collector_enabled"]:
            self.start()

    def _service(self):
        with self.lock:
            if self.service is None:
                self.service = LiveService(self.store, self.client_factory(), riot_id=self.settings.riot_id,
                                           goals_provider=goals_from_training(self.training_path),
                                           records_provider=self.records_provider, reconciler=self.reconciler)
            return self.service

    def fetch_recent(self):
        """Download the owner's newest five matches (any queue). Raises typed errors for the reconciler."""
        from riftlab.riot import InvalidCredentials, RiotClient, RiotError
        from riftlab.sync import Collector
        import httpx
        try:
            secret = self.read_key()
        except ValueError as error:
            raise LookupError(str(error)) from None
        path = self.settings.database
        try:
            with sync_lock(path):
                migrate(path)
                with closing(connect(path)) as db:
                    archive = Archive(db, self.settings)
                    with RiotClient(db, self.settings.region, secret, wait_limit=30) as riot:
                        collector = Collector(archive, riot)
                        puuid = collector.puuid()
                        ids = riot.ids(puuid, offset=0, count=5)
                        archive.enqueue(puuid, ids)
                        collector._fetch(puuid, ids)
        except InvalidCredentials:
            raise PermissionError("Riot key expired or rejected") from None
        except RiotError as error:
            raise RuntimeError(str(error)) from None
        except httpx.HTTPError as error:
            raise OSError(str(error)) from None

    # ----------------------------------------------------------------------------------------------- thread
    def start(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.stop_event.clear()
            self.thread = threading.Thread(target=self._run, name="riftlab-live", daemon=True)
            self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)
        self.thread = None

    def _run(self):
        while not self.stop_event.is_set():
            started = time.perf_counter()
            try:
                with self.lock:
                    delay = self.service.tick()
            except Exception as error:  # never let the collector thread die silently
                self.service.status.update(service="error", message=f"Collector error: {type(error).__name__}")
                delay = 15.0
            self.ticks += 1
            self.tick_ms = (self.tick_ms + [(time.perf_counter() - started) * 1000])[-120:]
            self.stop_event.wait(delay)

    def close(self):
        self.stop()
        with self.lock:
            if self.service:
                self.service.client.close()
            self.store.close()

    # ------------------------------------------------------------------------------------------------ views
    def update_settings(self, changes):
        result = self.store.update_settings(changes)
        if "collector_enabled" in changes:
            self.start() if result["collector_enabled"] else self.stop()
            if not result["collector_enabled"]:
                with self.lock:
                    self.service.status.update(service="disabled", message="Live collection is turned off.")
        return result

    def state(self):
        settings = self.store.settings()
        snapshot = self.service.snapshot()  # in-memory read; never blocks behind a slow reconciliation
        snapshot["settings"] = settings
        snapshot["gates"] = GATE_TEXT
        snapshot["running"] = bool(self.thread and self.thread.is_alive())
        snapshot["metrics"] = {"ticks": self.ticks, "store_writes": self.store.writes,
                               "client_requests": getattr(self.service.client, "requests", None),
                               "tick_ms_avg": round(sum(self.tick_ms) / len(self.tick_ms), 2) if self.tick_ms else None,
                               "tick_ms_max": round(max(self.tick_ms), 2) if self.tick_ms else None}
        if not snapshot["running"] and not settings["collector_enabled"]:
            snapshot["status"] = {"service": "disabled", "message": "Live collection is turned off.", "latency_ms": None}
        return snapshot

    def overlay(self):
        """Overlay payload honoring the compliance gates. Notifications are handed out once."""
        settings = self.store.settings()
        state = self.state()
        session = state.get("session")
        payload = {"overlay": settings["overlay"], "visible": False, "reason": None, "session": None, "notifications": []}
        if not settings["collector_enabled"]:
            payload["reason"] = "Live collection is turned off."
        elif settings["post_game_only"] or not settings["realtime_overlay"]:
            payload["reason"] = "Post-game-only mode: live values are shown after the game."
        elif session is None or session["state"] not in ("active", "connecting"):
            payload["reason"] = "No active game."
        else:
            payload["visible"] = True
            view = {key: session[key] for key in ("champion", "champion_display", "role", "practice", "game_time", "cs",
                                                   "cs_granularity", "cs_per_min", "kills", "deaths", "assists", "level", "items")}
            if settings["realtime_milestones"]:
                view["milestones"] = session["milestones"]
                payload["notifications"] = self.store.take_notifications(session["id"])
            payload["session"] = view
        return payload

    def reconcile_now(self, session_id):
        with self.lock:
            session = self.store.session(session_id)
            if session is None:
                raise ValueError("Unknown live session.")
            if session["state"] == "awaiting_result":
                self.store.update_session(session_id, next_attempt_ms=0)
                return self.service.reconcile(session_id)
            return session

    # -------------------------------------------------------------------------------------- diagnostics
    def diagnostics(self):
        data = self.service.diagnostics()
        data["gates"] = {key: value for key, value in self.store.settings().items() if key != "overlay"}
        data["thread"] = {"running": bool(self.thread and self.thread.is_alive()), "ticks": self.ticks,
                          "tick_ms_avg": round(sum(self.tick_ms) / len(self.tick_ms), 2) if self.tick_ms else None,
                          "store_writes": self.store.writes}
        return data

    def export_diagnostics(self, directory: Path):
        """Write a sanitized diagnostic log: no credentials, no Riot IDs, no other players' names."""
        if not directory.is_absolute() or not directory.is_dir():
            raise ValueError("Choose an existing local folder.")
        data = self.diagnostics()
        sessions = []
        for row in self.store.sessions(limit=20):
            events = self.store.events(row["id"])
            sessions.append({
                **{key: row.get(key) for key in ("id", "state", "reason", "champion", "role", "game_mode", "map_number",
                                                 "practice", "simulated", "result", "end_game_time", "last_game_time",
                                                 "granularity", "cs_precision", "interruptions", "attempts")},
                "linked_to_official_match": bool(row.get("match_id")),
                "milestones": [{k: m[k] for k in ("key", "state", "observed", "decided_t", "decided_by")}
                               for m in self.store.milestones(row["id"])],
                "samples": [{k: s.get(k) for k in ("t", "cs", "kills", "deaths", "assists", "level", "is_dead")}
                            for s in self.store.samples(row["id"])[-300:]],
                "events": [sanitize_event(event, self.service.names) for event in events[-200:]],
            })
        export = {"format": "riftlab-live-diagnostics/1", "generated_ms": int(time.time() * 1000),
                  "note": "Sanitized: the configured account is replaced by 'self'; other players are 'other'. "
                          "No API keys, PUUIDs or Riot IDs are included.",
                  "diagnostics": redact(data, self.service.names), "sessions": sessions}
        text = json.dumps(export, indent=2, default=str)
        for name in sorted(self.service.names, key=len, reverse=True):
            text = re.sub(re.escape(name), "self", text, flags=re.IGNORECASE) if len(name) >= 3 else text
        path = directory / time.strftime("riftlab-live-diagnostics-%Y%m%d-%H%M%S.json")
        path.write_text(text, encoding="utf-8")
        return {"path": str(path), "sessions": len(sessions)}


NAME_FIELDS = ("KillerName", "VictimName", "Recipient", "Acer", "Stolen")


def sanitize_event(event, own_names):
    own = {name.casefold() for name in own_names}
    data = {}
    for key, value in event["data"].items():
        if key in NAME_FIELDS and isinstance(value, str):
            data[key] = "self" if value.casefold() in own else "other"
        elif key == "Assisters" and isinstance(value, list):
            data[key] = ["self" if isinstance(v, str) and v.casefold() in own else "other" for v in value]
        elif isinstance(value, (int, float, bool)) or key in ("Result", "DragonType", "KillStreak", "AcingTeam", "BuildingType"):
            data[key] = value
    return {"event_id": event["event_id"], "name": event["name"], "t": event["t"], "data": data}


def redact(value, own_names):
    if isinstance(value, dict):
        return {key: ("self" if key in ("configured",) else redact(item, own_names)) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, own_names) for item in value]
    return value
