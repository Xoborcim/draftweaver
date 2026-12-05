"""M4 Electron integration tests: the real Windows desktop (Electron main process, preload, renderer, local Python
backend) against a real synthetic RiftLab server on 127.0.0.1.

    .venv/Scripts/python.exe tests/e2e/run_m4_electron.py [--out DIR] [--only PHASE,...] [--server http://127.0.0.1:PORT]

Phases:
  providers    first launch, standalone mode, server setup, sign-in, every migrated screen against both providers,
               account switching, account and administration screens, renderer isolation probes
  lifecycle    restart with a saved session, device revoked from another device, API stopped, standalone fallback,
               API restored and reconnect
  invitation   invitation registration, logout, safe server change
  diagnostics  unreachable, invalid address, HTTPS required, incompatible server, untrusted / pinned / expired /
               mismatched certificates

With --server (for example an SSH tunnel to the isolated homelab staging API) the providers and lifecycle phases run
against that server instead of a local synthetic one; server stop/start then go through --stop-cmd/--start-cmd.

Everything is synthetic. Results: <out>/report.json and screenshots in <out>/<phase>/.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

import httpx
import psutil

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "riftlab"
ELECTRON = DESKTOP / "node_modules" / "electron" / "dist" / "electron.exe"
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
SERVER = Path(__file__).resolve().parent / "synthetic_server.py"
OPENSSL = shutil.which("openssl") or r"C:\Program Files\Git\usr\bin\openssl.exe"
TOKEN = re.compile(rb"rl[ari]_[A-Za-z0-9_-]{20,}")

SCREENS = [("overview", "/overview"), ("matches", "/matches"), ("match", "/match/{match}"), ("analytics-career", "/analytics/career"),
           ("analytics-laning", "/analytics/laning"), ("analytics-economy", "/analytics/economy"), ("analytics-deaths", "/analytics/deaths"),
           ("champions", "/champions"), ("champion", "/champion/{champion}"), ("records", "/records"), ("activity", "/activity"),
           ("duo", "/duo"), ("team", "/team"), ("training", "/training"), ("bookmarks", "/bookmarks"), ("compare", "/compare"),
           ("players", "/players"), ("sync", "/sync"), ("settings", "/settings"), ("live", "/live")]

# Waits for the view to settle (no skeletons), then reports what the window shows.
PROBE = """(async () => {
  const c = document.querySelector('#content');
  const t0 = performance.now();
  for (let i = 0; i < 300; i++) { if (c && !c.querySelector('.loading') && c.innerText.trim().length && (document.body.dataset.pending ?? '0') === '0') break; await new Promise(r => setTimeout(r, 50)); }
  const badge = document.querySelector('[data-testid=connection-badge]');
  return { loading: !!c.querySelector('.loading'), panels: c.querySelectorAll('.panel').length, empty: c.querySelectorAll('.empty').length,
    failures: [...c.querySelectorAll('.failure')].map(f => ({ state: f.dataset.state, kind: f.dataset.kind, text: f.innerText.slice(0, 160) })),
    settle_ms: Math.round(performance.now() - t0), text: c.innerText.length, numbers: (c.innerText.match(/\\d/g) || []).length,
    source: badge?.dataset.source, state: badge?.dataset.state, badge: badge?.innerText,
    viewing: document.querySelector('[data-testid=account-select]')?.selectedOptions?.[0]?.text ?? null,
    banner: document.querySelector('[data-testid=connection-banner]')?.dataset.kind ?? null };
})()"""

IDENTITIES = """(async () => { for (let i = 0; i < 100; i++) { const t = document.querySelector('[data-testid=identities]')?.innerText ?? '';
  if (t && !t.includes('Checking')) return t; await new Promise(r => setTimeout(r, 100)); } return 'timeout'; })()"""

# Renderer isolation: what a page script (or an injected one) could reach.
SECURITY = """(async () => {
  const out = { bridge: Object.keys(window.riftlab).sort(), require: typeof require, process: typeof process, module: typeof module,
    electron: typeof window.electron, cookie: document.cookie, storage: JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }) };
  const tryCall = async fn => { try { const r = await fn(); return r && r.ok === false ? 'refused:' + r.error.kind : 'allowed'; } catch (e) { return 'threw:' + String(e.message).slice(0, 80); } };
  out.refresh = await tryCall(() => window.riftlab.remote('POST', '/v1/auth/refresh', {}));
  out.login = await tryCall(() => window.riftlab.remote('POST', '/v1/auth/login', { username: 'x', password: 'y' }));
  out.password = await tryCall(() => window.riftlab.remote('POST', '/v1/me/password', {}));
  out.absolute = await tryCall(() => window.riftlab.remote('GET', 'https://example.com/v1/me'));
  out.traversal = await tryCall(() => window.riftlab.remote('GET', '/v1/groups/../me'));
  out.views = await tryCall(() => window.riftlab.remote('GET', '/v1/groups/x/accounts/y/views/analytics'));
  out.dataV1 = await tryCall(() => window.riftlab.request('GET', '/v1/me'));
  out.dataDelete = await tryCall(() => window.riftlab.request('DELETE', '/workspace'));
  out.me = await tryCall(() => window.riftlab.remote('GET', '/v1/me'));
  const state = await window.riftlab.connection();
  out.stateKeys = Object.keys(state || {}).sort();
  out.stateText = JSON.stringify(state);
  out.navigation = await new Promise(done => { const before = location.href; try { location.href = 'https://example.com/'; } catch {} setTimeout(() => done(location.href === before ? 'blocked' : 'navigated'), 600); });
  out.popup = String(window.open('https://example.com/'));
  return out;
})()"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """A synthetic server process (or an external one reached through a tunnel)."""

    def __init__(self, world: Path, port: int, *, cert=None, key=None, revision=None, scheme=None, external=None,
                 stop_cmd=None, start_cmd=None):
        self.world, self.port, self.cert, self.key, self.revision = world, port, cert, key, revision
        self.external, self.stop_cmd, self.start_cmd = external, stop_cmd, start_cmd
        self.process: subprocess.Popen | None = None
        self.url = external or f"{scheme or ('https' if cert else 'http')}://127.0.0.1:{port}"

    def start(self, wait=True):
        if self.external:
            if self.start_cmd:
                subprocess.run(self.start_cmd, shell=True, check=True)
        else:
            args = [str(PYTHON), str(SERVER), "--dir", str(self.world), "--port", str(self.port)]
            if self.cert:
                args += ["--cert", str(self.cert), "--key", str(self.key)]
            if self.revision is not None:
                args += ["--compat-revision", str(self.revision)]
            log = open(self.world.parent / f"server-{self.port}.log", "ab")
            self.process = subprocess.Popen(args, cwd=ROOT, stdout=log, stderr=log, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        if wait:
            started = time.monotonic()
            while time.monotonic() - started < 240:
                try:
                    if httpx.get(self.url + "/v1/compat", verify=False, timeout=2).status_code == 200:
                        return time.monotonic() - started
                except httpx.HTTPError:
                    pass
                time.sleep(0.3)
            raise RuntimeError("server did not start: " + self.url)

    def stop(self):
        if self.external:
            if self.stop_cmd:
                subprocess.run(self.stop_cmd, shell=True, check=True)
            return
        if self.process:
            for child in psutil.Process(self.process.pid).children(recursive=True):
                child.kill()
            self.process.kill()
            self.process.wait(10)
            self.process = None

    def stats(self):
        if not self.process:
            return None
        root = psutil.Process(self.process.pid)
        tree = [root, *root.children(recursive=True)]   # the venv launcher starts the real interpreter as a child
        return {"rss_mb": round(sum(p.memory_info().rss for p in tree) / 2**20, 1),
                "cpu_seconds": round(sum(sum(p.cpu_times()[:2]) for p in tree), 2)}


def api(server: Server, facts: dict, username=None):
    username = username or facts["username"]
    client = httpx.Client(base_url=server.url, verify=False, timeout=30)
    tokens = client.post("/v1/auth/login", json={"username": username, "password": facts["password"],
                                                 "device": {"label": "Harness (other device)", "platform": "linux"}}).json()
    client.headers["Authorization"] = "Bearer " + tokens["access_token"]
    return client


def electron(out: Path, steps: list, userdata: Path, facts: dict, handlers: dict | None = None, pin: str | None = None, timeout=900):
    """Run one Electron session with an E2E plan; returns the step results."""
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("signal-*"):
        old.unlink()
    for old in out.glob("go-*"):
        old.unlink()
    plan = out / "plan.json"
    plan.write_text(json.dumps({"directory": str(out), "steps": steps}), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("RIOT_API_KEY", "ELECTRON_RUN_AS_NODE")}
    env.update({"RIFTLAB_TEST_MODE": "1", "RIFTLAB_E2E_PLAN": str(plan), "RIFTLAB_USER_DATA": str(userdata),
                "RIFTLAB_DATABASE": facts["archive"], "RIFTLAB_CONFIG": facts["config"],
                "RIFTLAB_LEAGUE_DIR": str(Path(userdata) / "no-league-client")})  # never read a real League client
    if pin:
        env["RIFTLAB_TEST_TRUSTED_CERT"] = pin
    started = time.monotonic()
    log = open(out / "electron.log", "wb")
    process = subprocess.Popen([str(ELECTRON), "."], cwd=DESKTOP, env=env, stdout=log, stderr=subprocess.STDOUT)
    done_signals = set()
    peak = 0.0
    try:
        while process.poll() is None:
            if time.monotonic() - started > timeout:
                raise RuntimeError("Electron run timed out: " + out.name)
            for signal in out.glob("signal-*"):
                name = signal.name[len("signal-"):]
                if name not in done_signals:
                    done_signals.add(name)
                    result = (handlers or {})[name]()
                    (out / f"go-{name}").write_text(json.dumps(result if result is not None else True), encoding="utf-8")
            try:
                tree = psutil.Process(process.pid)
                peak = max(peak, sum(p.memory_info().rss for p in [tree, *tree.children(recursive=True)]) / 2**20)
            except psutil.Error:
                pass
            time.sleep(0.2)
    finally:
        # Never leave a test window (and its local backend) running when a step handler or the timeout raises.
        if process.poll() is None:
            for child in psutil.Process(process.pid).children(recursive=True):
                child.kill()
            process.kill()
            process.wait(timeout=30)
        log.close()
    report = json.loads((out / "e2e.json").read_text(encoding="utf-8"))
    report["wall_s"] = round(time.monotonic() - started, 1)
    report["peak_tree_rss_mb"] = round(peak, 1)
    report["exit"] = process.returncode
    return report


def visit(prefix: str, facts: dict, screens=SCREENS):
    steps = []
    for name, path in screens:
        steps += [{"do": "route", "name": f"{prefix}:{name}:route", "path": path.format(**facts), "wait": 50},
                  {"do": "dom", "name": f"{prefix}:{name}", "code": PROBE},
                  {"do": "screenshot", "name": f"{prefix}:{name}:shot", "file": f"{prefix}-{name}.png", "settle": 250}]
    return steps


def connect_steps(facts, server_url, *, loopback=True, username=None, password=None):
    steps = [{"do": "route", "path": "/connect", "waitFor": "[data-testid=server-address]"},
             {"do": "fill", "selector": "[data-testid=server-address]", "value": server_url},
             {"do": "fill", "selector": "[data-testid=allow-loopback]", "value": loopback},
             {"do": "click", "selector": "[data-testid=save-server]"},
             {"do": "waitFor", "name": "login-form", "selector": "[data-testid=login-form]", "timeout": 20000}]
    if username:
        steps += [{"do": "fill", "selector": "[data-testid=login-username]", "value": username},
                  {"do": "fill", "selector": "[data-testid=login-password]", "value": password or facts["password"]},
                  {"do": "click", "name": "login", "selector": "[data-testid=login-submit]"},
                  {"do": "waitFor", "name": "signed-in", "selector": "[data-testid=session-info]", "timeout": 30000}]
    return steps


def by_name(report):
    return {r["step"]: r for r in report["results"]}


def scan_secrets(directory: Path, facts: dict, extra: list[str] = ()):
    """Look for plaintext tokens, the synthetic password or the invitation anywhere in a user-data directory."""
    hits = []
    needles = [facts["password"].encode(), facts["invitation"].encode(), *[e.encode() for e in extra if e]]
    for path in directory.rglob("*"):
        if not path.is_file() or path.stat().st_size > 50_000_000:
            continue
        data = path.read_bytes()
        if TOKEN.search(data) or any(n in data for n in needles):
            hits.append(str(path.relative_to(directory)))
    return hits


# ============================================================================================== phases

def phase_providers(base: Path, server: Server, facts: dict):
    out, userdata = base / "providers", base / "userdata-a"
    shutil.rmtree(userdata, ignore_errors=True)
    friend = facts["friend"]
    steps = [
        {"do": "waitFor", "name": "first-launch", "selector": "[data-testid=first-launch]", "timeout": 30000},
        {"do": "state", "name": "state:first"},
        {"do": "screenshot", "file": "01-first-launch.png"},
        {"do": "click", "name": "choose-standalone", "selector": "[data-testid=use-standalone]"},
        {"do": "waitFor", "selector": "[data-testid=connection-badge][data-source=local]", "timeout": 10000},
        *visit("standalone", facts),
        {"do": "metrics", "name": "metrics:standalone"},
        {"do": "route", "path": "/connect", "waitFor": "[data-testid=server-address]"},
        {"do": "fill", "selector": "[data-testid=server-address]", "value": server.url},
        {"do": "fill", "selector": "[data-testid=allow-loopback]", "value": False},
        {"do": "click", "selector": "[data-testid=test-server]"},
        {"do": "waitFor", "selector": "[data-testid=test-result]", "timeout": 20000},
        {"do": "dom", "name": "test:no-opt-in", "code": "document.querySelector('[data-testid=test-result]').dataset.kind ?? 'ok'"},
        {"do": "fill", "selector": "[data-testid=allow-loopback]", "value": server.url.startswith("http://")},
        {"do": "click", "selector": "[data-testid=test-server]", "wait": 300},
        {"do": "waitFor", "name": "test:ok", "selector": "[data-testid=test-result][data-ok=true]", "timeout": 20000},
        {"do": "screenshot", "file": "02-server-test.png"},
        {"do": "click", "name": "save-server", "selector": "[data-testid=save-server]"},
        {"do": "waitFor", "name": "login-form", "selector": "[data-testid=login-form]", "timeout": 20000},
        {"do": "fill", "selector": "[data-testid=login-username]", "value": facts["username"]},
        {"do": "fill", "selector": "[data-testid=login-password]", "value": "not the password 123"},
        {"do": "click", "selector": "[data-testid=login-submit]"},
        {"do": "waitFor", "name": "wrong-password", "selector": "[data-testid=sign-in-error]", "timeout": 20000},
        {"do": "dom", "name": "wrong-password:kind", "code": "document.querySelector('[data-testid=sign-in-error]').dataset.kind"},
        {"do": "dom", "name": "wrong-password:cleared", "code": "document.querySelector('[data-testid=login-password]').value"},
        {"do": "screenshot", "file": "03-sign-in-failed.png"},
        {"do": "fill", "selector": "[data-testid=login-password]", "value": facts["password"]},
        {"do": "click", "name": "login", "selector": "[data-testid=login-submit]"},
        {"do": "waitFor", "name": "signed-in", "selector": "[data-testid=session-info]", "timeout": 30000},
        {"do": "waitFor", "selector": "[data-testid=connection-badge][data-state=online]", "timeout": 20000},
        {"do": "state", "name": "state:connected"},
        {"do": "screenshot", "file": "04-connected.png"},
        *visit("connected", facts),
        {"do": "metrics", "name": "metrics:connected"},
        {"do": "route", "path": "/account", "waitFor": "[data-testid=identities]"},
        {"do": "dom", "name": "account", "code": PROBE},
        {"do": "dom", "name": "identities:owner", "code": IDENTITIES},
        {"do": "screenshot", "file": "05-account.png", "settle": 800},
        {"do": "route", "path": "/admin", "waitFor": "[data-testid=admin-page]"},
        *[x for tab in ("members", "invitations", "accounts", "claims", "status", "audit") for x in (
            {"do": "click", "selector": f"[data-testid=admin-tab-{tab}]"},
            {"do": "dom", "name": f"admin:{tab}", "code": PROBE},
            {"do": "screenshot", "file": f"06-admin-{tab}.png", "settle": 300})],
        # Account switching: friend account (also tracked by the group), then back.
        {"do": "fill", "name": "switch:friend", "selector": "[data-testid=account-select]", "value": friend},
        {"do": "waitFor", "selector": "[data-testid=connection-badge]", "text": facts["friend_riot_id"], "timeout": 15000},
        {"do": "state", "name": "state:friend"},
        {"do": "route", "path": "/overview", "wait": 50},
        {"do": "dom", "name": "friend:overview", "code": PROBE},
        {"do": "screenshot", "file": "07-viewing-friend.png"},
        {"do": "route", "path": "/matches", "wait": 50},
        {"do": "dom", "name": "friend:matches", "code": PROBE},
        {"do": "route", "path": "/account", "waitFor": "[data-testid=identities]"},
        {"do": "dom", "name": "identities:friend", "code": IDENTITIES},
        {"do": "local", "name": "live:friend", "path": "/live/state"},
        {"do": "overlay", "name": "overlay:friend"},
        {"do": "fill", "name": "switch:owner", "selector": "[data-testid=account-select]", "value": facts["owner"]},
        {"do": "waitFor", "selector": "[data-testid=connection-badge]", "text": facts["owner_riot_id"], "timeout": 15000},
        {"do": "local", "name": "training:after", "path": "/training"},
        {"do": "local", "name": "workspace:after", "path": "/workspace"},
        {"do": "dom", "name": "security", "code": SECURITY},
        {"do": "state", "name": "state:end"},
    ]
    return electron(out, steps, userdata, facts)


def phase_lifecycle(base: Path, server: Server, facts: dict):
    out, userdata = base / "lifecycle", base / "userdata-a"   # same profile: restart with the saved session
    timings = {}

    def revoke():
        client = api(server, facts)
        devices = client.get("/v1/me/devices").json()["devices"]
        target = [d for d in devices if not d["current"] and not d["revoked_at"] and d["label"] != "Harness (other device)"]
        for device in target:
            client.delete(f"/v1/me/devices/{device['id']}")
        return {"revoked": [d["label"] for d in target]}

    def stop():
        server.stop()
        timings["stopped_at"] = time.time()
        return True

    def start():
        timings["restart_s"] = server.start()
        return True

    steps = [
        {"do": "waitFor", "name": "restored", "selector": "[data-testid=connection-badge][data-state=online]", "timeout": 30000},
        {"do": "state", "name": "state:restored"},
        {"do": "route", "path": "/analytics/career", "wait": 50},
        {"do": "dom", "name": "restored:analytics", "code": PROBE},
        {"do": "screenshot", "file": "10-restored-session.png"},
        {"do": "signal", "signal": "revoke"},
        {"do": "awaitFile", "signal": "revoke"},
        {"do": "route", "path": "/records", "wait": 50},
        {"do": "waitFor", "name": "revoked-banner", "selector": "[data-testid=connection-banner][data-kind=device_revoked]", "timeout": 20000},
        {"do": "dom", "name": "revoked:view", "code": PROBE},
        {"do": "state", "name": "state:revoked"},
        {"do": "screenshot", "file": "11-device-revoked.png"},
        {"do": "route", "path": "/connect", "waitFor": "[data-testid=login-form]"},
        {"do": "fill", "selector": "[data-testid=login-username]", "value": facts["username"]},
        {"do": "fill", "selector": "[data-testid=login-password]", "value": facts["password"]},
        {"do": "click", "selector": "[data-testid=login-submit]"},
        {"do": "waitFor", "name": "signed-in-again", "selector": "[data-testid=session-info]", "timeout": 30000},
        {"do": "signal", "signal": "stop"},
        {"do": "awaitFile", "signal": "stop"},
        {"do": "route", "path": "/activity", "wait": 50},
        {"do": "waitFor", "name": "offline-banner", "selector": "[data-testid=connection-banner][data-kind=unreachable]", "timeout": 20000},
        {"do": "dom", "name": "offline:view", "code": PROBE},
        {"do": "state", "name": "state:offline"},
        {"do": "screenshot", "file": "12-server-offline.png"},
        {"do": "route", "path": "/overview", "wait": 50},
        {"do": "dom", "name": "offline:overview", "code": PROBE},
        {"do": "click", "name": "fallback", "selector": "[data-testid=banner-standalone]"},
        {"do": "waitFor", "selector": "[data-testid=connection-badge][data-source=local]", "timeout": 10000},
        {"do": "route", "path": "/overview", "wait": 50},
        {"do": "dom", "name": "fallback:overview", "code": PROBE},
        {"do": "screenshot", "file": "13-standalone-fallback.png"},
        {"do": "signal", "signal": "start"},
        {"do": "awaitFile", "signal": "start", "timeout": 300000},
        {"do": "action", "name": "use-connected", "action": "useConnected"},
        {"do": "waitFor", "name": "reconnected", "selector": "[data-testid=connection-badge][data-state=online]", "timeout": 30000},
        {"do": "route", "path": "/activity", "wait": 50},
        {"do": "dom", "name": "reconnected:activity", "code": PROBE},
        {"do": "screenshot", "file": "14-reconnected.png"},
        {"do": "metrics", "name": "metrics:lifecycle"},
        {"do": "state", "name": "state:end"},
    ]
    report = electron(out, steps, userdata, facts, {"revoke": revoke, "stop": stop, "start": start})
    report["timings"] = timings
    return report


def phase_invitation(base: Path, server: Server, facts: dict, alias_url: str):
    out, userdata = base / "invitation", base / "userdata-b"
    shutil.rmtree(userdata, ignore_errors=True)
    steps = [
        {"do": "waitFor", "selector": "[data-testid=first-launch]", "timeout": 30000},
        *connect_steps(facts, server.url, username=None),
        {"do": "click", "selector": "[data-testid=tab-invite]"},
        {"do": "fill", "selector": "[data-testid=register-invitation]", "value": facts["invitation"]},
        {"do": "fill", "selector": "[data-testid=register-username]", "value": "erin"},
        {"do": "fill", "selector": "[data-testid=register-display]", "value": "Erin"},
        {"do": "fill", "selector": "[data-testid=register-password]", "value": facts["password"]},
        {"do": "fill", "selector": "[data-testid=register-repeat]", "value": facts["password"]},
        {"do": "screenshot", "file": "20-invitation.png"},
        {"do": "click", "name": "register", "selector": "[data-testid=register-submit]"},
        {"do": "waitFor", "name": "registered", "selector": "[data-testid=session-info]", "timeout": 30000},
        {"do": "state", "name": "state:registered"},
        {"do": "route", "path": "/overview", "wait": 50},
        {"do": "dom", "name": "member:overview", "code": PROBE},
        {"do": "route", "path": "/admin", "wait": 50},
        {"do": "dom", "name": "member:admin", "code": PROBE},
        {"do": "dom", "name": "member:nav", "code": "[...document.querySelectorAll('.nav-item')].map(n => n.innerText.trim())"},
        {"do": "screenshot", "file": "21-member-no-admin.png"},
        {"do": "route", "path": "/connect", "waitFor": "[data-testid=logout]"},
        {"do": "click", "name": "logout", "selector": "[data-testid=logout]"},
        {"do": "waitFor", "name": "logged-out", "selector": "[data-testid=login-form]", "timeout": 15000},
        {"do": "state", "name": "state:logged-out"},
        {"do": "route", "path": "/overview", "wait": 50},
        {"do": "dom", "name": "logged-out:overview", "code": PROBE},
        {"do": "screenshot", "file": "22-signed-out.png"},
        # Safe server change: sign in, then switch to a different origin (an alias of the same synthetic server).
        {"do": "route", "path": "/connect", "waitFor": "[data-testid=login-form]"},
        {"do": "fill", "selector": "[data-testid=login-username]", "value": "erin"},
        {"do": "fill", "selector": "[data-testid=login-password]", "value": facts["password"]},
        {"do": "click", "selector": "[data-testid=login-submit]"},
        {"do": "waitFor", "selector": "[data-testid=session-info]", "timeout": 30000},
        {"do": "fill", "selector": "[data-testid=server-address]", "value": alias_url},
        {"do": "click", "selector": "[data-testid=save-server]"},
        {"do": "waitFor", "name": "confirm-change", "selector": "[data-testid=confirm-server-change]", "timeout": 5000},
        {"do": "screenshot", "file": "23-server-change.png"},
        {"do": "click", "selector": "[data-testid=confirm-change]"},
        {"do": "waitFor", "name": "changed", "selector": "[data-testid=login-form]", "timeout": 20000},
        {"do": "state", "name": "state:changed"},
    ]
    report = electron(out, steps, userdata, facts)
    report["credential_files"] = sorted(p.name for p in (userdata / "credentials").glob("*")) if (userdata / "credentials").exists() else []
    report["connection_json"] = json.loads((userdata / "connection.json").read_text(encoding="utf-8"))
    return report


def timeline_match(match_id: str) -> str:
    """The nearest synthetic match at or before ``match_id`` that has a timeline (fixtures skip every sixth)."""
    prefix, number = match_id.rsplit("_", 1)
    value = int(number) - (1 if int(number) % 6 == 0 else 0)
    return f"{prefix}_{value:0{len(number)}d}"


def phase_v1(base: Path, server: Server, facts: dict):
    """v1.0 screens in the real window: Community, member profile, Overview with insights, Training, Data Sync,
    post-game review; at two representative window sizes."""
    out, userdata = base / "v1", base / "userdata-v1"
    shutil.rmtree(userdata, ignore_errors=True)
    client = api(server, facts)
    me = client.get("/v1/me").json()["id"]
    client.close()
    screens = [("community", "/community"), ("member", f"/member/{me}"), ("overview", "/overview"),
               ("training", "/training"), ("sync", "/sync"), ("review", "/review/{match}"),
               ("roles", "/analytics/roles")]
    steps = connect_steps(facts, server.url, username=facts["username"])
    for width, height in ((1440, 900), (1100, 720)):
        steps.append({"do": "resize", "name": f"resize:{width}", "width": width, "height": height})
        steps += visit(f"{width}", facts, screens)
    steps += [{"do": "route", "path": "/community", "waitFor": "[data-testid=member-card]", "timeout": 20000},
              {"do": "dom", "name": "community:cards", "code": "document.querySelectorAll('[data-testid=member-card]').length"},
              {"do": "dom", "name": "community:external", "code": "document.querySelectorAll('[data-testid=external-card]').length"},
              {"do": "click", "name": "community:open", "selector": "[data-testid=member-card]"},
              {"do": "waitFor", "name": "member:scope", "selector": "[data-testid=profile-scope]", "timeout": 20000},
              {"do": "screenshot", "file": "member-opened.png"}]
    steps += [{"do": "route", "path": "/match/{match}".format(**facts), "waitFor": "[data-testid=contribution-table]", "timeout": 60000},
              {"do": "text", "name": "contribution:basis", "selector": "[data-testid=contribution-basis]"},
              {"do": "dom", "name": "contribution:rows", "code": "document.querySelectorAll('[data-testid=contribution-table] tbody tr').length"},
              {"do": "screenshot", "file": "contribution.png", "settle": 400},
              # Every sixth synthetic match has no timeline (deliberately); objectives need one.
              {"do": "route", "path": "/match/" + timeline_match(facts["match"]), "waitFor": "[data-testid=objective-list]", "timeout": 60000},
              {"do": "waitFor", "name": "objectives:list", "selector": "[data-testid=objective-list]", "timeout": 20000},
              {"do": "text", "name": "objectives:summary", "selector": "[data-testid=objective-summary]"},
              {"do": "dom", "name": "objectives:rows", "code": "document.querySelectorAll('[data-testid=objective-list] li').length"},
              {"do": "route", "path": "/overview", "waitFor": "[data-testid=efficiency]", "timeout": 60000},
              {"do": "dom", "name": "efficiency:rows", "code": "document.querySelectorAll('[data-testid=efficiency] tbody tr').length"},
              {"do": "screenshot", "file": "efficiency.png", "settle": 400},
              {"do": "route", "path": "/analytics/roles", "waitFor": "[data-testid=role-profiles]", "timeout": 60000},
              {"do": "dom", "name": "roles:cards", "code": "document.querySelectorAll('.role-card').length"}]
    # Draft Buddy: bundled dataset verified and loaded, manual entry, suggestions update, compliance gate shown.
    steps += [{"do": "route", "path": "/draft", "waitFor": "[data-testid=draft-picks]", "timeout": 60000},
              {"do": "text", "name": "draft:notice", "selector": "[data-testid=draft-notice]"},
              {"do": "text", "name": "draft:gate", "selector": "[data-testid=draft-live-gate]"},
              {"do": "fill", "name": "draft:enemy-mid", "selector": "[data-testid=draft-red-MIDDLE]", "value": "Ahri"},
              {"do": "fill", "name": "draft:ban", "selector": "[data-testid=draft-ban-0]", "value": "Yasuo"},
              {"do": "wait", "ms": 1500},
              {"do": "dom", "name": "draft:picks", "code": "[...document.querySelectorAll('[data-testid=draft-picks] tbody tr')].map(r => r.innerText.split('\t')[0].trim()).slice(0, 12)"},
              {"do": "dom", "name": "draft:bans", "code": "[...document.querySelectorAll('[data-testid=draft-bans-suggested] li')].map(l => l.innerText)"},
              {"do": "screenshot", "file": "draft-planned.png", "settle": 400},
              {"do": "click", "name": "draft:follow", "selector": "[data-testid=draft-follow]"},
              {"do": "wait", "ms": 2500},
              {"do": "text", "name": "draft:live-status", "selector": "[data-testid=draft-live-status]"}]
    report = electron(out, steps, userdata, facts)
    report["secrets"] = scan_secrets(userdata, facts)  # the app's data; out/ holds the harness plan (synthetic password)
    return report


def make_cert(directory: Path, name: str, san: str, *, expired=False):
    directory.mkdir(parents=True, exist_ok=True)
    key, cert = directory / f"{name}.key", directory / f"{name}.pem"
    args = [OPENSSL, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-keyout", str(key),
            "-out", str(cert), "-subj", "/CN=RiftLab synthetic test", "-addext", f"subjectAltName={san}"]
    args += ["-not_before", "20240101000000Z", "-not_after", "20250101000000Z"] if expired else ["-days", "2"]
    subprocess.run(args, check=True, capture_output=True)
    der = subprocess.run([OPENSSL, "x509", "-in", str(cert), "-outform", "der"], check=True, capture_output=True).stdout
    return cert, key, "sha256/" + base64.b64encode(hashlib.sha256(der).digest()).decode()


def phase_diagnostics(base: Path, world: Path, facts: dict):
    out = base / "diagnostics"
    certs = base / "certs"
    good = make_cert(certs, "good", "IP:127.0.0.1")
    expired = make_cert(certs, "expired", "IP:127.0.0.1", expired=True)
    mismatch = make_cert(certs, "mismatch", "DNS:wrong.example")
    servers = {"incompatible": Server(world, free_port(), revision=1), "good": Server(world, free_port(), cert=good[0], key=good[1]),
               "expired": Server(world, free_port(), cert=expired[0], key=expired[1]),
               "mismatch": Server(world, free_port(), cert=mismatch[0], key=mismatch[1])}
    for s in servers.values():
        s.start(wait=False)
    for s in servers.values():
        started = time.monotonic()
        while time.monotonic() - started < 240:
            try:
                httpx.get(s.url + "/v1/health", verify=False, timeout=2)
                break
            except httpx.HTTPError:
                time.sleep(0.3)

    def probe(label, address, loopback=False):
        return [{"do": "fill", "selector": "[data-testid=server-address]", "value": address},
                {"do": "fill", "selector": "[data-testid=allow-loopback]", "value": loopback},
                {"do": "click", "selector": "[data-testid=test-server]", "wait": 200},
                {"do": "waitFor", "selector": "[data-testid=test-result]", "timeout": 30000},
                {"do": "dom", "name": "diag:" + label, "code": "(() => { const r = document.querySelector('[data-testid=test-result]');"
                 " return { ok: r.dataset.ok === 'true', kind: r.dataset.kind ?? null, text: r.innerText.slice(0, 220) }; })()"},
                {"do": "screenshot", "file": f"30-diag-{label}.png", "settle": 150}]

    runs = {}
    start = [{"do": "waitFor", "selector": "[data-testid=first-launch]", "timeout": 30000},
             {"do": "route", "path": "/connect", "waitFor": "[data-testid=server-address]"}]
    plain = start + probe("invalid-address", "https://user:pw@host/path") + probe("https-required", "http://192.0.2.10:8773") \
        + probe("loopback-opt-in", f"http://127.0.0.1:{free_port()}") + probe("unreachable", f"http://127.0.0.1:{free_port()}", True) \
        + probe("dns", "https://riftlab-synthetic.invalid") + probe("incompatible", servers["incompatible"].url, True) \
        + probe("tls-untrusted", servers["good"].url) + probe("tls-expired-unpinned", servers["expired"].url)
    userdata = base / "userdata-diag"
    shutil.rmtree(userdata, ignore_errors=True)
    runs["unpinned"] = electron(out / "unpinned", plain, userdata, facts)
    for label, cert, server in (("pinned-good", good, servers["good"]), ("pinned-expired", expired, servers["expired"]),
                                ("pinned-mismatch", mismatch, servers["mismatch"])):
        shutil.rmtree(userdata, ignore_errors=True)
        runs[label] = electron(out / label, start + probe(label, server.url), userdata, facts, pin=cert[2])
    for s in servers.values():
        s.stop()
    return runs


# ============================================================================================== main

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "tests" / "e2e" / "out")
    parser.add_argument("--only", default="providers,lifecycle,invitation,diagnostics")
    parser.add_argument("--server", help="use an existing server (for example an SSH tunnel to staging)")
    parser.add_argument("--world", type=Path, help="world.json for --server (synthetic users and ids)")
    parser.add_argument("--stop-cmd")
    parser.add_argument("--start-cmd")
    args = parser.parse_args()
    phases = args.only.split(",")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    world = out / "world"
    report = {"started": time.strftime("%Y-%m-%dT%H:%M:%S"), "phases": {}}
    if args.server:
        server = Server(world, 0, external=args.server.rstrip("/"), stop_cmd=args.stop_cmd, start_cmd=args.start_cmd)
        facts = json.loads(args.world.read_text(encoding="utf-8"))
        world.mkdir(parents=True, exist_ok=True)
        local_world = out / "local-world"   # the desktop's own standalone archive stays synthetic and local
        if not (local_world / "world.json").exists():
            boot = Server(local_world, free_port()); boot.start(); boot.stop()
        local = json.loads((local_world / "world.json").read_text(encoding="utf-8"))
        facts.update({"archive": str(local_world / "social.sqlite3"), "config": str(local_world / "riftlab.toml")})
        facts.setdefault("invitation", local["invitation"])
    else:
        server = Server(world, free_port())
        report["server_first_start_s"] = round(server.start(), 1)
        facts = json.loads((world / "world.json").read_text(encoding="utf-8"))
        facts.update({"archive": str(world / "social.sqlite3"), "config": str(world / "riftlab.toml"), "username": "alice"})
    if not server.external or server.process:
        report["server_idle"] = server.stats()
    client = api(server, facts)
    first = client.get(f"/v1/groups/{facts['alpha']}/accounts/{facts['owner']}/views/explorer?limit=1").json()["data"]["matches"][0]
    facts["match"], facts["champion"] = first["match_id"], first["champion_name"]
    client.close()
    try:
        if "v1" in phases:
            report["phases"]["v1"] = phase_v1(out, server, facts)
        if "providers" in phases:
            report["phases"]["providers"] = phase_providers(out, server, facts)
            report["server_after_providers"] = server.stats()
        if "lifecycle" in phases:
            report["phases"]["lifecycle"] = phase_lifecycle(out, server, facts)
        if "invitation" in phases and not args.server:
            alias = server.url.replace("127.0.0.1", "localhost")
            report["phases"]["invitation"] = phase_invitation(out, server, facts, alias)
        if "diagnostics" in phases and not args.server:
            report["phases"]["diagnostics"] = phase_diagnostics(out, world, facts)
    finally:
        report["server_end"] = server.stats()
        if not args.server:
            server.stop()
    report["secrets_in_user_data"] = {d.name: scan_secrets(d, facts) for d in out.glob("userdata-*")}
    report["secrets_in_logs"] = [str(p.relative_to(out)) for p in out.rglob("electron.log") if TOKEN.search(p.read_bytes())
                                 or facts["password"].encode() in p.read_bytes()]
    (out / "report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps(summarize(report), indent=2))


def summarize(report):
    """Compact pass/fail view; the full detail stays in report.json."""
    summary = {}
    for phase, data in report["phases"].items():
        runs = data if phase == "diagnostics" else {phase: data}
        for name, run in runs.items():
            failed = [r["step"] for r in run["results"] if r.get("error") or r.get("ok") is False]
            summary[name] = {"steps": len(run["results"]), "failed": failed, "errors": run["errors"][:5], "wall_s": run["wall_s"],
                             "peak_rss_mb": run["peak_tree_rss_mb"]}
    summary["secrets"] = {"user_data": report["secrets_in_user_data"], "logs": report["secrets_in_logs"]}
    return summary


if __name__ == "__main__":
    sys.exit(main())
