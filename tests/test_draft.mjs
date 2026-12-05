// Draft Buddy (v1.0 K): bundled dataset integrity, engine provenance, and manual-planning behaviour.
// Run: node --test tests/test_draft.mjs
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { gzipSync } from "node:zlib";
import { DRAFT_DATASET_BYTES, DRAFT_DATASET_SHA256, loadDraftDataset } from "../riftlab/desktop/draft.ts";
import { aggregate, recommend, recommendBans, validateDataset } from "../riftlab/draft/engine.js";
import { dataRequestAllowed } from "../riftlab/desktop/allowlist.ts";

const ROOT = new URL("../riftlab/draft/", import.meta.url);
const sha = buf => createHash("sha256").update(buf).digest("hex");

// Hashes recorded in the Draftweaver recovery (RECOVERY-REPORT.md / draft/PROVENANCE.md): the engine is unmodified.
const ENGINE = {
  "engine.js": "6230834ff65979f73181db123be0d0457998b1815fd35f36144ae0684eec8777",
  "catalog.js": "4f6a5d4d5f637bbb1853a3c00930d79996b69952f5625066a93ab597b908b919",
  "composition.js": "7c6465fa1b2efab46541871ef4da1249f1ea5cf84b4b6e6af852c4b11af6a20e",
  "team_planning.js": "1cd901c6d8ce7e8b9ba28658600ba23940ddef492635943fec07cdd29380ea8a",
};

test("vendored engine files are byte-identical to the recovered originals", () => {
  for (const [name, expected] of Object.entries(ENGINE)) assert.equal(sha(readFileSync(new URL(name, ROOT))), expected, name);
});

const loaded = loadDraftDataset(new URL("data.json.gz", ROOT).pathname.replace(/^\/([A-Za-z]:)/, "$1"));
const dataset = loaded.ok ? JSON.parse(loaded.json) : null;

test("the bundled dataset decompresses to the recovered snapshot and passes the engine's validation", () => {
  assert.equal(loaded.ok, true, loaded.ok ? "" : loaded.error);
  assert.equal(loaded.sha256, DRAFT_DATASET_SHA256);
  assert.equal(Buffer.byteLength(loaded.json), DRAFT_DATASET_BYTES);
  validateDataset(dataset);
  assert.equal(dataset.matches.length, 25000);
  assert.deepEqual([...new Set(dataset.matches.map(m => m.patch))], ["16.23"]);
  const text = loaded.json;
  assert.equal(/"puuid"|"riotId"|"gameName"|"summonerName"|[A-Z]{2,4}\d?_\d{6,}/.test(text), false, "no player identities or Riot match IDs");
});

test("a damaged or substituted dataset is refused", () => {
  const dir = mkdtempSync(join(tmpdir(), "dw-draft-"));
  const fake = join(dir, "fake.json.gz");
  writeFileSync(fake, gzipSync(Buffer.from(JSON.stringify({ schemaVersion: 1, meta: {}, matches: [] }))));
  assert.equal(loadDraftDataset(fake).ok, false);
  const junk = join(dir, "junk.json.gz");
  writeFileSync(junk, Buffer.from("not gzip"));
  assert.equal(loadDraftDataset(junk).ok, false);
  assert.equal(loadDraftDataset(join(dir, "missing.json.gz")).ok, false);
});

test("recommendations respect the manual draft: no taken or banned champion, ranked by score", () => {
  const agg = aggregate(dataset, {});
  const blue = { TOP: "Garen", JUNGLE: "LeeSin" }, red = { MIDDLE: "Ahri" }, bans = ["Yasuo", "Zed"];
  const rows = recommend(agg, { role: "MIDDLE", side: "blue", blue, red, bans, minGames: 10 });
  assert.ok(rows.length > 10);
  const taken = new Set(["Garen", "LeeSin", "Ahri", "Yasuo", "Zed"]);
  assert.equal(rows.some(r => taken.has(r.champion)), false);
  assert.ok(rows.every(r => r.role === "MIDDLE" && r.games >= 10));
  for (let i = 1; i < rows.length; i++) assert.ok(rows[i - 1].score >= rows[i].score);
  const withLane = rows.filter(r => r.counterPairs.some(p => p.champion === "Ahri" && p.weight === 1.5));
  assert.ok(withLane.length > rows.length / 2, "observed lane matchups against the entered opponent are weighted 1.5x");
  for (const r of rows) assert.ok(r.interval[0] <= r.winRate && r.winRate <= r.interval[1]);
  const banRows = recommendBans(agg, { side: "blue", blue, red, bans, minGames: 10 });
  assert.equal(banRows.some(r => taken.has(r.champion)), false);
  assert.equal(banRows.some(r => r.role === "MIDDLE"), false, "a filled enemy role cannot take another pick");
});

test("filters narrow the sample (queue and sampled ladder tier)", () => {
  const all = aggregate(dataset, {}).total;
  const solo = aggregate(dataset, { queue: "solo" }).total, flex = aggregate(dataset, { queue: "flex" }).total;
  assert.equal(solo + flex, all);
  assert.ok(aggregate(dataset, { cohort: "GOLD" }).total < all);
});

test("local requests and the renderer share one allowlist (Insights included)", () => {
  assert.equal(dataRequestAllowed("GET", "/insights?role=MIDDLE"), true);
  assert.equal(dataRequestAllowed("GET", "/draft"), false, "the draft dataset never goes through the local backend");
});

import { EMPTY_BOARD, draftMinimum, setBan, setPick, snapshotAge, takenChampions } from "../riftlab/ui/draft-board.ts";

test("board: a champion is used at most once across picks and bans", () => {
  let b = setPick(EMPTY_BOARD, "red", "MIDDLE", "Ahri");
  assert.equal(setPick(b, "blue", "TOP", "Ahri"), b, "already picked by the other side");
  assert.equal(setBan(b, 0, "Ahri"), b, "a picked champion cannot be banned");
  b = setBan(b, 0, "Zed");
  assert.equal(setPick(b, "blue", "MIDDLE", "Zed"), b, "a banned champion cannot be picked");
  assert.deepEqual(setPick(b, "red", "MIDDLE", "Ahri"), b, "re-entering the same slot's champion is a no-op");
  assert.equal(setPick(b, "red", "MIDDLE", "Syndra").red.MIDDLE, "Syndra", "replacing a slot frees its old champion");
  assert.deepEqual([...takenChampions(b, "Ahri")].sort(), ["Zed"]);
});

test("board: bans stay compact and never exceed ten", () => {
  let b = EMPTY_BOARD;
  for (const c of ["A", "B", "C"]) b = setBan(b, b.bans.length, c);
  b = setBan(b, 1, "");
  assert.deepEqual(b.bans, ["A", "C"], "clearing a middle ban leaves no hole");
  for (const c of "DEFGHIJK") b = setBan(b, b.bans.length, c);
  assert.equal(b.bans.length, 10);
  assert.equal(setBan(b, 10, "L"), b, "an eleventh ban is refused");
  assert.equal(setBan(b, 10, ""), b);
});

test("minimum sample and snapshot age", () => {
  assert.equal(draftMinimum(25000, 0.5), 125);
  assert.equal(draftMinimum(1000, 0.5), 30, "never below 30 games");
  assert.equal(snapshotAge([{ timestamp: 0 }, { timestamp: 86_400_000 }], 3 * 86_400_000).days, 2);
});

import { liveDraft } from "../riftlab/ui/draft-board.ts";

test("live champion select fills the board without guessing enemy roles", () => {
  const known = new Set(["Ahri", "LeeSin", "Jinx", "Thresh", "Yasuo", "Garen"]);
  const live = { state: "active", side: "red", my_role: "MIDDLE", allies: { MIDDLE: "Ahri", JUNGLE: "LeeSin" },
                 ally_unassigned: ["Garen"], enemies: { BOTTOM: "Jinx" }, enemy_unassigned: ["Thresh", "Newchamp"],
                 bans: ["Yasuo", "Ahri", "Futurechamp"] };
  const result = liveDraft(live, known);
  assert.deepEqual(result.board, { blue: { BOTTOM: "Jinx" }, red: { MIDDLE: "Ahri", JUNGLE: "LeeSin" }, bans: ["Yasuo"] });
  assert.equal(result.side, "red");
  assert.equal(result.role, "MIDDLE");
  assert.deepEqual(result.unassignedEnemies, ["Thresh"]);
  // Unknown champions and ally picks without a role are kept out of suggestions; duplicates (Ahri as ban) are dropped.
  assert.deepEqual(result.unavailable.sort(), ["Futurechamp", "Garen", "Newchamp"]);
  assert.equal(liveDraft({ side: "?" }, known).side, null);
});

test("enemy picks without a lane go to their most-played free lane; the rest stay flex", () => {
  const known = new Set(["Ahri", "Jinx", "Thresh", "Garen", "Yone"]);
  const games = { "Thresh|UTILITY": 90, "Thresh|BOTTOM": 2, "Garen|TOP": 80, "Jinx|BOTTOM": 95, "Yone|MIDDLE": 50, "Yone|TOP": 40 };
  const lanes = (c, r) => games[`${c}|${r}`] ?? 0;
  const live = { side: "blue", allies: { MIDDLE: "Ahri" }, enemies: { MIDDLE: "Syndra" },
                 enemy_unassigned: ["Thresh", "Garen", "Jinx", "Yone"] };
  const result = liveDraft(live, new Set([...known, "Syndra"]), "blue", lanes);
  // Yone's main lane (MIDDLE) is taken, so he goes to his next lane (TOP)… which Garen already holds: flex.
  assert.deepEqual(result.board.red, { MIDDLE: "Syndra", UTILITY: "Thresh", TOP: "Garen", BOTTOM: "Jinx" });
  assert.deepEqual(result.unassignedEnemies, ["Yone"]);
});

test("live board drives the engine: picked, banned and flex enemies are never suggested", () => {

  const agg = aggregate(dataset, {});
  const known = new Set(agg.picks.keys());
  const [a, b, c, d] = [...known];
  const live = liveDraft({ side: "blue", my_role: "MIDDLE", allies: { TOP: a }, enemies: {}, enemy_unassigned: [b], bans: [c, d] }, known);
  const picks = recommend(agg, { role: "MIDDLE", side: "blue", minGames: 30, ...live.board, unassignedEnemies: live.unassignedEnemies,
                                 extraUnavailable: live.unavailable });
  assert.ok(picks.length > 0);
  for (const champion of [a, b, c, d]) assert.ok(!picks.some(p => p.champion === champion), champion);
});

test("live board keeps the user's chosen side when the client does not report one", () => {
  const result = liveDraft({ allies: { MIDDLE: "Ahri" }, enemies: { TOP: "Garen" } }, new Set(["Ahri", "Garen"]), "red");
  assert.deepEqual(result.board.red, { MIDDLE: "Ahri" });
  assert.deepEqual(result.board.blue, { TOP: "Garen" });
  assert.equal(result.side, null);
});
