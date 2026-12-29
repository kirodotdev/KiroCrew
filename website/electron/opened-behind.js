"use strict";

/**
 * A start that nobody waits for.
 *
 * A quit that puts in an update opens the app again when that is over, and so does one
 * whose update could not go in. The person has quit it and does something else by then.
 * So the window is there, but behind every other one, and the keyboard stays where it is:
 * no update surface opens by itself
 * (docs/decisions/2026-12-08-updates-install-overnight-and-never-pop-up.md).
 *
 * Each system in SYSTEMS has its own way to tell the new start (`take`), to show its
 * window (`show`) and to open the app without an installer (`openAfterThis`). A system
 * that is not there leaves the app closed after a plain quit. What the callers below are
 * given beside `osPlatform` goes on to it.
 */

const path = require("node:path");
const childProcess = require("node:child_process");
const { resolveHome } = require("./home-dir");

// What such a start is told: whether the quit before it got its update in.
const WITH_UPDATE = "with-update";
const WITHOUT_UPDATE = "without-update";

// macOS: `open` hands its environment on to the app. mac-switch.py sets this one too.
const VARIABLE = "KIROCREW_OPENED_BEHIND";

/**
 * What was chosen for this start alone, in its environment, and holds for the one after it:
 * another Crew home, as this app reads it, and another port. The app takes nothing else over.
 */
function chosenForStart(env) {
  return {
    ...(env.KIROCREW_HOME ? { KIROCREW_HOME: resolveHome({ env }) } : {}),
    ...(env.KIROCREW_PORT ? { KIROCREW_PORT: env.KIROCREW_PORT } : {}),
  };
}

const SYSTEMS = {
  darwin: {
    /** Taken out of the environment: neither a program that this app starts nor the app it restarts as is one. */
    take({ env }) {
      const says = env[VARIABLE];
      delete env[VARIABLE];
      return says;
    },
    /**
     * `open -g` starts the app without bringing it in front, but a window that is shown the
     * ordinary way brings it there after all. Neither of these does. Both put the window on
     * top, and `blur` orders it to the back before the screen is drawn.
     */
    show(win, { maximized }) {
      if (maximized) win.maximize();
      else win.showInactive();
      win.blur();
    },
    /** Not app.relaunch(): that start comes in front, and the gateway takes it for a restart (relaunch-intent.js). */
    openAfterThis({ bundle = path.resolve(process.execPath, "..", "..", ".."), pid = process.pid, spawn = childProcess.spawn, env = process.env }) {
      const wait = 'while kill -0 "$1" 2>/dev/null; do sleep 0.1; done; exec /usr/bin/open -n -g "$2"';
      const child = spawn("/bin/sh", ["-c", wait, "sh", String(pid), bundle], {
        detached: true, stdio: "ignore", env: { ...chosenForStart(env), [VARIABLE]: WITHOUT_UPDATE },
      });
      child.once("error", () => {});
      child.unref();
    },
  },
};

let cameWithoutUpdate = false;

/** Whether the app opens again after every quit that puts in an update, not only after a restart. */
function returnsAfterUpdate(osPlatform) {
  return Object.hasOwn(SYSTEMS, osPlatform);
}

/** Whether this start is one. Asked once, before anything else is started. */
function takeOpenedBehind({ osPlatform = process.platform, env = process.env, ...how } = {}) {
  const says = returnsAfterUpdate(osPlatform) ? SYSTEMS[osPlatform].take({ env, ...how }) : "";
  cameWithoutUpdate = says === WITHOUT_UPDATE;
  return says === WITH_UPDATE || cameWithoutUpdate;
}

/** Show a window that was built hidden, behind every other one and without the keyboard. */
function showBehind(win, { osPlatform = process.platform, ...how } = {}) {
  SYSTEMS[osPlatform].show(win, how);
}

/**
 * Whether the app opens again after a plain quit whose update does not go in.
 *
 * Once only: what kept the update out may do so at every quit, and an app that always comes
 * back is one that nobody can quit.
 */
function returnsWithoutUpdate() {
  return !cameWithoutUpdate;
}

/** Open this app again, behind, once it has ended, or return false: returnsWithoutUpdate(). */
function openBehindAfterThis({ osPlatform = process.platform, ...how } = {}) {
  if (!returnsWithoutUpdate()) return false;
  SYSTEMS[osPlatform].openAfterThis(how);
  return true;
}

module.exports = {
  VARIABLE, WITH_UPDATE, WITHOUT_UPDATE, chosenForStart, returnsAfterUpdate, takeOpenedBehind, showBehind,
  returnsWithoutUpdate, openBehindAfterThis,
};
