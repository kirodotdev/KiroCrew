"use strict";

/**
 * Quit on SIGTERM and SIGHUP, and say that the user did not choose that quit.
 *
 * On POSIX a Linux logout, `systemctl stop`, a scripted `kill` and the restart
 * handoff stopping its unconfirmed successor all arrive as a signal. Electron's
 * own handler turns one into the same `before-quit` the Quit menu item causes, so
 * the quit handler cannot tell them apart. SIGINT stays with Electron: Ctrl+C is
 * a stop the user chose.
 */

const { createQuitHold: holdQuit } = require("./quit-hold");
const { continueQuit, isContinuedQuit } = require("./relaunch-intent");

let signalQuit = false;
let armSignals = () => {};

/**
 * Watch the app's quits. Call it before the app's own `before-quit` listener is
 * added, so that one reads the answer for its quit, and before the first window
 * is built, so every page is watched.
 *
 * `onQuit` runs on every quit with whether the latest request came from a signal
 * rather than the user.
 */
function watchQuits(app, onQuit) {
  let lastQuit;
  app.on("before-quit", (event) => {
    lastQuit = event;
    if (!isContinuedQuit()) signalQuit = false;
    onQuit(signalQuit);
  });
  // A page's `beforeunload` (an unsaved edit) that refuses to close cancels the quit
  // and its reason, so the next signal must ask it again. A quit still held goes on.
  // A listener that prevents the page's event lets it close after all: read that last.
  app.on("web-contents-created", (_event, contents) => {
    contents.on("will-prevent-unload", (event) => {
      queueMicrotask(() => {
        if (event.defaultPrevented || lastQuit?.defaultPrevented) return;
        signalQuit = false;
        armSignals();
      });
    });
  });
}

/**
 * Pass on a Quit the user makes after a signal's quit started the gateway stop.
 * The quit's teardown runs once, so that stop was sent as nobody's choice. Call it
 * after the listener that starts the stop.
 *
 * @param {{
 *   app: {on: (event: string, listener: () => void) => void},
 *   onUserQuit: () => void,
 * }} deps  `onUserQuit` runs at most once.
 */
function followQuitStop({ app, onUserQuit }) {
  let started = false;
  let stoppedForSignal = false;
  app.on("before-quit", () => {
    if (!started) {
      started = true;
      stoppedForSignal = signalQuit;
    } else if (stoppedForSignal && !signalQuit) {
      stoppedForSignal = false;
      onUserQuit();
    }
  });
}

/**
 * The quit hold (quit-hold.js), whose replay, after the stop or at its cap,
 * continues the request it held instead of making a new one.
 */
function createQuitHold(options) {
  return holdQuit({ ...options, app: { quit: () => continueQuit(options.app) } });
}

/**
 * Take the signals. Call it once the app is ready: Electron installs its handlers
 * during startup and would replace an earlier one. Each signal is taken once, as
 * Electron takes it, so a second one ends an app whose quit is stuck.
 *
 * @param {{
 *   app: {quit: () => void},
 *   onSignal: (signal: string) => void,
 *   processObj?: NodeJS.Process,
 * }} deps  `onSignal` runs before the quit starts.
 */
function quitOnSignal({ app, onSignal, processObj = process }) {
  if (processObj.platform === "win32") return;
  const take = (signal) => {
    signalQuit = true;
    try {
      onSignal(signal);
    } finally {
      continueQuit(app);
    }
  };
  armSignals = () => {
    for (const signal of ["SIGTERM", "SIGHUP"]) {
      if (!processObj.listeners(signal).includes(take)) processObj.once(signal, take);
    }
  };
  armSignals();
}

module.exports = { quitOnSignal, watchQuits, followQuitStop, createQuitHold };
