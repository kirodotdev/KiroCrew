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
 *
 * It also holds how a Linux package starts its next copy (`relaunchAsChild`).
 */

const childProcess = require("node:child_process");
const fs = require("node:fs");

let relaunching = false;
let overnight = false;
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
 * Record that the quit under way is the overnight update's relaunch. The gateway keeps
 * the session yeses (Trust's once-a-session answers, an AWS mode's confirm) across it,
 * as across its own overnight restart; every other relaunch keeps none.
 */
function noteOvernightRelaunch() {
  relaunching = true;
  overnight = true;
}

/**
 * What the gateway's stop is told of this quit (`postShutdown`'s `restart`): `false`
 * for no relaunch, `"overnight"` for the overnight update's, else `true`.
 */
function restartKind() {
  if (!relaunching) return false;
  return overnight ? "overnight" : true;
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

// The next copy must not hold this one's open files and sockets, and Chromium does not mark
// its own close-on-exec: bash closes them, which plain sh cannot do above number 9. Then it
// reads the command from its standard input, a pipe that ends when this process does.
const START_AFTER_THIS = `for fd in /proc/$$/fd/*; do
  fd=\${fd##*/}
  if [ "$fd" -gt 2 ]; then exec {fd}>&-; fi
done
mapfile -d "" -t command
exec "\${command[@]}" </dev/null`;

/**
 * A .deb or .rpm: replace `app.relaunch` with a start as an ordinary child process.
 *
 * Electron starts the new copy with the kernel flag no_new_privs. Nothing can take the
 * flag off again, and every program below inherits it: pkexec cannot become root, so no
 * later update installs, and neither can sudo in the app's own terminal. electron-updater
 * calls `app.relaunch()` too after it has installed a package, so this covers that start.
 * An AppImage keeps Electron's: its program is gone from the disk once this process ends.
 */
function relaunchAsChild(app, { spawn = childProcess.spawn } = {}) {
  app.relaunch = ({ execPath = process.execPath, args = process.argv.slice(1) } = {}) => {
    const child = spawn("/bin/bash", ["-c", START_AFTER_THIS], {
      detached: true, stdio: ["pipe", "ignore", "ignore"],
    });
    const failed = (err) => console.error("could not start the app again:", err);
    child.once("error", failed);
    child.stdin.on("error", failed);
    child.stdin.write([execPath, ...args].map((part) => `${part}\0`).join(""));
    child.unref();
  };
}

/** Linux: whether no program that this process starts can become root (see relaunchAsChild). */
function cannotBecomeRoot({ readStatus = () => fs.readFileSync("/proc/self/status", "utf8") } = {}) {
  try {
    return /^NoNewPrivs:\s*1$/m.test(readStatus());
  } catch {
    return false;
  }
}

function resetForTests() {
  relaunching = false;
  overnight = false;
  returning = false;
}

module.exports = {
  noteRelaunch, isRelaunching, noteOvernightRelaunch, restartKind, noteReturn, comesBack,
  relaunchUnnoted, watchRelaunch, relaunchAsChild, cannotBecomeRoot, resetForTests,
};
