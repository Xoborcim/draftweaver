import argparse
from contextlib import asynccontextmanager, closing, contextmanager
import hmac
import os
from pathlib import Path
import socket
import sqlite3
from threading import Event, Lock, Thread

from collections import OrderedDict
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
import uvicorn

from riftlab.analytics import Filters, analytics, match_history, match_roster
from riftlab.archive import Archive
from riftlab.coaching import add_note, connect_training, save_goals, start_block, status as training_status
from riftlab.config import Settings, load_settings
from riftlab.db import connect, migrate, sync_lock
from riftlab.duo import DuoFilters, analyze
from riftlab.duo_export import export_duo
from riftlab.duo_store import discover_teammates
from riftlab.exports import write_exports
from riftlab.riot import InvalidCredentials, RiotClient, RiotError
from riftlab.sync import Collector
from riftlab.team import (explore, group_analysis, member_archive, members, pair_profile, profile,
                          refresh_ranks, register, set_roles, write_team_export)
from riftlab.win_credentials import read_key
from riftlab.assets import DataDragon
from riftlab.derived import DerivedCache
from riftlab.match_detail import PLATFORMS, match_detail, player_key
from riftlab import profiles, workspace
from riftlab.live_manager import LiveManager
from riftlab.champ_select import LcuReader
from riftlab.live_report import build_report


class Cancelled(RuntimeError):
    pass


class SyncJob:
    def __init__(self, settings, on_complete=None):
        self.settings = settings
        self.lock = Lock()
        self.cancelled = Event()
        self.on_complete = on_complete
        self.generation = 0
        self.state = {"state": "idle", "message": "No sync is running.", "generation": 0}

    def _state(self, state, message):
        with self.lock:
            if state in ("completed", "paused"):
                self.generation += 1  # The renderer refreshes archive views when the generation changes.
            self.state = {"state": state, "message": message, "generation": self.generation}
        if state in ("completed", "paused") and self.on_complete is not None:
            Thread(target=self.on_complete, daemon=True).start()

    def start(self, mode, member_id, retry):
        with self.lock:
            if self.state["state"] in ("running", "cancelling"):
                raise ValueError("A sync is already running.")
            self.cancelled.clear()
            self.state = {"state": "running", "message": "Preparing archive.", "generation": self.generation}
        Thread(target=self._worker, args=(mode, member_id, retry), daemon=True).start()
        return self.state

    def cancel(self):
        with self.lock:
            if self.state["state"] == "running":
                self.cancelled.set()
                self.state = {"state": "cancelling", "message": "Finishing the current request.",
                              "generation": self.generation}
            return self.state

    def _check(self):
        if self.cancelled.is_set():
            raise Cancelled

    def _sleep(self, seconds):
        if self.cancelled.wait(seconds):
            raise Cancelled

    def _progress(self, message):
        self._check()
        self._state("running", message)

    def _worker(self, mode, member_id, retry):
        try:
            secret = read_key()
            path = self.settings.database
            with sync_lock(path):
                migrate(path)
                with closing(connect(path)) as db:
                    archive = Archive(db, self.settings)
                    if member_id != "self":
                        member = members(archive, private=True).get(member_id)
                        if member is None:
                            raise ValueError("Unknown tracked friend.")
                        archive = member_archive(archive, member)
                    with RiotClient(db, archive.settings.region, secret, sleep=self._sleep) as riot:
                        collector = Collector(archive, riot, check_cancel=self._check)
                        puuid = collector.puuid()
                        if mode == "recent":
                            self._progress("Downloading recent Solo/Duo and Flex matches.")
                            collector.recent(puuid, retry_gaps=retry, progress=self._progress)
                        else:
                            self._progress("Downloading history. Completed writes are saved as they arrive.")
                            collector.backfill(puuid, retry_gaps=retry, progress=self._progress)
                self._state("completed", "Synchronization finished.")
        except Cancelled:
            self._state("paused", "Synchronization paused. Completed writes are saved.")
        except InvalidCredentials:
            self._state("credentials", "The Riot API key expired or was rejected. Save a new key, then retry.")
        except (RiotError, ValueError) as exc:
            self._state("error", str(exc))
        except (sqlite3.Error, OSError):
            self._state("error", "Archive or credential storage is unavailable.")
        except RuntimeError as exc:
            self._state("error", str(exc))
        except Exception:
            self._state("error", "Synchronization failed. Completed writes are saved.")


class SyncRequest(BaseModel):
    mode: str = "recent"
    member_id: str = "self"
    retry: bool = False


class GoalRequest(BaseModel):
    role: str
    targets: dict[str, int | float]


class BlockRequest(BaseModel):
    name: str
    role: str
    games: int
    queue: int = 420


class NoteRequest(BaseModel):
    block_id: int
    text: str
    match_id: str | None = None
    kind: str = "replay"


class FriendRequest(BaseModel):
    riot_id: str
    platform: str = "NA1"
    region: str = "americas"


class TeamRequest(BaseModel):
    members: list[str] = Field(min_length=5, max_length=9)
    queue: int = 440
    days: int | None = Field(default=None, ge=1)
    weights: dict[str, float] | None = None


class RolesRequest(BaseModel):
    locks: list[str] = []
    excluded: list[str] = []
    preferred: list[str] = []


class ExportRequest(BaseModel):
    directory: Path
    anonymize: bool = False
    timeline_csv: bool = False
    queue: int = 420
    recent: bool = True
    min_games: int = Field(default=5, ge=1, le=100)
    days: int | None = Field(default=None, ge=1)


class BookmarkRequest(BaseModel):
    match_id: str
    on: bool = True
    label: str | None = None


class FavoriteRequest(BaseModel):
    kind: str
    key: str
    on: bool = True
    label: str | None = None


class MatchNoteRequest(BaseModel):
    match_id: str | None = None
    note_id: int | None = None
    body: str = ""
    timestamp_ms: int | None = None
    delete: bool = False


class LiveNoteRequest(BaseModel):
    body: str
    t: float | None = None


class PreferenceRequest(BaseModel):
    key: str
    value: object = None


def create_desktop_app(settings, token, training_path, *, assets=None, state_dir=None, warm=False, live_client_factory=None,
                       champ_select=None,
                       live_read_key=read_key):
    if not token or len(token) < 32:
        raise ValueError("Desktop backend requires a session secret.")
    @asynccontextmanager
    async def lifespan(_app):
        yield
        close_state()

    app = FastAPI(title="RiftLab desktop", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    state_dir = Path(state_dir or Path(training_path).parent)
    ddragon = assets or DataDragon(state_dir / "ddragon")
    cache = DerivedCache(state_dir / "derived-cache.sqlite3")
    work = workspace.connect_workspace(state_dir / "workspace.sqlite3")
    work_lock = Lock()
    analytics_cache: OrderedDict = OrderedDict()

    def refresh_cache():
        if not settings.database.is_file():
            return
        try:
            with closing(connect(settings.database, read_only=True)) as db:
                cache.refresh(Archive(db, settings))
        except (sqlite3.Error, OSError, ValueError):
            pass

    job = SyncJob(settings, on_complete=refresh_cache)

    def live_records(role):
        """Role-specific personal bests from the summary cache, used for live record milestones."""
        if not settings.database.is_file():
            return {}
        try:
            with closing(connect(settings.database, read_only=True)) as db:
                with cache.lock:
                    owner = cache.refresh(Archive(db, settings))
                    rows = cache.summaries(owner) if owner else []
        except (sqlite3.Error, OSError, ValueError):
            return {}
        eligible = [row for row in rows if row.get("eligible") and row.get("role") == role and row.get("map_id") == 11]
        best = lambda key, rule=lambda row: True: max((row[key] for row in eligible if row.get(key) is not None and rule(row)),
                                                      default=None)
        return {"record_cs_per_minute": best("cs_min", lambda row: (row.get("duration_s") or 0) >= 900),
                "record_kills": best("kills")} if len(eligible) >= 10 else {}

    live = LiveManager(settings, state_dir, records_provider=live_records, read_key=live_read_key,
                       on_linked=lambda session, row: Thread(target=refresh_cache, daemon=True).start(),
                       **({"client_factory": live_client_factory} if live_client_factory else {}))
    app.state.live = live

    def close_state():
        live.close()
        with cache.lock:
            cache.close()
        with work_lock:
            work.close()
        if assets is None:
            ddragon.close()

    if warm:
        Thread(target=refresh_cache, daemon=True).start()

    @app.middleware("http")
    async def authorize(request: Request, call_next):
        supplied = request.headers.get("x-riftlab-session", "")
        if not hmac.compare_digest(supplied.encode("utf-8"), token.encode("utf-8")):
            return JSONResponse({"detail": "Unauthorized desktop request."}, status_code=401)
        return await call_next(request)

    @app.exception_handler(ValueError)
    async def bad_input(_request, exception):
        return JSONResponse({"detail": str(exception)}, status_code=400)

    @app.exception_handler(sqlite3.Error)
    async def database_error(_request, _exception):
        return JSONResponse({"detail": "Archive unavailable or needs an additive migration."}, status_code=409)

    @app.exception_handler(RiotError)
    async def riot_error(_request, exception):
        return JSONResponse({"detail": str(exception)}, status_code=422)

    @app.exception_handler(RuntimeError)
    async def runtime_error(_request, exception):
        return JSONResponse({"detail": str(exception)}, status_code=409)

    @contextmanager
    def read_archive():
        if not settings.database.is_file():
            raise HTTPException(404, "No archive found. Open your existing database in Settings or start a sync.")
        with closing(connect(settings.database, read_only=True)) as db:
            yield Archive(db, settings)

    def filters(queue: int | None = None, role: str | None = None, champion: str | None = None,
                patch: str | None = None, since_ms: int | None = None, until_ms: int | None = None):
        return Filters(queue, role, champion, patch, since_ms, until_ms)

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/settings")
    def get_settings():
        return {"riot_id": settings.riot_id, "database": str(settings.database), "found": settings.database.is_file(),
                "roles": [settings.primary_role, settings.secondary_role], "champions": settings.champion_focus}

    @app.get("/coverage")
    def coverage():
        if not settings.database.is_file():
            return {"resolved": False, "discovered": 0}
        with read_archive() as archive:
            return archive.coverage()

    def archive_fingerprint(archive):
        return tuple(archive.db.execute("SELECT count(*), max(checked_at), "
                                        "sum(status='stored') FROM resources").fetchone())

    def cached_analytics(archive, scope):
        key = (scope, archive_fingerprint(archive))
        if key in analytics_cache:
            analytics_cache.move_to_end(key)
            return analytics_cache[key]
        result = analytics(archive, scope)
        analytics_cache[key] = result
        while len(analytics_cache) > 48:
            analytics_cache.popitem(last=False)
        return result

    @app.get("/analytics")
    def get_analytics(scope: Filters = Depends(filters)):
        with read_archive() as archive:
            return cached_analytics(archive, scope)

    # Derived summaries, match browser and match detail ---------------------------------------------------------
    def owner_summaries(archive):
        with cache.lock:
            owner = cache.refresh(archive)
            if owner is None:
                raise HTTPException(404, "Resolve your account with a sync before browsing matches.")
            return owner, cache.summaries(owner)

    def tracked_map(archive):
        with cache.lock:
            return cache.tracked_keys(archive)

    def workspace_sets():
        with work_lock:
            return ({row["match_id"] for row in workspace.bookmarks(work)},
                    {row["key"] for row in workspace.favorites(work) if row["kind"] == "player"})

    def training_for(archive):
        try:
            return training_status(training_path, archive)
        except (sqlite3.Error, OSError):
            return {}

    @app.get("/derived/status")
    def derived_status():
        return cache.state

    @app.get("/matches")
    def matches(queue: int | None = None, role: str | None = None, champion: str | None = None,
                patch: str | None = None, result: str | None = None, since_ms: int | None = None,
                until_ms: int | None = None, teammate: str | None = None, teammate_champion: str | None = None,
                opponent_champion: str | None = None, block_id: int | None = None, bookmarked: bool = False,
                q: str | None = None, offset: int = 0, limit: int = 50):
        if offset < 0 or not 1 <= limit <= 200 or (result and result not in ("win", "loss", "remake")):
            raise ValueError("Invalid page or result filter.")
        query = profiles.MatchQuery(queue, role, champion, patch, result, since_ms, until_ms, teammate,
                                    teammate_champion, opponent_champion, block_id, bookmarked, (q or "").strip() or None)
        with read_archive() as archive:
            owner, rows = owner_summaries(archive)
            with cache.lock:
                appearances = cache.appearances(owner)
            tracked = tracked_map(archive)
            training = training_for(archive)
        marks, favorites = workspace_sets()
        return profiles.browse(rows, query, offset=offset, limit=limit, training=training, appearances=appearances,
                               tracked=tracked, bookmarks=marks, favorites=favorites)

    @app.get("/matches/{match_id}")
    def match_view(match_id: str):
        with read_archive() as archive:
            tracked = tracked_map(archive)
            view = match_detail(archive, match_id, salt=cache.salt, tracked=tracked)
            if view is None:
                raise HTTPException(404, "Match is unavailable in this archive.")
            owner, rows = owner_summaries(archive)
            summary = next((row for row in rows if row["match_id"] == match_id), None)
            training = training_for(archive)
        with work_lock:
            notes = workspace.notes(work, match_id)
            bookmarked = any(row["match_id"] == match_id for row in workspace.bookmarks(work))
            favorites = {row["key"] for row in workspace.favorites(work) if row["kind"] == "player"}
        with cache.lock:
            appearances = cache.appearances(owner)
        for player in view["participants"]:
            key = player["player_key"]
            player["favorite"] = key in favorites
            player["games_together"] = appearances.get(key, 0) if key else 0
        view["summary"] = summary
        view["bookmarked"] = bookmarked
        view["coaching"] = profiles.coaching(summary, rows, view, training=training, notes=notes) if summary else None
        index = next((i for i, row in enumerate(rows) if row["match_id"] == match_id), None)
        view["neighbors"] = {"newer": rows[index - 1]["match_id"] if index else None,
                             "older": rows[index + 1]["match_id"] if index is not None and index + 1 < len(rows) else None}
        return view

    contribution_validation: dict = {}

    @app.get("/roles")
    def roles_view():
        from riftlab import role_profiles
        with read_archive() as archive:
            _, rows = owner_summaries(archive)
        return role_profiles.profiles(rows, cache=contribution_validation)


    @app.get("/matches/{match_id}/contribution")
    def contribution_route(match_id: str):
        from riftlab import contribution
        with read_archive() as archive:
            _, rows = owner_summaries(archive)
        return contribution.contribution_view(match_id, rows, validation_cache=contribution_validation)

    @app.get("/champions/{champion}")
    def champion_view(champion: str, role: str | None = None, queue: int | None = None, patch: str | None = None,
                      since_ms: int | None = None, until_ms: int | None = None):
        if not champion.replace("'", "").replace(" ", "").isalnum() or len(champion) > 40:
            raise ValueError("Unknown champion.")
        with read_archive() as archive:
            owner, rows = owner_summaries(archive)
            with cache.lock:
                appearances = cache.appearances(owner)
            mine = [row for row in rows if (row.get("champion_name") or "").casefold() == champion.casefold()
                    and row.get("eligible") and (queue is None or row["queue_id"] == queue)]
            roles = {row.get("role") for row in mine}
            selected = role or (max(roles, key=lambda r: sum(row.get("role") == r for row in mine)) if roles else None)
            result = profiles.champion_profile(rows, champion, role=selected, queue=queue, patch=patch,
                                               since_ms=since_ms, until_ms=until_ms, appearances=appearances)
            if result["games"]:
                result["analytics"] = cached_analytics(archive, Filters(queue, selected, champion, patch, since_ms, until_ms))
        with work_lock:
            result["favorite"] = any(row["kind"] == "champion" and row["key"].casefold() == champion.casefold()
                                     for row in workspace.favorites(work))
        return result

    @app.get("/players")
    def players_index(limit: int = 60):
        with read_archive() as archive:
            owner, _ = owner_summaries(archive)
            tracked = tracked_map(archive)
            with cache.lock:
                rows = [dict(row) for row in cache.db.execute(
                    "SELECT player_key, max(riot_id) AS riot_id, count(*) AS games, sum(same_team) AS with_games, "
                    "sum(same_team AND won) AS with_wins, max(started_ms) AS last_ms FROM player_rows WHERE owner=? "
                    "GROUP BY player_key HAVING count(*) >= 2 OR player_key IN (%s) ORDER BY with_games DESC, games DESC LIMIT ?"
                    % ",".join("?" * len(tracked)), (owner, *tracked, min(max(limit, 1), 300)))]
        _, favorites = workspace_sets()
        for row in rows:
            row["tracked"] = row["player_key"] in tracked
            row["favorite"] = row["player_key"] in favorites
        return rows

    @app.get("/players/{key}")
    def player_view(key: str):
        if not key.startswith("pl-") or len(key) != 27:
            raise ValueError("Unknown player.")
        with read_archive() as archive:
            owner, rows = owner_summaries(archive)
            with cache.lock:
                player_rows = cache.player_rows(owner, key)
                puuid = cache.puuid(key)
            tracked = tracked_map(archive)
            member_id = tracked.get(key)
            member_games, ranks = None, None
            if member_id:
                member = members(archive, private=True).get(member_id)
                member_games = profiles.member_history(archive, member["puuid"], member["region"]) if member else []
                ranks = member["official_ranks"] if member else []
            partner = None
            if puuid and archive.db.execute("SELECT 1 FROM sqlite_master WHERE name='teammate_accounts'").fetchone():
                found = archive.db.execute("SELECT partner_id FROM teammate_accounts WHERE teammate_puuid=?", (puuid,)).fetchone()
                partner = found[0] if found else None
        if not player_rows and not member_id:
            raise HTTPException(404, "This player does not appear in your archive.")
        _, favorites = workspace_sets()
        result = profiles.player_profile(rows, player_rows, key, tracked_member=member_id, member_games=member_games,
                                         ranks=ranks, favorite=key in favorites)
        result["partner_id"] = partner
        return result

    @app.post("/players/{key}/track")
    def player_track(key: str):
        """Explicitly register an archived teammate as a tracked friend. This is the only Riot request here."""
        if not settings.database.is_file():
            raise HTTPException(404, "Sync the owner account before tracking friends.")
        with read_archive() as archive:
            owner, rows = owner_summaries(archive)
            with cache.lock:
                player_rows = cache.player_rows(owner, key)
        riot_id = next((row["riot_id"] for row in player_rows if row["riot_id"]), None)
        if riot_id is None:
            raise ValueError("This player has no visible Riot ID in your archive.")
        summary = next((row for row in rows if row["match_id"] == player_rows[0]["match_id"]), {})
        platform = (summary.get("platform") or settings.platform).upper()
        region = PLATFORMS.get(platform)
        if region is None:
            raise ValueError("Unknown platform for this player.")
        return team_register(FriendRequest(riot_id=riot_id, platform=platform, region=region))

    @app.get("/search")
    def global_search(q: str = ""):
        text = q.strip()[:60]
        if not text:
            return {"champions": [], "players": [], "matches": []}
        names = []
        try:
            names = [entry["id"] for entry in ddragon.metadata(None)["champions"].values()]
        except (OSError, ValueError):
            names = []
        with read_archive() as archive:
            owner, rows = owner_summaries(archive)
            with cache.lock:
                players = cache.search_players(owner, text)
        return profiles.search(rows, players, text, names)

    @app.get("/activity")
    def activity_view():
        with read_archive() as archive:
            _, rows = owner_summaries(archive)
        return {"games": profiles.activity(rows)}

    @app.get("/records")
    def records_view(role: str | None = None, queue: int | None = None):
        with read_archive() as archive:
            _, rows = owner_summaries(archive)
        return profiles.records(rows, role=role, queue=queue)

    @app.get("/insights")
    def insights_view(role: str | None = None, queue: int | None = None):
        from riftlab import insights
        with read_archive() as archive:
            _, rows = owner_summaries(archive)
        return insights.insights(rows, role=role, queue=queue)

    @app.get("/sessions")
    def sessions_view(ranked: bool = True):
        with read_archive() as archive:
            _, rows = owner_summaries(archive)
        return {"sessions": profiles.sessions(rows, ranked_only=ranked), "form": profiles.form(
            [row for row in rows if not ranked or row["queue_id"] in profiles.RANKED], 20)}

    # Workspace ---------------------------------------------------------------------------------------------------
    @app.get("/workspace")
    def workspace_state():
        with work_lock:
            return {"bookmarks": workspace.bookmarks(work), "favorites": workspace.favorites(work),
                    "preferences": workspace.preferences(work), "notes": workspace.notes(work)}

    @app.post("/workspace/bookmarks")
    def workspace_bookmark(body: BookmarkRequest):
        with work_lock:
            return workspace.set_bookmark(work, body.match_id, body.on, body.label)

    @app.post("/workspace/favorites")
    def workspace_favorite(body: FavoriteRequest):
        with work_lock:
            return workspace.set_favorite(work, body.kind, body.key, body.on, body.label)

    @app.post("/workspace/notes")
    def workspace_note(body: MatchNoteRequest):
        with work_lock:
            if body.note_id is not None and body.delete:
                return workspace.delete_note(work, body.note_id)
            if body.note_id is not None:
                return workspace.update_note(work, body.note_id, body.body, body.timestamp_ms)
            return workspace.add_note(work, body.match_id, body.body, body.timestamp_ms)

    @app.post("/workspace/preferences")
    def workspace_preference(body: PreferenceRequest):
        with work_lock:
            return workspace.set_preference(work, body.key, body.value)

    # Live client, overlay and post-game reports -------------------------------------------------------------
    @app.get("/live/state")
    def live_state():
        return live.state()

    lcu = champ_select or LcuReader()

    @app.get("/live/champ-select")
    def live_champ_select():
        # Local only: reads this PC's League client; nothing here is sent to the group server.
        return lcu.read()

    @app.get("/live/overlay")
    def live_overlay():
        return live.overlay()

    @app.post("/live/settings")
    def live_settings(body: dict):
        return live.update_settings(body)

    @app.get("/live/diagnostics")
    def live_diagnostics():
        return live.diagnostics()

    @app.post("/live/diagnostics/export")
    def live_diagnostics_export(body: ExportRequest):
        return live.export_diagnostics(body.directory)

    @app.get("/live/sessions")
    def live_sessions():
        # riot_id is the identity the League client reported for that game (local data; the main process uses it to
        # find which of the user's own verified accounts played, never the account selected in the UI).
        return [{key: row.get(key) for key in ("id", "state", "reason", "champion", "champion_display", "role",
                                               "game_mode", "practice", "simulated", "result", "start_wall_ms",
                                               "end_game_time", "match_id", "created_ms", "riot_id")}
                for row in live.store.sessions(limit=100)]

    @app.get("/live/sessions/{session_id}")
    def live_session(session_id: str):
        summaries, training = None, None
        if settings.database.is_file():
            with read_archive() as archive:
                try:
                    _, summaries = owner_summaries(archive)
                except HTTPException:
                    summaries = None
                training = training_for(archive)
        report = build_report(live.store, session_id, summaries=summaries, training=training)
        if report is None:
            raise HTTPException(404, "Unknown live session.")
        return report

    @app.post("/live/sessions/{session_id}/reconcile")
    def live_reconcile(session_id: str):
        session = live.reconcile_now(session_id)
        return {"state": session["state"], "reason": session["reason"], "match_id": session["match_id"]}

    @app.post("/live/sessions/{session_id}/notes")
    def live_note(session_id: str, body: LiveNoteRequest):
        if live.store.session(session_id) is None:
            raise HTTPException(404, "Unknown live session.")
        return live.store.add_note(session_id, body.body, body.t)

    # Data Dragon assets ------------------------------------------------------------------------------------------
    @app.get("/assets/meta")
    def asset_meta(version: str | None = None):
        return ddragon.metadata(version)

    @app.get("/assets/abilities")
    def asset_abilities(champion: str, version: str | None = None):
        return ddragon.abilities(version, champion)

    @app.get("/assets/queues")
    def asset_queues():
        return {"queues": ddragon.queues(), "maps": ddragon.maps()}

    @app.get("/assets/status")
    def asset_status():
        return ddragon.status()

    @app.get("/assets/img/{kind}/{version}/{key}")
    def asset_image(kind: str, version: str, key: str):
        path = ddragon.image(kind, None if version == "latest" else version, key)
        if path is None:
            raise HTTPException(404, "Asset unavailable.")
        return FileResponse(path, media_type="image/jpeg" if path.suffix == ".jpg" else "image/png",
                            headers={"cache-control": "private, max-age=604800, immutable"})

    @app.get("/history")
    def history(scope: Filters = Depends(filters)):
        with read_archive() as archive:
            return match_history(archive, scope)

    @app.get("/history/{match_id}")
    def roster(match_id: str):
        with read_archive() as archive:
            rows = match_roster(archive, match_id)
        if rows is None:
            raise HTTPException(404, "Match is unavailable.")
        return rows

    @app.get("/duo")
    def duo(queue: int = 420, recent: bool = True, min_games: int = 5):
        if queue not in (420, 440) or not 1 <= min_games <= 100:
            raise ValueError("Select a ranked queue and a minimum between 1 and 100.")
        with read_archive() as archive:
            result = analyze(archive, DuoFilters(queue=str(queue), days=90 if recent else None, min_games=min_games))
            identities = {row[0]: row[1] for row in archive.db.execute(
                "SELECT partner_id, teammate_puuid FROM teammate_accounts")}
        for partner in result.get("partners") or ():
            partner["player_key"] = player_key(cache.salt, identities.get(partner.get("partner_id")))
        return result

    @app.post("/duo/discover")
    def duo_discover():
        if not settings.database.is_file():
            raise HTTPException(404, "Sync the owner account before indexing teammates.")
        with sync_lock(settings.database):
            migrate(settings.database)
            with closing(connect(settings.database)) as db:
                return discover_teammates(Archive(db, settings))

    @app.post("/duo/export")
    def duo_export(body: ExportRequest):
        if not body.directory.is_absolute() or body.queue not in (420,440):
            raise ValueError("Choose a local destination and a ranked queue.")
        with read_archive() as archive:
            result = analyze(archive, DuoFilters(queue=str(body.queue), days=90 if body.recent else None,
                                                 min_games=body.min_games))
            return export_duo(result, body.directory, anonymize=body.anonymize)

    @app.post("/exports")
    def archive_export(body: ExportRequest):
        if not body.directory.is_absolute():
            raise ValueError("Choose a local export folder.")
        with read_archive() as archive:
            return write_exports(archive, body.directory, timeline_csv=body.timeline_csv, anonymize=body.anonymize)

    @app.get("/sync")
    def sync_status():
        return job.state

    @app.post("/sync")
    def sync_start(body: SyncRequest):
        if body.mode not in ("recent", "history"):
            raise ValueError("Invalid synchronization mode.")
        return job.start(body.mode, body.member_id, body.retry)

    @app.post("/sync/cancel")
    def sync_cancel():
        return job.cancel()

    @app.get("/training")
    def training():
        if not settings.database.is_file():
            return training_status(training_path)
        with read_archive() as archive:
            return training_status(training_path, archive)

    @app.post("/training/goals")
    def training_goals(body: GoalRequest):
        with closing(connect_training(training_path)) as db:
            return {"version": save_goals(db, body.role, body.targets)}

    @app.post("/training/block")
    def training_block(body: BlockRequest):
        with closing(connect_training(training_path)) as db:
            return {"block_id": start_block(db, body.role, body.name, body.games, body.queue)}

    @app.post("/training/note")
    def training_note(body: NoteRequest):
        with closing(connect_training(training_path)) as db:
            add_note(db, body.block_id, body.text, match_id=body.match_id, kind=body.kind)
        return {"saved": True}

    @app.get("/team")
    def team():
        with read_archive() as archive:
            if not archive.db.execute("SELECT 1 FROM sqlite_master WHERE name='team_members'").fetchone():
                account = archive.account()
                return [{"member_id": "self", "riot_id": account["riot_id"], "official_ranks": []}] if account else []
            people = members(archive, private=True)
        result = []
        for person in people.values():
            puuid = person.pop("puuid", None)
            result.append({**person, "player_key": None if person["member_id"] == "self" else player_key(cache.salt, puuid)})
        return result

    @app.post("/team")
    def team_register(body: FriendRequest):
        if not settings.database.is_file():
            raise HTTPException(404, "Sync the owner account before tracking friends.")
        secret = read_key()
        friend = Settings(**body.model_dump(), database=settings.database)
        with sync_lock(settings.database):
            migrate(settings.database)
            with closing(connect(settings.database)) as db, RiotClient(db, friend.region, secret) as riot:
                return register(Archive(db, settings), Archive(db, friend), riot.account(friend.riot_id))

    @app.get("/team/groups")
    def team_groups(queue: int = 440, days: int | None = None):
        with read_archive() as archive:
            return group_analysis(archive, queue, days)

    @app.get("/team/pairs")
    def team_pairs(left: str, right: str, queue: int = 440, days: int | None = None):
        with read_archive() as archive:
            return pair_profile(archive, left, right, queue=queue, days=days)

    @app.post("/team/export")
    def team_export(body: ExportRequest):
        if not body.directory.is_absolute() or body.queue not in (420,440):
            raise ValueError("Choose a local destination and a ranked queue.")
        with read_archive() as archive:
            return write_team_export(archive, body.directory, queue=body.queue, days=body.days,
                                     anonymize=body.anonymize)

    @app.get("/team/{member_id}")
    def team_profile(member_id: str, queue: int = 420, days: int | None = None, mode: str = "all", cohort: str = "self"):
        if days is not None and days <= 0 or mode not in ("all", "with", "without"):
            raise ValueError("Invalid period or cohort mode.")
        with read_archive() as archive:
            return profile(archive, member_id, queue=queue, days=days, mode=mode,
                           with_ids=tuple(value for value in cohort.split(",") if value))

    @app.post("/team/{member_id}/roles")
    def team_roles(member_id: str, body: RolesRequest):
        with sync_lock(settings.database):
            migrate(settings.database)
            with closing(connect(settings.database)) as db:
                set_roles(Archive(db, settings), member_id, body.locks, body.excluded, body.preferred)
        return {"saved": True}

    @app.post("/team/{member_id}/rank")
    def team_rank(member_id: str):
        secret = read_key()
        with sync_lock(settings.database), closing(connect(settings.database)) as db:
            archive = Archive(db, settings)
            person = members(archive).get(member_id)
            if person is None:
                raise ValueError("Unknown tracked friend.")
            with RiotClient(db, person["region"], secret) as riot:
                return refresh_ranks(archive, member_id, riot)

    @app.post("/team/explore")
    def team_explore(body: TeamRequest):
        if body.queue not in (420, 440):
            raise ValueError("Choose Solo/Duo or Flex.")
        with read_archive() as archive:
            return explore(archive, body.members, queue=body.queue, days=body.days, weights=body.weights)

    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", type=Path)
    parser.add_argument("--state-dir", type=Path, required=True)
    args = parser.parse_args()
    # RIFTLAB_CONFIG lets isolated test runs use a synthetic configuration instead of the project riftlab.toml.
    settings = load_settings(Path(os.environ.get("RIFTLAB_CONFIG") or "riftlab.toml"), args.database)
    app = create_desktop_app(settings, os.environ.pop("RIFTLAB_DESKTOP_SECRET", ""),
                             args.state_dir / "training.sqlite3", state_dir=args.state_dir, warm=True)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        print(listener.getsockname()[1], flush=True)
        uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning")).run(sockets=[listener])


if __name__ == "__main__":
    main()
