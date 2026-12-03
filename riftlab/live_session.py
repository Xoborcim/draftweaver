"""Live session lifecycle: game detection, identity checks, sampling, milestones and reconciliation scheduling.

State machine (persisted in live.sqlite3):

    idle ──game reachable──▶ connecting ──identity + mode OK──▶ active ──GameEnd──▶ ending ──▶ awaiting_result
                                 │                                │  ▲                          │
                                 └─mismatch / unsupported─▶ incomplete     API failure ▼  │ game resumes      ├─▶ reconciled
                                                                  disconnected ──10 min──▶ awaiting_result    └─▶ incomplete

A temporary API failure only moves a session to ``disconnected``; collection resumes when the same game answers
again (same identity, champion and mode, game clock not rewound). Application restarts reload open sessions as
``disconnected`` for the same reason. ``idle`` is the service state when no session is open.
"""

from __future__ import annotations

from collections import Counter, deque
import time

from riftlab.live_client import LIVE_ORIGIN, LiveSchemaError, LiveUnavailable, same_name
from riftlab.live_milestones import REMAKE_BEFORE_S, cs_precision, definitions, evaluate
from riftlab.live_store import OPEN_STATES, now_ms

IDLE_INTERVALS = (5.0, 5.0, 5.0, 10.0, 15.0)      # backoff while no game is reachable
ACTIVE_INTERVAL = 1.0
DISCONNECTED_INTERVAL = 2.0
DISCONNECT_GIVE_UP_S = 600
END_SCREEN_GRACE_S = 180
FLUSH_EVERY_S = 5.0
RECONCILE_BACKOFF_S = (120, 300, 900, 1800, 3600, 3 * 3600, 6 * 3600)
RECONCILE_GIVE_UP_S = 72 * 3600
FARMING_MODES = {"CLASSIC", "PRACTICETOOL"}
SUPPORTED_MODES = {"CLASSIC", "PRACTICETOOL", "ARAM", "URF", "ARURF", "ONEFORALL", "NEXUSBLITZ", "ULTBOOK"}
MILESTONE_MAPS = {11}
PERSONAL_EVENTS = {"ChampionKill", "Multikill", "FirstBlood", "Ace"}
GLOBAL_EVENTS = {"GameStart", "MinionsSpawning", "GameEnd"}


class LiveService:
    def __init__(self, store, client, *, riot_id, goals_provider=None, records_provider=None, reconciler=None,
                 clock=time.time):
        self.store, self.client, self.riot_id = store, client, riot_id
        self.goals_provider = goals_provider or (lambda role: ({}, None, None))
        self.records_provider = records_provider or (lambda role: {})
        self.reconciler = reconciler
        self.clock = clock
        self.misses = 0
        self.session = None
        self.samples, self.deaths, self.defs = [], [], []
        self.states = {}
        self.buffer, self.last_flush = [], 0.0
        self.cs_values = set()
        self.ended_marker = None
        self.ignored = None
        self.last_event_id = None
        self.status = {"service": "idle", "message": "Waiting for a game.", "latency_ms": None}
        self.simulated = getattr(client, "origin", LIVE_ORIGIN) != LIVE_ORIGIN
        self.cs_readings = []
        self.diag = {"consecutive_failures": 0, "interruptions": 0, "schema_errors": 0, "clock_resets": 0,
                     "last_ok_ms": None, "last_error": None, "last_error_ms": None, "polls": 0}
        self.log = deque(maxlen=200)          # bounded, sanitized lifecycle log
        self.missing = Counter()              # missing personal fields in the current session
        self.tick_walls = deque(maxlen=30)    # wall-clock times of recent samples
        self._recover()

    # ------------------------------------------------------------------------------------------- restart
    def _recover(self):
        for session in self.store.sessions(OPEN_STATES):
            self.store.update_session(session["id"], state="disconnected", reason="app_restart")
        open_sessions = self.store.sessions(("disconnected",), limit=1)
        if open_sessions:
            self._load(open_sessions[0])

    def _load(self, session):
        self.session = session
        self.last_event_id = None
        self.samples = [{**s, "t": s["t"]} for s in self.store.samples(session["id"])]
        self.deaths = [{"t": e["t"]} for e in self.store.events(session["id"]) if e["name"] == "ChampionKill"
                       and self._is_me(e["data"].get("VictimName"))]
        self.cs_values = {s["cs"] for s in self.samples if s.get("cs")}
        self.cs_readings = [s["cs"] for s in self.samples if s.get("cs") is not None]
        goals = session["goals"] or {}
        self.defs = definitions(goals.get("targets", {}), farming=goals.get("farming", False), records=goals.get("records"))
        self.states = {m["key"]: m["state"] for m in self.store.milestones(session["id"])}

    def note(self, kind, detail=""):
        """Append a sanitized log entry. Callers pass only states, reasons and counts, never names."""
        self.log.append({"wall_ms": now_ms(), "kind": kind, "detail": str(detail)[:160]})

    def _is_me(self, name):
        return bool(name) and any(same_name(name, candidate) for candidate in self.names)

    @property
    def names(self):
        session = self.session or {}
        names = {self.riot_id, self.riot_id.split("#")[0]}
        if session.get("riot_id"):
            names |= {session["riot_id"], session["riot_id"].split("#")[0]}
        return names

    # ------------------------------------------------------------------------------------------------- tick
    def tick(self):
        """Advance the lifecycle once and return the delay in seconds before the next tick."""
        self.diag["polls"] += 1
        try:
            stats = self.client.gamestats()
        except LiveSchemaError as error:
            self.diag["schema_errors"] += 1
            return self._unavailable("schema: " + str(error))
        except LiveUnavailable as error:
            return self._unavailable(str(error))
        if self.diag["consecutive_failures"]:
            self.note("api_available", f"after {self.diag['consecutive_failures']} failed polls")
        self.diag.update(consecutive_failures=0, last_ok_ms=now_ms())
        self.misses = 0
        self.status["latency_ms"] = getattr(self.client, "last_latency_ms", None)
        if self.ended_marker and stats.game_time <= self.ended_marker + END_SCREEN_GRACE_S \
                and (not self.session or self.session["state"] not in OPEN_STATES):
            self.status.update(service="ending", message="Game finished. Waiting for the client to close.")
            return DISCONNECTED_INTERVAL
        if self.ignored is not None and stats.game_time >= self.ignored - 5:
            self.ignored = stats.game_time
            return IDLE_INTERVALS[-1]
        try:
            active = self.client.active_player()
            players = self.client.players()
        except LiveUnavailable as error:
            return self._unavailable(str(error))
        except LiveSchemaError:
            return self._reject(stats, "spectator_or_loading", "No local player data (spectating or loading).")
        identity = active.riot_id or active.summoner_name
        if not any(same_name(identity, name) for name in (self.riot_id, self.riot_id.split("#")[0])):
            return self._reject(stats, "identity_mismatch", "The local player is not the configured account.")
        me = next((p for p in players if self._matches(p, active)), None)
        if stats.mode not in SUPPORTED_MODES:
            return self._reject(stats, "unsupported_mode", f"Game mode {stats.mode} is not supported.")
        self._ensure_session(stats, active, me)
        return self._collect(stats, active, me)

    def _matches(self, player, active):
        return any(same_name(name, candidate) for name in player.names()
                   for candidate in (active.riot_id, active.game_name, active.summoner_name) if candidate)

    def _reject(self, stats, reason, message):
        """Record one incomplete marker for this game and stop collecting until it goes away."""
        if self.ignored is None:
            self.store.create_session(state="incomplete", reason=reason, game_mode=stats.mode, map_number=stats.map_number,
                                      last_game_time=stats.game_time, last_seen_ms=now_ms())
        self.ignored = stats.game_time
        self.status.update(service="ignored", message=message)
        return IDLE_INTERVALS[-1]

    def _unavailable(self, reason):
        self.diag["consecutive_failures"] += 1
        self.diag.update(last_error=reason, last_error_ms=now_ms())
        self.ignored = None
        if self.session and self.session["state"] in ("active", "connecting"):
            self._flush(force=True)
            self.diag["interruptions"] += 1
            self.store.update_session(self.session["id"], state="disconnected", reason=reason, last_seen_ms=now_ms(),
                                      last_game_time=self.session.get("last_game_time"), granularity=self.granularity(),
                                      interruptions=(self.session.get("interruptions") or 0) + 1)
            self.session = self.store.session(self.session["id"])
            self.note("disconnected", reason)
        if self.session and self.session["state"] == "disconnected":
            if now_ms() - (self.session["last_seen_ms"] or now_ms()) > DISCONNECT_GIVE_UP_S * 1000:
                self._finish(result=None, end_time=None, reason="connection_lost")
            else:
                self.status.update(service="disconnected", message="Game connection interrupted. Waiting to resume.")
                return DISCONNECTED_INTERVAL
        if self.session and self.session["state"] == "ending":
            self._finish(result=self.session["result"], end_time=self.session["end_game_time"], reason=None)
        self.ended_marker = None
        self.misses += 1
        self.status.update(service="idle", message="Waiting for a game.")
        self._reconcile_due()
        return IDLE_INTERVALS[min(self.misses, len(IDLE_INTERVALS)) - 1]

    # --------------------------------------------------------------------------------------------- sessions
    def _ensure_session(self, stats, active, me):
        champion = me.champion if me else None
        current = self.session
        if current and current["state"] in OPEN_STATES:
            same = (current["champion"] == champion and current["game_mode"] == stats.mode
                    and stats.game_time >= (current["last_game_time"] or 0) - 5)
            if same:
                if current["state"] != "active":
                    self.store.update_session(current["id"], state="active", reason=None)
                    self.session = self.store.session(current["id"])
                    self.note("resumed", f"game time {stats.game_time:.0f}s")
                return
            if stats.game_time < (current["last_game_time"] or 0) - 5:
                self.diag["clock_resets"] += 1
                self.note("clock_reset", f"{current['last_game_time']:.0f}s -> {stats.game_time:.0f}s")
            self._flush(force=True)
            self._finish(result=None, end_time=None, reason="replaced_by_new_game")
        role = (me.position if me and me.position else None) or self.store.settings().get("default_role") or None
        practice = stats.mode == "PRACTICETOOL"
        farming = stats.mode in FARMING_MODES and stats.map_number in MILESTONE_MAPS and role is not None
        targets, source, block_id = self.goals_provider(role) if role and stats.map_number in MILESTONE_MAPS else ({}, None, None)
        records = self.records_provider(role) if farming and not practice else {}
        session = self.store.create_session(
            state="connecting", riot_id=active.riot_id, champion=champion, champion_display=me.champion_display if me else None,
            position=me.position if me else None, role=role, team=me.team if me else None, game_mode=stats.mode,
            map_number=stats.map_number, practice=int(practice),
            start_wall_ms=now_ms() - int(stats.game_time * 1000), last_game_time=stats.game_time, last_seen_ms=now_ms(),
            goals={"targets": targets, "farming": farming, "records": records}, goals_source=source, block_id=block_id,
            simulated=int(self.simulated), cs_precision="unverified")
        self.session = session
        self.cs_readings, self.missing = [], Counter()
        self.note("session_started", f"mode {stats.mode}, map {stats.map_number}, role {role or 'none'}")
        self.last_event_id = None
        self.samples, self.deaths, self.buffer, self.cs_values, self.states = [], [], [], set(), {}
        self.defs = definitions(targets, farming=farming, records=records)
        self.store.init_milestones(session["id"], self.defs)
        self.states = {d.key: "pending" for d in self.defs}
        self.store.update_session(session["id"], state="active")
        self.session = self.store.session(session["id"])

    def _collect(self, stats, active, me):
        session_id = self.session["id"]
        last_id = self.store.last_event_id(session_id) if self.last_event_id is None else self.last_event_id
        try:
            events = [e for e in self.client.events(last_id) if last_id is None or e.event_id > last_id]
        except (LiveUnavailable, LiveSchemaError):
            events = []
        if events:
            self.last_event_id = max([e.event_id for e in events] + ([last_id] if last_id is not None else []))
        relevant = [e for e in events if e.name in GLOBAL_EVENTS or (e.name in PERSONAL_EVENTS and (
            self._is_me(e.data.get("KillerName")) or self._is_me(e.data.get("VictimName"))
            or any(self._is_me(name) for name in e.data.get("Assisters") or ())))]
        fresh = self.store.add_events(session_id, relevant)
        for event in fresh:
            if event.name == "ChampionKill" and self._is_me(event.data.get("VictimName")):
                self.deaths.append({"t": event.time})
        sample = {"t": round(stats.game_time, 2), "wall_ms": now_ms(), "cs": me.creep_score if me else None,
                  "kills": me.kills if me else None, "deaths": me.deaths if me else None,
                  "assists": me.assists if me else None, "gold": active.current_gold,
                  "level": active.level if active.level is not None else (me.level if me else None),
                  "is_dead": me.is_dead if me else None, "respawn": me.respawn_timer if me else None,
                  "items": [list(item) for item in me.items] if me else None}
        for field, value in (("creepScore", sample["cs"]), ("kills", sample["kills"]), ("deaths", sample["deaths"]),
                             ("assists", sample["assists"]), ("currentGold", sample["gold"]), ("level", sample["level"]),
                             ("isDead", sample["is_dead"]), ("localPlayerRow", me), ("position", me.position if me else None)):
            if value is None:
                self.missing[field] += 1
        if not self.samples or sample["t"] > self.samples[-1]["t"]:
            self.samples.append(sample)
            self.buffer.append(sample)
            self.tick_walls.append((sample["wall_ms"], sample["t"]))
            if sample["cs"] is not None:
                self.cs_readings.append(sample["cs"])
            if sample["cs"]:
                self.cs_values.add(sample["cs"])
        granularity = self.granularity()
        changes = evaluate(self.defs, self.states, self.samples, self.deaths, now=stats.game_time, granularity=granularity)
        self._apply(changes, at=stats.game_time)
        if self._flush():
            self.store.update_session(session_id, last_game_time=stats.game_time, last_seen_ms=now_ms(), granularity=granularity,
                                      cs_precision=self.precision()["status"])
        self.session.update(last_game_time=stats.game_time, last_seen_ms=now_ms(), granularity=granularity)
        end = next((e for e in fresh if e.name == "GameEnd"), None)
        if end is not None:
            self._end(end)
            return DISCONNECTED_INTERVAL
        self.status.update(service="active", message=f"Recording {self.session['champion'] or 'game'}.")
        return ACTIVE_INTERVAL

    def precision(self):
        return cs_precision(self.cs_readings)

    def granularity(self):
        """Band used for CS decisions: exact only once single-CS reporting is observed in this session, otherwise a
        conservative 10-CS band. Precision itself stays explicitly unverified (see ``cs_precision``)."""
        return self.precision()["band"]

    def _apply(self, changes, *, at):
        if changes:
            self.store.decide(self.session["id"], changes, at=at)
            for key, (state, _, _) in changes.items():
                self.states[key] = state

    def _flush(self, force=False):
        if self.session and self.buffer and (force or self.clock() - self.last_flush >= FLUSH_EVERY_S):
            self.store.add_samples(self.session["id"], self.buffer)
            self.buffer = []
            self.last_flush = self.clock()
            return True
        return False

    def _end(self, event):
        result = event.data.get("Result") if event.data.get("Result") in ("Win", "Lose") else None
        end_time = event.time
        self._flush(force=True)
        last = self.samples[-1] if self.samples else {}
        final = {key: last.get(key) for key in ("cs", "kills", "deaths", "assists", "gold", "level")}
        self.store.update_session(self.session["id"], state="ending", result=result, end_game_time=end_time, final=final,
                                  last_game_time=self.session.get("last_game_time"), granularity=self.granularity(),
                                  cs_precision=self.precision()["status"])
        self.note("game_end", f"result {result or 'unknown'} at {end_time:.0f}s")
        self.session = self.store.session(self.session["id"])
        changes = evaluate(self.defs, self.states, self.samples, self.deaths, now=end_time, ended=True, end_time=end_time,
                           result=result, granularity=self.granularity(), final_stats=final)
        self._apply(changes, at=end_time)
        self.ended_marker = end_time
        self._finish(result=result, end_time=end_time, reason="remake" if end_time < REMAKE_BEFORE_S else None)
        self.status.update(service="ending", message="Game finished. Results saved.")

    def _finish(self, *, result, end_time, reason):
        if not self.session:
            return
        self._flush(force=True)
        practice = bool(self.session["practice"])
        state = "incomplete" if practice else "awaiting_result"
        self.store.update_session(self.session["id"], state=state, cs_precision=self.precision()["status"],
                                  reason="practice_tool" if practice else reason, next_attempt_ms=now_ms() + 120_000)
        self.note("session_finished", f"{state} ({'practice_tool' if practice else reason or 'ok'})")
        self.session = None
        self.samples, self.deaths, self.buffer, self.defs, self.states = [], [], [], [], {}

    # --------------------------------------------------------------------------------------- reconciliation
    def _reconcile_due(self):
        if self.reconciler is None:
            return
        for session in self.store.sessions(("awaiting_result",), limit=5):
            if (session["next_attempt_ms"] or 0) > now_ms():
                continue
            self.reconcile(session["id"])

    def reconcile(self, session_id):
        session = self.store.session(session_id)
        if session is None or session["state"] != "awaiting_result":
            return session
        outcome = self.reconciler(session)
        attempts = session["attempts"] + 1
        self.note("reconcile", f"{outcome['status']} {outcome.get('reason') or ''}".strip())
        if outcome["status"] == "matched":
            self.store.update_session(session_id, state="reconciled", reason=None, match_id=outcome["match_id"],
                                      attempts=attempts, reconciliation=outcome.get("report"))
        elif outcome["status"] == "failed" or now_ms() - session["created_ms"] > RECONCILE_GIVE_UP_S * 1000:
            self.store.update_session(session_id, state="incomplete", reason=outcome.get("reason") or "no_official_match",
                                      attempts=attempts)
        else:
            delay = outcome.get("retry_s") or RECONCILE_BACKOFF_S[min(attempts, len(RECONCILE_BACKOFF_S)) - 1]
            self.store.update_session(session_id, reason=outcome.get("reason"), attempts=attempts,
                                      next_attempt_ms=now_ms() + int(delay * 1000))
        return self.store.session(session_id)

    # ------------------------------------------------------------------------------------------ overlay view
    def snapshot(self):
        """Compact state for the overlay and status bar. Contains only the local player's own data."""
        session = self.session if self.session and self.session["state"] in OPEN_STATES else None
        result = {"status": dict(self.status), "session": None}
        if session is None:
            return result
        last = self.samples[-1] if self.samples else {}
        t = last.get("t") or 0
        granularity = self.granularity()
        cs = last.get("cs")
        result["session"] = {
            "id": session["id"], "state": session["state"], "champion": session["champion"],
            "champion_display": session["champion_display"], "role": session["role"], "mode": session["game_mode"],
            "practice": bool(session["practice"]), "game_time": t, "cs": cs, "cs_granularity": granularity,
            "cs_precision": self.precision()["status"],
            "cs_per_min": round(cs / (t / 60), 2) if cs is not None and t >= 60 else None,
            "kills": last.get("kills"), "deaths": last.get("deaths"), "assists": last.get("assists"),
            "gold": last.get("gold"), "level": last.get("level"), "is_dead": last.get("is_dead"),
            "items": [item[1] for item in last.get("items") or []],
            "death_times": [d["t"] for d in self.deaths][-10:],
            "milestones": [{"key": d.key, "label": d.label, "kind": d.kind, "target": d.target, "at": d.at,
                            "state": self.states.get(d.key, "pending")} for d in self.defs],
        }
        return result

    # ------------------------------------------------------------------------------------------ diagnostics
    def diagnostics(self):
        """Operational view for the Live Diagnostics panel. Contains the configured account but no other player."""
        open_session = self.session if self.session and self.session["state"] in OPEN_STATES else None
        latest = open_session or next(iter(self.store.sessions(limit=1)), None)
        last = self.samples[-1] if open_session and self.samples else None
        walls = list(self.tick_walls)
        wall_gaps = sorted((b[0] - a[0]) / 1000 for a, b in zip(walls, walls[1:]))
        game_gaps = sorted(b[1] - a[1] for a, b in zip(walls, walls[1:]))
        median = lambda values: round(values[len(values) // 2], 2) if values else None
        real = [row for row in self.store.sessions(limit=200) if not row.get("simulated") and row.get("cs_precision")
                and row["cs_precision"] != "unverified"]
        statuses = Counter(row["cs_precision"] for row in real)
        if len(real) >= 3 and set(statuses) == {"unit_observed"}:
            overall = "consistent_with_single_cs"
        elif len(real) >= 3 and set(statuses) == {"coarse_observed"}:
            overall = "consistent_with_steps_of_10"
        else:
            overall = "unverified"
        finished = next((row for row in self.store.sessions(limit=20) if row["state"] not in OPEN_STATES and row.get("champion")), None)
        return {
            "api": {"status": self.status["service"], "message": self.status["message"], "latency_ms": self.status["latency_ms"],
                    "requests": getattr(self.client, "requests", None), "source": "simulator" if self.simulated else "live client",
                    **self.diag},
            "account": {"configured": self.riot_id, "matched": bool(open_session)},
            "session": None if latest is None else {
                "id": latest["id"], "state": latest["state"], "reason": latest["reason"], "champion": latest["champion"],
                "game_mode": latest["game_mode"], "map_number": latest["map_number"], "role": latest["role"],
                "practice": bool(latest["practice"]), "simulated": bool(latest.get("simulated")),
                "game_time": last["t"] if last else latest.get("last_game_time"),
                "interruptions": latest.get("interruptions") or 0, "open": open_session is not None},
            "observation": None if last is None else {
                "game_time": last["t"], "cs_raw": last.get("cs"), "kills": last.get("kills"), "deaths": last.get("deaths"),
                "assists": last.get("assists"), "level": last.get("level"), "is_dead": last.get("is_dead")},
            "precision": {"session": self.precision() if open_session else
                          {"status": (latest or {}).get("cs_precision") or "unverified", "band": (latest or {}).get("granularity")},
                          "overall": overall, "real_sessions_with_evidence": dict(statuses),
                          "recent_readings": self.cs_readings[-12:] if open_session else []},
            "sampling": {"median_wall_interval_s": median(wall_gaps), "median_game_interval_s": median(game_gaps),
                         "max_game_interval_s": round(game_gaps[-1], 2) if game_gaps else None,
                         "samples_this_session": len(self.samples) if open_session else None},
            "missing_fields": dict(self.missing) if open_session else {},
            "milestones": [{"key": d.key, "label": d.label, "state": self.states.get(d.key, "pending")} for d in self.defs]
            if open_session else ([{"key": m["key"], "label": m["label"], "state": m["state"]}
                                   for m in self.store.milestones(latest["id"])] if latest else []),
            "reconciliation": None if finished is None else {
                "session_id": finished["id"], "state": finished["state"], "reason": finished["reason"],
                "attempts": finished["attempts"], "next_attempt_ms": finished["next_attempt_ms"], "linked": bool(finished["match_id"])},
            "log": list(self.log)[-40:],
        }
