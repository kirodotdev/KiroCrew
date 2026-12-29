"use strict";

/**
 * Whether the app's current quit is a relaunch rather than a Quit the user chose.
 *
 * The gateway keeps its YOLO and chat trust across every exit the user did not
 * choose, and the desktop tells it which quit is a user stop (`stopOnQuit`'s
 * `userStop`). A relaunch is a restart: the GPU-crash fallback's automatic one, the
 * update "Restart now", the dashboard's relaunch, a managed update's apply. Each of
 * them calls `app.relaunch()` before it quits, except the "Restart now" of a staged
 * update, which quits for the installer and calls `noteRelaunch()` itself.
 * `watchRelaunch(app)` wraps `app.relaunch` once at startup so every caller is seen.
 */

let relaunching = false;
let returning = false;
const unwatched = new WeakMap(); // app -> its own relaunch()

/** Record that the quit under way is a relaunch. */
function noteRelaunch() {
  relaunching = true;
}

/** Whether a relaunch was asked for in this run of the app. */
function isRelaunching() {
  return relaunching;
}

/**
 * Record that something opens the app once this process has ended, although the person
 * quit it: their quit had an update to put in. To the gateway it stays a Quit.
 */
function noteReturn() {
  returning = true;
}

/** Whether the app starts again after this process, a restart or not. */
function comesBack() {
  return relaunching || returning;
}

/** `app.relaunch(options)` for such a return: no restart that anybody asked for. */
function relaunchUnnoted(app, options) {
  const relaunch = unwatched.get(app);
  if (relaunch) relaunch(options);
  else app.relaunch(options);
}

/** Wrap `app.relaunch` so every call notes the relaunch first. Idempotent. */
function watchRelaunch(app) {
  if (!app || typeof app.relaunch !== "function" || app.relaunch.__notesRelaunch) return;
  const original = app.relaunch.bind(app);
  const wrapped = (...args) => {
    noteRelaunch();
    return original(...args);
  };
  wrapped.__notesRelaunch = true;
  unwatched.set(app, original);
  app.relaunch = wrapped;
}

function resetForTests() {
  relaunching = false;
  returning = false;
}

module.exports = { noteRelaunch, isRelaunching, noteReturn, comesBack, relaunchUnnoted, watchRelaunch, resetForTests };
