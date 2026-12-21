"use strict";

// Where the permission guide sits. Pure: rectangles in, a rectangle out, in
// the screen's points with the origin at the primary display's top left, the
// space both Electron's `screen` and the gateway's window read use.
//
// - Under System Settings' window: centered under the app list, which is the
//   right two-thirds of the window, with its top a small gap below the
//   window's bottom edge. When the work area has no room below the window, it
//   sits inside the window's bottom margin instead.
// - With no window frame yet: at the bottom center of the work area.
//
// Either way it stays on the work area.

/** The guide's size: a heading row, and one tile whose caption takes two lines
 *  (or the error line, Ask the agent and Retry in its place). */
const GUIDE_SIZE = Object.freeze({ width: 300, height: 148 });
/** The gap between System Settings' bottom edge and the guide. */
const GUIDE_GAP = 8;
/** The gap between the bottom of the work area and the guide, with no frame. */
const FALLBACK_MARGIN = 48;

const isFiniteNumber = (value) => typeof value === "number" && Number.isFinite(value);

/**
 * A frame the gateway answered, or null: an object whose `x` and `y` are
 * finite and whose `width` and `height` are finite and positive.
 *
 * @param {unknown} value
 * @returns {{x: number, y: number, width: number, height: number}|null}
 */
function validFrame(value) {
  if (!value || typeof value !== "object") return null;
  const { x, y, width, height } = value;
  if (![x, y, width, height].every(isFiniteNumber)) return null;
  if (width <= 0 || height <= 0) return null;
  return { x, y, width, height };
}

/** `value` within [low, high], or `low` when the range is empty. */
function clamp(value, low, high) {
  return Math.max(low, Math.min(value, high));
}

/** A rectangle of `size` at (x, y), moved onto `workArea`, in whole points. */
function onWorkArea(x, y, size, workArea) {
  const width = Math.min(size.width, Math.max(1, Math.floor(workArea.width)));
  const height = Math.min(size.height, Math.max(1, Math.floor(workArea.height)));
  return {
    x: Math.round(clamp(x, workArea.x, workArea.x + workArea.width - width)),
    y: Math.round(clamp(y, workArea.y, workArea.y + workArea.height - height)),
    width,
    height,
  };
}

/**
 * The guide under System Settings' window `frame`, on `workArea` (the work area
 * of the display that holds the frame).
 *
 * @param {{x: number, y: number, width: number, height: number}} frame
 * @param {{x: number, y: number, width: number, height: number}} workArea
 * @param {{width: number, height: number}} [size]
 */
function guideBounds(frame, workArea, size = GUIDE_SIZE) {
  const listCenter = frame.x + (frame.width * 2) / 3;
  const x = listCenter - size.width / 2;
  const bottom = frame.y + frame.height;
  const below = bottom + GUIDE_GAP;
  const roomBelow = below + size.height <= workArea.y + workArea.height;
  const y = roomBelow ? below : bottom - GUIDE_GAP - size.height;
  return onWorkArea(x, y, size, workArea);
}

/**
 * The guide with no frame: the bottom center of `workArea` (the work area of
 * the display under the pointer).
 *
 * @param {{x: number, y: number, width: number, height: number}} workArea
 * @param {{width: number, height: number}} [size]
 */
function fallbackBounds(workArea, size = GUIDE_SIZE) {
  const x = workArea.x + (workArea.width - size.width) / 2;
  const y = workArea.y + workArea.height - FALLBACK_MARGIN - size.height;
  return onWorkArea(x, y, size, workArea);
}

module.exports = {
  guideBounds,
  fallbackBounds,
  validFrame,
  GUIDE_SIZE,
  GUIDE_GAP,
  FALLBACK_MARGIN,
};
