"use strict";

// On X11 a window's "resize" can arrive before the content bounds it reports
// have caught up, and nothing fires once they do. A tiling window manager sends
// one configure per layout change, such as a window moving to a monitor of
// another size, so a child view sized only inside "resize" keeps the old size:
// clipped, or short of the window's edge. `fit` runs at once and again after
// each settle delay; a drag's stream of resizes re-arms the delays rather than
// stacking them.
const RESIZE_SETTLE_MS = [50, 250];

function onResizeSettled(win, fit, settleMs = RESIZE_SETTLE_MS) {
  let timers = [];
  const clear = () => {
    for (const timer of timers) clearTimeout(timer);
    timers = [];
  };
  win.on("resize", () => {
    fit();
    clear();
    timers = settleMs.map((ms) => setTimeout(fit, ms));
  });
  win.on("closed", clear);
}

module.exports = { RESIZE_SETTLE_MS, onResizeSettled };
