"use strict";

// A confirmed successor handoff ends this instance with app.exit(0), which skips
// `before-quit`, the only other writer of the relaunch window list. The handoff
// keeps the open connection windows itself, so the successor reopens them, and
// puts the record back as it was when the handoff fails and this instance
// stays (#62209).

const { EventEmitter } = require("node:events");
const path = require("node:path");
const { test, beforeEach } = require("node:test");
const assert = require("node:assert/strict");

const { createSuccessorHandoff } = require("../runtime/gateway/successor-handoff");
const { createRelaunchWindows, STORE_KEY } = require("../runtime/window/relaunch-windows");
const relaunchIntent = require("../relaunch-intent");

const PORT = 5476;
const flush = async () => {
  for (let i = 0; i < 10; i += 1) await new Promise((resolve) => setImmediate(resolve));
};

function memoryStore() {
  const data = new Map();
  return {
    data,
    get: (key) => (data.has(key) ? structuredClone(data.get(key)) : undefined),
    set: (key, value) => data.set(key, structuredClone(value)),
    delete: (key) => data.delete(key),
  };
}

function fakeWindow() {
  const win = new EventEmitter();
  win.isDestroyed = () => false;
  return win;
}

// `served` decides whether the port answers: false for the pre-spawn probe,
// then whatever the test sets once the successor runs.
function harness({ owner = "kirocrew", unread } = {}) {
  const state = { served: false, exits: [], failures: [], timers: [], copy: null, quitting: false };
  const store = memoryStore();
  if (unread) store.set(STORE_KEY, unread);
  const windows = createRelaunchWindows({ store });
  windows.track(fakeWindow(), 5480);
  windows.track(fakeWindow(), 5490);
  const handoff = createSuccessorHandoff({
    app: {
      releaseSingleInstanceLock() {},
      requestSingleInstanceLock() { return true; },
      // Electron's app.exit emits no `before-quit`, so nothing else writes here.
      exit(code) { state.exits.push(code); },
    },
    http: {
      get(_url, _options, onResponse) {
        const request = new EventEmitter();
        setImmediate(() => {
          if (!state.served) { request.emit("error", new Error("ECONNREFUSED")); return; }
          const response = new EventEmitter();
          response.statusCode = 200;
          response.resume = () => {};
          onResponse(response);
          response.emit("data", "{}");
          response.emit("end");
        });
        return request;
      },
    },
    spawn() {
      const copy = Object.assign(new EventEmitter(), { pid: 4242, unref() {}, kill() { return true; } });
      state.copy = copy;
      return copy;
    },
    processObj: { execPath: "/virtual/kirocrew", argv: ["kirocrew"], env: {} },
    path,
    dirname: "/virtual/electron",
    port: PORT,
    backendUrl: `http://localhost:${PORT}`,
    log: () => {},
    quitting: () => state.quitting,
    mainWindow: () => null,
    sendStatus: () => {},
    probeGatewayPortOwner: async () => owner,
    getLivenessMonitor: () => null,
    setLivenessMonitor: () => {},
    setTimeoutFn: (fn, ms) => { const timer = { fn, ms }; state.timers.push(timer); return timer; },
    clearTimeoutFn: (timer) => { state.timers = state.timers.filter((other) => other !== timer); },
    keepRelaunchWindows: () => windows.keepForSuccessor(),
  });
  const begin = async () => {
    void handoff.relaunchViaConfirmedSuccessor((outcome) => state.failures.push(outcome.reason));
    await flush();
    return state.copy;
  };
  return { state, store, begin };
}

beforeEach(() => relaunchIntent.resetForTests());

test("the windows are kept before the successor starts, so its first read finds them", async () => {
  const { store, begin } = harness();
  const copy = await begin();
  assert.ok(copy, "a successor was spawned");
  assert.deepEqual(store.get(STORE_KEY), [5480, 5490]);
});

test("a confirmed handoff leaves the windows for the successor and marks a relaunch", async () => {
  const { state, store, begin } = harness();
  const copy = await begin();
  copy.emit("spawn");
  state.served = true;
  await flush();
  // The poll runs on the injected timer; run it once the port serves.
  state.timers.filter((timer) => timer.ms < 1000).forEach((timer) => timer.fn());
  await flush();
  assert.deepEqual(state.exits, [0]);
  assert.deepEqual(state.failures, []);
  assert.equal(relaunchIntent.isRelaunching(), true);
  const successorWindows = createRelaunchWindows({ store });
  assert.deepEqual(successorWindows.takeRemembered(), [5480, 5490]);
});

test("a failed handoff drops the kept windows and marks no relaunch", async () => {
  const { state, store, begin } = harness();
  const copy = await begin();
  copy.emit("spawn");
  await flush();
  state.timers.reduce((a, b) => (b.ms > a.ms ? b : a)).fn();
  assert.deepEqual(state.failures, ["successor-failed"]);
  assert.deepEqual(state.exits, []);
  assert.equal(store.get(STORE_KEY), undefined);
  assert.equal(relaunchIntent.isRelaunching(), false);
});

test("a handoff that fails while this app quits leaves the list that quit wrote", async () => {
  const { state, store, begin } = harness();
  const copy = await begin();
  state.quitting = true;
  copy.emit("exit", 1, null);
  assert.deepEqual(state.failures, ["successor-failed"]);
  assert.deepEqual(store.get(STORE_KEY), [5480, 5490]);
});

test("a busy port keeps nothing, since no successor is started", async () => {
  const { state, store, begin } = harness();
  state.served = true;
  const copy = await begin();
  assert.equal(copy, null);
  assert.deepEqual(state.failures, ["port-busy"]);
  assert.equal(store.get(STORE_KEY), undefined);
});

test("a list this launch has not restored yet is kept ahead of the open windows", async () => {
  const { store, begin } = harness({ unread: [17892] });
  await begin();
  assert.deepEqual(store.get(STORE_KEY), [17892, 5480, 5490]);
});

test("a failed handoff puts back the list this launch has not restored yet", async () => {
  const { state, store, begin } = harness({ unread: [17892] });
  const copy = await begin();
  copy.emit("exit", 1, null);
  assert.deepEqual(state.failures, ["successor-failed"]);
  assert.deepEqual(store.get(STORE_KEY), [17892]);
});

test("handoffs in flight at once count each window once and keep the record until the last fails", () => {
  const store = memoryStore();
  store.set(STORE_KEY, [17892]);
  const windows = createRelaunchWindows({ store });
  windows.track(fakeWindow(), 5480);
  const undoFirst = windows.keepForSuccessor();
  const undoSecond = windows.keepForSuccessor();
  assert.deepEqual(store.get(STORE_KEY), [17892, 5480]);
  undoFirst();
  undoFirst();
  assert.deepEqual(store.get(STORE_KEY), [17892, 5480], "the other handoff still needs it");
  undoSecond();
  assert.deepEqual(store.get(STORE_KEY), [17892]);
});

test("a handoff with no window open and no unread list writes nothing", () => {
  const store = memoryStore();
  const windows = createRelaunchWindows({ store });
  assert.equal(windows.keepForSuccessor(), null);
  assert.equal(store.get(STORE_KEY), undefined);
});
