/**
 * Where a panel opens beside its anchor (app-window-placement.js).
 *
 * `placeBesideAnchor` is pure geometry, so these tests call it directly. They pin
 * the side rule (the anchor's centre against the work area's centre), the
 * top-aligned slot, and the clamp to the work area, including displays with
 * negative origins.
 */

const test = require("node:test");
const assert = require("node:assert");

const { ANCHOR_GAP, WORK_AREA_MARGIN, clamp, idealLeft, placeBesideAnchor } = require("../app-window-placement");

const WORK = { x: 0, y: 0, width: 1920, height: 1080 };
const PANEL = { width: 400, height: 600 };
const ANCHOR = { width: 120, height: 120 };

test("an anchor on the left half gets the panel on its right", () => {
  const anchor = { ...ANCHOR, x: 100, y: 200 };
  const placed = placeBesideAnchor(anchor, PANEL, WORK);
  assert.strictEqual(placed.side, "right");
  assert.deepStrictEqual(placed.rect, {
    x: 100 + 120 + ANCHOR_GAP,
    y: 200,
    width: 400,
    height: 600,
  });
  assert.strictEqual(placed.clamped, false);
});

test("an anchor on the right half gets the panel on its left, even with room to its right", () => {
  // Centre at 1060, just right of the 960 midline, with 740px free to the right:
  // enough for the 400px panel, and the panel still opens on the left.
  const anchor = { ...ANCHOR, x: 1000, y: 200 };
  const placed = placeBesideAnchor(anchor, PANEL, WORK);
  assert.strictEqual(placed.side, "left");
  assert.strictEqual(placed.rect.x, 1000 - ANCHOR_GAP - 400);
  assert.strictEqual(placed.clamped, false);
});

test("an anchor centred exactly on the midline counts as the left half", () => {
  const anchor = { ...ANCHOR, x: 960 - 60, y: 200 };
  assert.strictEqual(placeBesideAnchor(anchor, PANEL, WORK).side, "right");
});

test("the panel is clamped inside the work area and reports it", () => {
  // Near the bottom-right corner: the left-side slot fits horizontally, but the
  // top-aligned slot would run past the bottom edge.
  const anchor = { ...ANCHOR, x: 1780, y: 900 };
  const placed = placeBesideAnchor(anchor, PANEL, WORK);
  const margin = WORK_AREA_MARGIN;
  assert.strictEqual(placed.side, "left");
  assert.strictEqual(placed.rect.y, 1080 - 600 - margin);
  assert.strictEqual(placed.clamped, true);
});

test("an anchor at the left edge keeps the panel off the screen edge", () => {
  const anchor = { ...ANCHOR, x: -50, y: -40 };
  const placed = placeBesideAnchor(anchor, PANEL, WORK);
  assert.strictEqual(placed.side, "right");
  assert.strictEqual(placed.rect.y, WORK_AREA_MARGIN);
  assert.strictEqual(placed.clamped, true);
});

test("a display left of and above the primary keeps its negative origin", () => {
  const work = { x: -1920, y: -1080, width: 1920, height: 1080 };
  const anchor = { ...ANCHOR, x: -1700, y: -900 };
  const placed = placeBesideAnchor(anchor, PANEL, work);
  assert.strictEqual(placed.side, "right");
  assert.deepStrictEqual(
    { x: placed.rect.x, y: placed.rect.y },
    { x: -1700 + 120 + ANCHOR_GAP, y: -900 },
  );
  assert.strictEqual(placed.clamped, false);
});

test("options override the gap, margin and vertical offset", () => {
  const anchor = { ...ANCHOR, x: 100, y: 200 };
  const placed = placeBesideAnchor(anchor, PANEL, WORK, { gap: 20, margin: 0, slotOffsetY: 50 });
  assert.deepStrictEqual({ x: placed.rect.x, y: placed.rect.y }, { x: 240, y: 150 });
});

test("a panel wider than the work area pins to the left margin", () => {
  const work = { x: 0, y: 0, width: 300, height: 1080 };
  const anchor = { ...ANCHOR, x: 10, y: 10 };
  const placed = placeBesideAnchor(anchor, PANEL, work);
  assert.strictEqual(placed.rect.x, WORK_AREA_MARGIN);
  assert.strictEqual(placed.clamped, true);
});

test("clamp returns min when the range is inverted", () => {
  assert.strictEqual(clamp(5, 0, 10), 5);
  assert.strictEqual(clamp(-5, 0, 10), 0);
  assert.strictEqual(clamp(50, 0, 10), 10);
  assert.strictEqual(clamp(5, 10, 0), 10);
});

test("idealLeft puts the panel one gap beside the anchor", () => {
  const anchor = { x: 100, y: 0, width: 120, height: 120 };
  assert.strictEqual(idealLeft(anchor, 400, "right", 12), 232);
  assert.strictEqual(idealLeft(anchor, 400, "left", 12), -312);
});
