// M5 desktop logic: post-game detection and reporting, local goal evaluation, renderer allowlist.
// Run: node --test tests/test_postgame.mjs
import assert from "node:assert/strict";
import test from "node:test";
import {
  PostGameWatcher, cleanPrefs, finishedSessions, gameActive, mapAccount, outcomeOf, postGameBody,
} from "../riftlab/desktop/postgame.ts";
import { evaluateGoals, goalsFor } from "../riftlab/desktop/goals.ts";
import { remoteAllowed } from "../riftlab/desktop/allowlist.ts";

const NOW = Date.UTC(2026, 11, 4, 18, 0, 0);
const session = (over = {}) => ({ id: "s1", state: "awaiting_result", riot_id: "Synthetic Owner#TEST", start_wall_ms: NOW - 40 * 60_000,
  end_game_time: 1834.6, practice: false, simulated: false, ...over });
const claims = [
  { account: "a-friend", group: "g-alpha", riot_id: "Synthetic Friend#TEST", status: "verified", main: false },
  { account: "a-own", group: "g-alpha", riot_id: "Synthetic Owner#TEST", status: "verified", main: true },
  { account: "a-pending", group: "g-alpha", riot_id: "Pending Smurf#TEST", status: "pending", main: false },
];

test("only finished, recent, real games of a known account are reported", () => {
  const sessions = [session(), session({ id: "practice", practice: true }), session({ id: "sim", simulated: true }),
    session({ id: "live", state: "active" }), session({ id: "old", start_wall_ms: NOW - 7 * 3600_000 }),
    session({ id: "anon", riot_id: null }), session({ id: "done-before" })];
  const ids = finishedSessions(sessions, new Set(["done-before"]), NOW).map(s => s.id);
  assert.deepEqual(ids, ["s1"]);
  assert.deepEqual(finishedSessions(sessions, new Set(), NOW, { allowSimulated: true }).map(s => s.id).sort(), ["done-before", "s1", "sim"]);
});

test("the played account maps to the caller's own verified link only, case- and width-insensitively", () => {
  assert.deepEqual(mapAccount("synthetic owner#test", claims), { group: "g-alpha", account: "a-own" });
  assert.deepEqual(mapAccount("Ｓynthetic Owner#TEST", claims), { group: "g-alpha", account: "a-own" });  // NFKC
  assert.equal(mapAccount("Pending Smurf#TEST", claims), null);  // unverified claims never count
  assert.equal(mapAccount("Someone Else#EUW", claims), null);
});

test("the request carries only group, account, start and duration", () => {
  const body = postGameBody(session(), { group: "g-alpha", account: "a-own" });
  assert.deepEqual(body, { group: "g-alpha", account: "a-own", game_start_ms: NOW - 40 * 60_000, duration_s: 1835 });
  assert.equal(JSON.stringify(body).includes("#"), false, "no Riot ID is sent");
  assert.equal("duration_s" in postGameBody(session({ end_game_time: 12 }), { group: "g", account: "a" }), false);
});

test("outcomes: verified match, not yet available, failure, waiting", () => {
  const t = { group: "g", account: "a" };
  assert.deepEqual(outcomeOf({ state: "done", result: { status: "verified", match_id: "NA1_1" } }, t), { kind: "ready", matchId: "NA1_1", ...t });
  assert.deepEqual(outcomeOf({ state: "done", result: { status: "not_yet_available" } }, t), { kind: "unavailable" });
  assert.equal(outcomeOf({ state: "failed", error: { message: "x" } }, t).kind, "failed");
  assert.equal(outcomeOf({ state: "waiting_for_riot" }, t).kind, "waiting");
  assert.deepEqual(cleanPrefs({ enabled: false, autoOpen: "yes" }), { enabled: false, notify: true, autoOpen: false });
  assert.equal(gameActive({ session: { state: "active" } }), true);
  assert.equal(gameActive({ session: { state: "awaiting_result" } }), false);
});

function harness({ status = "online", prefs = { enabled: true, notify: true, autoOpen: false } } = {}) {
  const h = { sessions: [session()], live: { session: null }, requests: {}, posted: [], events: [], reported: new Set(), now: NOW };
  h.watcher = new PostGameWatcher({
    local: async path => path === "/live/sessions" ? h.sessions : h.live,
    api: async (method, path, body) => {
      if (method === "POST" && path === "/v1/sync/post-game") { h.posted.push(body); return { request: "r1", joined_existing: false }; }
      if (method === "GET" && path.startsWith("/v1/sync/requests/")) return h.requests[path.split("/").pop()] ?? { state: "queued" };
      throw new Error("unexpected " + method + " " + path);
    },
    connection: () => ({ mode: "connected", status, claims, selection: { group: "g-alpha", account: "a-friend" } }),
    prefs: () => prefs, reported: h.reported, notify: e => h.events.push(e), now: () => h.now,
  });
  return h;
}

test("watcher reports once, follows the request, and holds the notification while a game is running", async () => {
  const h = harness();
  await h.watcher.tick();
  assert.equal(h.posted.length, 1);
  assert.equal(h.posted[0].account, "a-own", "the account that played, not the one selected in the UI (a-friend)");
  await h.watcher.tick();
  assert.equal(h.posted.length, 1, "never reported twice");
  h.requests.r1 = { state: "done", result: { status: "verified", match_id: "NA1_42" } };
  h.live = { session: { state: "active" } };  // the next game has already started
  await h.watcher.tick();
  assert.deepEqual(h.events.map(e => e.kind), ["submitted"], "no ready notification during a game");
  h.live = { session: null };
  await h.watcher.tick();
  const ready = h.events.at(-1);
  assert.equal(ready.kind, "ready");
  assert.equal(ready.matchId, "NA1_42");
});

test("watcher does nothing when disabled, offline or in standalone mode", async () => {
  for (const h of [harness({ prefs: { enabled: false, notify: true, autoOpen: false } }), harness({ status: "offline" })]) {
    await h.watcher.tick();
    assert.equal(h.posted.length, 0);
  }
});

test("a game on an account that is not the caller's verified account is skipped, not sent", async () => {
  const h = harness();
  h.sessions = [session({ riot_id: "Pending Smurf#TEST" })];
  await h.watcher.tick();
  assert.equal(h.posted.length, 0);
  assert.equal(h.events[0].kind, "skipped");
});

test("local goals: evaluated from the match summary, unmeasurable without a timeline", () => {
  const training = { goal_versions: [
    { id: 1, role: "BOTTOM", goals: { cs_10: 60 } },
    { id: 3, role: "BOTTOM", goals: { cs_10: 70, deaths_per_game: 4, deathless_before_10_rate: 0.8 } },
    { id: 2, role: "MIDDLE", goals: { cs_10: 80 } }] };
  const goals = goalsFor(training, "BOTTOM");
  assert.deepEqual(goals, { cs_10: 70, deaths_per_game: 4, deathless_before_10_rate: 0.8 });
  const withTimeline = evaluateGoals({ deaths: 3, cs_min: 7.4, facts: { cs_at: { 10: 74 }, early_deaths: 0 } }, goals);
  assert.deepEqual(withTimeline.map(g => [g.goal, g.passed]), [["cs_10", true], ["deaths_per_game", true], ["deathless_before_10_rate", true]]);
  const noTimeline = evaluateGoals({ deaths: 6, cs_min: 7.4, facts: {} }, goals);
  assert.deepEqual(noTimeline.map(g => [g.goal, g.passed]), [["cs_10", null], ["deaths_per_game", false], ["deathless_before_10_rate", null]]);
  assert.deepEqual(evaluateGoals({ eligible: false, deaths: 0 }, goals), [], "remakes are not evaluated");
  assert.equal(goalsFor(training, "TOP"), null);
});

test("renderer allowlist: sync status and requests yes, post-game and worker internals no", () => {
  const g = "Gabcdefghijk", a = "Aabcdefghijk";
  assert.equal(remoteAllowed("GET", `/v1/groups/${g}/accounts/${a}/sync`), true);
  assert.equal(remoteAllowed("POST", `/v1/groups/${g}/accounts/${a}/sync/refresh`), true);
  assert.equal(remoteAllowed("PATCH", `/v1/groups/${g}/accounts/${a}/sync/settings`), true);
  assert.equal(remoteAllowed("GET", "/v1/sync/requests?limit=20"), true);
  assert.equal(remoteAllowed("POST", "/v1/sync/post-game"), false, "only the main process reports finished games");
  assert.equal(remoteAllowed("DELETE", `/v1/groups/${g}/accounts/${a}/sync/settings`), false);
  assert.equal(remoteAllowed("GET", "/v1/sync/requests?limit=500"), false);
  assert.equal(remoteAllowed("GET", "/v1/riot/lol/match/v5/matches/NA1_1"), false);
  assert.equal(remoteAllowed("GET", `/v1/groups/${g}/community`), true, "Community directory (group-scoped, read-only)");
  assert.equal(remoteAllowed("POST", `/v1/groups/${g}/community`), false);
  assert.equal(remoteAllowed("GET", "/v1/community"), false, "no cross-group or public directory");
});
