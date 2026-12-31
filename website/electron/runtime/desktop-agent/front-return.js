"use strict";

// Gives the front back to the app the person was in, once the panel they
// clicked hides.
//
// A click on the panel makes Kiro Crew the active app: macOS lets a click pass
// without that only on a real NSPanel, and Electron's "panel" window is an
// NSWindow. When the panel then hides, Kiro Crew stays in front and the
// person's keys go nowhere they look. So the app that was in front before is
// brought forward again, as a click on its Dock tile would.
//
// Only what such a click took is given back. Nothing happens when Kiro Crew was
// the active app before the click, when the person went to another app or to
// another window of Kiro Crew since, when the panel hides without the keys, or
// when that app is gone.
//
// Finder is left where it is: opened with no window of its own it makes one,
// and whether it has one cannot be told from here.
//
// Electron and the reads of macOS come in as callbacks, so this runs in tests.

const { execFile } = require("node:child_process");

const LSAPPINFO = "/usr/bin/lsappinfo";
const READ_TIMEOUT_MS = 2000;
/** A press this soon, in ms, after the app became active is the one that made it
 *  so: macOS tells of the activation first. */
const SAME_CLICK_MS = 50;
const FINDER = "/System/Library/CoreServices/Finder.app";

const lsappinfo = (args, run) => new Promise((resolve) => {
  run(LSAPPINFO, args, { encoding: "utf8", timeout: READ_TIMEOUT_MS }, (err, stdout) => resolve(err ? "" : String(stdout || "")));
});

/** The value `lsappinfo info` prints for *key*, or undefined. */
function valueOf(text, key) {
  const line = text.split("\n").find((one) => one.startsWith(`"${key}"=`));
  try {
    return line && JSON.parse(line.slice(key.length + 3));
  } catch {
    return undefined;
  }
}

/** One running app: its LaunchServices number, its process and its bundle. */
const readApp = async (asn, run) => {
  const info = await lsappinfo(["info", "-only", "pid", "-only", "bundlepath", asn], run);
  return { asn, pid: valueOf(info, "pid"), bundle: valueOf(info, "LSBundlePath") };
};

/**
 * The app that was in front before this one, or null. lsappinfo lists the
 * running apps that show, the front one first.
 *
 * @param {object} [deps]
 * @param {number} [deps.pid] this process
 * @param {Function} [deps.run] `child_process.execFile`, injected for tests
 * @returns {Promise<{asn: string, pid: number, bundle: string}|null>} never rejects
 */
async function readAppBehind({ pid = process.pid, run = execFile } = {}) {
  try {
    // ASN:0x0-0x1a2b3c-"Name": ASN:0x0-0x4d5e6f-"Other_Name":
    const asns = (await lsappinfo(["visibleProcessList"], run)).split("ASN:").slice(1, 3).map((one) => `ASN:${one.slice(0, one.indexOf('-"'))}`);
    for (const asn of asns) {
      const one = await readApp(asn, run);
      if (one.pid === pid) continue;
      return typeof one.pid === "number" && typeof one.bundle === "string" && one.bundle.startsWith("/") && one.bundle.endsWith(".app") ? one : null;
    }
  } catch {
    /* no answer names no app */
  }
  return null;
}

/** Whether *one*, from `readAppBehind`, is running still. Never rejects. */
async function stillRuns(one, run = execFile) {
  try {
    return (await readApp(one.asn, run)).pid === one.pid;
  } catch {
    return false;
  }
}

/**
 * @param {object} deps
 * @param {{ on: Function, removeListener?: Function }} deps.app Electron's app
 * @param {string} deps.platform `process.platform`
 * @param {(target: string) => Promise<string>} deps.openPath Electron's
 *   `shell.openPath`: "" once opened, an error message otherwise
 * @param {() => Promise<object|null>} [deps.appBehind] `readAppBehind`
 * @param {(one: object) => Promise<boolean>} [deps.runs] `stillRuns`
 * @param {(line: string) => void} [deps.log]
 * @returns {{ pressed: () => void, keysLeft: () => void, shown: () => void, hiding: (hasKeys: boolean) => Promise<void>, dispose: () => void }}
 *   *pressed*: a press on the panel; *keysLeft*: the panel lost the keys;
 *   *shown*: it shows, or was asked to; *hiding*: it hides now, with the keys or not
 */
function createFrontReturn({ app, platform, openPath, appBehind = readAppBehind, runs = (one) => stillRuns(one), log = () => {} }) {
  let activeAt = -Infinity;
  /** The read of the app a click on the panel took the front from, while the
   *  person is still in the panel. */
  let taken = null;
  /** The hide that gives the front back: none once the person did anything else. */
  let hide = null;
  const cameForward = () => { activeAt = performance.now(); };
  const wentBack = () => { taken = hide = null; };
  const mac = platform === "darwin";
  if (mac) {
    app.on("did-become-active", cameForward);
    app.on("did-resign-active", wentBack);
  }
  return {
    pressed() { if (performance.now() - activeAt < SAME_CLICK_MS) taken = appBehind(); },
    keysLeft() { taken = null; },
    shown() { hide = null; },
    async hiding(hasKeys) {
      const read = hasKeys ? taken : null;
      taken = null;
      if (!read) return;
      const mine = (hide = {});
      const one = await read;
      if (!one || one.bundle === FINDER || !(await runs(one)) || hide !== mine) return;
      try {
        const error = await openPath(one.bundle);
        if (error) log(`desktop agent: the app in front before did not come back: ${error}`);
      } catch (err) {
        log(`desktop agent: the app in front before did not come back: ${err && err.message}`);
      }
    },
    dispose() {
      if (!mac || typeof app.removeListener !== "function") return;
      app.removeListener("did-become-active", cameForward);
      app.removeListener("did-resign-active", wentBack);
    },
  };
}

module.exports = { createFrontReturn, readAppBehind, stillRuns };
