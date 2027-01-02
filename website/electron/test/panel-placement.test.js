"use strict";

// Where the desktop agent's panel goes on a display
// (runtime/desktop-agent/panel-placement.js): the orb's spot, which is the
// window's top-left corner. The orb is centered on the display's whole
// rectangle, kept 8 inside the work area's sides, and 8 under the menu bar,
// whose height is the one shown now, else the one remembered for that display,
// else 38 on a built-in display and 25 on any other.

const { test } = require("node:test");
const assert = require("node:assert/strict");

const {
  menuBarInset, orbSize, placeOrigin, rememberInset,
  BUILT_IN_MENU_BAR, OTHER_MENU_BAR, PANEL_EDGE_GAP, PANEL_ORB_SIZE,
} = require("../runtime/desktop-agent/panel-placement");

/** A notched built-in display, 1512 by 982, with its 32 tall menu bar. */
const BUILT_IN = Object.freeze({
  id: 1,
  internal: true,
  bounds: { x: 0, y: 0, width: 1512, height: 982 },
  workArea: { x: 0, y: 32, width: 1512, height: 950 },
});
/** An external display right of it, its menu bar 30 tall and its Dock on the left. */
const EXTERNAL = Object.freeze({
  id: 2,
  internal: false,
  bounds: { x: 1512, y: 0, width: 3008, height: 1692 },
  workArea: { x: 1590, y: 30, width: 2930, height: 1662 },
});
/** The same display with its menu bar hidden: the work area starts at the top. */
const hidden = (display) => ({ ...display, workArea: { ...display.workArea, y: display.bounds.y, height: display.bounds.height } });
/** The orb's center for a spot. */
const center = ({ x, y }) => ({ x: x + PANEL_ORB_SIZE / 2, y: y + PANEL_ORB_SIZE / 2 });

test("a size of the orb is a whole number from 36 to 224, and anything else is the usual one", () => {
  for (const size of [36, 37, 112, 224]) assert.equal(orbSize(size), size);
  for (const bad of [35, 225, 0, -112, 112.5, NaN, Infinity, "200", null, undefined, true, {}, [200]]) {
    assert.equal(orbSize(bad), PANEL_ORB_SIZE, String(bad));
  }
});

test("an orb of any size has its middle at the display's center, and its top where it is", () => {
  const display = { id: 1, bounds: { x: 0, y: 0, width: 1512, height: 982 }, workArea: { x: 0, y: 33, width: 1512, height: 900 } };
  for (const orb of [36, 112, 224]) assert.deepEqual(placeOrigin(display, new Map(), orb), { x: 756 - orb / 2, y: 41 });
});

test("the constants: a 112 orb, 8 from the menu bar, 38 and 25 for a menu bar never seen", () => {
  assert.deepEqual([PANEL_ORB_SIZE, PANEL_EDGE_GAP, BUILT_IN_MENU_BAR, OTHER_MENU_BAR], [112, 8, 38, 25]);
});

test("the orb is centered on the display, 8 under the menu bar it shows", () => {
  const memory = new Map();
  assert.deepEqual(placeOrigin(BUILT_IN, memory), { x: 700, y: 40 });
  assert.equal(center(placeOrigin(BUILT_IN, memory)).x, 1512 / 2, "the orb's center is the display's");
  // The display's whole rectangle, not its work area: a Dock at the side moves
  // the work area's center, never the camera housing.
  assert.deepEqual(placeOrigin(EXTERNAL, memory), { x: 1512 + 1504 - 56, y: 38 });
  // A display left of the main one, at negative coordinates.
  const left = { id: 3, internal: false, bounds: { x: -1920, y: 0, width: 1920, height: 1080 }, workArea: { x: -1920, y: 25, width: 1920, height: 1055 } };
  assert.deepEqual(placeOrigin(left, memory), { x: -1016, y: 33 });
  // An odd width rounds its half to a whole point.
  const odd = { ...left, bounds: { ...left.bounds, width: 1921 }, workArea: { ...left.workArea, width: 1921 } };
  assert.equal(placeOrigin(odd, memory).x, -1920 + 961 - 56);
  // A display above the main one keeps its own top.
  const above = { id: 4, internal: false, bounds: { x: 0, y: -1080, width: 1920, height: 1080 }, workArea: { x: 0, y: -1055, width: 1920, height: 1055 } };
  assert.deepEqual(placeOrigin(above, memory), { x: 904, y: -1047 });
});

test("the orb stays 8 inside the work area's sides", () => {
  // A work area that ends left of the display's center (a Dock on the right
  // of a very narrow display) keeps the whole orb 8 inside it.
  const dockRight = { id: 5, internal: false, bounds: { x: 0, y: 0, width: 400, height: 300 }, workArea: { x: 0, y: 25, width: 200, height: 275 } };
  assert.deepEqual(placeOrigin(dockRight), { x: 200 - 8 - 112, y: 33 });
  const dockLeft = { id: 6, internal: false, bounds: { x: 0, y: 0, width: 400, height: 300 }, workArea: { x: 230, y: 25, width: 170, height: 275 } };
  assert.deepEqual(placeOrigin(dockLeft), { x: 230 + 8, y: 33 });
  // A work area too narrow for the orb and both gaps: its left edge wins.
  const tiny = { id: 7, internal: false, bounds: { x: 100, y: 0, width: 40, height: 300 }, workArea: { x: 100, y: 25, width: 40, height: 275 } };
  assert.equal(placeOrigin(tiny).x, 108);
});

test("the menu bar's height is remembered by display id while it shows, and nothing else is", () => {
  const memory = new Map();
  assert.equal(rememberInset(memory, BUILT_IN), memory);
  rememberInset(memory, EXTERNAL);
  assert.deepEqual([...memory], [[1, 32], [2, 30]]);
  // A newer height replaces the older.
  rememberInset(memory, { ...BUILT_IN, workArea: { ...BUILT_IN.workArea, y: 37 } });
  assert.equal(memory.get(1), 37);
  // A hidden menu bar, a work area above the display's top, and a display with
  // no numeric id keep nothing.
  rememberInset(memory, hidden(BUILT_IN));
  rememberInset(memory, { ...EXTERNAL, workArea: { ...EXTERNAL.workArea, y: -4 } });
  for (const id of [undefined, null, "2", NaN]) rememberInset(memory, { ...EXTERNAL, id, workArea: { ...EXTERNAL.workArea, y: 44 } });
  assert.deepEqual([...memory], [[1, 37], [2, 30]]);
});

test("a hidden menu bar places the orb under the height remembered for that display", () => {
  const memory = new Map();
  rememberInset(memory, BUILT_IN);
  rememberInset(memory, EXTERNAL);
  assert.equal(menuBarInset(hidden(BUILT_IN), memory), 32);
  assert.deepEqual(placeOrigin(hidden(BUILT_IN), memory), placeOrigin(BUILT_IN, memory), "the orb stays where it was");
  assert.deepEqual(placeOrigin(hidden(EXTERNAL), memory), { x: 1512 + 1504 - 56, y: 38 });
  // The height shown now wins over the one remembered.
  assert.equal(menuBarInset({ ...BUILT_IN, workArea: { ...BUILT_IN.workArea, y: 24 } }, memory), 24);
});

test("a display never seen with its menu bar takes 38 when built in and 25 otherwise", () => {
  const memory = new Map([[9, 50]]);
  assert.equal(menuBarInset(hidden(BUILT_IN), memory), 38);
  assert.deepEqual(placeOrigin(hidden(BUILT_IN), memory), { x: 700, y: 38 + 8 }, "below any camera housing");
  assert.equal(menuBarInset(hidden(EXTERNAL), memory), 25);
  assert.deepEqual(placeOrigin(hidden(EXTERNAL)), { x: 1512 + 1504 - 56, y: 25 + 8 }, "no memory at all");
  // Only `internal: true` is a built-in display.
  for (const internal of [undefined, 1, "true"]) assert.equal(menuBarInset({ ...hidden(BUILT_IN), internal }, memory), 25);
  // Memory under another id is not this display's.
  assert.equal(menuBarInset({ ...hidden(EXTERNAL), id: 9 }, memory), 50);
});

test("a display that names no bounds is taken as its work area", () => {
  const area = { x: 0, y: 0, width: 1440, height: 900 };
  assert.deepEqual(placeOrigin({ workArea: area }), { x: 664, y: 33 });
  assert.deepEqual(placeOrigin({ workArea: area, bounds: { x: 0, y: "0" } }), { x: 664, y: 33 });
  assert.deepEqual(placeOrigin({ workArea: { ...area, y: 25 } }, new Map()), { x: 664, y: 25 + 25 + 8 });
});
