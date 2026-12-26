"use strict";

/**
 * idle-ticks.js — how an app-list poller leaves ticks out while nothing can change.
 *
 * Every `/api/apps` probe makes the gateway rebuild every installed app's row. A
 * poller whose last tick could change nothing until the gateway's answer does (the
 * answer was a real one and the poller serves nothing) leaves out 1, 3, 7, then 11
 * ticks between probes: one probe a minute at a 5 s tick. Any other tick, or a
 * focused shell window (where an app is turned on), brings back every tick.
 */

const MAX_QUIET_TICKS = 11;

/** @param {() => boolean} userActive true while one of the shell's windows is focused */
function createIdleTicks(userActive) {
  let quiet = 0;
  let left = 0;
  return {
    /** True when this tick is left out. */
    skip() {
      if (left === 0 || userActive()) return false;
      left -= 1;
      return true;
    },
    /** After a tick ran: *idle* when it could change nothing. */
    record(idle) {
      quiet = idle && !userActive() ? Math.min(quiet * 2 + 1, MAX_QUIET_TICKS) : 0;
      left = quiet;
    },
  };
}

module.exports = { createIdleTicks };
