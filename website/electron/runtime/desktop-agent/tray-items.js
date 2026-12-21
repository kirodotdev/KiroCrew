"use strict";

// The desktop agent's items in the tray menu (close-hide-notice.js places
// them). Main-process text is English-only, like the rest of the tray.

/**
 * @param {object} o
 * @param {boolean} o.shown whether the agent is on and this app runs its gateway
 * @param {string} o.accelerator the chord registered now, "" when none is
 * @param {boolean} o.live whether a run or a turn is in progress that this app
 *   can stop, its panel open or not
 * @param {() => void} o.onAsk
 * @param {() => void} o.onStop
 * @returns {object[]} Ask while the agent is shown, and Stop while a run is
 *   live, shown or not: a run keeps its Stop until it ends
 */
function desktopAgentTrayItems({ shown, accelerator, live, onAsk, onStop }) {
  const items = [];
  if (shown === true) {
    const ask = { label: "Ask Kiro Crew", click: () => onAsk() };
    // Shown beside the item only: the global shortcut already holds the chord.
    if (accelerator) Object.assign(ask, { accelerator, registerAccelerator: false });
    items.push(ask);
  }
  if (live === true) items.push({ label: "Stop", click: () => onStop() });
  return items;
}

module.exports = { desktopAgentTrayItems };
