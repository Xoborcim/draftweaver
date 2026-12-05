// Connected-desktop main-process logic, tested in Node against an in-memory synthetic server.
// Run: node --test tests/test_desktop_connection.mjs
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { isLoopback, parseServerAddress, safeApiPath } from "../riftlab/desktop/address.ts";
import { classifyApiError, classifyNetworkError, tailscaleInterfaceUp } from "../riftlab/desktop/diagnostics.ts";
import { remoteProvider, sourceOf } from "../riftlab/desktop/provider.ts";
import { RemoteClient } from "../riftlab/desktop/remote.ts";
import { SessionVault } from "../riftlab/desktop/vault.ts";
import { ConnectionManager } from "../riftlab/desktop/connection.ts";
import { dataRequestAllowed, remoteAllowed } from "../riftlab/desktop/allowlist.ts";

// ------------------------------------------------------------------------------------------ synthetic server
function fakeServer({ revision = 2, minimum = "0.8.0" } = {}) {
  const s = { users: { alice: { id: "u-alice", password: "correct horse battery 42", status: "active" } },
    groups: [{ id: "g-alpha", name: "Alpha", role: "admin", members: ["u-alice"] }],
    accounts: { "g-alpha": [{ id: "a-own", riot_id: "Synthetic Owner#TEST", region: "americas", status: "tracked", ownership: "verified" },
                            { id: "a-friend", riot_id: "Synthetic Friend#TEST", region: "americas", status: "tracked", ownership: "unclaimed" }] },
    claims: [{ id: "c1", account: "a-own", riot_id: "Synthetic Owner#TEST", group: "g-alpha", status: "verified", main: true }],
    sessions: new Map(), refreshes: new Map(), devices: new Map(), counter: 0, log: [], down: false, delay: 0, refreshCalls: 0,
    revision, minimum };
  const token = kind => `${kind}_${"x".repeat(20)}${++s.counter}${"y".repeat(20)}`;
  const issue = (user, device, family) => {
    const access = token("rla"), refresh = token("rlr");
    s.sessions.set(access, { user, device, family, expires: Date.now() + 900_000 });
    s.refreshes.set(refresh, { user, device, family, rotated: false, revoked: null });
    return { access_token: access, refresh_token: refresh, token_type: "Bearer", expires_in: 900, device_id: device, user_id: user };
  };
  const reply = (status, body, headers = {}) => ({ status, headers: { get: n => headers[n.toLowerCase()] ?? null }, text: async () => body === undefined ? "" : JSON.stringify(body) });
  const error = (status, code, reason) => reply(status, { error: { code, message: "refused", ...(reason ? { reason } : {}) } });
  const fetch = async (url, init) => {
    if (s.delay) await new Promise((done, fail) => { const t = setTimeout(done, s.delay); init.signal.addEventListener("abort", () => { clearTimeout(t); fail(Object.assign(new Error("aborted"), { name: "AbortError" })); }); });
    if (s.down) throw new Error("net::ERR_CONNECTION_REFUSED");
    assert.equal(init.redirect, "error");
    const { pathname } = new URL(url);
    s.log.push(init.method + " " + pathname);
    const body = init.body ? JSON.parse(init.body) : undefined;
    const auth = (init.headers.authorization ?? "").replace("Bearer ", "");
    if (pathname === "/v1/compat") return reply(200, { service: "riftlab", api: 1, revision: s.revision, minimum_desktop: s.minimum });
    if (pathname === "/v1/auth/login") {
      const user = s.users[body.username];
      if (!user || user.password !== body.password) return error(401, "invalid_credentials");
      const device = body.device_id && s.devices.get(body.device_id) === user.id ? body.device_id : "d" + (++s.counter);
      s.devices.set(device, user.id);
      return reply(200, issue(user.id, device, "f" + s.counter));
    }
    if (pathname === "/v1/auth/register") {
      if (body.invitation !== "rli_valid") return error(400, "invalid_request");
      s.users[body.username] = { id: "u-" + body.username, password: body.password, status: "active" };
      s.groups[0].members.push("u-" + body.username);
      const device = "d" + (++s.counter); s.devices.set(device, "u-" + body.username);
      return reply(201, issue("u-" + body.username, device, "f" + s.counter));
    }
    if (pathname === "/v1/auth/refresh") {
      s.refreshCalls++;
      const row = s.refreshes.get(body.refresh_token);
      if (!row) return error(401, "invalid_token");
      if (!s.devices.has(row.device)) return error(401, "invalid_token", "device_revoked");
      if (row.revoked) return error(401, "invalid_token", row.revoked);
      if (row.rotated) { for (const r of s.refreshes.values()) if (r.family === row.family) r.revoked = "refresh_replay"; return error(401, "invalid_token", "refresh_replay"); }
      row.rotated = true;
      return reply(200, issue(row.user, row.device, row.family));
    }
    const session = s.sessions.get(auth);
    if (!session || session.expires < Date.now() || !s.devices.has(session.device)) return error(401, "invalid_token");
    const user = Object.values(s.users).find(u => u.id === session.user);
    if (pathname === "/v1/auth/logout") { for (const r of s.refreshes.values()) if (r.family === session.family) r.revoked = "session_revoked"; s.sessions.delete(auth); return reply(204); }
    if (pathname === "/v1/me/password") {
      if (body.current_password !== user.password) return error(401, "invalid_credentials");
      user.password = body.new_password;
      for (const r of s.refreshes.values()) if (r.user === user.id) r.revoked = "password_changed";
      for (const [key, value] of s.sessions) if (value.user === user.id) s.sessions.delete(key);
      return reply(200, { sessions_revoked: 1 });
    }
    if (pathname === "/v1/me") return reply(200, { id: session.user, username: "alice", display_name: "Alice", password_change_required: false, device_id: session.device });
    if (pathname === "/v1/groups") return reply(200, { groups: s.groups.filter(g => g.members.includes(session.user)).map(({ id, name, role }) => ({ id, name, role })) });
    if (pathname === "/v1/me/accounts") return reply(200, { accounts: s.claims });
    const groupMatch = pathname.match(/^\/v1\/groups\/([^/]+)(\/.*)?$/);
    if (groupMatch) {
      const group = s.groups.find(g => g.id === groupMatch[1] && g.members.includes(session.user));
      if (!group) return error(404, "not_found");
      if (groupMatch[2] === "/accounts") return reply(200, { accounts: s.accounts[group.id] });
      const view = groupMatch[2]?.match(/^\/accounts\/([^/]+)(\/.*)$/);
      if (view) {
        if (!s.accounts[group.id].some(a => a.id === view[1] && a.status === "tracked")) return error(404, "not_found");
        return reply(200, { account: { id: view[1] }, data: { served: view[2], account: view[1], matches: [{ match_id: "NA1_1" }, { match_id: "NA1_2" }] } });
      }
    }
    return error(404, "not_found");
  };
  return { s, fetch };
}

const cipher = { available: () => true, encrypt: plain => Buffer.from([...Buffer.from(plain)].map(b => b ^ 0x5a)), decrypt: data => Buffer.from([...data].map(b => b ^ 0x5a)).toString() };
const device = () => ({ label: "Synthetic PC", platform: "windows" });

function manager(directory, server, extra = {}) {
  const calls = [];
  const local = async (method, path) => {
    calls.push(method + " " + path);
    if (path === "/workspace") return { bookmarks: [{ match_id: "NA1_2" }], favorites: [], preferences: {} };
    if (path === "/settings") return { riot_id: "Local Owner#PC", roles: ["BOTTOM"], champions: ["Jhin"] };
    return { local: path };
  };
  const timers = [];
  const m = new ConnectionManager({ configPath: join(directory, "connection.json"), vault: new SessionVault(join(directory, "credentials"), cipher),
    fetchFor: () => server.fetch, local, tailscaleUp: () => true, device, localArchive: async () => true,
    schedule: (fn, ms) => { timers.push({ fn, ms }); return timers.length; }, unschedule: () => undefined, ...extra });
  return { m, calls, timers };
}

// ------------------------------------------------------------------------------------------ addresses
test("server addresses require HTTPS except explicitly allowed loopback, and are bare origins", () => {
  assert.equal(parseServerAddress("riftlab.example.ts.net").origin, "https://riftlab.example.ts.net");
  assert.equal(parseServerAddress("https://100.101.102.103:8443/").tailnet, true);
  for (const bad of ["", "   ", "ftp://x", "https://user:pw@host", "https://host/path", "https://host/?q=1", "https://host#x", "https://ho st", 42]) {
    assert.equal(parseServerAddress(bad).ok, false, String(bad));
  }
  assert.equal(parseServerAddress("http://riftlab.example.ts.net").code, "https_required");
  assert.equal(parseServerAddress("http://192.168.1.10:8773").code, "https_required");
  assert.equal(parseServerAddress("http://127.0.0.1:18773").code, "loopback_opt_in");
  const tunnel = parseServerAddress("http://127.0.0.1:18773", { allowLoopbackHttp: true });
  assert.ok(tunnel.ok && tunnel.insecure && tunnel.loopback);
  assert.ok(isLoopback("localhost") && isLoopback("127.8.0.1") && isLoopback("[::1]") && !isLoopback("127.0.0.1.evil.com"));
  assert.equal(parseServerAddress("http://127.0.0.1.evil.com", { allowLoopbackHttp: true }).code, "https_required");
  assert.ok(safeApiPath("/v1/me") && !safeApiPath("/v1/../admin") && !safeApiPath("/admin") && !safeApiPath("/v1//x"));
});

test("network and API failures become specific diagnoses", () => {
  const ctx = { tailnet: false };
  assert.equal(classifyNetworkError(new Error("net::ERR_CERT_AUTHORITY_INVALID"), ctx).kind, "tls");
  assert.match(classifyNetworkError(new Error("net::ERR_CERT_DATE_INVALID"), ctx).message, /expired/);
  assert.match(classifyNetworkError(new Error("net::ERR_CERT_COMMON_NAME_INVALID"), ctx).message, /does not match/);
  assert.equal(classifyNetworkError(new Error("net::ERR_CONNECTION_REFUSED"), ctx).kind, "unreachable");
  assert.equal(classifyNetworkError(new Error("net::ERR_NAME_NOT_RESOLVED"), ctx).kind, "dns");
  assert.equal(classifyNetworkError(new Error("net::ERR_CONNECTION_TIMED_OUT"), { tailnet: true, tailscaleUp: false }).kind, "tailscale_disconnected");
  assert.equal(classifyNetworkError(new Error("net::ERR_CONNECTION_REFUSED"), { tailnet: true, tailscaleUp: true }).kind, "unreachable");
  assert.equal(classifyNetworkError(Object.assign(new Error("x"), { name: "AbortError" }), ctx).kind, "cancelled");
  assert.ok(tailscaleInterfaceUp({ Tailscale: [{ address: "100.101.1.2", family: "IPv4" }] }));
  assert.ok(!tailscaleInterfaceUp({ Ethernet: [{ address: "192.168.1.2", family: "IPv4" }], cgnat: [{ address: "100.63.0.1", family: "IPv4" }] }));
  assert.equal(classifyApiError(401, { error: { code: "invalid_credentials" } }).kind, "invalid_credentials");
  assert.equal(classifyApiError(401, { error: { code: "invalid_token", reason: "device_revoked" } }).kind, "device_revoked");
  assert.equal(classifyApiError(401, { error: { code: "invalid_token", reason: "refresh_replay" } }).kind, "session_revoked");
  assert.equal(classifyApiError(401, { error: { code: "invalid_token" } }).kind, "signed_out");
  assert.match(classifyApiError(405, { error: { code: "method_not_allowed", message: "Method not allowed." } }).message, /update Draftweaver/);
  assert.equal(classifyApiError(403, { error: { code: "password_change_required" } }).kind, "password_change_required");
  assert.equal(classifyApiError(429, { error: { code: "rate_limited" } }, 7).extra.retryAfter, 7);
});

// ------------------------------------------------------------------------------------------ remote client
function client(server, persisted = []) {
  return new RemoteClient({ origin: "https://riftlab.test", fetch: server.fetch, persist: (token, who) => persisted.push([token, who]) });
}

test("compatibility is checked before sign-in", async () => {
  await assert.doesNotReject(client(fakeServer()).compat());
  await assert.rejects(client(fakeServer({ revision: 1 })).compat(), { kind: "incompatible" });
  await assert.rejects(client(fakeServer({ minimum: "9.0.0" })).compat(), { kind: "incompatible" });
  const other = { fetch: async () => ({ status: 200, headers: { get: () => null }, text: async () => JSON.stringify({ hello: "world" }) }) };
  await assert.rejects(client(other).compat(), { kind: "not_riftlab" });
  const html = { fetch: async () => ({ status: 404, headers: { get: () => null }, text: async () => "<html>" }) };
  await assert.rejects(client(html).compat(), { kind: "not_riftlab" });
  const redirect = { fetch: async () => { throw new TypeError("fetch failed: redirect mode is set to error"); } };
  await assert.rejects(client(redirect).compat(), { kind: "server" });
});

test("login keeps the access token in memory and persists only the refresh token", async () => {
  const server = fakeServer(), persisted = [];
  const c = client(server, persisted);
  await assert.rejects(c.login("alice", "wrong password here", device()), { kind: "invalid_credentials" });
  assert.equal(persisted.length, 0);
  await c.login("alice", "correct horse battery 42", device());
  assert.equal(persisted.length, 1);
  assert.match(persisted[0][0], /^rlr_/);
  assert.ok(!JSON.stringify(persisted).includes("rla_") && !JSON.stringify(persisted).includes("battery"));
  assert.equal((await c.request("GET", "/v1/me")).username, "alice");
});

test("concurrent requests during an expired access token share one refresh (no replay)", async () => {
  const server = fakeServer(), persisted = [];
  let now = Date.now();
  const c = new RemoteClient({ origin: "https://riftlab.test", fetch: server.fetch, persist: (t, w) => persisted.push([t, w]), now: () => now });
  await c.login("alice", "correct horse battery 42", device());
  now += 20 * 60_000;  // access token is past its lifetime
  const results = await Promise.all(Array.from({ length: 8 }, () => c.request("GET", "/v1/me")));
  assert.equal(results.length, 8);
  assert.equal(server.s.refreshCalls, 1);
  assert.equal(c.refreshCount, 1);
  for (const r of server.s.refreshes.values()) assert.notEqual(r.revoked, "refresh_replay");
});

test("a server-rejected access token is refreshed once and retried once", async () => {
  const server = fakeServer();
  const c = client(server);
  await c.login("alice", "correct horse battery 42", device());
  server.s.sessions.clear();  // server forgot the access tokens (e.g. expired early)
  await Promise.all([c.request("GET", "/v1/me"), c.request("GET", "/v1/groups"), c.request("GET", "/v1/me/accounts")]);
  assert.equal(server.s.refreshCalls, 1);
});

test("revoked devices end the session, clear stored material and never re-authenticate silently", async () => {
  const server = fakeServer(), persisted = [], ended = [];
  const c = new RemoteClient({ origin: "https://riftlab.test", fetch: server.fetch, persist: (t, w) => persisted.push([t, w]), onSignedOut: e => ended.push(e.kind) });
  await c.login("alice", "correct horse battery 42", device());
  server.s.devices.clear();
  server.s.sessions.clear();
  await assert.rejects(c.request("GET", "/v1/me"), { kind: "device_revoked" });
  assert.deepEqual(ended, ["device_revoked"]);
  assert.deepEqual(persisted.at(-1), [null, null]);
  const before = server.s.log.length;
  await assert.rejects(c.request("GET", "/v1/me"), { kind: "signed_out" });
  assert.equal(server.s.log.length, before, "no network call after the session ended");
});

test("timeouts, cancellation and connection loss are distinct errors", async () => {
  const server = fakeServer();
  const c = new RemoteClient({ origin: "https://riftlab.test", fetch: server.fetch, persist: () => undefined, timeoutMs: 50 });
  await c.login("alice", "correct horse battery 42", device());
  server.s.delay = 500;
  await assert.rejects(c.request("GET", "/v1/me"), { kind: "timeout" });
  const slow = new RemoteClient({ origin: "https://riftlab.test", fetch: server.fetch, persist: () => undefined, timeoutMs: 5000 });
  server.s.delay = 0;
  await slow.login("alice", "correct horse battery 42", device());
  server.s.delay = 500;
  const pending = slow.request("GET", "/v1/me");
  setTimeout(() => slow.cancelAll(), 20);
  await assert.rejects(pending, { kind: "cancelled" });
  server.s.delay = 0;
  server.s.down = true;
  await assert.rejects(slow.request("GET", "/v1/me"), { kind: "unreachable" });
});

// ------------------------------------------------------------------------------------------ vault
test("the vault stores only ciphertext, scoped per server, and refuses without OS encryption", () => {
  const directory = mkdtempSync(join(tmpdir(), "rl-vault-"));
  const vault = new SessionVault(directory, cipher);
  const token = "rlr_" + "S".repeat(43);
  assert.ok(vault.save("https://a.test", { refreshToken: token, userId: "u1", deviceId: "d1" }));
  const files = readdirSync(directory);
  assert.equal(files.length, 1);
  assert.ok(!readFileSync(join(directory, files[0]), "utf8").includes(token));
  assert.equal(vault.load("https://a.test").refreshToken, token);
  assert.equal(vault.load("https://b.test"), null, "credentials are scoped to their server");
  writeFileSync(join(directory, files[0]), "{corrupt");
  assert.equal(vault.load("https://a.test"), null);
  assert.equal(readdirSync(directory).length, 0, "unreadable material is removed");
  const off = new SessionVault(directory, { ...cipher, available: () => false });
  assert.equal(off.save("https://a.test", { refreshToken: token, userId: null, deviceId: null }), false);
  assert.equal(readdirSync(directory).length, 0);
});

// ------------------------------------------------------------------------------------------ providers
test("private data stays local; local-archive screens are reported, never substituted", async () => {
  for (const path of ["/workspace", "/training", "/live/state", "/live/overlay", "/assets/meta", "/health"]) {
    assert.equal(sourceOf({ method: "GET", path }), "private", path);
  }
  assert.equal(sourceOf({ method: "GET", path: "/analytics" }), "server");
  const localCalls = [];
  const context = { selection: { group: "g", account: "a", riotId: "Owner#TEST" },
    local: async (m, p) => { localCalls.push(p); return { bookmarks: [{ match_id: "NA1_2" }], favorites: [] }; },
    remote: async () => { throw Object.assign(new Error("down"), { kind: "unreachable" }); } };
  await assert.rejects(remoteProvider({ method: "GET", path: "/analytics?queue=420" }, context), { kind: "unreachable" });
  assert.deepEqual(localCalls, [], "a remote failure never falls back to local analytics");
  for (const path of ["/players", "/players/pl-1", "/history/NA1_1", "/duo/discover", "/exports", "/team/x/roles", "/sync"]) {
    await assert.rejects(remoteProvider({ method: path === "/sync" || path.endsWith("roles") || path.endsWith("discover") || path === "/exports" ? "POST" : "GET", path }, context), { kind: "unavailable" }, path);
  }
  await assert.rejects(remoteProvider({ method: "GET", path: "/matches?block_id=1" }, context), { kind: "unavailable" });
  await assert.rejects(remoteProvider({ method: "GET", path: "/analytics" }, { ...context, selection: null }), { kind: "not_found" });
});

test("the remote provider maps every analytics screen to the selected group and account", async () => {
  const seen = [];
  const context = { selection: { group: "g-1", account: "a-1", riotId: "Owner#TEST" },
    local: async p => ({ bookmarks: [{ match_id: "NA1_2" }], favorites: [{ kind: "champion", key: "Jhin" }], roles: ["BOTTOM"], champions: [] }),
    remote: async (m, p) => { seen.push(m + " " + p); return { data: { matches: [{ match_id: "NA1_1" }, { match_id: "NA1_2" }], members: ["m"], groups: ["g"], match: { match_id: "NA1_2" } } }; } };
  const v = "/v1/groups/g-1/accounts/a-1";
  const cases = [
    ["/analytics?queue=420&role=BOTTOM&from=bad", `GET ${v}/views/analytics?queue=420&role=BOTTOM`],
    ["/matches?limit=6", `GET ${v}/views/explorer?limit=6`],
    ["/matches?bookmarked=true&limit=200", `GET ${v}/views/explorer?limit=200&ids=NA1_2`],
    ["/matches/NA1_2", `GET ${v}/views/matches/NA1_2`],
    ["/champions/Jhin?queue=420", `GET ${v}/views/champions/Jhin?queue=420`],
    ["/records?role=BOTTOM", `GET ${v}/views/records?role=BOTTOM`],
    ["/sessions?ranked=true", `GET ${v}/views/sessions?ranked=true`],
    ["/activity", `GET ${v}/views/activity`],
    ["/search?q=jhin", `GET ${v}/views/search?q=jhin`],
    ["/duo?queue=420&recent=true&min_games=5", `GET ${v}/duo?queue=420&min_games=5&days=90`],
    ["/duo?queue=440&recent=false&min_games=3", `GET ${v}/duo?queue=440&min_games=3`],
    ["/team", `GET ${v}/team`],
    ["/team/groups?queue=440&days=30", `GET ${v}/team?queue=440&days=30`],
    ["/team/pairs?queue=440&left=self&right=m1", `GET ${v}/views/team/pairs?left=self&right=m1&queue=440`],
    ["/team/self?queue=420&mode=all&cohort=self", `GET ${v}/views/team/members/self?queue=420&mode=all&cohort=self`],
    ["/coverage", `GET ${v}/views/status`],
  ];
  for (const [path, expected] of cases) {
    seen.length = 0;
    await remoteProvider({ method: "GET", path }, context);
    assert.equal(seen[0], expected, path);
  }
  seen.length = 0;
  await remoteProvider({ method: "POST", path: "/team/explore", body: { members: [1, 2, 3, 4, 5] } }, context);
  assert.equal(seen[0], `POST ${v}/views/team/explore`);
  const page = await remoteProvider({ method: "GET", path: "/matches?limit=6" }, context);
  assert.deepEqual(page.matches.map(r => r.bookmarked), [false, true], "local bookmarks merged into server pages");
  const settings = await remoteProvider({ method: "GET", path: "/settings" }, context);
  assert.equal(settings.riot_id, "Owner#TEST");
  assert.equal(settings.source, "server");
});

// ------------------------------------------------------------------------------------------ connection manager
test("first launch, sign-in, restart with a stored session, logout and server change", async () => {
  const directory = mkdtempSync(join(tmpdir(), "rl-conn-"));
  const server = fakeServer();
  const first = manager(directory, server);
  await first.m.init();
  assert.equal(first.m.state().mode, "unset");
  const bad = await first.m.setServer("http://riftlab.example.ts.net", false);
  assert.equal(bad.ok, false);
  assert.equal(bad.diagnosis.kind, "https_required");
  const saved = await first.m.setServer("https://riftlab.test", false);
  assert.ok(saved.ok);
  assert.equal(first.m.state().status, "signed_out");
  await assert.rejects(first.m.login("alice", "nope nope nope"), { kind: "invalid_credentials" });
  const state = await first.m.login("alice", "correct horse battery 42");
  assert.equal(state.status, "online");
  assert.deepEqual(state.selection, { group: "g-alpha", account: "a-own", riotId: "Synthetic Owner#TEST", region: "americas" }, "main account first");
  const config = readFileSync(join(directory, "connection.json"), "utf8");
  assert.ok(!config.includes("rlr_") && !config.includes("rla_") && !config.includes("battery"), "config holds no secrets");

  const restarted = manager(directory, server);
  await restarted.m.init();
  assert.equal(restarted.m.state().status, "online", "session restored after restart");
  assert.equal(restarted.m.state().selection.account, "a-own");
  const answer = await restarted.m.data("GET", "/analytics?queue=420");
  assert.equal(answer.source, "server");
  assert.equal(answer.data.served, "/views/analytics");

  const generation = restarted.m.generation;
  await restarted.m.logout();
  assert.equal(restarted.m.state().status, "signed_out");
  assert.ok(restarted.m.generation > generation);
  assert.equal(readdirSync(join(directory, "credentials")).length, 0, "logout removes local session material");
  const again = manager(directory, server);
  await again.m.init();
  assert.equal(again.m.state().status, "signed_out", "no silent re-authentication after logout");

  await again.m.login("alice", "correct horse battery 42");
  const other = fakeServer();
  const switched = manager(directory, other);
  await switched.m.init();
  await switched.m.setServer("https://other.test", false);
  assert.equal(switched.m.state().status, "signed_out");
  assert.equal(readdirSync(join(directory, "credentials")).length, 0, "changing server clears the old server's session");
});

test("account switching bumps the generation and drops responses from the old context", async () => {
  const directory = mkdtempSync(join(tmpdir(), "rl-switch-"));
  const server = fakeServer();
  const { m } = manager(directory, server);
  await m.init();
  await m.setServer("https://riftlab.test", false);
  await m.login("alice", "correct horse battery 42");
  server.s.delay = 80;
  const pending = m.data("GET", "/analytics");
  await new Promise(done => setTimeout(done, 10));
  server.s.delay = 0;
  await m.select("g-alpha", "a-friend");
  await assert.rejects(pending, error => ["context_changed", "cancelled"].includes(error.kind));
  assert.equal((await m.data("GET", "/analytics")).data.account, "a-friend");
});

test("removed group membership clears the selection and explains why", async () => {
  const directory = mkdtempSync(join(tmpdir(), "rl-removed-"));
  const server = fakeServer();
  const { m } = manager(directory, server);
  await m.init();
  await m.setServer("https://riftlab.test", false);
  await m.login("alice", "correct horse battery 42");
  server.s.groups[0].members = [];
  await assert.rejects(m.data("GET", "/analytics"), error => ["membership_removed", "not_found"].includes(error.kind));
  const state = m.state();
  assert.equal(state.selection, null);
  assert.equal(state.notice.kind, "membership_removed");
  await assert.rejects(m.data("GET", "/analytics"), { kind: "not_found" });
});

test("a group with no tracked League account keeps its identity and the user's role (fresh server)", async () => {
  const directory = mkdtempSync(join(tmpdir(), "rl-empty-"));
  const server = fakeServer();
  server.s.accounts["g-alpha"] = [];
  server.s.claims = [];
  server.s.groups[0].name = "Our group";
  const { m } = manager(directory, server);
  await m.init();
  await m.setServer("https://riftlab.test", false);
  let state = await m.login("alice", "correct horse battery 42");
  assert.equal(state.selection, null);                       // nothing to view yet ...
  assert.deepEqual(state.group, { id: "g-alpha", name: "Our group", role: "admin" });  // ... but the group and role stay
  assert.equal(state.role, "admin");
  assert.deepEqual(state.accounts, []);
  await assert.rejects(m.data("GET", "/analytics"), { kind: "not_found" });  // analytics need an account, administration does not
  assert.equal(m.state().role, "admin");

  // The administrator adds the first account; until the server tracks it nothing is selected, and no account is invented.
  server.s.accounts["g-alpha"].push({ id: "a-first", riot_id: "First Player#TEST", region: "americas", status: "requested", ownership: "unclaimed" });
  state = await m.refreshIdentity();
  assert.equal(state.selection, null);
  assert.equal(state.role, "admin");
  assert.equal(state.accounts.length, 1);
  const generation = state.generation;
  server.s.accounts["g-alpha"][0].status = "tracked";
  state = await m.refreshIdentity();
  assert.equal(state.selection.account, "a-first");
  assert.equal(state.group.id, "g-alpha");
  assert.ok(state.generation > generation);                   // renderer drops old data when the first account appears
  assert.equal((await m.data("GET", "/analytics")).data.account, "a-first");

  // The group is remembered across restarts even before any account existed.
  server.s.accounts["g-alpha"] = [];
  const second = manager(directory, server).m;
  await second.init();
  assert.equal(second.state().group.id, "g-alpha");
  assert.equal(second.state().role, "admin");
  assert.equal(second.state().selection, null);
});

test("a member of a group with no tracked account sees the group with the member role, never admin", async () => {
  const directory = mkdtempSync(join(tmpdir(), "rl-empty-member-"));
  const server = fakeServer();
  server.s.groups = [{ id: "g-alpha", name: "Alpha", role: "member", members: ["u-alice"] },
                     { id: "g-beta", name: "Beta", role: "admin", members: ["u-alice"] }];
  server.s.accounts = { "g-alpha": [], "g-beta": [] };
  server.s.claims = [];
  const { m } = manager(directory, server);
  await m.init();
  await m.setServer("https://riftlab.test", false);
  let state = await m.login("alice", "correct horse battery 42");
  assert.equal(state.group.id, "g-alpha");
  assert.equal(state.role, "member");
  // Switching groups switches the role with it, without needing an account in either group.
  state = await m.select("g-beta");
  assert.equal(state.role, "admin");
  assert.equal(state.selection, null);
  state = await m.select("g-alpha");
  assert.equal(state.role, "member");
});

test("connection loss goes offline with bounded backoff, and reconnection restores", async () => {
  const directory = mkdtempSync(join(tmpdir(), "rl-offline-"));
  const server = fakeServer();
  const { m, timers } = manager(directory, server);
  await m.init();
  await m.setServer("https://riftlab.test", false);
  await m.login("alice", "correct horse battery 42");
  const refreshed = m.state().lastRefresh;
  server.s.down = true;
  await assert.rejects(m.data("GET", "/analytics"), { kind: "unreachable" });
  assert.equal(m.state().status, "offline");
  assert.equal(m.state().lastRefresh, refreshed, "the last successful refresh time is kept");
  await assert.rejects(m.data("GET", "/records"), { kind: "offline" });
  for (let i = 0; i < 20 && timers.length; i++) { const t = timers.shift(); await t.fn(); }
  assert.deepEqual(m.state().reconnect, null);
  assert.equal(m.state().status, "offline", "retries stop after the bounded schedule");
  server.s.down = false;
  await m.reconnect();
  assert.equal(m.state().status, "online");
  assert.ok((await m.data("GET", "/analytics")).data);
});

test("there is no standalone mode: match data needs the server, and an old standalone setup returns to its server", async () => {
  const directory = mkdtempSync(join(tmpdir(), "rl-no-standalone-"));
  const { m, calls } = manager(directory, fakeServer());
  await m.init();
  assert.equal(m.state().mode, "unset");
  await assert.rejects(m.data("GET", "/analytics?queue=420"), e => e.kind === "signed_out");
  assert.ok(!calls.includes("GET /analytics?queue=420"), "never answered from the local archive");
  assert.ok((await m.data("GET", "/workspace")).data, "private data still works");

  const old = mkdtempSync(join(tmpdir(), "rl-was-standalone-"));
  writeFileSync(join(old, "connection.json"), JSON.stringify({ version: 1, mode: "standalone", server: { origin: "https://riftlab.test", allowLoopbackHttp: false }, devices: {}, selections: {} }));
  const again = manager(old, fakeServer()).m;
  await again.init();
  assert.equal(again.state().mode, "connected");
  writeFileSync(join(old, "connection.json"), JSON.stringify({ version: 1, mode: "standalone", server: null, devices: {}, selections: {} }));
  const bare = manager(old, fakeServer()).m;
  await bare.init();
  assert.equal(bare.state().mode, "unset");
});

test("password change signs in again with the new password; the old refresh token is dead", async () => {
  const directory = mkdtempSync(join(tmpdir(), "rl-m4-"));
  const server = fakeServer();
  const { m } = manager(directory, server);
  await m.init();
  await m.setServer("https://riftlab.example.ts.net", false);
  await m.login("alice", "correct horse battery 42");
  const oldToken = [...server.s.refreshes.keys()].at(-1);
  const before = m.generation;
  await assert.rejects(m.changePassword("wrong password", "another long passphrase 7"), e => e.kind === "invalid_credentials");
  assert.equal(m.state().status, "online");
  const state = await m.changePassword("correct horse battery 42", "another long passphrase 7");
  assert.equal(state.status, "online");
  assert.equal(state.user.username, "alice");
  assert.equal(state.notice, null);
  assert.ok(m.generation > before);
  assert.equal(server.s.refreshes.get(oldToken).revoked, "password_changed");
  const files = readdirSync(join(directory, "credentials"));
  assert.equal(files.length, 1);
  const stored = readFileSync(join(directory, "credentials", files[0]));
  for (const secret of ["correct horse", "another long", oldToken]) assert.ok(!stored.includes(secret) && !readFileSync(join(directory, "connection.json"), "utf8").includes(secret));
});

test("renderer IPC allowlists: no auth endpoints, no password endpoint, no path tricks", () => {
  for (const [method, path] of [["POST", "/v1/auth/login"], ["POST", "/v1/auth/refresh"], ["POST", "/v1/me/password"], ["GET", "/v1/groups/g/accounts/a/views/analytics"],
    ["GET", "/v1/groups/../me"], ["DELETE", "/v1/me"], ["GET", "https://evil/v1/me"], ["GET", "/v1/me/accounts/link"], ["POST", "/v1/me/accounts/link/x"], ["GET", "/v1/groups/g/audit?limit=5&x=1"], ["PUT", "/v1/me"]]) {
    assert.equal(remoteAllowed(method, path), false, method + " " + path);
  }
  for (const [method, path] of [["GET", "/v1/me"], ["GET", "/v1/me/devices"], ["POST", "/v1/groups/g-1/invitations"], ["GET", "/v1/groups/g/audit?limit=100"],
    ["POST", "/v1/groups/g/claims/c_1/verify"], ["PATCH", "/v1/groups/g/members/u-2"], ["POST", "/v1/me/accounts/link"]]) {
    assert.equal(remoteAllowed(method, path), true, method + " " + path);
  }
  assert.ok(dataRequestAllowed("GET", "/analytics?queue=420") && dataRequestAllowed("GET", "/settings?scope=local"));
  for (const [method, path] of [["DELETE", "/workspace"], ["GET", "/../secret"], ["GET", "/v1/me"], ["GET", "/matches\\x"], ["PUT", "/workspace"]]) {
    assert.equal(dataRequestAllowed(method, path), false, method + " " + path);
  }
});

test("test-mode certificate pin waives only the authority: expiry and host name are still enforced", async t => {
  const { execFileSync } = await import("node:child_process");
  const { createHash, X509Certificate } = await import("node:crypto");
  const { pinVerdict } = await import("../riftlab/desktop/pin.ts");
  const openssl = process.env.OPENSSL ?? "openssl";
  try { execFileSync(openssl, ["version"]); } catch { t.skip("openssl not available"); return; }
  const directory = mkdtempSync(join(tmpdir(), "rl-pin-"));
  const make = (name, san, dates) => {
    execFileSync(openssl, ["req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-keyout", join(directory, name + ".key"),
      "-out", join(directory, name + ".pem"), "-subj", "/CN=RiftLab synthetic test", "-addext", "subjectAltName=" + san, ...dates], { stdio: "ignore" });
    const pem = readFileSync(join(directory, name + ".pem"), "utf8");
    const pin = "sha256/" + createHash("sha256").update(new X509Certificate(pem).raw).digest("base64");
    return { pem, pin };
  };
  const good = make("good", "IP:127.0.0.1", ["-days", "2"]);
  const expired = make("expired", "IP:127.0.0.1", ["-not_before", "20240101000000Z", "-not_after", "20250101000000Z"]);
  const named = make("named", "DNS:riftlab.example.ts.net", ["-days", "2"]);
  const ask = (cert, hostname, errorCode = -202) => ({ hostname, errorCode, certificate: { fingerprint: cert.pin, data: cert.pem } });
  assert.equal(pinVerdict(ask(good, "127.0.0.1"), good.pin), 0);
  assert.equal(pinVerdict(ask(good, "127.0.0.1"), named.pin), -3);              // not the pinned certificate: Chromium decides
  assert.equal(pinVerdict(ask(expired, "127.0.0.1"), expired.pin), -201);       // pinned but expired
  assert.equal(pinVerdict(ask(named, "127.0.0.1"), named.pin), -200);           // pinned but for another host
  assert.equal(pinVerdict(ask(named, "riftlab.example.ts.net"), named.pin), 0);
  assert.equal(pinVerdict(ask(good, "127.0.0.1", -201), good.pin), -201);       // other Chromium errors are never waived
  assert.equal(pinVerdict({ hostname: "127.0.0.1", errorCode: -202, certificate: { fingerprint: good.pin, data: "garbage" } }, good.pin), -2);
});
