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
const { relaunchUnnoted } = require("./relaunch-intent");

// What such a start is told: whether the quit before it got its update in.
const WITH_UPDATE = "with-update";
const WITHOUT_UPDATE = "without-update";

// macOS: `open` hands its environment on to the app. mac-switch.py sets this one too.
const VARIABLE = "KIROCREW_OPENED_BEHIND";

// Windows: one option goes the whole way. The quit gives it to the installer
// (runtime/update/win-prepare.js), and that to the app it starts (StartApp in
// build/installer.nsh). An installer or an app from before it does not know it, and the
// app opens as after a restart.
const OPTION = "--open-behind";
const OPTION_WITHOUT_UPDATE = `${OPTION}=${WITHOUT_UPDATE}`;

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
  win32: {
    /**
     * Taken out of what Electron hands on to the app it restarts as: a person asks for that
     * one. The only restart that nobody asks for gives its arguments itself
     * (gpu-crash-fallback.js), so process.argv keeps the word.
     */
    take({ app, argv = process.argv }) {
      if (!opensBehind(argv)) return "";
      const args = argumentsInFront(argv);
      const relaunch = app.relaunch.bind(app);
      app.relaunch = (options) => relaunch({ args, ...options });
      return argv.includes(OPTION_WITHOUT_UPDATE) ? WITHOUT_UPDATE : WITH_UPDATE;
    },
    /**
     * showInactive() by itself leaves the keyboard alone, but Windows then puts the window in
     * front of the one the person looks at, unless they have just pressed a key. `blur` after
     * it does so when they have. Electron can place a window only right above another one. A
     * window that is minimized lies behind all others, so one of our own is the mark, for a
     * moment and too small to be seen. maximize() takes the keyboard: it waits until the
     * person comes to the window.
     */
    show(win, { maximized, BaseWindow }) {
      const mark = new BaseWindow({
        show: false, x: 0, y: 0, width: 1, height: 1, frame: false, transparent: true, skipTaskbar: true, focusable: false,
      });
      try {
        mark.showInactive();
        mark.minimize();
        win.moveAbove(mark.getMediaSourceId());
      } catch {
        // It comes in front then, still without the keyboard.
      } finally {
        mark.destroy();
      }
      win.showInactive();
      if (maximized) win.once("focus", () => { if (!win.isDestroyed()) win.maximize(); });
    },
    /**
     * As the installer would start it. Whether the update has failed or only waits is on
     * record (forgetSettled in runtime/update/install-retry.js). The quit stays the person's own.
     * A person's `--disable-gpu` (disable-gpu.js) goes on; a link that this app has opened does not.
     */
    openAfterThis({ app, argv = process.argv }) {
      const gpu = argv.includes("--disable-gpu") ? ["--disable-gpu"] : [];
      relaunchUnnoted(app, { args: [...gpu, "--updated", OPTION_WITHOUT_UPDATE] });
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

/**
 * Windows: an installer that does not know OPTION starts the app with --updated alone, also
 * when the update did not go in. The record tells then (forgetSettled in
 * runtime/update/install-retry.js).
 */
function noteWithoutUpdate() {
  cameWithoutUpdate = true;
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

/** Windows: whether a command line is one of a start like this. */
function opensBehind(argv) {
  return argv.includes(OPTION) || argv.includes(OPTION_WITHOUT_UPDATE);
}

/** Windows: the arguments of a command line for a start that somebody waits for. */
function argumentsInFront(argv) {
  return argv.slice(1).filter((arg) => arg !== OPTION && arg !== OPTION_WITHOUT_UPDATE);
}

/**
 * Windows: what a plain quit asks of the installer: to open the app again, behind. An app
 * that came back without its update comes back only when this one goes in (without
 * --force-run): returnsWithoutUpdate().
 */
function installerOptions() {
  return returnsWithoutUpdate() ? ["--force-run", OPTION] : [OPTION];
}

module.exports = {
  VARIABLE, OPTION, OPTION_WITHOUT_UPDATE, WITH_UPDATE, WITHOUT_UPDATE, chosenForStart,
  returnsAfterUpdate, takeOpenedBehind, noteWithoutUpdate, showBehind, returnsWithoutUpdate, openBehindAfterThis,
  opensBehind, argumentsInFront, installerOptions,
};
