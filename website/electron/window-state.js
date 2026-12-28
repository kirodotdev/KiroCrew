"use strict";

// Persisted main-window geometry.
//
// Without this, createWindow() always rebuilds the window at the hardcoded
// default size. When the user quits while in native macOS fullscreen, macOS
// restores the fullscreen Space on the next launch and drops our fixed-size
// window into it. That surfaces as the two long-standing symptoms:
//   - "blacked out": the small WebContentsView doesn't fill the fullscreen
//     window, so the dark BaseWindow backgroundColor (#0f1117) shows through.
//   - "super tiny": the window comes up at the default size inside the big
//     restored fullscreen Space (or at a degenerate restored frame).
//
// The fix is to own the geometry: persist the normal (restore) bounds plus a
// fullScreen flag, then recreate the window with those bounds and re-enter
// fullscreen ourselves so the window fills its Space and the view lays out.
//
// That restore is for macOS only. On Windows and Linux fullscreen is a
// borderless window with no caption buttons and no menu bar, and F11 is the
// only way out. Bringing it back on launch leaves a user who pressed F11 once
// with a window, splash included, that has no visible control to leave it.
// The caller passes `restoreFullScreen: false` there.
//
// A maximized flag is restored on every platform the same way: the window is
// built at its normal bounds and then maximized, so un-maximizing returns there.
// Under X11 a maximized window can report the maximized frame as its normal
// bounds; captureWindowState then keeps the frame saved last.

const DEFAULT_BOUNDS = { width: 1280, height: 860 };
const MIN_SIZE = { width: 550, height: 600 };

// At least this many px of the window must overlap a display work area for the
// saved position to be considered usable (else a window saved on an
// now-disconnected monitor would be restored off-screen).
const VISIBLE_MARGIN = 80;

// The most px that any axis of a window's reported frame may differ from the frame
// it was built with and still count as display-scale drift (trackFrameDrift).
// The drift seen at 125% is up to 6; an invisible resize border is 8 a side.
const MAX_FRAME_DRIFT = 16;

const isFiniteNum = (v) => typeof v === "number" && Number.isFinite(v);
const sameFrame = (a, b) =>
  !!a && !!b && a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height;

/**
 * True if the window rect overlaps some display's work area by VISIBLE_MARGIN
 * on both axes.
 *
 * @param {Array<{workArea:{x:number,y:number,width:number,height:number}}>} displays
 * @param {{x:number,y:number,width:number,height:number}} b
 */
function isVisibleOn(displays, b) {
  if (!Array.isArray(displays) || displays.length === 0) return false;
  return displays.some((d) => {
    const wa = d && d.workArea;
    if (!wa) return false;
    const overlapW = Math.min(b.x + b.width, wa.x + wa.width) - Math.max(b.x, wa.x);
    const overlapH = Math.min(b.y + b.height, wa.y + wa.height) - Math.max(b.y, wa.y);
    return overlapW >= VISIBLE_MARGIN && overlapH >= VISIBLE_MARGIN;
  });
}

/**
 * Decide the constructor geometry a freshly-created window should use, given
 * previously-saved state and the currently-connected displays. Pure: takes no
 * Electron objects.
 *
 * Rules:
 *   - Missing/malformed saved state            -> default size, not fullscreen.
 *   - Saved size NaN/non-finite or below the    -> default size. This is what
 *     minimum window size                          kills the "super tiny" window.
 *   - Saved position not visible on any         -> drop x/y (OS centers it),
 *     connected display                            keep the (valid) size.
 *   - fullScreen is carried through as a boolean only — never the fs frame.
 *     So is maximized — never the maximized frame.
 *   - restoreFullScreen: false                  -> fullScreen is always false.
 *
 * @param {*} saved  Raw value read from persistent storage (may be undefined).
 * @param {{displays?:Array, defaults?:{width:number,height:number}, minSize?:{width:number,height:number}, restoreFullScreen?:boolean}} [opts]
 * @returns {{width:number, height:number, fullScreen:boolean, alwaysOnTop:boolean, maximized:boolean, x?:number, y?:number}}
 */
function sanitizeWindowState(saved, opts = {}) {
  const defaults = opts.defaults || DEFAULT_BOUNDS;
  const minSize = opts.minSize || MIN_SIZE;
  const displays = Array.isArray(opts.displays) ? opts.displays : [];

  const fullScreen = opts.restoreFullScreen !== false && !!(saved && saved.fullScreen);
  // Legacy saved states predate these keys; !! coerces missing/odd values to false.
  const alwaysOnTop = !!(saved && saved.alwaysOnTop);
  const maximized = !!(saved && saved.maximized);

  let width = isFiniteNum(saved && saved.width) ? saved.width : null;
  let height = isFiniteNum(saved && saved.height) ? saved.height : null;

  // Reject degenerate / too-small sizes -> fall back to defaults.
  if (width === null || height === null || width < minSize.width || height < minSize.height) {
    width = defaults.width;
    height = defaults.height;
  }

  const result = { width, height, fullScreen, alwaysOnTop, maximized };

  const x = isFiniteNum(saved && saved.x) ? saved.x : null;
  const y = isFiniteNum(saved && saved.y) ? saved.y : null;
  if (x !== null && y !== null && isVisibleOn(displays, { x, y, width, height })) {
    result.x = x;
    result.y = y;
  }
  // else: omit x/y so Electron centers the window on the primary display.

  return result;
}

/**
 * Undo the difference between the frame a window was built with and the frame
 * it reports back, so saving one and building from it again does not add up.
 *
 * At a fractional Windows display scale (125%) a window built 1234x773 reports
 * 1238x779 with nobody touching it. Saving that report made the next launch
 * build from it and grow again.
 *
 * Until the person moves or resizes the window (`will-move` / `will-resize`,
 * which come before the change), the difference is drift when it is at most
 * MAX_FRAME_DRIFT on every axis. After that the last drift seen is taken off
 * what the window reports. A larger difference on any axis makes the whole
 * frame a real change, made without those events (by another program, say).
 * None of it is measured as drift, but drift seen before it still comes off:
 * the next window built from the saved frame gains it again.
 *
 * Drift belongs to the display scale it was measured at. On a display with
 * another scale the reported frame is saved as it is, and the next launch
 * measures the drift there. At scale 1 there is nothing to undo: no drift is
 * measured, and a small change by another program is saved as it is.
 *
 * @param {object} win
 * @param {{x?:number, y?:number, width:number, height:number}} built  constructor geometry
 * @param {(frame:object) => number} scaleOf  scale factor of the display showing a frame
 * @returns {(reported:object) => {x:number,y:number,width:number,height:number}}
 */
function trackFrameDrift(win, built, scaleOf) {
  const drift = { x: 0, y: 0, width: 0, height: 0 };
  let driftScale = null;
  let touched = false;
  const sample = (reported) => {
    const scale = scaleOf(reported);
    if (touched || scale === 1) return; // so driftScale is never 1
    if (scale !== driftScale) Object.assign(drift, { x: 0, y: 0, width: 0, height: 0 });
    driftScale = scale;
    // An axis built had no value for (no position) has no difference to judge.
    const deltas = Object.keys(drift)
      .filter((key) => isFiniteNum(built[key]))
      .map((key) => [key, reported[key] - built[key]]);
    if (deltas.every(([, delta]) => Math.abs(delta) <= MAX_FRAME_DRIFT)) {
      Object.assign(drift, Object.fromEntries(deltas));
    }
  };
  const touch = () => {
    sample(win.getNormalBounds());
    touched = true;
  };
  // Now, before another program can move the window; later samples replace it.
  sample(win.getNormalBounds());
  win.once("will-move", touch);
  win.once("will-resize", touch);
  return (reported) => {
    sample(reported);
    if (scaleOf(reported) !== driftScale) return reported;
    return {
      x: reported.x - drift.x,
      y: reported.y - drift.y,
      // Below the minimum, sanitizeWindowState would drop the size.
      width: Math.max(reported.width - drift.width, MIN_SIZE.width),
      height: Math.max(reported.height - drift.height, MIN_SIZE.height),
    };
  };
}

/**
 * Capture the geometry to persist from a live BaseWindow/BrowserWindow.
 *
 * Uses getNormalBounds() so the stored size is the frame to return to, not the
 * fullscreen or maximized frame. The fullscreen and maximized states are stored
 * as separate flags.
 *
 * `saved` is the state stored last. Under X11, Electron loses the restore frame
 * of a window that the window manager maximized or that was maximized right
 * after it was built: getNormalBounds() then returns the maximized frame. A
 * maximized window whose normal bounds equal its live bounds keeps the saved
 * frame instead, so a quit while maximized keeps the size to un-maximize to.
 *
 * `transientFullScreen` marks a fullscreen a page raised (html-fullscreen.js
 * tracks it when a `<video>`'s fullscreen button makes Electron raise the window)
 * rather than one the user chose. That state must not reach disk: a quit or
 * crash mid-video would otherwise persist `fullScreen: true` and relaunch into a
 * fullscreen Space the user never asked for — the restore path this module's
 * header describes as the "blacked out" failure. The user's own preference is
 * unchanged by a video, so the flag is recorded as false.
 *
 * @param {object} [opts]
 * @param {boolean} [opts.transientFullScreen] - current fullscreen is app-raised
 * @param {*} [opts.saved] - the state stored last (may be null or malformed)
 * @param {Function|null} [opts.correctFrame] - trackFrameDrift's correction for this window
 * @returns {{x:number,y:number,width:number,height:number,fullScreen:boolean,alwaysOnTop:boolean,maximized:boolean}|null}
 */
function captureWindowState(win, opts = {}) {
  if (!win || (typeof win.isDestroyed === "function" && win.isDestroyed())) return null;
  const isFullScreen = typeof win.isFullScreen === "function" ? win.isFullScreen() : false;
  const fullScreen = opts.transientFullScreen ? false : isFullScreen;
  // A fullscreen window is never recorded as maximized, so the fullscreen
  // restore never meets a maximize() on the next launch.
  const maximized = !isFullScreen && typeof win.isMaximized === "function" && win.isMaximized();
  const alwaysOnTop = typeof win.isAlwaysOnTop === "function" ? win.isAlwaysOnTop() : false;
  let b =
    (typeof win.getNormalBounds === "function"
      ? win.getNormalBounds()
      : typeof win.getBounds === "function"
        ? win.getBounds()
        : null) || {};
  if (!isFiniteNum(b.width) || !isFiniteNum(b.height)) return null;
  const saved = opts.saved;
  if (
    maximized &&
    typeof win.getBounds === "function" &&
    sameFrame(b, win.getBounds()) &&
    saved && isFiniteNum(saved.width) && isFiniteNum(saved.height)
  ) {
    b = { x: saved.x, y: saved.y, width: saved.width, height: saved.height };
  } else if (opts.correctFrame) {
    b = opts.correctFrame(b);
  }
  return { x: b.x, y: b.y, width: b.width, height: b.height, fullScreen, alwaysOnTop, maximized };
}

module.exports = {
  DEFAULT_BOUNDS,
  MIN_SIZE,
  VISIBLE_MARGIN,
  isVisibleOn,
  sanitizeWindowState,
  trackFrameDrift,
  captureWindowState,
};
