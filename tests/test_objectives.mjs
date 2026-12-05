// Match objectives (v1.0 C): order, credited team, involvement and participation from timeline events.
import assert from "node:assert/strict";
import test from "node:test";
import { monsterName, objectiveStory } from "../riftlab/ui/objectives.ts";

const players = [1, 2, 3, 4, 5].map(i => ({ participant_id: i, team_id: 100, is_self: i === 5 }))
  .concat([6, 7, 8, 9, 10].map(i => ({ participant_id: i, team_id: 200 })));
const view = events => ({ participants: players, timeline: { available: true, events } });

test("monsters credit the taking team, buildings the team that destroyed them, in time order", () => {
  const story = objectiveStory(view([
    { type: "BUILDING_KILL", t: 900_000, team_id: 200, killer_id: 1, building_type: "TOWER_BUILDING", lane_type: "BOT_LANE", tower_type: "OUTER_TURRET" },
    { type: "ELITE_MONSTER_KILL", t: 400_000, killer_team_id: 100, killer_id: 2, assists: [5, 7], monster_type: "DRAGON", monster_sub_type: "FIRE_DRAGON" },
    { type: "ELITE_MONSTER_KILL", t: 1_300_000, killer_team_id: 200, killer_id: 6, monster_type: "BARON_NASHOR" },
    { type: "BUILDING_KILL", t: 1_400_000, team_id: 100, killer_id: 0, building_type: "INHIBITOR_BUILDING", lane_type: "MID_LANE" },
    { type: "CHAMPION_KILL", t: 100_000, killer_id: 1, victim_id: 6 },
  ]));
  assert.deepEqual(story.rows.map(r => [r.name, r.own]), [["Infernal Drake", true], ["Bottom outer tower", true], ["Baron", false], ["Mid inhibitor", false]]);
  assert.deepEqual(story.rows[0].involved, [2, 5]);  // the enemy assist (7) is not counted for the taking team
  assert.equal(story.rows[0].self_involved, true);
  assert.deepEqual(story.counts, { own: { monsters: 1, structures: 1 }, enemy: { monsters: 1, structures: 1 } });
  assert.deepEqual(story.firsts, { drake: true, tower: true });
  assert.deepEqual(story.participation, { present: 1, of: 1 });
});

test("no timeline means no story, and unknown teams are left out rather than guessed", () => {
  assert.equal(objectiveStory({ participants: players, timeline: { available: false, events: [{ type: "ELITE_MONSTER_KILL" }] } }).rows.length, 0);
  const story = objectiveStory(view([{ type: "ELITE_MONSTER_KILL", t: 1, killer_id: 0, monster_type: "RIFTHERALD" }]));
  assert.equal(story.rows.length, 0);
  assert.equal(monsterName({ monster_type: "HORDE" }), "Void Grubs");
  assert.equal(monsterName({ monster_type: "DRAGON" }), "Drake");
});

test("one Void Grubs camp is one row with a count, not three monsters", () => {
  const grub = (t, team, killer) => ({ type: "ELITE_MONSTER_KILL", t, killer_team_id: team, killer_id: killer, monster_type: "HORDE" });
  const story = objectiveStory(view([grub(360_000, 100, 2), grub(370_000, 100, 5), grub(380_000, 100, 2), grub(900_000, 200, 6), grub(905_000, 100, 1)]));
  assert.deepEqual(story.rows.map(r => [r.team, r.count ?? 1]), [[100, 3], [200, 1], [100, 1]]);
  assert.equal(story.rows[0].self_involved, true);
  assert.deepEqual(story.counts.own, { monsters: 2, structures: 0 });
});
