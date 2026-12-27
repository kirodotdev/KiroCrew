"use strict";

// The desktop agent's items in the tray menu (close-hide-notice.js places
// them). Main-process text is English-only, like the rest of the tray.

/**
 * @param {object} o
 * @param {boolean} o.shown whether the agent is on and this app runs its gateway
 * @param {string} o.accelerator the chord registered now, "" when none is
 * @param {boolean} o.live whether a run or a turn is in progress that this app
 *   can stop, its panel open or not
 * @param {boolean} o.onScreen whether the panel is on screen now with
 *   nothing live
 * @param {() => void} o.onAsk
 * @param {() => void} o.onHide
 * @param {() => void} o.onStop
 * @returns {object[]} Ask while the agent is shown, or Hide in its place while
 *   *onScreen*, and Stop while a run is live, shown or not: a run keeps its
 *   Stop until it ends
 */
function desktopAgentTrayItems({ shown, accelerator, live, onScreen, onAsk, onHide, onStop }) {
  const items = [];
  if (shown === true && onScreen === true) {
    // No chord beside it: the shortcut listens, it does not hide.
    items.push({ label: "Hide Ask Kiro Crew", click: () => onHide() });
  } else if (shown === true) {
    const ask = { label: "Ask Kiro Crew", click: () => onAsk() };
    // Shown beside the item only: the global shortcut already holds the chord.
    if (accelerator) Object.assign(ask, { accelerator, registerAccelerator: false });
    items.push(ask);
  }
  if (live === true) items.push({ label: "Stop", click: () => onStop() });
  return items;
}

module.exports = { desktopAgentTrayItems };
