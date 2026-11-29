// The feed lane's phases: five small enums in place of the booleans its check,
// download, quit and install used to coordinate through. Each changes only
// through its own transition(), which throws on a move the lane never makes, so
// an impossible combination stops where it is made instead of steering a later
// handler. auto-update.lane-phases.test.js drives the real lane to every
// combination it reaches and pins it to these values.
//
// Five rather than one, because some of them overlap on purpose: a check can
// still be in flight while the quit path installs, a stage with no version can
// install while its download still runs, and a retraction can release the quit
// claim while the quit path still holds the quit.

/** For each enum, the moves the lane makes from each value; the first value is where it starts. */
const MOVES = {
  // The one electron-updater check that can be in flight, and which gate gave
  // up waiting for it (its late outcome is then inert; see freshness-gate.js).
  check: {
    idle: ["running"],
    running: ["idle", "abandoned-by-download", "abandoned-by-quit"],
    "abandoned-by-download": ["idle", "running"],
    "abandoned-by-quit": ["idle", "running"],
  },
  // Which freshness gate is waiting on the feed: a Download click's, or the quit's verify.
  gateOwner: {
    none: ["download", "install"],
    download: ["none"],
    install: ["none"],
  },
  download: {
    idle: ["running"],
    running: ["idle"],
  },
  // The quit handler took this quit for an install.
  quitClaim: {
    none: ["claimed"],
    claimed: ["none"],
  },
  // The quit-time install: holding the quit through its verify and the gateway
  // stop, dispatched, Squirrel.Mac staging it (with a quit held meanwhile), or a
  // quit held during staging that is replayed because the installer refused.
  quitPath: {
    idle: ["holding", "installing"],
    holding: ["idle"],
    installing: ["staging", "idle", "quit-replayed"],
    staging: ["staging-quit-held", "installing"],
    "staging-quit-held": ["installing"],
    "quit-replayed": ["idle"],
  },
};

/**
 * One of the lane's enums. `value` is read freely; `transition(next)` is the
 * only way it changes. Asking for the value it already holds is not a move.
 */
function createPhase(name) {
  const moves = MOVES[name];
  let value = Object.keys(moves)[0];
  return {
    get value() { return value; },
    transition(next) {
      if (next === value) return;
      if (!moves[value].includes(next)) throw new Error(`[update] impossible ${name} move: ${value} -> ${next}`);
      value = next;
    },
  };
}

module.exports = { createPhase };
