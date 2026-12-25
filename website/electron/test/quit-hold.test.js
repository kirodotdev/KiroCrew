// The quit waits for the gateway's graceful stop: on Windows the app's exit
// otherwise kills the gateway mid-shutdown and orphans its children.
const { test } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { createQuitHold } = require("../quit-hold");

/** A deferred stop, a fake app and a manual timer, so each step is driven by the test. */
function fixture({ isUnheldQuit = () => false, teardown } = {}) {
  let finishStop;
  const stop = new Promise((resolve) => { finishStop = resolve; });
  const calls = { teardown: 0, quit: 0, cleared: 0 };
  const timers = [];
  const logs = [];
  const app = { quit: () => { calls.quit += 1; } };
  const onBeforeQuit = createQuitHold({
    app,
    isUnheldQuit,
    capMs: 1000,
    setTimeoutFn: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeoutFn: () => { calls.cleared += 1; },
    log: (message) => logs.push(message),
    teardown: teardown || (() => { calls.teardown += 1; return stop; }),
  });
  const quitEvent = () => {
    const event = { prevented: false, preventDefault() { this.prevented = true; } };
    onBeforeQuit(event);
    return event.prevented;
  };
  return { quitEvent, finishStop, calls, timers, logs };
}

const nextImmediate = () => new Promise((resolve) => setImmediate(resolve));

/** Let the hold's promise chain run, then the immediate that replays the quit. */
const settle = async () => {
  await nextImmediate();
  await nextImmediate();
};

test("the first quit is held until the stop settles, then asked for again and let through", async () => {
  const f = fixture();
  assert.strictEqual(f.quitEvent(), true, "the quit that starts the stop is held");
  assert.strictEqual(f.calls.teardown, 1);
  await settle();
  assert.strictEqual(f.calls.quit, 0, "nothing quits while the stop is pending");
  f.finishStop();
  await settle();
  assert.strictEqual(f.calls.quit, 1, "the held quit is replayed once the stop settles");
  assert.strictEqual(f.calls.cleared, 1, "the cap timer is cleared");
  assert.strictEqual(f.quitEvent(), false, "the replayed quit goes through");
  assert.strictEqual(f.calls.teardown, 1, "the teardown runs once");
});

test("a stop that is already settled replays the quit after the prevented event, not inside it", async () => {
  for (const stop of [undefined, Promise.resolve()]) {
    const f = fixture({ teardown: () => stop });
    assert.strictEqual(f.quitEvent(), true);
    for (let i = 0; i < 20; i += 1) await null;
    assert.strictEqual(f.calls.cleared, 1, "the microtasks have drained: the hold has settled");
    assert.strictEqual(f.calls.quit, 0, "nothing quits in the event's own microtasks");
    await nextImmediate();
    assert.strictEqual(f.calls.quit, 1, "the next immediate replays the quit, once");
  }
});

test("a second quit during the stop is held and starts no second stop", async () => {
  const f = fixture();
  f.quitEvent();
  assert.strictEqual(f.quitEvent(), true);
  assert.strictEqual(f.calls.teardown, 1);
  f.finishStop();
  await settle();
  assert.strictEqual(f.calls.quit, 1, "one replay, however many quits were held");
});

test("the installer's quit for an update and the OS ending the session are never held", async () => {
  let unheld = false;
  const f = fixture({ isUnheldQuit: () => unheld });
  f.quitEvent();
  unheld = true;
  assert.strictEqual(f.quitEvent(), false, "that quit goes through while the stop runs");
  const g = fixture({ isUnheldQuit: () => true });
  assert.strictEqual(g.quitEvent(), false);
  assert.strictEqual(g.calls.teardown, 1, "its teardown still runs");
});

test("a stop that never settles is cut off at the cap", async () => {
  const f = fixture();
  f.quitEvent();
  assert.strictEqual(f.timers.length, 1);
  assert.strictEqual(f.timers[0].ms, 1000);
  f.timers[0].fn();
  await settle();
  assert.strictEqual(f.calls.quit, 1);
  assert.match(f.logs.join("\n"), /still pending after 1000ms/);
});

test("the default cap outlasts a stop that needs 31 seconds", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let quits = 0;
  let finishStop;
  const stop = new Promise((resolve) => { finishStop = resolve; });
  const logs = [];
  const onBeforeQuit = createQuitHold({
    app: { quit: () => { quits += 1; } },
    teardown: () => stop,
    log: (message) => logs.push(message),
  });
  onBeforeQuit({ preventDefault() {} });
  t.mock.timers.tick(31000);
  await settle();
  assert.strictEqual(quits, 0, "nothing quits while the stop is still running");
  finishStop();
  await settle();
  assert.strictEqual(quits, 1, "the quit is asked for once the stop settles");
  t.mock.timers.tick(120000);
  await settle();
  assert.strictEqual(quits, 1);
  assert.deepStrictEqual(logs, [], "the cap never fires");
});

test("a teardown that throws or a stop that rejects still ends the quit", async () => {
  const thrown = fixture({ teardown: () => { throw new Error("boom"); } });
  assert.strictEqual(thrown.quitEvent(), true);
  await settle();
  assert.strictEqual(thrown.calls.quit, 1);
  assert.match(thrown.logs.join("\n"), /teardown failed — boom/);
  const rejected = fixture({ teardown: () => Promise.reject(new Error("stop failed")) });
  rejected.quitEvent();
  await settle();
  assert.strictEqual(rejected.calls.quit, 1);
});

/** main.js's own teardown listener, run with fakes in place of what it stops. */
function teardownListener() {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8").replace(/\r\n/g, "\n");
  const start = main.indexOf("let quitTeardownStarted = false;");
  const end = main.indexOf("\n});\n", start);
  assert.ok(start !== -1 && end > start);
  const state = { relaunching: false, sessionEnded: false };
  const seen = { oneShot: 0, remembered: [], stops: [] };
  let listener;
  vm.runInNewContext(main.slice(start, end + 5), {
    app: { on: (_event, fn) => { listener = fn; } },
    isQuitting: false,
    quittingForUpdate: false,
    osSessionEnding: false,
    isRelaunching: () => state.relaunching,
    shellBundleWatch: { stop: () => { seen.oneShot += 1; } },
    desktopMetricsRecorder: null,
    appWindowHost: null,
    desktopSharing: null,
    shutdownMochi: () => {},
    shutdownCrewCompanion: () => {},
    windows: {
      diagnostics: { stopForQuit: () => {} },
      connectionWindows: { rememberOnQuit: (relaunching) => seen.remembered.push(relaunching) },
    },
    sessionEndStop: { claimQuitStop: () => !state.sessionEnded },
    gateway: { stopOnQuit: (options) => { seen.stops.push({ ...options }); return Promise.resolve(); } },
  });
  return { quit: () => listener(), state, seen };
}

test("a restart asked for during a held quit keeps the windows and tells the running stop", () => {
  const { quit, state, seen } = teardownListener();
  quit();
  assert.deepStrictEqual(seen.remembered, [false]);
  assert.deepStrictEqual(seen.stops, [{ userStop: true, restart: false }]);
  state.relaunching = true;
  quit();
  assert.deepStrictEqual(seen.remembered, [false, true]);
  assert.deepStrictEqual(seen.stops[1], { restart: true });
  assert.strictEqual(seen.oneShot, 1, "the rest of the teardown runs once");
});

test("a repeated plain quit repeats nothing, and a session end keeps its own stop", () => {
  const plain = teardownListener();
  plain.quit();
  plain.quit();
  assert.deepStrictEqual(plain.seen.remembered, [false]);
  assert.strictEqual(plain.seen.stops.length, 1);
  const ended = teardownListener();
  ended.state.sessionEnded = true;
  ended.quit();
  ended.state.relaunching = true;
  ended.quit();
  assert.deepStrictEqual(ended.seen.stops, []);
});

test("main.js holds before-quit for the stop that stopOnQuit returns", () => {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8").replace(/\r\n/g, "\n");
  const teardown = main.indexOf('app.on("before-quit", () => {\n  if (quitTeardownStarted) {');
  const stop = main.indexOf("quitStop = gateway.stopOnQuit({", teardown);
  const hold = main.indexOf('app.on("before-quit", createQuitHold({ app, log: glog, isUnheldQuit: () => quittingForUpdate || osSessionEnding, teardown: () => quitStop }));');
  assert.ok(teardown !== -1 && stop > teardown && hold > stop, "the teardown runs once and starts the stop before the hold reads it");
  const supervisor = fs.readFileSync(path.join(__dirname, "..", "gateway-supervisor.js"), "utf8");
  assert.match(supervisor, /return stopGatewayGracefully\(\{ userStop, restart \}\)/);
});
