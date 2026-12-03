import assert from "node:assert/strict";
import test from "node:test";
import { anchorFromBounds, overlayBounds } from "../riftlab/overlay-geometry.ts";

const primary = { id: 1, workArea: { x: 0, y: 0, width: 1920, height: 1032 } };
// A 4K monitor at 150% scaling to the left: Electron reports its work area in DIP (2560×1400).
const left = { id: 2, workArea: { x: -2560, y: 0, width: 2560, height: 1400 } };
const displays = [primary, left];
const content = { width: 180, height: 90 };

test("anchors place the overlay inside the chosen display's work area", () => {
  assert.deepEqual(overlayBounds(displays, primary, content, 1, { display: 1, x: 1, y: 0 }), { x: 1740, y: 0, width: 180, height: 90 });
  const onLeft = overlayBounds(displays, primary, content, 1.5, { display: 2, x: 0, y: 1 });
  assert.deepEqual(onLeft, { x: -2560, y: 1265, width: 270, height: 135 });
  assert.ok(onLeft.x + onLeft.width <= 0, "stays on the left monitor");
});

test("a disconnected display falls back to the primary display and out-of-range anchors are clamped", () => {
  const bounds = overlayBounds([primary], primary, content, 1, { display: 2, x: 3, y: -1 });
  assert.deepEqual(bounds, { x: 1740, y: 0, width: 180, height: 90 });
});

test("dragging round-trips through the stored anchor at any scale", () => {
  for (const scale of [0.75, 1, 1.25, 2]) {
    const start = overlayBounds(displays, primary, content, scale, { display: 2, x: 0.3, y: 0.6 });
    const anchor = anchorFromBounds(left, start);
    assert.equal(anchor.display, 2);
    assert.deepEqual(overlayBounds(displays, primary, content, scale, anchor), start);
  }
});
