"use strict";

// One permission guide's run, from the Allow that showed it to the moment it
// closes: where it sits, and when it ends.
//
// While it runs it polls two readings:
// - System Settings' window frame, at once and then every FRAME_POLL_MS
//   (`readFrame`, the gateway's settings-window read): a frame, null when the
//   gateway answered no window, or undefined when the read got no answer (a
//   timeout, a refusal, a body that is not one). Each frame places the guide
//   under that window (`onFrame`). With no frame in the first FALLBACK_MS, the
//   guide shows at its fallback spot (`onFallback`), and moves once a frame
//   arrives. A read with no answer changes nothing.
// - this app's own readings of both grants, every GRANT_POLL_MS (`readState`).
//   Each change, from the readings at the start or from the last change, goes
//   to `onState`.
//
// It ends once, on the first of:
// - `granted`: the grant reads granted, or `restart` (Screen Recording on,
//   waiting for a relaunch);
// - `settings_gone`: a frame was seen, and every answer since has been no
//   window for SETTINGS_GONE_MS, counted from the first of them (System
//   Settings closed, quit, minimized or moved to another Space);
// - `expired`: MAX_LIFE_MS after it started;
// - whatever reason the owner ends it with (`end`): the close button, the
//   window going away, a second Allow.
// It never starts again by itself.
//
// Timers and the clock are injected, so a test drives every rule.

const FRAME_POLL_MS = 250;
const GRANT_POLL_MS = 500;
const FALLBACK_MS = 3000;
const SETTINGS_GONE_MS = 1000;
const MAX_LIFE_MS = 10 * 60 * 1000;

/** The readings `readState` answers, in the order a change is keyed on. */
const GRANT_KEYS = Object.freeze(["accessibility", "screen_recording"]);
/** A grant on: `restart` is Screen Recording on, waiting for a relaunch. */
const GRANTED_READINGS = new Set(["granted", "restart"]);

/**
 * @param {object} deps
 * @param {string} deps.grant `accessibility` or `screen_recording`
 * @param {() => Promise<object|null|undefined>} deps.readFrame System Settings'
 *   frame, null for the gateway's answer of no window, undefined for no answer
 * @param {() => { accessibility: string, screen_recording: string }} deps.readState
 *   this app's own readings of both grants
 * @param {(state: object) => void} [deps.onState] the readings, each time they change
 * @param {(frame: object) => void} deps.onFrame
 * @param {() => void} deps.onFallback
 * @param {(reason: string) => void} deps.onEnd
 * @param {{ setInterval: Function, clearInterval: Function, setTimeout: Function,
 *   clearTimeout: Function }} deps.timers
 * @param {() => number} deps.now monotonic milliseconds
 * @param {(line: string) => void} [deps.log]
 * @returns {{ grant: string, end: (reason: string) => void, ended: () => boolean }}
 */
function startGuideSession({
  grant,
  readFrame,
  readState,
  onState = () => {},
  onFrame,
  onFallback,
  onEnd,
  timers,
  now,
  log = () => {},
}) {
  let ended = false;
  /** A frame has answered. */
  let seen = false;
  /** When the first answer of no window since the newest frame came, or null. */
  let goneSince = null;
  /** A frame read is out: the next tick waits for it. */
  let reading = false;
  const stops = [];

  const quietly = (label, fn) => {
    try {
      fn();
    } catch (err) {
      log(`permission guide: ${label} failed: ${err && err.message}`);
    }
  };

  function end(reason) {
    if (ended) return;
    ended = true;
    for (const stop of stops.splice(0)) stop();
    quietly("end", () => onEnd(reason));
  }

  function settleFrame(frame) {
    reading = false;
    if (ended || frame === undefined) return;
    if (frame) {
      seen = true;
      goneSince = null;
      quietly("place", () => onFrame(frame));
      return;
    }
    if (!seen) return;
    if (goneSince === null) goneSince = now();
    if (now() - goneSince >= SETTINGS_GONE_MS) end("settings_gone");
  }

  function pollFrame() {
    if (ended || reading) return;
    reading = true;
    let pending;
    try {
      pending = Promise.resolve(readFrame());
    } catch {
      pending = Promise.resolve(undefined);
    }
    pending.then(settleFrame, () => settleFrame(undefined));
  }

  const readings = () => {
    try {
      const state = readState();
      return state && typeof state === "object" ? state : null;
    } catch {
      return null;
    }
  };
  const keyOf = (state) => GRANT_KEYS.map((key) => String(state[key])).join(" ");
  const before = readings();
  /** The readings the last change carried, or the ones at the start. */
  let lastKey = before ? keyOf(before) : "";

  function pollGrant() {
    if (ended) return;
    const state = readings();
    if (!state) return;
    const key = keyOf(state);
    if (key !== lastKey) {
      lastKey = key;
      quietly("state", () => onState({ ...state }));
    }
    if (GRANTED_READINGS.has(state[grant])) end("granted");
  }

  const every = (fn, ms) => {
    const handle = timers.setInterval(fn, ms);
    stops.push(() => timers.clearInterval(handle));
  };
  const after = (fn, ms) => {
    const handle = timers.setTimeout(fn, ms);
    stops.push(() => timers.clearTimeout(handle));
  };

  every(pollFrame, FRAME_POLL_MS);
  every(pollGrant, GRANT_POLL_MS);
  after(() => {
    if (!ended && !seen) quietly("fallback", onFallback);
  }, FALLBACK_MS);
  after(() => end("expired"), MAX_LIFE_MS);
  pollFrame();

  return { grant, end, ended: () => ended };
}

module.exports = {
  startGuideSession,
  FRAME_POLL_MS,
  GRANT_POLL_MS,
  FALLBACK_MS,
  SETTINGS_GONE_MS,
  MAX_LIFE_MS,
};
