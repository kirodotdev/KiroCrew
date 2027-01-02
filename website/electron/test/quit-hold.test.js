"use strict";

// The app's process stays, without a window, until the gateway it started has its stop.
// On Windows the gateway ends with the app, in the middle of its own shutdown.

const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");
const assert = require("node:assert/strict");

const { HOLD_LIMIT_MS, createQuitHold } = require("../quit-hold");
const intent = require("../relaunch-intent");

function rig({ osEnding = false, onHold, osPlatform = "linux", present = [] } = {}) {
  const calls = [];
  const timers = [];
  const app = {
    exit: (code) => calls.push(["exit", code]),
    relaunch: (options) => calls.push(["relaunch", options]),
  };
  intent.resetForTests();
  intent.watchRelaunch(app); // as main.js does
  const hold = createQuitHold({
    app,
    comesBack: intent.comesBack,
    osEnding: () => osEnding,
    onHold: onHold || (() => calls.push(["hold"])),
    setTimeoutFn: (fn, ms) => { timers.push({ fn, ms }); return 0; },
    osPlatform,
    exists: (file) => present.includes(file),
  });
  const willQuit = () => {
    const event = { prevented: false, preventDefault() { event.prevented = true; } };
    hold.onWillQuit(event);
    return event.prevented;
  };
  return { app, hold, calls, timers, willQuit };
}

function deferred() {
  const d = {};
  d.promise = new Promise((resolve, reject) => { d.resolve = resolve; d.reject = reject; });
  return d;
}

const turns = async () => { for (let i = 0; i < 5; i += 1) await Promise.resolve(); };

test("the app ends once the gateway has its stop, and not before", async () => {
  const { hold, calls, willQuit } = rig();
  const stop = deferred();
  hold.until(stop.promise);
  assert.equal(willQuit(), true, "the quit waits");
  await turns();
  assert.deepEqual(calls, [["hold"]]);
  stop.resolve();
  await turns();
  assert.deepEqual(calls, [["hold"], ["exit", 0]]);
});

test("a stop that failed lets the app go too", async () => {
  const { hold, calls, willQuit } = rig();
  const stop = deferred();
  hold.until(stop.promise);
  willQuit();
  stop.reject(new Error("no"));
  await turns();
  assert.deepEqual(calls.at(-1), ["exit", 0]);
});

test("with no gateway to stop, or one already stopped, the quit is the plain one", async () => {
  const idle = rig();
  assert.equal(idle.willQuit(), false);
  const done = rig();
  done.hold.until(Promise.resolve());
  await turns();
  assert.equal(done.willQuit(), false);
  assert.deepEqual(done.calls, []);
});

test("a gateway that never stops does not keep the app for good", async () => {
  const { hold, calls, timers, willQuit } = rig();
  hold.until(new Promise(() => {}));
  willQuit();
  assert.equal(willQuit(), true, "a second quit waits with the first");
  assert.deepEqual(timers.map((t) => t.ms), [HOLD_LIMIT_MS]);
  assert.ok(HOLD_LIMIT_MS > 31_000, "longer than a stop that also ends what is left of its processes");
  timers[0].fn();
  assert.deepEqual(calls, [["hold"], ["exit", 0]]);
});

test("every stop of a repeated quit is waited for", async () => {
  const { hold, calls, willQuit } = rig();
  const first = deferred();
  const second = deferred();
  hold.until(first.promise);
  hold.until(second.promise);
  willQuit();
  first.resolve();
  await turns();
  assert.deepEqual(calls, [["hold"]]);
  second.resolve();
  await turns();
  assert.deepEqual(calls.at(-1), ["exit", 0]);
});

test("the end of the OS session is never held up", () => {
  const { hold, calls, willQuit } = rig({ osEnding: true });
  hold.until(new Promise(() => {}));
  assert.equal(willQuit(), false);
  assert.deepEqual(calls, []);
});

test("opening the app during the wait starts it again afterwards, with its own arguments", async () => {
  const { hold, calls, willQuit } = rig();
  const stop = deferred();
  const second = ["/opt/kirocrew", "kirocrew://x"];
  assert.equal(hold.reopen(second), false, "a running app shows its window instead");
  hold.until(stop.promise);
  assert.equal(hold.reopen(), false, "its windows are still there");
  willQuit();
  assert.equal(hold.reopen(second), true);
  assert.deepEqual(calls, [["hold"], ["relaunch", { args: ["kirocrew://x"] }]]);
  stop.resolve();
  await turns();
  assert.deepEqual(calls.at(-1), ["exit", 0]);
});

test("macOS names no command line: the app starts as it was started", () => {
  const { hold, calls, willQuit } = rig({ osPlatform: "darwin" });
  hold.until(new Promise(() => {}));
  willQuit();
  assert.equal(hold.reopen(), true);
  assert.deepEqual(calls, [["hold"], ["relaunch", {}]]);
});

// Electron starts one copy per `app.relaunch` call, and the first to run keeps the lock.
test("the app starts once, however often it is opened during the wait", () => {
  const { hold, calls, willQuit } = rig({ osPlatform: "win32" });
  hold.until(new Promise(() => {}));
  willQuit();
  for (let i = 0; i < 3; i += 1) assert.equal(hold.reopen(["KiroCrew.exe"]), true);
  assert.equal(hold.reopen(), true);
  assert.deepEqual(calls, [["hold"], ["relaunch", { args: [] }]]);
});

test("opening the app during a restart's wait leaves the start to the restart", () => {
  const launcher = "/opt/tools/bin/kirocrew-desktop";
  const { app, hold, calls, willQuit } = rig();
  app.relaunch({ execPath: launcher, args: [] });
  hold.until(new Promise(() => {}));
  willQuit();
  assert.equal(hold.reopen(["/opt/tools/1.0.0/KiroCrew"]), true);
  assert.deepEqual(calls, [["relaunch", { execPath: launcher, args: [] }], ["hold"]]);
});

test("on Windows the program the person opened starts, not the version that is ending", () => {
  const next = "C:\\tools\\2.0.0\\KiroCrew.exe";
  const opened = (program) => {
    const { hold, calls, willQuit } = rig({ osPlatform: "win32", present: [next, "KiroCrew.exe"] });
    hold.until(new Promise(() => {}));
    willQuit();
    assert.equal(hold.reopen([program, "--hidden"]), true);
    return calls.at(-1);
  };
  assert.deepEqual(opened(next), ["relaunch", { execPath: next, args: ["--hidden"] }]);
  // One this process cannot name for sure leaves the start to its own program.
  for (const odd of ["C:\\tools\\3.0.0\\KiroCrew.exe", "KiroCrew.exe", undefined]) {
    assert.deepEqual(opened(odd), ["relaunch", { args: ["--hidden"] }]);
  }
});

test("opening the app during the wait of a quit that puts an update in leaves the start to the update", () => {
  const { hold, calls, willQuit } = rig({ osPlatform: "darwin" });
  intent.noteReturn();
  hold.until(new Promise(() => {}));
  willQuit();
  assert.equal(hold.reopen(), true);
  assert.deepEqual(calls, [["hold"]]);
});

test("a screen that cannot be cleared does not end the wait", async () => {
  const { hold, calls, willQuit } = rig({ onHold: () => { throw new Error("no tray"); } });
  const stop = deferred();
  hold.until(stop.promise);
  willQuit();
  stop.resolve();
  await turns();
  assert.deepEqual(calls, [["exit", 0]]);
});

test("a restart asked for while the quit waits reaches the stop that runs, and is waited for", async () => {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8").replace(/\r\n/g, "\n");
  const start = main.indexOf('app.on("before-quit", () => {');
  const end = main.indexOf("\n});\n", start);
  assert.ok(start !== -1 && end > start);
  const { app, hold, calls, willQuit } = rig();
  const stops = [];
  let quit;
  vm.runInNewContext(main.slice(start, end + 5), {
    app: { on: (_event, fn) => { quit = fn; } },
    isQuitting: false,
    quittingForUpdate: false,
    osSessionEnding: false,
    isRelaunching: intent.isRelaunching,
    restartKind: intent.restartKind,
    shellBundleWatch: { stop: () => {} },
    desktopMetricsRecorder: null,
    appWindowHost: null,
    desktopSharing: null,
    shutdownMochi: () => {},
    windows: {
      diagnostics: { stopForQuit: () => {} },
      connectionWindows: { rememberOnQuit: () => {} },
    },
    sessionEndStop: { claimQuitStop: () => true },
    gateway: { stopOnQuit: (options) => { const d = deferred(); stops.push({ ...options, d }); return d.promise; } },
    quitHold: hold,
  });
  quit();
  willQuit();
  app.relaunch({});
  quit();
  assert.equal(willQuit(), true, "the second quit waits with the first");
  assert.deepEqual(stops.map(({ userStop, restart }) => ({ userStop, restart })), [
    { userStop: true, restart: false }, { userStop: false, restart: true },
  ]);
  stops[0].d.resolve();
  await turns();
  assert.deepEqual(calls, [["hold"], ["relaunch", {}]]);
  stops[1].d.resolve();
  await turns();
  assert.deepEqual(calls.at(-1), ["exit", 0]);
});

test("main.js waits for the quit's stop and answers a reopen during the wait", () => {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8");
  assert.ok(main.includes("quitHold.until(gateway.stopOnQuit({"));
  const willQuit = main.slice(main.indexOf('app.on("will-quit"'));
  assert.ok(willQuit.slice(0, willQuit.indexOf("});")).includes("quitHold.onWillQuit(event);"));
  assert.ok(main.includes("if (quitHold.reopen(argv)) return;"));
  assert.match(main, /createQuitHold\(\{\s*app,\s*comesBack,/);
  assert.equal(main.split("createQuitHold(").length, 2, "one hold: a quit is not held a second time by before-quit");
});
