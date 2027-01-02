"use strict";

// Gives the front back to the app the person was in, once the panel they
// clicked hides, or stays with nothing to type in it (`giving`).
//
// A click on the panel makes Kiro Crew the active app: macOS lets a click pass
// without that only on a real NSPanel, and Electron's "panel" window is an
// NSWindow. When the panel then hides, Kiro Crew stays in front and the
// person's keys go nowhere they look. So the app that was in front before is
// brought forward again, as a click on its Dock tile would.
//
// As a key window hides, macOS gives the keys to the active app's next window and
// raises it, before any other app can be asked for. So for that moment the app's
// other windows take no keys (as mochi/panelWindow.js does), and stay where they are.
//
// That app is read before the click, whose own work is to bring this one in front, and
// is kept by its identity: no later read can name another. macOS is asked as the panel
// gets the keys with no click, as it loses them, as it is shown without them and as the
// pointer comes over it. The first of these waits for the answer: a click may follow at
// once. A click that comes while one of the others is asked waits for its answer.
// A window of this app that gets the keys, or a click on the Dock tile, says that
// the person is in this app. Electron's `did-become-active` is not used: it was seen not
// to come with such a click.
//
// Only what such a click took is given back. Nothing happens when Kiro Crew was
// the active app before the click, when the person went to another app or to
// another window of Kiro Crew since, when the panel hides without the keys, or
// when that app is gone.
//
// A panel that stays lets go of its keys in one of three ways. A click on it took the
// front: that app is brought forward, and has the keys with it. The person was in another
// window of Kiro Crew: that window gets them. The shell gave the panel its keys and no
// click came since, so the app in front never left it: the panel only gives them up, and
// macOS has them go to that app. Electron's `isActive` does not tell this: it is true as
// soon as the panel has the keys, also while macOS names another app as the front one.
//
// Finder is left where it is: opened with no window of its own it makes one,
// and whether it has one cannot be told from here.
//
// Electron and the reads of macOS come in as callbacks, so this runs in tests.

const { execFile, execFileSync } = require("node:child_process");

const LSAPPINFO = "/usr/bin/lsappinfo";
const READ_TIMEOUT_MS = 2000;
/** How long, in ms, the other windows take no keys as the panel hides. The window
 *  server was seen to be done well before. */
const NO_KEYS_MS = 300;
/** The shell waits this long, in ms, for each read of the front app. Both take about 20. */
const FRONT_TIMEOUT_MS = 250;
/** How often, in ms, a pointer that moves over the resting panel has the front app read. */
const LOOK_EVERY_MS = 500;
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

/** What names one running app: its process and its bundle. */
const infoOf = (asn) => ["info", "-only", "pid", "-only", "bundlepath", asn];

/** The app *asn* that *info* tells of, or null for this process and for a program with no app bundle. */
function otherApp(asn, info, ownPid) {
  const app = { asn, pid: valueOf(info, "pid"), bundle: valueOf(info, "LSBundlePath") };
  const named = typeof app.pid === "number" && typeof app.bundle === "string" && app.bundle.startsWith("/") && app.bundle.endsWith(".app");
  return named && app.pid !== ownPid ? app : null;
}

/**
 * The app in front now, read at once: null when it is this one, or unread. Never throws.
 *
 * @param {object} [deps]
 * @param {number} [deps.pid] this process
 * @param {Function} [deps.run] `child_process.execFileSync`, injected for tests
 * @returns {{asn: string, pid: number, bundle: string}|null}
 */
function readFrontNow({ pid = process.pid, run = execFileSync } = {}) {
  try {
    const ask = (args) => String(run(LSAPPINFO, args, { encoding: "utf8", timeout: FRONT_TIMEOUT_MS }));
    const asn = ask(["front"]).trim();
    return otherApp(asn, ask(infoOf(asn)), pid);
  } catch {
    return null;
  }
}

/** The same, without waiting; or, *behind*, the app right behind the front one, in
 *  macOS's list of the apps that show. Never rejects. */
async function readFront({ behind = false, pid = process.pid, run = execFile } = {}) {
  try {
    const told = await lsappinfo([behind ? "visibleProcessList" : "front"], run);
    // ASN:0x0-0x1a2b3c-"Name": ASN:0x0-0x4d5e6f-"Other_Name":
    const asn = behind ? `ASN:${told.split("ASN:")[2].split('-"')[0]}` : told.trim();
    return otherApp(asn, await lsappinfo(infoOf(asn), run), pid);
  } catch {
    return null;
  }
}

/** Whether *one*, from `readFront`, is running still. Never rejects. */
async function stillRuns(one, run = execFile) {
  try {
    return valueOf(await lsappinfo(infoOf(one.asn), run), "pid") === one.pid;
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
 * @param {{ getAllWindows: () => object[] }} deps.BaseWindow
 *   Electron's class, which lists every window of this app
 * @param {() => object|null} [deps.frontNow] `readFrontNow`
 * @param {(which?: { behind: boolean }) => Promise<object|null>} [deps.front] `readFront`
 * @param {(one: object) => boolean} deps.isPanel whether a window is the panel
 * @param {(one: object) => Promise<boolean>} [deps.runs] `stillRuns`
 * @param {(line: string) => void} [deps.log]
 * @returns {{ looked: () => void, tookKeys: () => void, pressed: () => void, typed: () => void, keysLeft: () => void, shown: () => void, hiding: (hasKeys: boolean) => Promise<void>, giving: () => boolean, dispose: () => void }}
 *   *looked*: the panel shows with no keys, or the pointer is over it then;
 *   *tookKeys*: the panel was given its keys just now, with no click;
 *   *pressed*: a press on the panel; *typed*: a key in it; *keysLeft*: the panel lost the keys;
 *   *shown*: it shows, or was asked to; *hiding*: it hides now, with the keys or not;
 *   *giving*: it stays and has no use for its keys. True when it is to give them up itself
 */
function createFrontReturn({ app, platform, openPath, BaseWindow, isPanel, frontNow = readFrontNow, front = readFront, runs = (one) => stillRuns(one), log = () => {} }) {
  /** The other app in front as this was last read, before a click on the panel. */
  let before = null;
  /** The read of it in flight, which leaves *before* as it is until it is answered. */
  let look = null;
  let lookedAt = -Infinity;
  /** The app a click on the panel took the front from, or a promise of it, while the
   *  person is still in the panel. */
  let taken = null;
  /** What gives the front back now: none once the person did anything else. */
  let back = null;
  /** The other window of this app the person was in last, until they go to another app. */
  let own = null;
  /** The shell gave the panel the keys it has, and no click on it came since. */
  let lent = false;
  // The person chose this app: another window of it, or its Dock tile.
  const chosen = () => { before = look = taken = back = null; };
  const watched = new WeakSet();
  /** This app's windows but the panel. The first time, each is asked to tell of its keys. */
  function otherWindows() {
    const others = BaseWindow.getAllWindows().filter((one) => !one.isDestroyed() && !isPanel(one));
    for (const one of others) {
      if (watched.has(one)) continue;
      watched.add(one);
      one.on("focus", () => {
        chosen();
        own = one;
      });
    }
    return others;
  }
  function askFront() {
    otherWindows();
    lookedAt = performance.now();
    const mine = (look = front());
    void mine.then((app) => {
      if (look !== mine) return;
      before = app;
      look = null;
    });
  }
  const wentBack = () => { taken = back = own = null; };
  /** The windows kept from the keys now, each with what ends that. */
  const held = new Map();
  // A click on the Dock tile chooses this app. A window that shows already is only
  // raised by it, so one kept from the keys is given them here.
  const reopened = () => {
    chosen();
    const kept = [...held.keys()];
    for (const release of [...held.values()]) release();
    if (!otherWindows().some((one) => one.isFocused())) kept.find((one) => !one.isDestroyed() && one.isVisible() && one.isFocusable())?.focus();
  };
  const mac = platform === "darwin";
  if (mac) {
    app.on("activate", reopened);
    app.on("did-resign-active", wentBack);
  }
  /** Have macOS find no other window of this app to give the keys to. What a window
   *  is asked to be meanwhile (an app's overlay turns its own keys on and off) is
   *  kept, and is what it gets back. One this app gives the keys to (the dashboard's
   *  shortcut, a click on the Dock tile) has them at once, and no other app comes over it. */
  function keepOthersBack(others) {
    // The time runs from this hide, also when the one before is not done.
    for (const release of [...held.values()]) release();
    for (const one of others.filter((other) => other.isFocusable())) {
      let wanted = true;
      one.setFocusable(false);
      const release = () => {
        clearTimeout(timer);
        held.delete(one);
        delete one.setFocusable;
        delete one.focus;
        delete one.show;
        if (!one.isDestroyed()) one.setFocusable(wanted);
      };
      const timer = setTimeout(release, NO_KEYS_MS);
      held.set(one, release);
      one.setFocusable = (on) => { wanted = on; };
      for (const gives of ["focus", "show"]) {
        one[gives] = () => {
          release();
          one[gives]();
        };
      }
    }
  }
  /** Bring the app forward that a click on the panel took the front from, if one did. */
  async function bringBack(hides) {
    const read = taken;
    taken = null;
    if (!read) return;
    const mine = (back = { read });
    if (hides) keepOthersBack(otherWindows());
    try {
      const one = await read;
      if (!one || one.bundle === FINDER || !(await runs(one)) || back !== mine) return;
      // A window opened since was not asked to tell.
      if (otherWindows().some((other) => other.isFocused())) return;
      const error = await openPath(one.bundle);
      if (error) log(`desktop agent: the app in front before did not come back: ${error}`);
    } catch (err) {
      log(`desktop agent: the app in front before did not come back: ${err && err.message}`);
    }
  }
  return {
    looked() {
      if (!mac) return;
      if (otherWindows().some((one) => one.isFocused())) chosen();
      else if (performance.now() - lookedAt >= LOOK_EVERY_MS) askFront();
    },
    tookKeys() {
      look = null;
      before = mac ? frontNow() : null;
      lent = mac;
    },
    pressed() {
      const [reads, last] = [look, before];
      look = back = null;
      lent = false;
      if (taken) return;
      taken = last;
      if (!reads) return;
      // macOS is being asked. Another app it names had the front before this click. This app
      // may have it by the click alone: if another had it before, that one is right behind now.
      const mine = (taken = reads.then((app) => app || (last && front({ behind: true }))));
      void mine.then((app) => { if (taken === mine) taken = app; });
    },
    typed() {
      if (!back) return;
      taken ??= back.read;
      back = null;
    },
    keysLeft() {
      taken = null;
      lent = false;
      if (mac) askFront();
    },
    shown() {
      back = null;
      if (mac) own = otherWindows().find((one) => one.isFocused()) ?? own;
    },
    async hiding(hasKeys) {
      if (!hasKeys) taken = null;
      await bringBack(true);
    },
    giving() {
      if (taken) void bringBack(false);
      else if (own && !own.isDestroyed() && own.isVisible()) own.focus();
      else return lent;
      return false;
    },
    dispose() {
      if (!mac || typeof app.removeListener !== "function") return;
      app.removeListener("activate", reopened);
      app.removeListener("did-resign-active", wentBack);
    },
  };
}

module.exports = { createFrontReturn, readFrontNow, readFront, stillRuns };
