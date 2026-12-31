"use strict";

// An app that another program installs and updates (an EXTERNALLY-MANAGED marker) prepares no
// update beside itself and does not come back by itself (runtime/update/mac-prepare.js,
// opened-behind.js). One test for each way out of it, on macOS and Windows: what the quit
// does, what starts the app afterwards, and that nothing of the self-updating app was asked.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const cp = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { EventEmitter } = require("node:events");

const { initAutoUpdate } = require("../auto-update");
const { createUpdateArm } = require("../runtime/update/update-arm");
const { createQuitHold } = require("../quit-hold");
const intent = require("../relaunch-intent");
const { makeDeps } = require("./auto-update-test-helpers");

// The stable launch link of the other program. It has to exist, and any file does.
const LINK = process.execPath;
const BARE = { managedBy: "a package manager", updateCommand: "", checkCommand: "", relaunchPath: "" };
const FULL = { ...BARE, updateCommand: "apply", checkCommand: "check", relaunchPath: LINK, updatePrompts: "edition" };

const turns = async () => { for (let i = 0; i < 100; i += 1) await new Promise(setImmediate); };

/**
 * A managed app with main.js's own wiring of a quit: its relaunch watch and its quit hold.
 * `does` gathers all that the ways out may do; `asked` everything of the self-updating app.
 */
async function managedApp(t, { osPlatform, marker = FULL, armed = false, fails = false, sessionEnds = () => false }) {
  intent.resetForTests();
  const does = [];
  const asked = [];
  const { deps, states } = makeDeps({ osPlatform, externallyManaged: marker });
  const bus = new EventEmitter();
  Object.assign(deps.app, {
    on: (ev, fn) => bus.on(ev, fn),
    once: (ev, fn) => bus.once(ev, fn),
    removeListener: (ev, fn) => bus.removeListener(ev, fn),
    quit: () => { does.push("quit"); },
    exit: (code) => { does.push(["exit", code]); },
    relaunch: (options) => { does.push(["relaunch", options]); },
  });
  intent.watchRelaunch(deps.app);
  const hold = createQuitHold({ app: deps.app, comesBack: intent.comesBack, osPlatform, setTimeoutFn: () => 0 });
  const store = new Map();
  const { spawn } = cp;
  t.after(() => { cp.spawn = spawn; intent.resetForTests(); });
  cp.spawn = (command) => {
    if (command !== "check") does.push(["run", command]);
    const child = Object.assign(new EventEmitter(), { stdout: new EventEmitter(), stderr: new EventEmitter() });
    setImmediate(() => {
      if (command === "check" && !does.some((d) => d[1] === "apply")) child.stdout.emit("data", Buffer.from("2.0.0"));
      child.emit("close", command === "apply" && fails ? 1 : 0, null);
    });
    return child;
  };
  const updater = initAutoUpdate({
    ...deps,
    stopGateway: async () => { does.push("stop"); },
    getAutoDownloadPreference: () => false,
    updateArm: createUpdateArm({ store: { get: (k, d) => (store.has(k) ? store.get(k) : d), set: (k, v) => store.set(k, v), delete: (k) => store.delete(k) } }),
    isOsSessionEnding: sessionEnds,
    preparer: new Proxy({}, { get: (_, name) => () => { asked.push(name); } }),
    openBehind: () => { asked.push("openBehind"); return true; },
    onInstallStarting: () => { asked.push("onInstallStarting"); },
    showInstallWindow: () => { asked.push("showInstallWindow"); },
  });
  if (armed) { await updater.check(); await updater.install(); }
  return {
    updater, does, states, hold,
    /** Electron's before-quit. Resolves whether the quit was held. */
    quit: async () => {
      let held = false;
      bus.emit("before-quit", { preventDefault() { held = true; } });
      await turns();
      return held;
    },
    /** Someone clicks the app while its quit still works. */
    openAgain: () => { bus.emit("activate"); bus.emit("second-instance", {}, []); },
    untouched: () => {
      assert.deepEqual(asked, [], "nothing of the self-updating app");
      assert.deepEqual(bus.eventNames().filter((ev) => ev !== "before-quit"), [], "nor does it listen for a click on the app");
    },
  };
}

for (const osPlatform of ["darwin", "win32"]) {
  const managed = (name, run) => test(`managed: as before: ${osPlatform}: ${name}`, run);

  for (const [shape, marker] of [["an empty marker", BARE], ["a marker with commands", FULL]]) {
    managed(`a plain quit with ${shape} and no update is not held, and the app stays closed`, async (t) => {
      const app = await managedApp(t, { osPlatform, marker });
      assert.equal(await app.quit(), false);
      assert.deepEqual(app.does, []);
      assert.equal(intent.comesBack(), false);
      app.untouched();
    });
  }

  managed("a plain quit with an armed update runs the command, and the app stays closed", async (t) => {
    const app = await managedApp(t, { osPlatform, armed: true });
    const quitting = app.quit();
    app.openAgain();
    assert.equal(await quitting, true);
    assert.deepEqual(app.does, ["stop", ["run", "apply"], ["exit", 0]]);
    assert.equal(intent.comesBack(), false);
    assert.ok(app.states.every((s) => !("reopens" in s)), "it does not say that it opens again");
    app.untouched();
  });

  managed("a plain quit whose command fails ends the app too, and it stays closed", async (t) => {
    const app = await managedApp(t, { osPlatform, armed: true, fails: true });
    assert.equal(await app.quit(), true);
    assert.deepEqual(app.does, ["stop", ["run", "apply"], ["exit", 0]]);
    assert.equal(intent.comesBack(), false);
    app.untouched();
  });

  managed("a restart with an armed update starts the program's link, once", async (t) => {
    const app = await managedApp(t, { osPlatform, armed: true });
    app.updater.relaunch();
    assert.equal(await app.quit(), true);
    assert.deepEqual(app.does, [
      ["relaunch", { execPath: LINK, args: process.argv.slice(1) }], "quit", "stop", ["run", "apply"], ["exit", 0],
    ]);
    app.untouched();
  });

  managed("a restart with no update starts the program's link, once", async (t) => {
    const app = await managedApp(t, { osPlatform });
    app.updater.relaunch();
    assert.equal(await app.quit(), false);
    assert.deepEqual(app.does, [["relaunch", { execPath: LINK, args: process.argv.slice(1) }], "quit"]);
    app.untouched();
  });

  managed("the end of the OS session is not held, and runs and starts nothing", async (t) => {
    const app = await managedApp(t, { osPlatform, armed: true, sessionEnds: () => true });
    assert.equal(await app.quit(), false);
    assert.deepEqual(app.does, []);
    app.untouched();
  });

  managed("opening the app while a quit waits for its gateway starts it once, a restart's own start aside", async (t) => {
    for (const restart of [false, true]) {
      const app = await managedApp(t, { osPlatform });
      if (restart) app.updater.relaunch();
      await app.quit();
      app.hold.until(new Promise(() => {}));
      app.hold.onWillQuit({ preventDefault() {} });
      for (let i = 0; i < 2; i += 1) assert.equal(app.hold.reopen([LINK]), true);
      assert.equal(app.does.filter((d) => d[0] === "relaunch").length, 1, `restart ${restart}`);
      app.untouched();
    }
  });
}

test("managed: as before: win32: only the app's own runs of the installer can open the app behind, and they change nothing there", () => {
  const wizard = fs.readFileSync(path.join(__dirname, "..", "build", "installer.nsh"), "utf8").replace(/\r\n/g, "\n");
  // The owner's run of Setup is no update of ours ($KiroVisibleUpdate): it ends as it did.
  const end = wizard.slice(wizard.indexOf("!macro customInstall\n"), wizard.indexOf("!macro customInit\n"));
  const ours = end.indexOf("${If} $KiroVisibleUpdate == 1\n    SetErrorLevel 0\n");
  assert.ok(ours !== -1 && end.indexOf("$KiroBehind") > ours && end.indexOf("$KiroBehind") < end.indexOf("Call KiroEndUpdate"));
  assert.ok(end.indexOf("Call KiroEndUpdate") < end.indexOf("Call KiroSweep"), "and only ours starts the app");
  // One of ours with the marker beside the app quits before it has looked for anything.
  const settle = wizard.slice(wizard.indexOf("Function KiroSettleInstallDir"));
  assert.match(settle, /\$\{If\} \$KiroVisibleUpdate == 1\n +\$\{AndIf\} \$\{FileExists\} "\$KiroInstallDir\\\$\{KIRO_MANAGED_MARKER\}"\n[^]*?Quit\n/);
  const init = wizard.slice(wizard.indexOf("!macro customInit\n"));
  assert.ok(init.indexOf("Call KiroSettleInstallDir") < init.indexOf('"open-behind"'));
});
