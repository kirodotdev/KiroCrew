"use strict";

// A gateway shows its page before its start is over, and that start can hang or fail.
// The connect goes on watching it after the page is up, as it does before: an exit of
// this app's own gateway shows the failure dialog at once, a start that never ends
// shows it at the end of the wait the connect began with. The liveness monitor, which
// starts a dead gateway again, takes over once the start is over.

const { EventEmitter } = require("node:events");
const { test } = require("node:test");
const assert = require("node:assert/strict");

const { FIRST_LOAD_READY_WAIT_MS, LOCAL_GATEWAY_WAIT_MS } = require("../gateway-wait");
const { fakeDialogWindows, flush, harness } = require("./gateway-supervisor-test-helpers");

const STARTING = { status: 503, body: { ready: false } };
const PAGE_READY = { status: 503, body: { ready: false, page_ready: true } };
const READY = { status: 200, body: { ready: true } };
const REFUSED = null;
const SILENT = { silent: true };

async function settle() {
  for (let i = 0; i < 12; i += 1) await flush();
}

/** This app's own gateway, whose `/api/ready` answers what `state.ready` holds. */
async function openedPage(t, ready, { liveAfterMs = 0, ...overrides } = {}) {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  const state = { ready, asked: 0, live: liveAfterMs === 0 };
  const { windows, FakeBrowserWindow } = fakeDialogWindows();
  const window = {
    loads: [],
    destroyed: false,
    isDestroyed: () => window.destroyed,
    isMinimized: () => false,
    show() {},
    focus() {},
    webContents: Object.assign(new EventEmitter(), {
      isDestroyed: () => false,
      loadFile: async () => {},
      loadURL: async (url) => { window.loads.push(url); },
      send() {},
    }),
  };
  let quits = 0;
  // The liveness monitor's start is announced (gateway-supervisor.own-gateway-serving.test.js).
  let monitors = 0;
  const built = harness({
    ...overrides,
    onOwnGatewayServing: () => { monitors += 1; },
    mainWindow: window,
    BrowserWindow: FakeBrowserWindow,
    requestQuit: () => { quits += 1; },
    httpMod: {
      get(url, options, callback) {
        const onResponse = typeof options === "function" ? options : callback;
        const request = Object.assign(new EventEmitter(), { destroy() {} });
        const asksReady = String(url).endsWith("/api/ready");
        if (asksReady) state.asked += 1;
        const answer = asksReady ? state.ready : (state.live ? READY : REFUSED);
        queueMicrotask(() => {
          if (answer === REFUSED) return request.emit("error", new Error("connection refused"));
          if (answer.silent) return request.emit("timeout");
          const response = Object.assign(new EventEmitter(), { statusCode: answer.status, resume() {} });
          onResponse(response);
          response.emit("data", JSON.stringify(answer.body));
          return response.emit("end");
        });
        return request;
      },
    },
  });
  state.live = false; // nothing holds the port before the app starts its gateway
  assert.equal(await built.supervisor.start(), true);
  state.live = liveAfterMs === 0;
  const pass = async (ms, step = 1_000) => {
    for (let gone = 0; gone < ms; gone += step) {
      t.mock.timers.tick(step);
      await settle();
    }
  };
  // Connect, and let the time a sign-in takes pass until the page is open.
  const connect = async (options) => {
    const began = Date.now();
    let open = false;
    const connecting = built.supervisor.connect(window, undefined, options).then(() => { open = true; });
    await settle();
    if (!state.live) {
      await pass(liveAfterMs);
      state.live = true;
    }
    for (let i = 0; i < 100 && !open; i += 1) await pass(100, 100);
    await connecting;
    return { until: (ms) => pass(began + ms - Date.now(), 100) };
  };
  const { until } = await connect();
  assert.equal(window.loads.length, 1, "the page opens before the start is over");
  state.asked = 0;
  // This app's own gateway ends, as a process does: its port refuses first.
  const exits = (code, signal = null) => {
    state.ready = REFUSED;
    state.live = false;
    const { child } = built.spawnCalls.at(-1);
    child.exitCode = code;
    child.emit("exit", code, signal);
  };
  return {
    ...built, connect, until, pass, state, window, windows, exits, monitored: () => monitors, quits: () => quits,
  };
}

const text = (dialog) => decodeURIComponent(dialog.loaded[0]);

for (const [what, answer] of [
  ["answers", STARTING],
  ["lists the chats", PAGE_READY],
  ["is too busy to answer in time", SILENT],
]) {
  test(`a gateway that ${what} but never finishes gets the dialog at the end of the wait`, { timeout: 30_000 }, async (t) => {
    const run = await openedPage(t, answer);
    await run.until(LOCAL_GATEWAY_WAIT_MS - 1_000);
    assert.equal(run.windows.length, 0, "not before the wait is over");
    await run.until(LOCAL_GATEWAY_WAIT_MS + 2_000);
    assert.equal(run.windows.length, 1);
    assert.match(text(run.windows[0]), /gateway did not finish starting/);
    assert.match(text(run.windows[0]), /answers, but it did not finish starting within 120 seconds/);
    assert.match(text(run.windows[0]), /Show launch log/);

    // Retry waits for the same gateway again: nothing is started or stopped.
    run.windows[0].click("retry");
    await run.pass(LOCAL_GATEWAY_WAIT_MS + 5_000);
    assert.equal(run.window.loads.length, 2);
    assert.equal(run.spawnCalls.length, 1);
    assert.equal(run.windows.length, 2, "and tells again");
    run.windows[1].click("quit");
    await settle();
    assert.equal(run.quits(), 1);
  });
}

for (const [what, code, signal, says] of [
  ["exits with an error", 1, null, /exited on launch \(code 1\)/],
  ["is killed", null, "SIGKILL", /killed on launch \(SIGKILL\)/],
  ["is stopped by somebody", 0, null, /exited on launch \(code 0\)/],
]) {
  test(`a gateway that ${what} behind its page gets the start failure dialog`, { timeout: 30_000 }, async (t) => {
    const run = await openedPage(t, PAGE_READY);
    await run.pass(3_000);
    // The port refuses for a moment before the exit is known.
    run.state.ready = REFUSED;
    await run.pass(3_000);
    assert.deepEqual([run.windows.length, run.monitored()], [0, 0]);
    run.exits(code, signal);
    await run.pass(1_100, 100);
    assert.equal(run.windows.length, 1);
    assert.match(text(run.windows[0]), /gateway failed to start/);
    assert.match(text(run.windows[0]), says);
    assert.match(text(run.windows[0]), /Show launch log/);
    await run.pass(LOCAL_GATEWAY_WAIT_MS);
    assert.deepEqual([run.spawnCalls.length, run.monitored(), run.windows.length], [1, 0, 1],
      "nothing starts it again by itself, and it is told once");

    run.windows[0].click("retry");
    await run.pass(500, 100);
    assert.equal(run.spawnCalls.length, 2, "Retry does");
    run.windows.at(-1).click?.("quit");
  });
}

test("a gateway that finishes its start is the liveness monitor's from then on", { timeout: 30_000 }, async (t) => {
  const run = await openedPage(t, STARTING);
  await run.pass(5_000);
  assert.ok(run.state.asked >= 5);
  assert.equal(run.monitored(), 0);
  run.state.ready = READY;
  await run.pass(1_000);
  assert.equal(run.monitored(), 1);
  run.state.asked = 0;
  run.state.ready = STARTING;
  await run.pass(LOCAL_GATEWAY_WAIT_MS);
  assert.deepEqual([run.windows.length, run.state.asked], [0, 0]);
});

test("a gateway that this app ends itself behind its page reports nothing", { timeout: 30_000 }, async (t) => {
  let quitting = false;
  const run = await openedPage(t, STARTING, { isQuitting: () => quitting });
  quitting = true;
  run.exits(0);
  await run.pass(LOCAL_GATEWAY_WAIT_MS + 5_000);
  assert.deepEqual([run.windows.length, run.spawnCalls.length], [0, 1]);
});

test("a later connect of the window watches instead of this one", { timeout: 30_000 }, async (t) => {
  const run = await openedPage(t, STARTING);
  await run.until(LOCAL_GATEWAY_WAIT_MS - 10_000);
  const later = await run.connect({ reconnect: true });
  await later.until(LOCAL_GATEWAY_WAIT_MS - 1_000);
  assert.equal(run.windows.length, 0, "the first connect's wait ended without a word");
  await later.until(LOCAL_GATEWAY_WAIT_MS + 2_000);
  assert.equal(run.windows.length, 1);
  run.windows[0].click("quit");
  await settle();
});

test("a window that was closed is watched no more", { timeout: 30_000 }, async (t) => {
  const run = await openedPage(t, STARTING);
  run.window.destroyed = true;
  await run.pass(2_000);
  run.state.asked = 0;
  await run.pass(LOCAL_GATEWAY_WAIT_MS);
  assert.deepEqual([run.windows.length, run.state.asked], [0, 0]);
});

test("a gateway that answers at the end of the wait still gets time to finish", { timeout: 30_000 }, async (t) => {
  const run = await openedPage(t, STARTING, { liveAfterMs: LOCAL_GATEWAY_WAIT_MS - 1_000 });
  await run.pass(FIRST_LOAD_READY_WAIT_MS - 1_000);
  assert.equal(run.windows.length, 0);
  run.state.ready = READY;
  await run.pass(LOCAL_GATEWAY_WAIT_MS);
  assert.equal(run.windows.length, 0);
});
