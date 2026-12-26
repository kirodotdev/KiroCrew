// A SIGTERM or SIGHUP quit (a Linux logout, systemd, `kill`, the restart handoff
// stopping its successor) is not a stop the user chose, so the gateway must keep
// YOLO and chat trust across it.
const { test } = require("node:test");
const assert = require("node:assert");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");

const { quitOnSignal, watchQuits, followQuitStop, createQuitHold } = require("../signal-quit");
const { continueQuit } = require("../relaunch-intent");
const { initAutoUpdate } = require("../auto-update");
const { makeDeps } = require("./auto-update-test-helpers");

function rig({ platform = "linux", onSignal } = {}) {
  const trace = [];
  const processObj = Object.assign(new EventEmitter(), { platform });
  quitOnSignal({
    app: { quit: () => trace.push("quit") },
    onSignal: onSignal || ((signal) => trace.push(signal)),
    processObj,
  });
  return { processObj, trace };
}

// An app whose quit emits `before-quit` as Electron's does, watched as main.js
// watches it. `userStops` has what each quit tells the gateway.
function watchedApp() {
  const userStops = [];
  const app = new EventEmitter();
  app.quit = () => app.emit("before-quit", { defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } });
  watchQuits(app, (bySignal) => userStops.push(!bySignal));
  const processObj = Object.assign(new EventEmitter(), { platform: "linux" });
  quitOnSignal({ app, onSignal: () => {}, processObj });
  const page = new EventEmitter();
  app.emit("web-contents-created", {}, page);
  const refuseClose = () => { page.emit("will-prevent-unload", { defaultPrevented: false }); return turn(); };
  return { app, page, refuseClose, processObj, userStops };
}

const turn = () => new Promise((resolve) => setImmediate(resolve));

// Counts event-loop turns, never wall-clock time, so a slow machine cannot fail it.
async function until(done, what, userStops) {
  for (let i = 0; i < 200 && !done(); i += 1) await turn();
  assert.ok(done(), `${what} never came; quits so far: ${JSON.stringify(userStops)}`);
}

for (const signal of ["SIGTERM", "SIGHUP"]) {
  for (const platform of ["linux", "darwin"]) {
    test(`${signal} on ${platform} is noted before the quit starts, and taken once`, () => {
      const { processObj, trace } = rig({ platform });
      processObj.emit(signal, signal); // Node passes the signal's name
      assert.deepStrictEqual(trace, [signal, "quit"]);
      assert.strictEqual(processObj.listenerCount(signal), 0, "a second signal gets the default action");
    });
  }
}

test("SIGINT stays with Electron, and Windows gets no handler", () => {
  assert.strictEqual(rig().processObj.listenerCount("SIGINT"), 0);
  assert.deepStrictEqual(rig({ platform: "win32" }).processObj.eventNames(), []);
});

test("the app still quits when the note throws", () => {
  const { processObj, trace } = rig({ onSignal: () => { throw new Error("log failed"); } });
  assert.throws(() => processObj.emit("SIGTERM"), /log failed/);
  assert.deepStrictEqual(trace, ["quit"]);
});

for (const userQuits of [false, true]) {
  test(`an update replays a held signal quit as ${userQuits ? "the user's after a Quit during the hold" : "the signal's"}`, async () => {
    const { app, processObj, userStops } = watchedApp();
    const { deps, emit, calls } = makeDeps();
    let governed = false;
    let stopped;
    deps.app = Object.assign(app, deps.app, { once: app.once, removeListener: app.removeListener });
    deps.stopGateway = () => new Promise((resolve) => { stopped = resolve; });
    deps.getAutoDownloadPreference = () => false;
    deps.isPolicyGoverned = () => governed;
    const updater = initAutoUpdate(deps);
    emit("update-downloaded", { version: "9.9.9" });
    await updater.install();

    processObj.emit("SIGTERM");
    // The update holds the quit on the gateway's stop.
    await until(() => stopped, "the gateway stop", userStops);
    try {
      if (userQuits) app.quit();
      governed = true; // so the lane quits without installing
    } finally {
      stopped();
    }
    await until(() => userStops.length >= (userQuits ? 3 : 2), "the replayed quit", userStops);
    assert.deepStrictEqual(userStops, userQuits ? [false, true, true] : [false, false]);
    assert.strictEqual(calls.quitAndInstall.length, 0);
  });
}

test("a page that refuses to close arms the signal again, and one let go does not", async () => {
  const { app, page, refuseClose, processObj, userStops } = watchedApp();
  processObj.emit("SIGTERM");

  // relay-crew-window.js prevents the event, which closes the page after all.
  const letGo = { defaultPrevented: false };
  page.once("will-prevent-unload", (event) => { event.defaultPrevented = true; });
  page.emit("will-prevent-unload", letGo);
  await turn();
  assert.strictEqual(processObj.listenerCount("SIGTERM"), 0, "the quit goes on");

  await refuseClose();
  await refuseClose();
  assert.strictEqual(processObj.listenerCount("SIGTERM"), 1);
  assert.strictEqual(processObj.listenerCount("SIGHUP"), 1);
  app.quit(); // the user's own Quit
  processObj.emit("SIGTERM");
  assert.deepStrictEqual(userStops, [false, true, false]);
});

// The held stop, wired as main.js wires it: the follower, then the quit hold.
function heldApp() {
  const watched = watchedApp();
  const { app } = watched;
  const seen = { userQuits: 0 };
  let finishStop;
  const stop = new Promise((resolve) => { finishStop = resolve; });
  let reachCap;
  followQuitStop({ app, onUserQuit: () => { seen.userQuits += 1; } });
  app.on("before-quit", createQuitHold({
    app, teardown: () => stop, setTimeoutFn: (fn) => { reachCap = fn; }, clearTimeoutFn: () => {},
  }));
  const replayAfter = async (end) => {
    const before = watched.userStops.length;
    end();
    await until(() => watched.userStops.length > before, "the hold's replay", watched.userStops);
  };
  return {
    ...watched,
    seen,
    settleStop: () => replayAfter(finishStop),
    timeOut: () => replayAfter(reachCap),
  };
}

test("the hold's replay at its cap, with the stop still running, stays the signal's", async () => {
  const { app, processObj, userStops, seen, timeOut } = heldApp();
  processObj.emit("SIGTERM");
  await timeOut();
  assert.deepStrictEqual(userStops, [false, false]);
  assert.strictEqual(seen.userQuits, 0);
  app.quit(); // a page refused the replayed quit: this one is the user's
  assert.strictEqual(seen.userQuits, 1);
});

test("a Quit during a signal's held stop is passed on once, and the hold's replay is not one", async () => {
  const { app, processObj, userStops, seen, settleStop } = heldApp();
  processObj.emit("SIGTERM");
  continueQuit(app); // the last window closed
  assert.strictEqual(seen.userQuits, 0);
  app.quit();
  app.quit();
  assert.strictEqual(seen.userQuits, 1);
  await settleStop();
  assert.strictEqual(seen.userQuits, 1);
  assert.deepStrictEqual(userStops, [false, false, true, true, true]);
});

test("a close refused during the hold keeps the signal's quit; one that cancels the replay makes the last window's close the user's", async () => {
  const { app, refuseClose, processObj, userStops, seen, settleStop } = heldApp();
  processObj.emit("SIGTERM");
  await refuseClose(); // the quit is still held, so it goes on
  assert.strictEqual(processObj.listenerCount("SIGTERM"), 0, "a second signal still ends the app");
  await settleStop();
  assert.strictEqual(seen.userQuits, 0);
  await refuseClose(); // the page cancels the replayed quit
  continueQuit(app); // the user closes the last window
  assert.deepStrictEqual(userStops, [false, false, true]);
  assert.strictEqual(seen.userQuits, 1);
});

test("a user's own quit is not passed on again", async () => {
  const { app, seen, settleStop } = heldApp();
  app.quit();
  app.quit();
  await settleStop();
  assert.strictEqual(seen.userQuits, 0);
});

test("main.js passes a later Quit on between its teardown and the quit hold", () => {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8").replace(/\r\n/g, "\n");
  const follow = main.indexOf("\nfollowQuitStop({");
  assert.ok(follow > main.indexOf("quitStop = gateway.stopOnQuit({"));
  assert.ok(follow < main.indexOf('app.on("before-quit", createQuitHold({'));
  assert.match(
    main.slice(follow),
    /if \(quittingForUpdate \|\| osSessionEnding \|\| isRelaunching\(\)\) return;\s*void gateway\.stopOnQuit\(\{ userStop: true \}\);/,
  );
  assert.match(main, /createQuitHold \} = require\("\.\/signal-quit"\);/, "the hold whose replay is no new Quit");
  assert.match(main, /app\.on\("window-all-closed", \(\) => \{[^}]*continueQuit\(app\);/);
});

test("main.js watches quits before its own quit listener and before any window is built", () => {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8");
  const watched = main.indexOf("\nwatchQuits(app, (bySignal) => { quitBySignal = bySignal; });");
  assert.ok(watched !== -1 && watched < main.indexOf("app.whenReady().then("));
  assert.ok(watched < main.indexOf('app.on("before-quit"'));
});

test("main.js takes the signals once the app is ready and sends no user stop for them", () => {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8");
  const ready = main.indexOf("app.whenReady().then(async () => {");
  const armed = main.indexOf("quitOnSignal({", ready);
  assert.ok(ready !== -1 && armed > ready, "registered after Electron's own handlers");
  assert.match(main, /userStop: [^,]*&& !quitBySignal &&/);
});
