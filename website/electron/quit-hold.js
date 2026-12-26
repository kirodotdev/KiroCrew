"use strict";

const fs = require("node:fs");
const path = require("node:path");

/**
 * Keeps the app's process, with every window closed, until the gateway it started has
 * its stop.
 *
 * A quit asks the gateway to stop and would end the app a tenth of a second later. On
 * Windows the gateway ends with the app, so its shutdown would be cut short and the
 * app backends it had not stopped yet would live on. Elsewhere it survives, but a
 * request not sent yet, or a gateway that has to be signalled because it does not
 * answer, needs the app a moment longer. What "has its stop" means on each system is
 * the supervisor's answer (`stopOnQuit`); here it is a promise.
 *
 * The windows are gone by then, so a person sees nothing of the wait. Opening the app
 * again meanwhile starts it once this process has ended: it still holds the
 * single-instance lock and the profile. What starts then is the program the person
 * opened: an update can have put a newer version beside this one while it ran. It is
 * one start, however often the app is opened, and none beside the one a restart asked
 * for: `app.relaunch` starts one copy per call, and the first of them keeps the lock.
 *
 * @param {{
 *   app: object,
 *   isRelaunching: () => boolean,
 *   osEnding?: () => boolean,
 *   onHold?: () => void,
 *   log?: (line: string) => void,
 *   setTimeoutFn?: typeof setTimeout,
 *   osPlatform?: string,
 *   exists?: (file: string) => boolean,
 * }} deps
 *   `isRelaunching`: a start after this process is asked for (relaunch-intent.js, which
 *   sees every `app.relaunch`, the one made here too).
 *   `osEnding`: the operating system ends the session, which must not be held up.
 *   `onHold` runs once when the wait starts, to take away what is still on screen.
 */

// Only a stop that never settles meets this. A stop can take 15 s until it escalates and
// 3 s more until its own safety net, then reads the processes that are left one by one,
// up to 2 s each, and gives them 10 s more (gateway-stop.js).
const HOLD_LIMIT_MS = 60_000;

function createQuitHold({
  app, isRelaunching, osEnding = () => false, onHold = () => {}, log = () => {},
  setTimeoutFn = setTimeout, osPlatform = process.platform, exists = fs.existsSync,
}) {
  const waitingFor = new Set();
  let holding = false;

  function release(why) {
    if (!holding) return;
    log(`quit: ${why}; the app ends`);
    // Not quit(): every quit handler has run, and they are not made to run twice.
    app.exit(0);
  }

  // Windows only, where the wait is long. An AppImage's program is gone with its launch.
  function programOf(argv) {
    const program = osPlatform === "win32" ? argv[0] : "";
    return program && path.win32.isAbsolute(program) && exists(program) ? { execPath: program } : {};
  }

  return {
    /** A stop this quit started; the app does not end before it settles. */
    until(stop) {
      waitingFor.add(stop);
      const done = () => {
        waitingFor.delete(stop);
        if (!waitingFor.size) release("the gateway has its stop");
      };
      Promise.resolve(stop).then(done, done);
    },
    /** The `will-quit` listener: every window is closed. */
    onWillQuit(event) {
      if (!waitingFor.size || osEnding()) return;
      event.preventDefault();
      if (holding) return;
      holding = true;
      log("quit: waiting for the gateway to stop");
      setTimeoutFn(() => release("the gateway did not stop in time"), HOLD_LIMIT_MS);
      try { onHold(); } catch { /* the wait matters more than the screen */ }
    },
    /**
     * Somebody opens the app again. True when this process is only waiting to end: the
     * app then starts afterwards, as `argv` (a second launch's own command line) says.
     */
    reopen(argv) {
      if (!holding) return false;
      log("quit: the app was opened again; it starts once this one has ended");
      if (!isRelaunching()) app.relaunch(argv ? { ...programOf(argv), args: argv.slice(1) } : {});
      return true;
    },
  };
}

module.exports = { HOLD_LIMIT_MS, createQuitHold };
