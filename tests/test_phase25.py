"""Phase 2.5 regression tests: match explorer, Data Dragon assets, map alignment, workspace and privacy."""

from contextlib import closing
import json
from pathlib import Path
import threading

import httpx
from fastapi.testclient import TestClient

from riftlab.assets import DataDragon
from riftlab.derived import DerivedCache
from riftlab.desktop_server import create_desktop_app
from riftlab.match_detail import item_history, match_detail, purchase_groups, rift_region
from riftlab.profiles import MatchQuery, browse
from riftlab import workspace
from test_duo import FRIEND, PARTNER, game
from test_exports import resolve, save
from test_phase1 import PUUID, archive, directory

TOKEN = "s" * 64
VERSIONS = ["16.24.1", "16.23.1", "16.8.1", "14.24.1", "14.23.1", "lolpatch_3.7"]
CHAMPIONS = {"data": {"Jhin": {"id": "Jhin", "key": "202", "name": "Jhin", "title": "the Virtuoso", "tags": [],
                               "image": {"full": "Jhin.png"}},
                      "Lulu": {"id": "Lulu", "key": "117", "name": "Lulu", "title": "", "tags": [], "image": {"full": "Lulu.png"}}}}
ITEMS = {"data": {"1055": {"name": "Doran's Blade", "description": "<stats>8 AD</stats><br>Lifesteal", "gold": {"total": 450}}}}
RUNES = [{"id": 8000, "name": "Precision", "icon": "perk-images/Styles/7201_Precision.png", "slots": [
    {"runes": [{"id": 8008, "name": "Lethal Tempo", "icon": "perk-images/Styles/Precision/LethalTempo/LethalTempoTemp.png",
                "shortDesc": "Attack speed"}]}]}]
SUMMONERS = {"data": {"SummonerFlash": {"key": "4", "name": "Flash", "description": "Blink", "image": {"full": "SummonerFlash.png"}}}}


class CDN:
    """Mock Data Dragon. Records every request and fails the test if credentials appear."""

    def __init__(self):
        self.requests = []
        self.lock = threading.Lock()

    def __call__(self, request):
        with self.lock:
            self.requests.append(str(request.url))
        assert "x-riot-token" not in {key.lower() for key in request.headers}
        assert "api_key" not in request.url.params and "rgapi" not in str(request.url).lower()
        path = request.url.path
        if path == "/api/versions.json":
            return httpx.Response(200, json=VERSIONS)
        if path.endswith("/champion.json"):
            return httpx.Response(200, json=CHAMPIONS)
        if path.endswith("/item.json"):
            return httpx.Response(200, json=ITEMS)
        if path.endswith("/runesReforged.json"):
            return httpx.Response(200, json=RUNES)
        if path.endswith("/summoner.json"):
            return httpx.Response(200, json=SUMMONERS)
        if path.endswith("/queues.json"):
            return httpx.Response(200, json=[{"queueId": 420, "map": "Summoner's Rift", "description": "5v5 Ranked Solo games"}])
        if path.endswith(("Jhin.png", "1055.png", "LethalTempoTemp.png", "map11.png", "SummonerFlash.png")):
            return httpx.Response(200, content=b"\x89PNG-fixture-" + path.encode())
        return httpx.Response(404)


def ddragon(root, cdn=None, **kwargs):
    return DataDragon(root, transport=httpx.MockTransport(cdn or CDN()), **kwargs)


def timeline_with_items(match_id, metadata):
    events = [
        {"type": "ITEM_PURCHASED", "timestamp": 5000, "participantId": 1, "itemId": 1055},
        {"type": "ITEM_PURCHASED", "timestamp": 5000, "participantId": 1, "itemId": 2003},
        {"type": "ITEM_UNDO", "timestamp": 6000, "participantId": 1, "beforeId": 2003, "afterId": 0, "goldGain": 50},
        {"type": "SKILL_LEVEL_UP", "timestamp": 7000, "participantId": 1, "skillSlot": 1, "levelUpType": "NORMAL"},
        {"type": "ITEM_SOLD", "timestamp": 300000, "participantId": 1, "itemId": 1055},
        {"type": "ITEM_UNDO", "timestamp": 301000, "participantId": 1, "beforeId": 0, "afterId": 1055, "goldGain": -180},
        {"type": "CHAMPION_KILL", "timestamp": 400000, "killerId": 6, "victimId": 1, "assistingParticipantIds": [7],
         "position": {"x": 12000, "y": 1500}},
        {"type": "ELITE_MONSTER_KILL", "timestamp": 430000, "killerId": 7, "killerTeamId": 200, "monsterType": "DRAGON",
         "position": {"x": 9866, "y": 4414}},
    ]
    frames = []
    for minute in range(0, 27):
        frames.append({"timestamp": minute * 60000, "events": events if minute == 1 else [], "participantFrames": {
            str(idx): {"participantId": idx, "minionsKilled": minute * 6, "jungleMinionsKilled": 0, "xp": minute * 300 + idx,
                       "totalGold": minute * 350 + (200 if idx <= 5 else 0), "level": 1 + minute // 2,
                       "position": {"x": 500 + minute * 300, "y": 400 + idx * 10}} for idx in range(1, 11)}})
    return {"metadata": metadata, "info": {"frameInterval": 60000, "frames": frames}}


def seed(archive):
    resolve(archive)
    first = game(archive, 1, (PARTNER,), (FRIEND,), queue=420)
    payload = json.loads(__import__("gzip").decompress(archive.db.execute(
        "SELECT body_gzip FROM raw_responses WHERE match_id=? AND kind='detail'", (first,)).fetchone()[0]))
    save(archive, first, "timeline", timeline_with_items(first, payload["metadata"]))
    game(archive, 2, (PARTNER,), queue=440, won=False, role="UTILITY", champion="Lulu")
    game(archive, 3, (), queue=420, timeline=False)
    return first


# ------------------------------------------------------------------------------------------- data dragon

def test_version_resolution_uses_major_minor_not_build(directory):
    service = ddragon(directory / "dd")
    assert service.resolve("16.8.766.8562") == {"version": "16.8.1", "exact": True, "requested": "16.8.766.8562"}
    assert service.resolve("14.24.643.5128")["version"] == "14.24.1"
    missing = service.resolve("15.2.1.1")
    assert missing == {"version": "14.24.1", "exact": False, "requested": "15.2.1.1"}  # closest earlier patch
    assert service.resolve("17.1.0.0")["version"] == "16.24.1"  # newer than the cached list: latest
    assert service.resolve(None)["version"] == "16.24.1"
    assert "lolpatch_3.7" not in service.versions()


def test_assets_cache_offline_dedupe_and_missing_fallback(directory):
    cdn = CDN()
    online = ddragon(directory / "dd", cdn)
    path = online.image("champion", "16.8.766.8562", 202)
    assert path.read_bytes().startswith(b"\x89PNG") and "16.8.1" in str(path)
    threads = [threading.Thread(target=online.image, args=("item", "16.8.1", "1055")) for _ in range(8)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert sum(url.endswith("/1055.png") for url in cdn.requests) == 1  # concurrent requests share one download
    assert online.image("item", "16.8.1", "99999") is None  # missing asset: falls back to latest, then None
    before = len(cdn.requests)
    assert online.image("item", "16.8.1", "99999") is None
    assert len(cdn.requests) == before  # remembered for the session
    rune = online.image("rune", "16.8.1", "8008")
    assert rune is not None and "shared" in str(rune)
    meta = online.metadata("16.8.766.8562")
    assert meta["items"]["1055"]["description"] == "8 AD\nLifesteal" and meta["champions"]["202"]["id"] == "Jhin"
    assert meta["summoners"]["4"]["name"] == "Flash" and "Riot Games" in meta["attribution"]

    def unreachable(request):
        raise httpx.ConnectError("offline")

    offline = DataDragon(directory / "dd", transport=httpx.MockTransport(unreachable))
    assert offline.versions()[0] == "16.24.1"  # cached version list survives without network
    assert offline.image("champion", "16.8.1", 202) == path
    assert offline.metadata("16.8.1")["available"] is True
    assert offline.image("champion", "16.8.1", "117") is None  # never cached and unreachable: UI falls back


def test_asset_service_refuses_other_hosts_and_bad_keys(directory):
    service = ddragon(directory / "dd")
    for kind, key in (("champion", "../../secret"), ("unknown", "1"), ("item", "a/b")):
        try:
            service.image(kind, "16.8.1", key)
            raise AssertionError("expected rejection")
        except ValueError:
            pass
    try:
        service._fetch("https://example.com/x.png")
        raise AssertionError("expected host refusal")
    except ValueError:
        pass


# --------------------------------------------------------------------------------------- match detail

def test_item_undo_and_sale_undo_are_applied():
    events = [
        {"type": "ITEM_PURCHASED", "t": 1, "participant_id": 1, "item_id": 3006},
        {"type": "ITEM_DESTROYED", "t": 1, "participant_id": 1, "item_id": 1001},
        {"type": "ITEM_PURCHASED", "t": 2, "participant_id": 1, "item_id": 2003},
        {"type": "ITEM_UNDO", "t": 3, "participant_id": 1, "before_id": 3006, "after_id": 0},
        {"type": "ITEM_SOLD", "t": 4, "participant_id": 1, "item_id": 2003},
        {"type": "ITEM_UNDO", "t": 5, "participant_id": 1, "before_id": 0, "after_id": 2003},
        {"type": "ITEM_PURCHASED", "t": 6, "participant_id": 2, "item_id": 1055},
    ]
    actions = item_history(events, 1)
    by = {(a["action"], a["item_id"], a["t"]): a for a in actions}
    assert by[("purchase", 3006, 1)]["undone"] and by[("destroyed", 1001, 1)]["undone"]
    assert not by[("purchase", 2003, 2)]["undone"] and by[("sale", 2003, 4)]["undone"]
    assert [g["items"] for g in purchase_groups(actions)] == [[2003]]
    assert item_history([{"type": "ITEM_UNDO", "t": 1, "participant_id": 1, "before_id": 9, "after_id": 0}], 1)[0]["reverts"] is None


def test_match_detail_participants_build_laning_and_missing_timeline(archive, directory):
    first = seed(archive)
    view = match_detail(archive, first, salt="salt")
    assert len(view["participants"]) == 10 and view["self_participant_id"] == 1
    me = next(p for p in view["participants"] if p["is_self"])
    for key in ("kills", "deaths", "assists", "kda", "cs", "cs_min", "gold", "damage_to_champions", "items", "spells",
                "runes", "kill_participation", "damage_share", "vision_score", "healing_teammates", "time_dead_s"):
        assert key in me
    assert me["kills"] == 2 and me["cs"] == 188 and me["damage_to_champions"] == 12500
    assert all(p["player_key"] is None or p["player_key"].startswith("pl-") for p in view["participants"])
    assert PUUID not in json.dumps(view)
    history = view["build"]["items"]["1"]
    assert [a["undone"] for a in history if a["action"] == "purchase"] == [False, True]
    assert next(a for a in history if a["action"] == "sale")["undone"] is True
    assert view["build"]["skills"]["1"] == [{"t": 7000, "slot": "Q", "type": "NORMAL"}]
    assert view["laning"]["opponent"] == {"participant_id": 6, "certain": True, "reason": "Unique opposing assigned position."}
    ten = next(row for row in view["laning"]["checkpoints"]["solo"] if row["minute"] == 10)
    assert ten["gold_diff"] == 200 and ten["cs_diff"] == 0
    assert view["laning"]["duo"]["certain"] and view["laning"]["duo"]["opponent_ids"] == [6, 7]
    assert view["deaths"][0]["region"] == {"region": "Bottom lane", "certain": True}
    assert view["timeline"]["team_gold"][1]["diff"] == 1000

    bare = match_detail(archive, "NA1_3", salt="salt")
    assert bare["timeline"]["available"] is False and bare["build"]["items"]["1"] == []
    assert bare["laning"]["available"] is False and bare["deaths"] == []
    assert match_detail(archive, "NA1_999", salt="salt") is None


def test_rift_regions_report_uncertainty_near_boundaries():
    assert rift_region(400, 400) == {"region": "Blue base", "certain": True}
    assert rift_region(14300, 14300)["region"] == "Red base"
    assert rift_region(7400, 7400)["region"] in ("Mid lane", "River") and not rift_region(7400, 7400)["certain"]
    assert rift_region(1000, 9000) == {"region": "Top lane", "certain": True}
    assert rift_region(None, 5)["region"] is None


# ----------------------------------------------------------------------------------- browse and filters

def test_summaries_filters_and_teammate_navigation(archive, directory):
    seed(archive)
    cache = DerivedCache(directory / "derived.sqlite3")
    try:
        owner = cache.refresh(archive)
        rows = cache.summaries(owner)
        assert [row["match_id"] for row in rows] == ["NA1_3", "NA1_2", "NA1_1"]
        assert browse(rows, MatchQuery(queue=420))["total"] == 2
        assert browse(rows, MatchQuery(queue=440, role="UTILITY"))["total"] == 1
        assert browse(rows, MatchQuery(role="BOTTOM", result="win"))["total"] == 2
        assert browse(rows, MatchQuery(champion="lulu"))["matches"][0]["match_id"] == "NA1_2"
        partner = next(m for m in rows[-1]["teammates"] if m["riot_id"] == "First#NA1")["player_key"]
        assert browse(rows, MatchQuery(teammate=partner))["total"] == 2
        assert browse(rows, MatchQuery(teammate=partner, teammate_champion="Lulu"))["total"] == 2
        assert browse(rows, MatchQuery(bookmarked=True), bookmarks={"NA1_2"})["total"] == 1
        assert browse(rows, MatchQuery(), offset=1, limit=1)["matches"][0]["match_id"] == "NA1_2"
        assert len(cache.player_rows(owner, partner)) == 2
        assert cache.puuid(partner) == PARTNER
        assert cache.refresh(archive) == owner  # unchanged fingerprints: no rebuild
        facts = next(row for row in rows if row["match_id"] == "NA1_1")["facts"]
        assert facts["timeline"] and facts["early_deaths"] == 1 and facts["cs_at"]["10"] == 60
        assert next(row for row in rows if row["match_id"] == "NA1_3")["facts"] == {"timeline": False, "cs_at": {}, "gold_at": {}}
    finally:
        cache.close()


# ---------------------------------------------------------------------------------------- workspace

def test_bookmarks_notes_and_global_filters_persist(directory):
    path = directory / "workspace.sqlite3"
    with closing(workspace.connect_workspace(path)) as db:
        workspace.set_bookmark(db, "NA1_1", True)
        workspace.set_preference(db, "global_filters", {"queue": "440", "role": "UTILITY"})
        notes = workspace.add_note(db, "NA1_1", "Check vision before dragon", 412000)
        workspace.update_note(db, notes[0]["id"], "Ward river first", 410000)
        workspace.set_favorite(db, "champion", "Jhin", True)
    with closing(workspace.connect_workspace(path)) as db:
        assert [row["match_id"] for row in workspace.bookmarks(db)] == ["NA1_1"]
        assert workspace.preferences(db)["global_filters"] == {"queue": "440", "role": "UTILITY"}
        assert workspace.notes(db, "NA1_1")[0]["body"] == "Ward river first"
        assert workspace.favorites(db)[0]["key"] == "Jhin"
        for bad in (lambda: workspace.set_bookmark(db, "../x", True), lambda: workspace.set_preference(db, "secret", 1),
                    lambda: workspace.add_note(db, "NA1_1", " ")):
            try:
                bad()
                raise AssertionError("expected rejection")
            except ValueError:
                pass


# -------------------------------------------------------------------------------- desktop API privacy

def test_desktop_routes_navigation_and_privacy(archive, directory):
    first = seed(archive)
    cdn = CDN()
    app = create_desktop_app(archive.settings, TOKEN, directory / "training.sqlite3",
                             assets=ddragon(directory / "dd", cdn), state_dir=directory)
    with TestClient(app) as client:
        assert client.get("/matches").status_code == 401
        client.headers["x-riftlab-session"] = TOKEN
        listing = client.get("/matches?queue=420").json()
        assert listing["total"] == 2 and listing["matches"][0]["match_id"] == "NA1_3"
        detail = client.get("/matches/" + first).json()
        assert detail["coaching"]["replay_candidates"][0]["killer_champion"] == "Ashe"
        assert detail["neighbors"] == {"newer": "NA1_2", "older": None}
        teammate = next(p for p in detail["participants"] if p["riot_id"] == "First#NA1")
        profile = client.get("/players/" + teammate["player_key"]).json()
        assert profile["with"]["games"] == 2 and profile["riot_id"] == "First#NA1"
        assert client.get("/players/pl-" + "0" * 24).status_code == 404
        assert client.get("/champions/Jhin?role=BOTTOM").json()["games"] == 2
        assert client.get("/search?q=first").json()["players"][0]["player_key"] == teammate["player_key"]
        client.post("/workspace/bookmarks", json={"match_id": first, "on": True})
        client.post("/workspace/preferences", json={"key": "global_filters", "value": {"queue": "440"}})
        assert client.get("/matches?bookmarked=true").json()["total"] == 1
        bodies = [client.get(path).text for path in ("/matches", "/matches/" + first, "/players/" + teammate["player_key"],
                                                     "/records", "/sessions", "/activity", "/search?q=a", "/players",
                                                     "/champions/Jhin", "/workspace")]
        assert all(PUUID not in body and PARTNER not in body for body in bodies)
        image = client.get("/assets/img/champion/16.8.766.8562/202")
        assert image.status_code == 200 and image.headers["content-type"] == "image/png"
        assert client.get("/assets/img/item/16.8.1/424242").status_code == 404
        assert client.get("/assets/img/champion/16.8.1/..%2F..%2Fx").status_code in (400, 404)
        assert all("ddragon.leagueoflegends.com" in url or "static.developer" in url for url in cdn.requests)
    app2 = create_desktop_app(archive.settings, TOKEN, directory / "training.sqlite3",
                              assets=ddragon(directory / "dd", cdn), state_dir=directory)
    with TestClient(app2) as client:
        client.headers["x-riftlab-session"] = TOKEN
        state = client.get("/workspace").json()
        assert state["bookmarks"][0]["match_id"] == first and state["preferences"]["global_filters"] == {"queue": "440"}
