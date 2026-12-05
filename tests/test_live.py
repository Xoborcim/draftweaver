"""Live Client integration tests. All game data comes from the scripted FakeGame; no real game is contacted."""

import json
import ssl

import pytest
from fastapi.testclient import TestClient

from riftlab import live_session
from riftlab.desktop_server import create_desktop_app
from riftlab.live_client import LiveClient, parse_active, parse_player, riot_context, LiveSchemaError
from riftlab.live_milestones import PRESETS, definitions, evaluate
from riftlab.live_reconcile import make_reconciler
from riftlab.live_session import LiveService
from riftlab.live_simulator import FakeGame
from riftlab.live_store import LiveStore, validate_overlay
from riftlab.db import connect
from test_duo import game as archived_game
from test_exports import resolve
from test_phase1 import NOW, archive, directory

TOKEN = "t" * 64
OPEN = []

def seed_live_settings(directory, **values):
    """Store live settings before a LiveManager opens the store (so its collector thread never starts)."""
    from riftlab.live_store import LiveStore
    store = LiveStore(directory / "live.sqlite3")
    store.update_settings(values)
    store.close()



@pytest.fixture(autouse=True)
def close_stores(directory):
    yield
    while OPEN:
        OPEN.pop().close()


def tracked(store):
    OPEN.append(store)
    return store


def service(directory, fake, *, role_goals=None, name="live.sqlite3", records=None, reconciler=None):
    store = tracked(LiveStore(directory / name))
    goals = role_goals if role_goals is not None else PRESETS
    client = LiveClient(transport=fake.transport(), origin="http://127.0.0.1:1")
    OPEN.append(client)
    svc = LiveService(store, client, riot_id="134340#Mog",
                      goals_provider=lambda role: (dict(goals.get(role, {})), "test", None),
                      records_provider=lambda role: records or {}, reconciler=reconciler)
    return store, svc


def play(svc, fake, start, stop, step=1.0):
    t = start
    delays = []
    while t <= stop:
        fake.t = t
        delays.append(svc.tick())
        t += step
    return delays


def states(store, session_id):
    return {m["key"]: (m["state"], m["observed"]) for m in store.milestones(session_id)}


# --------------------------------------------------------------------------------------------- client

def test_tls_context_trusts_only_riot_game_ca_and_simulator_is_loopback_only(monkeypatch):
    context = riot_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert [c["subject"][-2][0][1] for c in context.get_ca_certs()] == ["LoL Game Engineering Certificate Authority"]
    assert ssl.create_default_context().check_hostname  # global defaults untouched
    # Riot's local certificates lack an Authority Key Identifier: only the strict X.509 profile is relaxed (found on
    # the first real client, Python 3.13); chain verification against Riot's root stays required.
    assert not context.verify_flags & getattr(ssl, "VERIFY_X509_STRICT", 0)
    assert ssl.create_default_context().verify_flags & getattr(ssl, "VERIFY_X509_STRICT", 0) or not hasattr(ssl, "VERIFY_X509_STRICT")
    monkeypatch.setenv("RIFTLAB_LIVE_SIMULATOR", "http://example.com:2999")
    with pytest.raises(ValueError):
        LiveClient()
    monkeypatch.setenv("RIFTLAB_LIVE_SIMULATOR", "http://127.0.0.1:2998")
    assert LiveClient().origin == "http://127.0.0.1:2998"


def test_schema_validation_tolerates_missing_fields():
    row = parse_player({"riotId": "A#1", "scores": {"creepScore": "12", "kills": 3}, "isDead": "no",
                        "rawChampionName": "game_character_displayname_Kaisa", "items": [{"itemID": 1055}, "junk"]})
    assert row.creep_score is None and row.kills == 3 and row.is_dead is None and row.champion == "Kaisa"
    with pytest.raises(LiveSchemaError):
        parse_active({"level": 3})  # spectator: no local player


# ------------------------------------------------------------------------------------------- lifecycle

def test_normal_lifecycle_records_samples_and_decides_milestones(directory):
    fake = FakeGame(cs_step=1, cs_per_min=8.0, deaths=(700.0,), end_at=1810.0)
    store, svc = service(directory, fake)
    play(svc, fake, 0, 1815)
    session = store.sessions()[0]
    assert session["state"] == "awaiting_result" and session["result"] == "Win" and session["role"] == "BOTTOM"
    assert session["granularity"] == 1 and session["final"]["deaths"] == 1
    result = states(store, session["id"])
    assert result["cs_5"][0] == "achieved" and result["cs_10"][0] == "achieved"
    assert result["deathless_10"] == ("achieved", 0.0)  # the only death is at 11:40
    assert result["deaths_per_game"] == ("achieved", 1.0)
    assert result["cs_per_minute"][0] == "achieved"
    assert len(store.samples(session["id"])) > 1700
    assert {e["name"] for e in store.events(session["id"])} >= {"GameStart", "ChampionKill", "GameEnd"}
    first = store.take_notifications(session["id"])
    assert first and store.take_notifications(session["id"]) == []  # each achievement announced once


def test_api_unavailable_backs_off_without_sessions(directory):
    fake = FakeGame(available=False)
    store, svc = service(directory, fake)
    delays = [svc.tick() for _ in range(7)]
    assert delays == [5.0, 5.0, 5.0, 10.0, 15.0, 15.0, 15.0]
    assert store.sessions() == [] and svc.status["service"] == "idle"


def test_reconnection_resumes_same_session_without_duplicates(directory):
    fake = FakeGame(cs_step=1)
    store, svc = service(directory, fake)
    play(svc, fake, 0, 400)
    session_id = store.sessions()[0]["id"]
    fake.available = False
    for _ in range(20):
        assert svc.tick() == 2.0
    assert store.session(session_id)["state"] == "disconnected"
    fake.available = True
    play(svc, fake, 401, 900)
    assert [s["id"] for s in store.sessions()] == [session_id]
    assert store.session(session_id)["state"] == "active"
    times = [s["t"] for s in store.samples(session_id)]
    assert len(times) == len(set(times))
    deaths = [e for e in store.events(session_id) if e["name"] == "ChampionKill" and e["data"]["VictimName"] == "134340"]
    assert len(deaths) == 2 and len(svc.deaths) == 2  # repeated event polls are deduplicated


def test_application_restart_during_game_resumes_and_keeps_milestones(directory, monkeypatch):
    fake = FakeGame(cs_step=1, cs_per_min=9.0, deaths=(900.0,), end_at=1500.0)
    store, svc = service(directory, fake)
    play(svc, fake, 0, 650)
    svc._flush(force=True)
    session_id = store.sessions()[0]["id"]
    assert states(store, session_id)["deathless_10"][0] == "achieved"
    OPEN.remove(store)
    store.close()
    store2, svc2 = service(directory, fake)  # new process, same files
    assert store2.session(session_id)["state"] == "disconnected" and store2.session(session_id)["reason"] == "app_restart"
    play(svc2, fake, 651, 1505)
    assert [s["id"] for s in store2.sessions()] == [session_id]
    final = states(store2, session_id)
    assert final["deathless_10"][0] == "achieved"  # the death at 15:00 does not revoke it
    assert store2.session(session_id)["state"] == "awaiting_result"


def test_identity_mismatch_collects_nothing(directory):
    fake = FakeGame(riot_id="Someone Else#EUW")
    store, svc = service(directory, fake)
    play(svc, fake, 0, 30)
    sessions = store.sessions()
    assert len(sessions) == 1 and sessions[0]["state"] == "incomplete" and sessions[0]["reason"] == "identity_mismatch"
    assert store.samples(sessions[0]["id"]) == []


def test_unsupported_mode_and_practice_tool(directory):
    arena = FakeGame(mode="CHERRY", map_number=30)
    store, svc = service(directory, arena, name="arena.sqlite3")
    play(svc, arena, 0, 10)
    assert store.sessions()[0]["reason"] == "unsupported_mode"
    practice = FakeGame(mode="PRACTICETOOL", cs_step=1, end_at=700.0, deaths=())
    store, svc = service(directory, practice, name="practice.sqlite3")
    play(svc, practice, 0, 705)
    session = store.sessions()[0]
    assert session["practice"] == 1 and session["state"] == "incomplete" and session["reason"] == "practice_tool"
    assert states(store, session["id"])["deathless_10"][0] == "achieved"


def test_missing_observation_at_checkpoint_is_uncertain(directory):
    fake = FakeGame(cs_step=1, deaths=())
    store, svc = service(directory, fake)
    play(svc, fake, 0, 589)
    fake.available = False
    svc.tick()
    fake.available = True
    play(svc, fake, 612, 640)
    session_id = store.sessions()[0]["id"]
    assert states(store, session_id)["cs_10"] == ("uncertain", None)
    assert states(store, session_id)["deathless_10"] == ("uncertain", None)


def test_coarse_creep_score_never_claims_false_precision(directory):
    fake = FakeGame(cs_step=10, cs_per_min=7.0)  # true CS at 5:00 is 24 (reported 20)
    store, svc = service(directory, fake)
    play(svc, fake, 0, 320)
    result = states(store, store.sessions()[0]["id"])
    assert result["cs_5"][0] == "uncertain"


def test_early_termination_voids_milestones(directory):
    fake = FakeGame(end_at=200.0, deaths=(), result="Lose")
    store, svc = service(directory, fake)
    play(svc, fake, 0, 205)
    session = store.sessions()[0]
    assert session["reason"] == "remake"
    assert {state for state, _ in states(store, session["id"]).values()} == {"void"}


def test_final_milestones_wait_for_game_end_and_support_has_no_farming(directory):
    fake = FakeGame(position="UTILITY", champion="Lulu", deaths=())
    store, svc = service(directory, fake)
    play(svc, fake, 0, 900)
    result = states(store, store.sessions()[0]["id"])
    assert set(result) == {"deathless_10", "deaths_per_game"}  # no ADC farming targets for supports
    assert result["deaths_per_game"][0] == "pending" and result["deathless_10"][0] == "achieved"


def test_late_death_cannot_revoke_deathless_milestone():
    defs = definitions({"deathless_before_10_rate": 1})
    samples = [{"t": float(t), "deaths": 0 if t < 720 else 1, "cs": 0} for t in range(0, 800)]
    first = evaluate(defs, {}, samples[:601], [], now=600)
    assert first["deathless_10"][0] == "achieved"
    assert evaluate(defs, {"deathless_10": "achieved"}, samples, [{"t": 720.0}], now=800) == {}
    early = evaluate(defs, {}, samples[:430], [{"t": 420.0}], now=429)
    assert early["deathless_10"][0] == "missed"


def test_disconnect_too_long_moves_to_awaiting_result(directory, monkeypatch):
    fake = FakeGame(cs_step=1)
    store, svc = service(directory, fake)
    play(svc, fake, 0, 300)
    fake.available = False
    svc.tick()
    clock = [live_session.now_ms() + 11 * 60_000]
    monkeypatch.setattr(live_session, "now_ms", lambda: clock[0])
    svc.tick()
    session = store.sessions()[0]
    assert session["state"] == "awaiting_result" and session["reason"] == "connection_lost"


# -------------------------------------------------------------------------------------- reconciliation

def finished_session(store, *, start_wall_ms, champion="Jhin", final=None, end=1600.0):
    session = store.create_session(state="awaiting_result", riot_id="134340#Mog", champion=champion, role="BOTTOM",
                                   game_mode="CLASSIC", map_number=11, start_wall_ms=start_wall_ms, end_game_time=end,
                                   final=final or {"kills": 2, "deaths": 1, "cs": 180}, result="Win",
                                   goals={"targets": {"cs_10": 60, "deathless_before_10_rate": 1, "deaths_per_game": 6}})
    store.init_milestones(session["id"], definitions({"cs_10": 60, "deathless_before_10_rate": 1, "deaths_per_game": 6}))
    store.decide(session["id"], {"cs_10": ("uncertain", 50, {}), "deathless_10": ("uncertain", None, {})}, at=600)
    return store.session(session["id"])


def test_official_reconciliation_links_once_and_resolves_uncertain(archive, directory):
    resolve(archive)
    archived_game(archive, 1, timeline=True)
    store = tracked(LiveStore(directory / "live.sqlite3"))
    reconcile = make_reconciler(settings=archive.settings, store=store,
                                connect=lambda: connect(archive.settings.database, read_only=True))
    session = finished_session(store, start_wall_ms=NOW * 1000 + 60_000 + 40_000)
    outcome = reconcile(session)
    assert outcome["status"] == "matched" and outcome["match_id"] == "NA1_1"
    assert outcome["report"]["result_consistent"] is True
    result = states(store, session["id"])
    assert result["cs_10"] == ("missed", 50.0) and result["deathless_10"] == ("missed", 1.0)  # official death at 6:40
    assert result["deaths_per_game"] == ("achieved", 1.0)
    store.update_session(session["id"], state="reconciled", match_id="NA1_1")
    duplicate = finished_session(store, start_wall_ms=NOW * 1000 + 60_000)
    assert reconcile(duplicate)["status"] == "pending"  # the match is already linked to the first session


def test_reconciliation_refuses_uncertain_identity_and_defers(archive, directory):
    resolve(archive)
    archived_game(archive, 1, timeline=True)
    store = tracked(LiveStore(directory / "live.sqlite3"))
    reconcile = make_reconciler(settings=archive.settings, store=store,
                                connect=lambda: connect(archive.settings.database, read_only=True))
    wrong = finished_session(store, start_wall_ms=NOW * 1000 + 60_000, champion="Ashe")
    assert reconcile(wrong)["status"] == "failed" and "champion" in reconcile(wrong)["reason"]
    wrong_score = finished_session(store, start_wall_ms=NOW * 1000 + 60_000, final={"kills": 9, "deaths": 1})
    assert reconcile(wrong_score)["status"] == "failed"
    later = finished_session(store, start_wall_ms=NOW * 1000 + 3_600_000)
    assert reconcile(later) == {"status": "pending", "reason": "official_match_not_yet_available"}


def test_credential_expiration_and_offline_defer_reconciliation(archive, directory):
    resolve(archive)
    store = tracked(LiveStore(directory / "live.sqlite3"))

    def expired():
        raise PermissionError("expired")

    def offline():
        raise OSError("offline")

    session = finished_session(store, start_wall_ms=NOW * 1000)
    for fetch, reason in ((expired, "credentials_expired"), (offline, "offline")):
        reconcile = make_reconciler(settings=archive.settings, store=store, fetch_recent=fetch,
                                    connect=lambda: connect(archive.settings.database, read_only=True))
        assert reconcile(session)["reason"] == reason
    fake = FakeGame(available=False)
    _, svc = service(directory, fake, name="svc.sqlite3", reconciler=lambda s: {"status": "pending", "reason": "offline"})
    store2 = svc.store
    pending = finished_session(store2, start_wall_ms=NOW * 1000)
    after = svc.reconcile(pending["id"])
    assert after["state"] == "awaiting_result" and after["attempts"] == 1 and after["next_attempt_ms"] > pending["updated_ms"]


# ----------------------------------------------------------------------------------- overlay settings

def test_overlay_settings_validate_and_persist(directory):
    store = tracked(LiveStore(directory / "live.sqlite3"))
    saved = store.update_settings({"overlay": {"layout": "training", "opacity": 0.7, "scale": 1.25, "click_through": False,
                                               "anchor": {"display": 2779098405, "x": 0.82, "y": 0.06},
                                               "saved_layouts": {"Laning": {"layout": "training", "scale": 1.1}}}})
    store.close()
    reopened = tracked(LiveStore(directory / "live.sqlite3")).settings()["overlay"]
    assert reopened == saved["overlay"] and reopened["anchor"]["display"] == 2779098405 and reopened["click_through"] is False
    for bad in ({"layout": "huge"}, {"opacity": 0.05}, {"anchor": {"display": 1, "x": 1.4, "y": 0}}, {"hotkey": ""}):
        with pytest.raises(ValueError):
            validate_overlay({**reopened, **bad})


def test_desktop_live_gates_and_post_game_report(archive, directory):
    resolve(archive)
    fake = FakeGame(cs_step=1, cs_per_min=9.0, deaths=(450.0,), end_at=900.0)
    # Start from every gate closed (the shipped defaults open the live overlay) to walk through each gate in turn.
    seed_live_settings(directory, collector_enabled=False, post_game_only=True, realtime_overlay=False)
    app = create_desktop_app(archive.settings, TOKEN, directory / "training.sqlite3", state_dir=directory,
                             live_client_factory=lambda: LiveClient(transport=fake.transport(), origin="http://127.0.0.1:1"),
                             live_read_key=None)
    live = app.state.live
    with TestClient(app) as client:
        client.headers["x-riftlab-session"] = TOKEN
        state = client.get("/live/state").json()
        assert state["settings"]["collector_enabled"] is False and state["running"] is False
        assert state["settings"]["post_game_only"] is True
        assert client.post("/live/settings", json={"bogus": 1}).status_code == 400
        play(live.service, fake, 0, 320)  # drive the collector deterministically instead of via its thread
        live.store.update_settings({"collector_enabled": True})
        assert client.get("/live/overlay").json()["visible"] is False  # post-game-only still hides live values
        live.store.update_settings({"post_game_only": False, "realtime_overlay": True})
        overlay = client.get("/live/overlay").json()
        assert overlay["visible"] and overlay["session"]["cs"] is not None and "milestones" not in overlay["session"]
        assert overlay["notifications"] == []  # milestone gate still closed
        live.store.update_settings({"realtime_milestones": True})
        play(live.service, fake, 321, 330)
        first = client.get("/live/overlay").json()
        assert any(n["key"] == "cs_5" for n in first["notifications"])
        assert client.get("/live/overlay").json()["notifications"] == []
        play(live.service, fake, 331, 905)
        sessions = client.get("/live/sessions").json()
        assert sessions[0]["state"] == "awaiting_result" and sessions[0]["result"] == "Win"
        report = client.get("/live/sessions/" + sessions[0]["id"]).json()
        assert report["final"]["deaths"] == 1 and report["deaths"][0]["t"] == 450.0 and report["deaths"][0]["killer"] == "enemy champion"
        assert report["checkpoints"][0]["minute"] == 5 and report["phases"][0]["phase"] == "early"
        assert {m["key"]: m["state"] for m in report["milestones"]}["deathless_10"] == "missed"
        notes = client.post("/live/sessions/" + sessions[0]["id"] + "/notes", json={"body": "Review 7:30 death", "t": 450}).json()
        assert notes[0]["body"] == "Review 7:30 death"
        assert "puuid" not in json.dumps(report).lower()


def test_every_lane_has_default_goals_and_old_empty_versions_are_filled(directory):
    import sqlite3
    from contextlib import closing
    from riftlab.coaching import connect_training
    from riftlab.live_milestones import LANE_TARGETS
    path = directory / "lanes.sqlite3"
    with closing(connect_training(path)) as db:
        latest = {role: json.loads(db.execute("SELECT goals FROM goal_versions WHERE role=? ORDER BY id DESC LIMIT 1",
                                              (role,)).fetchone()["goals"]) for role in LANE_TARGETS}
    assert latest == LANE_TARGETS
    assert latest["JUNGLE"]["cs_10"] < latest["TOP"]["cs_10"] and "cs_10" not in latest["UTILITY"]
    # An older install saved an empty support version and none for top: both get their lane defaults, once.
    old = directory / "old.sqlite3"
    with closing(connect_training(old)) as db:
        db.execute("DELETE FROM goal_versions WHERE role IN ('TOP','UTILITY')")
        db.execute("INSERT INTO goal_versions(role,created_ms,goals) VALUES ('UTILITY',1,'{}')")
        db.commit()
    for _ in range(2):
        connect_training(old).close()
    with closing(sqlite3.connect(old)) as db:
        counts = dict(db.execute("SELECT role, COUNT(*) FROM goal_versions GROUP BY role").fetchall())
        support = json.loads(db.execute("SELECT goals FROM goal_versions WHERE role='UTILITY' ORDER BY id DESC").fetchone()[0])
    assert counts["TOP"] == 1 and counts["UTILITY"] == 2 and support == LANE_TARGETS["UTILITY"]
