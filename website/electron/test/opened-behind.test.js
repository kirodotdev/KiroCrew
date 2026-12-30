"use strict";

// The app that comes back by itself after a plain quit (opened-behind.js): who opens it, and
// what main.js does with such a start. The window is in ask-launch-hidden-window.test.js, the
// quit of a Mac app that asks for it in mac-prepare.test.js.

const { test, afterEach } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const childProcess = require("node:child_process");
const { EventEmitter } = require("node:events");

const {
  VARIABLE, OPTION, OPTION_WITHOUT_UPDATE, WITH_UPDATE, WITHOUT_UPDATE,
  returnsAfterUpdate, takeOpenedBehind, noteWithoutUpdate, openBehindAfterThis, installerOptions,
} = require("../opened-behind");
const { initAutoUpdate } = require("../auto-update");
const { initGpuCrashFallback } = require("../gpu-crash-fallback");
const { createSuccessorHandoff } = require("../runtime/gateway/successor-handoff");
const intent = require("../relaunch-intent");
const installRetry = require("../runtime/update/install-retry");
const { makeDeps } = require("./auto-update-test-helpers");

const { GATEWAY_STILL_RUNNING } = require("../gateway-stop");

const read = (...parts) => fs.readFileSync(path.join(__dirname, "..", ...parts), "utf8").replace(/\r\n/g, "\n");
const APP = "/Applications/Kiro Crew.app";

const taken = (env) => takeOpenedBehind({ env, osPlatform: "darwin" });

/** What openBehindAfterThis() would start for an app with this environment, or null. */
function started(env = {}) {
  let call = null;
  const spawn = (file, args, options) => {
    call = { file, args, options };
    return Object.assign(new EventEmitter(), { unref() {} });
  };
  const opens = openBehindAfterThis({ osPlatform: "darwin", bundle: APP, pid: 7, spawn, env });
  assert.equal(opens, call !== null, "it says whether the app comes back");
  return call;
}

test("a start says once that nobody waits for it, and what it starts itself does not hear it", () => {
  for (const [says, behind] of [[WITH_UPDATE, true], [WITHOUT_UPDATE, true], [undefined, false], ["1", false]]) {
    const env = says === undefined ? {} : { [VARIABLE]: says };
    assert.equal(taken(env), behind, String(says));
    assert.deepEqual(env, {});
  }
});

test("the exchange program and the app agree on the words", () => {
  const program = read("runtime", "update", "mac-switch.py");
  assert.ok(program.includes(`word = "${WITH_UPDATE}" if came_in else "${WITHOUT_UPDATE}"`));
  assert.ok(program.includes(`{"${VARIABLE}": word}`));
});

test("a system without a way of its own is asked nothing and opens nothing", () => {
  assert.deepEqual(["darwin", "win32", "linux", "toString"].map(returnsAfterUpdate), [true, true, false, false]);
  const env = { [VARIABLE]: WITH_UPDATE };
  assert.equal(takeOpenedBehind({ env, osPlatform: "linux" }), false);
  assert.deepEqual(env, { [VARIABLE]: WITH_UPDATE });
});

test("after a quit whose update could not go in the app opens once, not at every quit after it", () => {
  taken({});
  const { options } = started();
  assert.deepEqual(options, { detached: true, stdio: "ignore", env: { [VARIABLE]: WITHOUT_UPDATE } });
  taken({ ...options.env });
  assert.equal(started(), null, "the app that came back like this can be quit");
  taken({ [VARIABLE]: WITH_UPDATE });
  assert.ok(started(), "one that came back with its update is a start like any other");
  taken({});
});

test("it gets the home and the port that were chosen for this start, and nothing else", () => {
  taken({});
  const chosen = { KIROCREW_HOME: path.resolve("/data/other"), KIROCREW_PORT: "5999" };
  const { options } = started({ ...chosen, KIROCREW_NODE: "/x", PATH: "/usr/bin" });
  assert.deepEqual(options.env, { ...chosen, [VARIABLE]: WITHOUT_UPDATE });
});

test("it opens when the app has ended, and not before", { skip: process.platform === "win32" && "a shell of macOS", timeout: 10_000 }, async (t) => {
  taken({});
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kc-behind-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const gone = path.join(dir, "gone");
  const note = path.join(dir, "note");
  const app = childProcess.spawn("/bin/sh", ["-c", "read line; : > \"$1\"", "sh", gone], { stdio: ["pipe", "ignore", "inherit"] });
  t.after(() => app.kill());
  const { file, args } = started();
  assert.ok(args[1].endsWith("exec /usr/bin/open -n -g \"$2\""));
  // `open` notes what it was given and whether the app had done its last act by then.
  const script = args[1].replace("/usr/bin/open", `/bin/sh -c '[ -e "$0" ] && echo "after $*" > "$1"' "${gone}" "${note}"`);
  const waiter = childProcess.spawn(file, [args[0], script, args[2], String(app.pid), APP], { stdio: "ignore" });
  t.after(() => waiter.kill());
  const ended = new Promise((resolve) => { waiter.once("exit", resolve); });
  app.stdin.end();
  await ended;
  assert.equal(fs.readFileSync(note, "utf8"), `after ${note} -n -g ${APP}\n`);
});

test("main.js asks before it starts anything, opens the window behind and leaves out the install window", () => {
  const main = read("main.js");
  const asked = main.indexOf("const openedBehind = takeOpenedBehind({ app });");
  assert.ok(asked !== -1 && asked < main.indexOf("createGatewaySupervisor({"), "the gateway gets this app's environment");
  assert.ok(main.includes("behind: openedBehind"));
  assert.ok(main.includes("hidden: askLaunch || openedBehind,"), "the connect would show it once more, in front");
  const retry = main.slice(main.indexOf("async function retryInstallAtStart("), main.indexOf("async function offerRelocationIfUnupdatable("));
  const left = retry.indexOf("installRetry.leaveForNextQuit(");
  assert.ok(left !== -1 && left < retry.indexOf("installSplash.show("));
  // Windows: the installer's start can come when the person has opened the app already.
  assert.ok(asked > main.indexOf("watchRelaunch(app);"), "its restarts are still seen as restarts");
  const second = main.slice(main.indexOf('app.on("second-instance", (_event, argv) => {'));
  const late = second.indexOf("if (opensBehind(argv)) return;");
  assert.ok(late > second.indexOf("if (quitHold.reopen(argv)) return;"), "an app that is ending still starts again");
  assert.ok(late !== -1 && late < second.indexOf("windows?.noteShowRequest();"));
});

// ---------------------------------------------------------------------------
// Windows: the word goes through the installer. packaging.installer-switch.test.js has what
// the installer does with it.
// ---------------------------------------------------------------------------

/** A Windows app that notes what it is started again with. */
function restartable() {
  const starts = [];
  return { starts, relaunch: (options) => { starts.push(options); } };
}
const startedWith = (...args) => takeOpenedBehind({ osPlatform: "win32", app: restartable(), argv: ["KiroCrew.exe", ...args] });

afterEach(() => {
  startedWith();
  intent.resetForTests();
});

test("on Windows a start hears that nobody waits for it, and the restart that a person asks for later does not", () => {
  for (const option of [OPTION, OPTION_WITHOUT_UPDATE]) {
    const app = restartable();
    assert.equal(takeOpenedBehind({ osPlatform: "win32", app, argv: ["KiroCrew.exe", "--updated", option, "--flag"] }), true);
    app.relaunch();
    app.relaunch({});
    app.relaunch({ execPath: "C:\\new\\KiroCrew.exe", args: ["kirocrew://chat"] });
    assert.deepEqual(app.starts, [
      { args: ["--updated", "--flag"] },
      { args: ["--updated", "--flag"] },
      { execPath: "C:\\new\\KiroCrew.exe", args: ["kirocrew://chat"] },
    ]);
  }
  const app = restartable();
  const { relaunch } = app;
  assert.equal(takeOpenedBehind({ osPlatform: "win32", app, argv: ["KiroCrew.exe", "--updated"] }), false);
  assert.equal(app.relaunch, relaunch, "any other start is left as it is");
});

test("the copy of the app that Start Local Gateway starts comes in front: somebody has clicked for it", async () => {
  for (const option of [OPTION, OPTION_WITHOUT_UPDATE]) {
    const argv = ["KiroCrew.exe", "--updated", option, "--flag"];
    const copies = [];
    const http = { get: () => {
      const request = new EventEmitter();
      setImmediate(() => request.emit("error", new Error("ECONNREFUSED")));
      return request;
    } };
    const { relaunchViaConfirmedSuccessor } = createSuccessorHandoff({
      app: { releaseSingleInstanceLock() {} }, http, path,
      spawn: (file, args) => { copies.push(args); return new EventEmitter(); },
      processObj: { execPath: argv[0], argv, env: {} },
      port: 5476, backendUrl: "http://localhost:5476", log() {}, mainWindow: () => null, sendStatus() {},
      getLivenessMonitor: () => null, setLivenessMonitor() {},
    });
    await relaunchViaConfirmedSuccessor(assert.fail);
    assert.deepEqual(copies, [["--updated", "--flag"]]);
  }
});

test("the restart after a GPU crash is no person's: it hands on that nobody waits", () => {
  for (const args of [["--updated", OPTION], [OPTION_WITHOUT_UPDATE], ["--flag"]]) {
    const argv = ["KiroCrew.exe", ...args];
    const data = {};
    const app = Object.assign(new EventEmitter(), restartable(), { getVersion: () => "1.0.0" });
    takeOpenedBehind({ osPlatform: "win32", app, argv });
    initGpuCrashFallback({
      app, argv, platform: "win32", backendUrl: "http://localhost:5476", isQuitting: () => false, requestQuit() {},
      store: { get: (key) => data[key], set: (key, value) => { data[key] = value; } },
    });
    app.emit("child-process-gone", {}, { type: "GPU", reason: "crashed", exitCode: 1 });
    assert.deepEqual(app.starts, [{ args }]);
  }
});

test("on Windows an app that came back without its update can be quit: the next one brings it back only when it goes in", () => {
  startedWith("--updated", OPTION_WITHOUT_UPDATE);
  assert.deepEqual(installerOptions(), [OPTION], "no --force-run");
  for (const args of [["--updated", OPTION], []]) {
    startedWith(...args);
    assert.deepEqual(installerOptions(), ["--force-run", OPTION]);
  }
});

test("the app and the Windows installer use the same words", () => {
  const wizard = read("build", "installer.nsh");
  assert.ok(wizard.includes('${StdUtils.TestParameter} $0 "open-behind"\n  ${If} $0 == "true"\n    StrCpy $KiroBehind " --open-behind"\n'));
  assert.ok(wizard.includes('StrCpy $1 "--updated$KiroBehind"\n'));
  assert.ok(read("build", "installer-switch.nsh").includes('StrCpy $KiroBehind " --open-behind=without-update"\n'));
  assert.deepEqual([OPTION, OPTION_WITHOUT_UPDATE], ["--open-behind", "--open-behind=without-update"]);
});

const stillRunning = async () => { throw Object.assign(new Error("still there"), { code: GATEWAY_STILL_RUNNING }); };

/** A Windows lane with a prepared update, and a quit that ends the way `how` says. */
async function quitWithUpdate({ stopGateway = async () => {}, sessionEnds = () => false, click = true, store = null, refused = false, prepared = true } = {}) {
  const { deps, emit } = makeDeps({ osPlatform: "win32" });
  const app = Object.assign(new EventEmitter(), { isPackaged: true, getVersion: () => "1.0.0", exit() {}, did: [] });
  app.relaunch = (options) => app.did.push(options ? ["relaunch", options.args] : "relaunch");
  app.quit = () => app.did.push("quit");
  intent.resetForTests();
  intent.watchRelaunch(app);
  const installs = [];
  const opens = []; // whether each run of an installer was asked to open the app, as one that knows no OPTION hears it
  deps.autoUpdater.quitAndInstall = function quitAndInstall() { opens.push(this.autoRunAppAfterInstall); };
  const waits = (version) => installRetry.waitsForQuit(store, "1.0.0", version);
  Object.assign(deps, {
    app, stopGateway, isOsSessionEnding: sessionEnds, nativeAutoUpdater: new EventEmitter(),
    getAutoDownloadPreference: (version) => !store || waits(version),
    ...(store ? { waitsForQuit: waits, onInstallStarting: (install) => installRetry.noteInstall(store, install) } : {}),
    preparer: {
      prepare: async () => ({ ready: true }), sweep: async () => {}, sweepAfterStart() {},
      install: (options) => {
        if (refused) throw new Error("Windows does not start it");
        if (!prepared) return false;
        installs.push({ ...options, comesBack: intent.comesBack() });
        opens.push(options.relaunch || installerOptions().includes("--force-run"));
        return true;
      },
    },
  });
  const updater = initAutoUpdate(deps);
  const settle = async () => { for (let i = 0; i < 20; i += 1) await new Promise(setImmediate); };
  emit("update-available", { version: "9.9.9" });
  if (click) await updater.download();
  if (!updater.flags().downloading) return null; // offered, and nobody has asked for it
  emit("update-downloaded", { version: "9.9.9", downloadedFile: "C:\\cache\\Setup.exe" });
  await settle();
  if (click) await updater.install();
  let held = false;
  const quit = async () => { app.emit("before-quit", { preventDefault: () => { held = true; } }); await settle(); };
  return { app, updater, installs, opens, quit, held: () => held };
}

test("on Windows a plain quit tells the installer that nobody waits, and one with the app opened meanwhile does not", async () => {
  let h = await quitWithUpdate();
  await h.quit();
  // Not noted as a return: an app that somebody opens in the last second starts by itself.
  assert.deepEqual(h.installs, [{ relaunch: false, comesBack: false }]);
  h = await quitWithUpdate({ stopGateway: async () => { h.app.emit("second-instance", {}, ["KiroCrew.exe"]); } });
  await h.quit();
  assert.deepEqual(h.installs, [{ relaunch: true, comesBack: false }], "whoever opens it looks for it in front");
});

test("a quit while Windows ends the session goes through at once, and nothing is installed or comes back", async () => {
  const h = await quitWithUpdate({ sessionEnds: () => true });
  await h.quit();
  assert.equal(h.held(), false);
  assert.deepEqual([h.installs, h.app.did], [[], []]);
});

for (const restart of [false, true]) {
  test(`Windows begins to end the session while the gateway stops: no installer, and nothing comes back, restart ${restart}`, async () => {
    let ends = false;
    const h = await quitWithUpdate({ sessionEnds: () => ends, stopGateway: async () => { ends = true; } });
    if (restart) { h.updater.relaunch(); h.app.did.length = 0; }
    await h.quit();
    assert.deepEqual([h.installs, h.app.did], [[], ["quit"]]);
  });
}

test("on Windows an update that cannot even be handed over brings the app back behind, once", async () => {
  let h = await quitWithUpdate({ stopGateway: stillRunning });
  await h.quit();
  assert.deepEqual([h.installs, h.app.did], [[], [["relaunch", ["--updated", OPTION_WITHOUT_UPDATE]], "quit"]]);
  // The quit stays the person's own: it keeps no connection windows, and the gateway's trust ends.
  assert.deepEqual([intent.comesBack(), intent.isRelaunching()], [true, false]);
  startedWith("--updated", OPTION_WITHOUT_UPDATE);
  h = await quitWithUpdate({ stopGateway: stillRunning });
  await h.quit();
  assert.deepEqual(h.app.did, ["quit"], "that app can be quit");
});

/** What install-retry.js keeps between the runs of the app, after the install `earlier`. */
function runs(earlier = null) {
  const data = {};
  const store = { get: (key, fallback) => data[key] ?? fallback, set: (key, value) => { data[key] = value; } };
  if (earlier) installRetry.noteInstall(store, earlier);
  const start = (args) => {
    startedWith(...args);
    // As ipc-registrar.js does it.
    if (installRetry.forgetSettled(store, "1.0.0", { osPlatform: "win32", argv: ["KiroCrew.exe", ...args] })) noteWithoutUpdate();
  };
  /** One run in which nothing but an earlier click asks for the update, up to its quit. */
  const run = async ({ click = false, args = [], restart = false, ...how } = {}) => {
    start(args);
    const failed = installRetry.failedTarget(store, "1.0.0", "win32");
    const h = await quitWithUpdate({ ...how, click, store });
    if (h && restart) h.updater.relaunch();
    if (h) await h.quit();
    return h && { ...h, failed };
  };
  return Object.assign(run, { start });
}

test("on Windows the update a person chose goes in at the next quit when the end of the session kept it out of this one", async () => {
  for (const endsDuringTheStop of [false, true]) {
    const run = runs();
    let ends = !endsDuringTheStop;
    let h = await run({ click: true, sessionEnds: () => ends, stopGateway: async () => { ends = true; } });
    assert.deepEqual(h.installs, []);
    h = await run();
    assert.equal(h.failed, "", "and About says of no failure");
    assert.equal(h.installs.length, 1, "staged again and put in without another click");
  }
  assert.equal(await runs()(), null, "one that nobody chose waits for a click");
});

test("the same for one that a gateway kept out: the app comes back, and says of no failure", async () => {
  // A restart hands on what the app was started with, and that is --updated after an update.
  for (const restarts of [0, 1, 2]) {
    const run = runs();
    let h = await run({ click: true, stopGateway: stillRunning });
    let [[, args]] = h.app.did;
    // The ones before the last are over before the update is staged again.
    for (let i = 0; i < restarts; i += 1) { if (i) run.start(args); args = ["--updated"]; }
    h = await run({ args });
    assert.equal(h.failed, "", `after ${restarts} restarts`);
    assert.equal(h.installs.length, 1, `after ${restarts} restarts`);
  }
});

test("an installer that cannot be told that nobody waits opens the app once in a row too, so it can be quit", async () => {
  // One without our mark is run by electron-updater; v0.18.0-rc.2 has the mark and does not
  // know the option. Either starts the old version with --updated when the new one stays out.
  for (const prepared of [false, true]) {
    const run = runs();
    assert.deepEqual((await run({ click: true, prepared })).opens, [true]);
    const again = await run({ click: true, prepared, args: ["--updated"] });
    assert.equal(again.failed, "9.9.9");
    assert.deepEqual(again.opens, [false], `prepared ${prepared}`);
    assert.deepEqual((await run({ click: true, prepared, args: ["--updated"], restart: true })).opens, [true], "a restart always");
    const updated = runs({ from: "0.9.0", to: "1.0.0" });
    assert.deepEqual((await updated({ click: true, prepared, args: ["--updated"] })).opens, [true], "after an update that went in");
  }
  assert.ok(read("ipc-registrar.js").includes("if (installRetry.forgetSettled(store, app.getVersion())) noteWithoutUpdate();"));
});

test("the return without an installer keeps the graphics off, and opens no link again", () => {
  const app = restartable();
  startedWith();
  openBehindAfterThis({ osPlatform: "win32", app, argv: ["KiroCrew.exe", "--disable-gpu", "--updated", OPTION, "--", "kirocrew://chat"] });
  assert.deepEqual(app.starts, [{ args: ["--disable-gpu", "--updated", OPTION_WITHOUT_UPDATE] }]);
});

test("one that Windows does not start the installer for has failed: the app comes back and says so", async () => {
  const run = runs();
  let h = await run({ click: true, refused: true });
  const [[, args]] = h.app.did;
  assert.deepEqual(args, ["--updated", OPTION_WITHOUT_UPDATE]);
  h = await run({ args, click: true });
  assert.equal(h.failed, "9.9.9");
});
