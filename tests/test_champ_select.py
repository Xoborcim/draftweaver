"""Draft Buddy's champion-select reader. A scripted fake League client answers; no real client is contacted."""

import base64
import json

import httpx
from fastapi.testclient import TestClient

from riftlab.champ_select import LcuReader, lockfile_path, parse_lockfile, summarize
from riftlab.desktop_server import create_desktop_app
from test_phase1 import archive, directory  # noqa: F401  (fixtures)

PASSWORD = "s3cretLcuPassw0rd"
SUMMARY = [{"id": -1, "alias": "None"}, {"id": 103, "alias": "Ahri"}, {"id": 157, "alias": "Yasuo"},
           {"id": 62, "alias": "MonkeyKing"}, {"id": 412, "alias": "Thresh"}, {"id": 222, "alias": "Jinx"},
           {"id": 64, "alias": "LeeSin"}, {"id": 24, "alias": "Jax"}]


def session(local=2, team=1):
    return {
        "localPlayerCellId": local,
        "myTeam": [{"cellId": local, "team": team, "championId": 103, "assignedPosition": "middle", "summonerId": 99,
                    "gameName": "Someone", "puuid": "p" * 78},
                   {"cellId": local + 1, "team": team, "championId": 64, "assignedPosition": "jungle"},
                   {"cellId": local + 2, "team": team, "championId": 0, "assignedPosition": "top"}],
        "theirTeam": [{"cellId": 7, "championId": 222, "assignedPosition": ""}, {"cellId": 8, "championId": 412},
                      {"cellId": 9, "championId": 9999}],
        "bans": {"myTeamBans": [], "theirTeamBans": []},
        "actions": [[{"type": "ban", "completed": True, "championId": 157}, {"type": "ban", "completed": False, "championId": 24}],
                    [{"type": "pick", "completed": True, "championId": 103}]],
        "timer": {"phase": "BAN_PICK"},
    }


def fake_client(state):
    seen = []

    def handler(request):
        seen.append(request)
        expected = "Basic " + base64.b64encode(f"riot:{PASSWORD}".encode()).decode()
        if request.headers.get("authorization") != expected:
            return httpx.Response(401)
        if request.url.path == "/lol-game-data/assets/v1/champion-summary.json":
            return httpx.Response(200, json=SUMMARY)
        if request.url.path == "/lol-champ-select/v1/session":
            return httpx.Response(404, json={"message": "No active delegate"}) if state["session"] is None else httpx.Response(200, json=state["session"])
        return httpx.Response(404)
    return httpx.MockTransport(handler), seen


def reader(tmp_path, state, *, lock_text=f"LeagueClient:1234:50123:{PASSWORD}:https"):
    lock = tmp_path / "lockfile"
    if lock_text is not None:
        lock.write_text(lock_text, encoding="utf-8")
    transport, seen = fake_client(state)
    return LcuReader(find_lockfile=lambda: lock if lock.exists() else None, transport=transport), seen


def test_lockfile_parsing_and_discovery(tmp_path):
    assert parse_lockfile(f"LeagueClient:1234:50123:{PASSWORD}:https\n") == (50123, PASSWORD)
    for bad in ("", "LeagueClient:1:2:3", "LeagueClient:1:http:pw:https", "LeagueClient:1:70000:pw:https", "LeagueClient:1:5:pw:http",
                "LeagueClient:1:5::https"):
        assert parse_lockfile(bad) is None
    assert lockfile_path({"RIFTLAB_LEAGUE_DIR": str(tmp_path)}) is None
    (tmp_path / "lockfile").write_text("x", encoding="utf-8")
    assert lockfile_path({"RIFTLAB_LEAGUE_DIR": str(tmp_path)}) == tmp_path / "lockfile"


def test_states_and_minimal_summary(tmp_path):
    state = {"session": None}
    missing, _ = reader(tmp_path, state, lock_text=None)
    assert missing.read() == {"state": "not_running"}
    (tmp_path / "g").mkdir()
    garbled, _ = reader(tmp_path / "g", state, lock_text="garbage")
    assert garbled.read() == {"state": "not_running"}

    lcu, seen = reader(tmp_path, state)
    assert lcu.read() == {"state": "no_champ_select"}
    state["session"] = session()
    result = lcu.read()
    assert result == {"state": "active", "phase": "BAN_PICK", "side": "blue", "my_role": "MIDDLE",
                      "allies": {"MIDDLE": "Ahri", "JUNGLE": "LeeSin"}, "ally_unassigned": [],
                      "enemies": {}, "enemy_unassigned": ["Jinx", "Thresh"],  # unknown id 9999 is skipped, not guessed
                      "bans": ["Yasuo"]}                                      # only completed bans
    # Only loopback, only the two documented endpoints; the password and player identities never come back.
    assert {r.url.host for r in seen} == {"127.0.0.1"} and {r.url.port for r in seen} == {50123}
    assert {r.url.path for r in seen} == {"/lol-champ-select/v1/session", "/lol-game-data/assets/v1/champion-summary.json"}
    text = json.dumps(result)
    assert PASSWORD not in text and "Someone" not in text and "p" * 78 not in text and "summonerId" not in text
    # The champion list is fetched once per client session, not on every poll.
    lcu.read()
    assert sum(r.url.path.endswith("champion-summary.json") for r in seen) == 1

    state["session"] = session(local=7, team=2)
    assert lcu.read()["side"] == "red"
    state["session"] = {"myTeam": "nonsense"}
    assert lcu.read()["state"] == "active"  # tolerated: nothing to show
    state["session"] = ["not", "a", "dict"]
    assert lcu.read() == {"state": "error", "message": "The League client answered in an unexpected way."}


def test_side_from_cell_and_duplicate_roles():
    names = {103: "Ahri", 64: "LeeSin"}
    data = {"localPlayerCellId": 6, "myTeam": [{"cellId": 6, "championId": 103, "assignedPosition": "middle"},
                                              {"cellId": 7, "championId": 64, "assignedPosition": "middle"}]}
    result = summarize(data, names)
    assert result["side"] == "red" and result["allies"] == {"MIDDLE": "Ahri"} and result["ally_unassigned"] == ["LeeSin"]


def test_unreachable_client_and_untrusted_tls(tmp_path):
    lock = tmp_path / "lockfile"
    lock.write_text(f"LeagueClient:1:1:{PASSWORD}:https", encoding="utf-8")  # port 1: nothing listens
    assert LcuReader(find_lockfile=lambda: lock, timeout=0.5).read() == {"state": "not_running"}

    def refuse(request):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
    # A certificate failure is reported as an error, not hidden as "client not running".
    assert LcuReader(find_lockfile=lambda: lock, transport=httpx.MockTransport(refuse)).read()["state"] == "error"

    def closed(request):
        raise httpx.ConnectError("connection refused")
    assert LcuReader(find_lockfile=lambda: lock, transport=httpx.MockTransport(closed)).read() == {"state": "not_running"}


def test_desktop_route_is_local(archive, directory, tmp_path):
    state = {"session": session()}
    lcu, _ = reader(tmp_path, state)
    token = "t" * 64
    app = create_desktop_app(archive.settings, token, directory / "training.sqlite3", state_dir=directory,
                             champ_select=lcu, live_read_key=None)
    with TestClient(app) as client:
        assert client.get("/live/champ-select").status_code in (401, 403)
        client.headers["x-riftlab-session"] = token
        body = client.get("/live/champ-select").json()
    assert body["state"] == "active" and body["allies"]["MIDDLE"] == "Ahri" and PASSWORD not in json.dumps(body)


def test_odd_shapes_and_missing_champion_names(tmp_path):
    state = {"session": {**session(), "bans": ["not", "a", "dict"], "timer": "x"}}
    lcu, _ = reader(tmp_path, state)
    result = lcu.read()
    assert result["state"] == "active" and result["bans"] == ["Yasuo"] and result["phase"] is None

    def no_names(request):
        if request.url.path.endswith("champion-summary.json"):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=session())
    lock = tmp_path / "lockfile"
    empty = LcuReader(find_lockfile=lambda: lock, transport=httpx.MockTransport(no_names))
    assert empty.read()["state"] == "error"  # never an "active" board silently missing every pick


def test_locked_enemy_pick_only_in_actions_is_still_shown():
    names = {103: "Ahri", 222: "Jinx", 412: "Thresh"}
    data = {"localPlayerCellId": 1,
            "myTeam": [{"cellId": 1, "championId": 103, "assignedPosition": "middle"}],
            "theirTeam": [{"cellId": 6, "championId": 0}, {"cellId": 7, "championId": 412}],
            "actions": [[{"type": "pick", "completed": True, "actorCellId": 6, "championId": 222},
                         {"type": "pick", "completed": True, "actorCellId": 7, "championId": 412},
                         {"type": "pick", "completed": True, "actorCellId": 1, "championId": 103},
                         {"type": "pick", "completed": False, "actorCellId": 8, "championId": 64}]]}
    result = summarize(data, names)
    assert result["enemy_unassigned"] == ["Thresh", "Jinx"]  # no duplicates, no ally, no unfinished hover
    assert result["allies"] == {"MIDDLE": "Ahri"}
