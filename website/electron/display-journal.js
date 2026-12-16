"use strict";

/**
 * Journal the display set and the main window's state at each power and
 * display event, on macOS.
 *
 * A main window in native full screen can come back blank after the Mac wakes
 * on a different set of displays. Without these lines nothing in
 * `gateway-launch.log` would say which displays existed or where the window
 * was: each event writes one `display: <event>` line.
 *
 * It only records: it moves, shows, hides and redraws nothing. Off macOS it
 * binds nothing.
 */

const { isVisibleOn } = require("./window-state");

const POWER_EVENTS = ["suspend", "resume", "lock-screen", "unlock-screen"];
const DISPLAY_EVENTS = ["display-added", "display-removed", "display-metrics-changed"];

/** Each display's id, bounds and scale factor. */
function describeDisplays(displays) {
  return displays.map((d) => ({ id: d.id, bounds: d.bounds, scale: d.scaleFactor }));
}

/**
 * The main window's full-screen, visibility and frame, and the display it is
 * on: the first whose work area `isVisibleOn` accepts, or null when the frame
 * is on none. Null for no window.
 */
function describeWindow(win, displays) {
  if (!win || win.isDestroyed()) return null;
  const bounds = win.getBounds();
  const on = displays.find((d) => isVisibleOn([d], bounds));
  return {
    fullScreen: win.isFullScreen(),
    visible: win.isVisible(),
    bounds,
    display: on ? on.id : null,
  };
}

/**
 * Bind the journal. `getMainWindow()` is read at each event, so a window
 * created after this is armed is described too. Returns the function that
 * unbinds it.
 */
function watchDisplayJournal({ platform, powerMonitor, screen, getMainWindow, log }) {
  if (platform !== "darwin") return () => {};
  const bound = [];
  const bind = (emitter, event) => {
    const listener = (_event, display, changedMetrics) => {
      const displays = screen.getAllDisplays();
      const about = emitter === screen ? ` id=${display.id}` : "";
      const changed = event === "display-metrics-changed" ? ` changed=${changedMetrics}` : "";
      log(
        `display: ${event}${about}${changed} displays=${JSON.stringify(describeDisplays(displays))}` +
          ` window=${JSON.stringify(describeWindow(getMainWindow(), displays))}`,
      );
    };
    emitter.on(event, listener);
    bound.push(() => emitter.removeListener(event, listener));
  };
  for (const event of POWER_EVENTS) bind(powerMonitor, event);
  for (const event of DISPLAY_EVENTS) bind(screen, event);
  return () => {
    for (const unbind of bound) unbind();
  };
}

module.exports = { watchDisplayJournal };
