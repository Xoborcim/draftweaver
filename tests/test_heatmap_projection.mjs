import assert from "node:assert/strict";
import test from "node:test";
import { MAP_ANCHORS, MINIMAP_BOUNDS, projectMapImage, projectRiotPoint } from "../riftlab/heatmap-projection.ts";

const plotBounds = [-120, -120, 14870, 14980];
const size = 560;
const project = (x, y) => projectRiotPoint(x, y, plotBounds, size, size);

test("timeline corners and center retain the north-up projection", () => {
  assert.deepEqual(project(-120, 14980), { x: 0, y: 0 });
  assert.deepEqual(project(14870, -120), { x: size, y: size });
  assert.deepEqual(project(7375, 7430), { x: size / 2, y: size / 2 });
  assert.ok(project(5000, 12000).y < project(5000, 2500).y);
  assert.ok(project(-121, 1000).x < 0);
});

test("the minimap and debug anchors share one world-to-screen transform", () => {
  const map = projectMapImage(plotBounds);
  assert.ok(map.left > 0 && map.top > 0 && map.left + map.width < 100 && map.top + map.height < 100);
  for (const anchor of MAP_ANCHORS) {
    const local = projectRiotPoint(anchor.x, anchor.y, MINIMAP_BOUNDS, map.width, map.height);
    const plot = project(anchor.x, anchor.y);
    assert.ok(Math.abs((map.left + local.x) * size / 100 - plot.x) < 1e-10);
    assert.ok(Math.abs((map.top + local.y) * size / 100 - plot.y) < 1e-10);
  }
  const [blue, red] = MAP_ANCHORS.map(anchor => project(anchor.x, anchor.y));
  assert.ok(blue.x < size / 2 && blue.y > size / 2);
  assert.ok(red.x > size / 2 && red.y < size / 2);
});

import { MAP_ASSETS, SPAWN_ANCHORS, flipPoint, unprojectPoint } from "../riftlab/heatmap-projection.ts";

test("every map asset places recorded fountain spawns inside the matching base corner", () => {
  for (const asset of Object.values(MAP_ASSETS)) {
    const [blue, red] = SPAWN_ANCHORS[asset.mapId].map(a => projectRiotPoint(a.x, a.y, asset.bounds, 1000, 1000));
    assert.ok(blue.x < 120 && blue.y > 880, `${asset.id} blue spawn ${JSON.stringify(blue)}`);
    assert.ok(red.x > 880 && red.y < 120, `${asset.id} red spawn ${JSON.stringify(red)}`);
  }
  // The Data Dragon Rift image is documented as (-120,-120)…(14870,14980), not 0…15000.
  assert.deepEqual(MAP_ASSETS["rift-ddragon"].bounds, [-120, -120, 14870, 14980]);
  assert.deepEqual(MAP_ASSETS["abyss-ddragon"].bounds, [-28, -19, 12849, 12858]);
});

test("unprojection inverts projection and red-side flips swap the bases", () => {
  const bounds = MAP_ASSETS["rift-ddragon"].bounds;
  const screen = projectRiotPoint(4321, 9876, bounds, 600, 600);
  const world = unprojectPoint(screen.x, screen.y, bounds, 600, 600);
  assert.ok(Math.abs(world.x - 4321) < 1e-6 && Math.abs(world.y - 9876) < 1e-6);
  const red = SPAWN_ANCHORS[11][1];
  const flipped = flipPoint(red.x, red.y, bounds);
  const onScreen = projectRiotPoint(flipped.x, flipped.y, bounds, 1000, 1000);
  assert.ok(onScreen.x < 120 && onScreen.y > 880);
});
