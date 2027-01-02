"use strict";

// Where the desktop agent's panel goes on a display: the spot of the orb the
// panel rests as, which is the window's top-left corner. Every face grows right
// and down from it, so the orb never moves.
//
// - The left edge is the display's center minus half the orb, so the orb is
//   centered on the display. The display's whole rectangle (`bounds`), not its
//   work area: on a notched Mac the camera housing is centered on the display,
//   and a Dock at one side moves the work area's center but not the housing.
//   The edge is kept PANEL_EDGE_GAP inside the work area's sides.
// - The top is the display's top, plus the menu bar's height, plus
//   PANEL_EDGE_GAP. The menu bar's height is the one the display shows now
//   (`workArea.y - bounds.y`) when it is above 0, and `rememberInset` keeps it
//   by display id. With the menu bar hidden (in full screen, or set to hide)
//   the work area starts at the display's top, and the remembered height is
//   used. A display never seen with its menu bar takes BUILT_IN_MENU_BAR when it
//   is built in, taller than any camera housing, or OTHER_MENU_BAR otherwise.
//   So the orb is never behind the housing, and a menu bar that slides down
//   never covers it.
//
// Pure: no Electron import. A display is Electron's `Display` shape (`id`,
// `internal`, `bounds`, `workArea`); one that names no bounds is taken as its
// work area.

/** The orb the panel rests as, as wide as it is tall, while the person has chosen no other
 *  size. A page that says no size draws this one (`--da-orb`, desktopAgentIsland.css). */
const PANEL_ORB_SIZE = 112;
/** The smallest and the largest orb the person can choose. */
const PANEL_ORB_LEAST = 36;
const PANEL_ORB_MOST = 224;
/** The gap between the menu bar and the orb, and the least room between the
 *  orb and a side of the work area. */
const PANEL_EDGE_GAP = 8;
/** The menu bar's height on a built-in display never seen with its menu bar. */
const BUILT_IN_MENU_BAR = 38;
/** The menu bar's height on any other display never seen with its menu bar. */
const OTHER_MENU_BAR = 25;

const isFiniteNumber = (value) => typeof value === "number" && Number.isFinite(value);

const isRect = (value) => Boolean(value) && typeof value === "object"
  && isFiniteNumber(value.x) && isFiniteNumber(value.y)
  && isFiniteNumber(value.width) && isFiniteNumber(value.height);

/** *value* as a size of the orb: PANEL_ORB_SIZE for anything but a whole number the person can choose. */
function orbSize(value) {
  return Number.isInteger(value) && value >= PANEL_ORB_LEAST && value <= PANEL_ORB_MOST ? value : PANEL_ORB_SIZE;
}

/** The display's whole rectangle: its `bounds`, or its work area when it names none. */
function boundsOf(display) {
  return isRect(display.bounds) ? display.bounds : display.workArea;
}

/** The height of the menu bar the display shows now; 0 while it shows none. */
function shownInset(display) {
  const inset = display.workArea.y - boundsOf(display).y;
  return inset > 0 ? inset : 0;
}

/**
 * Keep the height of the menu bar `display` shows now in `memory`, by the
 * display's id. Nothing while the menu bar is hidden, or for a display with no
 * numeric id. Returns `memory`.
 *
 * @param {Map<number, number>} memory
 * @param {{id?: number, bounds?: object, workArea: object}} display
 * @returns {Map<number, number>}
 */
function rememberInset(memory, display) {
  const inset = shownInset(display);
  if (inset > 0 && isFiniteNumber(display.id)) memory.set(display.id, inset);
  return memory;
}

/**
 * The menu bar's height to place under on `display`: the one it shows now,
 * else the one `memory` kept for its id, else BUILT_IN_MENU_BAR for a built-in
 * display and OTHER_MENU_BAR for any other.
 *
 * @param {{id?: number, internal?: boolean, bounds?: object, workArea: object}} display
 * @param {Map<number, number>} [memory]
 * @returns {number}
 */
function menuBarInset(display, memory) {
  const shown = shownInset(display);
  if (shown > 0) return shown;
  if (memory && isFiniteNumber(display.id) && memory.has(display.id)) return memory.get(display.id);
  return display.internal === true ? BUILT_IN_MENU_BAR : OTHER_MENU_BAR;
}

/**
 * The orb's spot on `display`, which is the panel window's top-left corner:
 * the display's center minus half the orb, *orb* points wide as the page's zoom
 * draws it, kept PANEL_EDGE_GAP inside the work
 * area's sides, and PANEL_EDGE_GAP under the menu bar (`menuBarInset`). Whole
 * points.
 *
 * @param {{id?: number, internal?: boolean, bounds?: object, workArea: object}} display
 * @param {Map<number, number>} [memory] menu bar heights by display id (`rememberInset`)
 * @param {number} [orb] the orb's width in points
 * @returns {{x: number, y: number}}
 */
function placeOrigin(display, memory, orb = PANEL_ORB_SIZE) {
  const bounds = boundsOf(display);
  const area = display.workArea;
  const centered = bounds.x + Math.round(bounds.width / 2) - orb / 2;
  const least = area.x + PANEL_EDGE_GAP;
  const most = area.x + area.width - PANEL_EDGE_GAP - orb;
  const x = Math.max(least, Math.min(most, centered));
  const y = bounds.y + menuBarInset(display, memory) + PANEL_EDGE_GAP;
  return { x: Math.round(x), y: Math.round(y) };
}

module.exports = {
  placeOrigin,
  rememberInset,
  menuBarInset,
  orbSize,
  PANEL_ORB_SIZE,
  PANEL_ORB_LEAST,
  PANEL_ORB_MOST,
  PANEL_EDGE_GAP,
  BUILT_IN_MENU_BAR,
  OTHER_MENU_BAR,
};
