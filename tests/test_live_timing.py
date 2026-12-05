"""Timing, precision, restart and diagnostics checks for the live collector (simulated Live Client only)."""

import json

from riftlab.live_milestones import cs_precision, definitions, evaluate
from riftlab.live_store import DEFAULT_SETTINGS, LiveStore
from riftlab.live_manager import LiveManager
from riftlab.live_client import LiveClient
from riftlab.config import Settings
from riftlab.live_simulator import FakeGame
from test_live import OPEN, close_stores, play, service, states, tracked  # noqa: F401  (fixture reused)
from test_phase1 import directory  # noqa: F401

def seed_live_settings(directory, **values):
    """Store live settings before a LiveManager opens the store (so its collector thread never starts)."""
    from riftlab.live_store import LiveStore
    store = LiveStore(directory / "live.sqlite3")
    store.update_settings(values)
    store.close()



# ------------------------------------------------------------------------------------------ precision

def test_precision_stays_unverified_without_evidence():
    assert cs_precision([])["status"] == "unverified"
    assert cs_precision([0, 10, 20, 30])["status"] == "unverified"  # few increases: not enough evidence
    assert cs_precision([0, 10, 20, 30])["band"] == 10              # conservative band, not an assumption
    assert cs_precision(list(range(0, 120, 10)))["status"] == "coarse_observed"
    unit = cs_precision([0, 10, 13, 20])
    assert unit["status"] == "unit_observed" and unit["band"] == 1


def test_session_reports_precision_and_never_claims_verified(directory):
    coarse = FakeGame(cs_step=10, cs_per_min=7.0, end_at=None)
    store, svc = service(directory, coarse, name="coarse.sqlite3")
    play(svc, coarse, 0, 200)
    assert svc.precision()["status"] == "unverified"
    play(svc, coarse, 201, 1300)
    assert svc.precision()["status"] == "coarse_observed"
    diagnostics = svc.diagnostics()
    assert diagnostics["precision"]["overall"] == "unverified"  # simulated sessions never count as real evidence
    fine = FakeGame(cs_step=1, end_at=None)
    store2, svc2 = service(directory, fine, name="fine.sqlite3")
    play(svc2, fine, 0, 200)
    assert svc2.precision()["status"] == "unit_observed" and svc2.granularity() == 1


# --------------------------------------------------------------------------------- checkpoint timing

def samples_at(times, cs=30):
    return [{"t": float(t), "cs": cs, "deaths": 0} for t in times]


def test_checkpoint_boundaries_use_the_five_second_window_inclusively():
    defs = definitions({"cs_5": 25})
    exact = evaluate(defs, {}, samples_at([290, 300.0]), [], now=300.0)
    assert exact["cs_5"][0] == "achieved"
    window_edge = evaluate(defs, {}, samples_at([295.0, 301.0], cs=20), [], now=301.0, granularity=1)
    assert window_edge["cs_5"] == ("missed", 20, {"at": 295.0, "range": [20, 20]})
    too_old = evaluate(defs, {}, samples_at([294.9, 301.0], cs=20), [], now=301.0, granularity=1)
    assert too_old["cs_5"][0] == "uncertain"  # 5.1 s before the checkpoint is outside the window
    after_only = evaluate(defs, {}, samples_at([300.5], cs=40), [], now=300.5)
    assert after_only["cs_5"][0] == "uncertain"  # a reading after 5:00 is not credited to the checkpoint
    early = evaluate(defs, {}, samples_at([250.0], cs=26), [], now=250.0)
    assert early["cs_5"] == ("achieved", 26, {"at": 250.0})


def test_delayed_polling_never_fabricates_checkpoints(directory):
    fake = FakeGame(cs_step=1, cs_per_min=9.0, deaths=(), end_at=None)
    store, svc = service(directory, fake)
    play(svc, fake, 0, 280, step=1.0)
    play(svc, fake, 283.0, 299.0, step=4.0)   # slow polls: 283, 287, 291, 295, 299
    play(svc, fake, 307.0, 590.0, step=7.0)   # 7 s gaps around later checkpoints
    play(svc, fake, 596.5, 620.0, step=9.0)   # 596.5 is within 5 s of 10:00
    result = states(store, store.sessions()[0]["id"])
    assert result["cs_5"][0] == "achieved"     # reached before 5:00 from a real reading
    assert result["cs_10"][0] in ("achieved", "missed")
    assert result["deathless_10"][0] == "achieved"
    gap = FakeGame(cs_step=1, cs_per_min=5.0, deaths=(), end_at=None)
    store2, svc2 = service(directory, gap, name="gap.sqlite3")
    play(svc2, gap, 0, 590)
    play(svc2, gap, 608.0, 620.0)             # nothing between 590 and 608
    assert states(store2, store2.sessions()[0]["id"])["cs_10"] == ("uncertain", None)


# -------------------------------------------------------------------------------- clock and restarts

def test_game_clock_reset_starts_a_new_session(directory):
    fake = FakeGame(cs_step=1, end_at=None)
    store, svc = service(directory, fake)
    play(svc, fake, 0, 400)
    first = store.sessions()[0]["id"]
    play(svc, fake, 397.0, 410.0)             # small backwards jitter within 5 s: same game
    assert [s["id"] for s in store.sessions()] == [first]
    play(svc, fake, 0, 30)                    # clock reset: a different game with the same champion
    sessions = store.sessions()
    assert len(sessions) == 2 and sessions[1]["id"] == first
    assert sessions[1]["state"] == "awaiting_result" and sessions[1]["reason"] == "replaced_by_new_game"
    assert sessions[0]["state"] == "active" and svc.diag["clock_resets"] == 1
    assert len(store.samples(sessions[0]["id"])) <= 31


def test_restart_resumes_or_closes_depending_on_the_game(directory):
    fake = FakeGame(cs_step=1, end_at=None)
    store, svc = service(directory, fake)
    play(svc, fake, 0, 300)
    svc._flush(force=True)
    session_id = store.sessions()[0]["id"]
    OPEN.remove(store)
    store.close()
    store2, svc2 = service(directory, fake)    # restart #1, game continues
    play(svc2, fake, 305, 330)
    assert store2.session(session_id)["state"] == "active" and len(store2.sessions()) == 1
    svc2._flush(force=True)
    OPEN.remove(store2)
    store2.close()
    store3, svc3 = service(directory, fake)    # restart #2, but a new game is running now
    play(svc3, fake, 10, 20)
    sessions = store3.sessions()
    assert len(sessions) == 2 and store3.session(session_id)["state"] == "awaiting_result"
    times = [s["t"] for s in store3.samples(session_id)]
    assert len(times) == len(set(times))


# --------------------------------------------------------------------------------- diagnostics/export

def test_diagnostics_and_sanitized_export(directory):
    fake = FakeGame(cs_step=1, deaths=(200.0,), end_at=None)
    settings = Settings(database=directory / "missing.sqlite3")
    seed_live_settings(directory, collector_enabled=False)  # drive the collector by hand, not by its thread
    manager = LiveManager(settings, directory, client_factory=lambda: LiveClient(transport=fake.transport(), origin="http://127.0.0.1:1"))
    try:
        assert manager.store.settings()["collector_enabled"] is False and manager.thread is None
        play(manager.service, fake, 0, 260)
        fake.available = False
        manager.service.tick()
        fake.available = True
        play(manager.service, fake, 262, 280)
        data = manager.diagnostics()
        assert data["api"]["interruptions"] == 1 and data["session"]["interruptions"] == 1
        assert data["observation"]["cs_raw"] is not None and data["precision"]["session"]["status"] == "unit_observed"
        assert data["sampling"]["median_game_interval_s"] == 1.0 and data["missing_fields"] == {}
        assert {"collector_enabled", "realtime_overlay", "realtime_milestones", "post_game_only"} <= set(data["gates"])
        out = directory / "export"
        out.mkdir()
        result = manager.export_diagnostics(out)
        text = open(result["path"], encoding="utf-8").read()
        assert "134340" not in text and "Mog" not in text and "Enemy" not in text
        exported = json.loads(text)
        kill = next(e for s in exported["sessions"] for e in s["events"] if e["name"] == "ChampionKill" and e["t"] == 200.0)
        assert kill["data"]["VictimName"] == "self" and kill["data"]["KillerName"] == "other"
        exported.pop("note")
        body = json.dumps(exported).lower()
        assert not any(k in body for k in ("rgapi", "puuid", "x-riot-token", "riotid"))
    finally:
        manager.close()


def test_live_cs_and_deaths_overlay_on_by_default_milestones_opt_in(directory):
    fresh = tracked(LiveStore(directory / "fresh.sqlite3")).settings()
    assert {k: fresh[k] for k in ("collector_enabled", "post_game_only", "realtime_overlay", "realtime_milestones")} == {
        "collector_enabled": True, "post_game_only": False, "realtime_overlay": True, "realtime_milestones": False}
    assert fresh["overlay"]["enabled"] is True and fresh["overlay"]["layout"] == "minimal"
