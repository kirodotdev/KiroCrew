"use strict";

// The gateway this app spawned dies while the dashboard is open: the app starts
// a new one at once instead of waiting for the liveness monitor to miss six
// probes. The monitor's interval is held by the fake timers and never ticks
// here, so every gateway these tests see was started by the exit itself.

const { test } = require("node:test");
const assert = require("node:assert");

const {
  fakeTimers, flush, harness, ownerProbe, switchableHttp,
} = require("./gateway-supervisor-test-helpers");

const RESTART_LINE = "starting a new one now";

// switchableHttp, for callers that pass no options too (the dashboard probe).
function gatewayHttp(gateway) {
  const http = switchableHttp(gateway);
  return { get: (url, options, callback) => http.get(url, {}, callback || options) };
}

function dashboardWindow() {
  const window = {
    destroyed: false,
    loads: [],
    splashes: [],
    raised: 0,
    isDestroyed() { return this.destroyed; },
    isMinimized: () => false,
    show() { window.raised += 1; },
    focus() { window.raised += 1; },
    webContents: {
      isDestroyed: () => false,
      loadFile: async (_file, options) => { window.splashes.push(options && options.query); },
      loadURL(url) { window.loads.push(url); },
      send() {},
    },
  };
  return window;
}

// A supervisor whose spawned gateway answers and whose main window has its
// dashboard open, which is the state the restart is for.
async function openDashboard(overrides = {}) {
  let spawnCalls = [];
  // The port answers while the newest child lives, or while another gateway holds it.
  const gateway = {
    other: false,
    get status() {
      const newest = spawnCalls.at(-1);
      return gateway.other || (newest && !newest.child.gone) ? 200 : null;
    },
  };
  const window = dashboardWindow();
  const timers = fakeTimers();
  const quit = { now: false };
  const built = harness({
    mainWindow: window,
    timers,
    httpMod: gatewayHttp(gateway),
    execFileFn: ownerProbe("", { listening: false }),
    isQuitting: () => quit.now,
    ...overrides,
  });
  ({ spawnCalls } = built);
  assert.strictEqual(await built.supervisor.start(), true);
  assert.strictEqual(built.spawnCalls.length, 1);
  await built.supervisor.connect(window);
  assert.strictEqual(window.loads.length, 1, "the dashboard is open");
  return { ...built, gateway, window, timers, quit };
}

async function until(done, what) {
  for (let i = 0; i < 200; i += 1) {
    if (done()) return;
    await flush();
  }
  assert.fail(what);
}

// Enough turns for a restart that should not happen to show itself.
async function idle() {
  for (let i = 0; i < 50; i += 1) await flush();
}

function die(built, code, signal) {
  const { child } = built.spawnCalls.at(-1);
  child.gone = true;
  child.exitCode = code;
  child.emit("exit", code, signal);
}

async function restarted(built, spawns) {
  await until(() => built.spawnCalls.length === spawns, `gateway ${spawns} was started:\n${built.logs.join("\n")}`);
  await until(() => built.window.loads.length === spawns, `the window reconnected:\n${built.logs.join("\n")}`);
}

for (const [name, code, signal] of [
  ["the loop watchdog's alarm", null, "SIGALRM"],
  ["a crash", null, "SIGSEGV"],
  ["an error exit", 1, null],
]) {
  test(`a gateway ended by ${name} is started again at once`, { timeout: 10_000 }, async () => {
    const built = await openDashboard();
    const raised = built.window.raised;
    die(built, code, signal);
    await restarted(built, 2);
    await idle();
    assert.strictEqual(built.spawnCalls.length, 2, "exactly one new gateway");
    assert.strictEqual(built.window.raised, raised, "nobody asked for it, so the window is not raised");
    assert.strictEqual(built.window.splashes.at(-1).reconnect, "1");
    assert.strictEqual(built.timers.intervals.length, 1, "one liveness monitor, for the new gateway");
  });
}

test("a stop somebody asked for is not answered with a new gateway", { timeout: 10_000 }, async () => {
  for (const [code, signal] of [[0, null], [null, "SIGTERM"], [null, "SIGINT"]]) {
    const built = await openDashboard();
    die(built, code, signal);
    await idle();
    assert.strictEqual(built.spawnCalls.length, 1, `${code}/${signal}:\n${built.logs.join("\n")}`);
    assert.strictEqual(built.timers.intervals.length, 1, "the liveness monitor still decides");
  }
});

test("a gateway that dies while the app quits or installs an update is not started again", { timeout: 10_000 }, async () => {
  const quitting = await openDashboard();
  quitting.quit.now = true;
  die(quitting, null, "SIGKILL");
  await idle();
  assert.strictEqual(quitting.spawnCalls.length, 1, quitting.logs.join("\n"));

  const updating = await openDashboard();
  updating.supervisor.onInstallDispatched();
  die(updating, null, "SIGKILL");
  await idle();
  assert.strictEqual(updating.spawnCalls.length, 1, updating.logs.join("\n"));
});

test("a gateway that dies again soon after its restart waits for the liveness monitor", { timeout: 10_000 }, async (t) => {
  t.mock.timers.enable({ apis: ["Date"] });
  const built = await openDashboard();
  die(built, null, "SIGSEGV");
  await restarted(built, 2);

  t.mock.timers.tick(59_000);
  die(built, null, "SIGSEGV");
  await idle();
  assert.strictEqual(built.spawnCalls.length, 2, `no tight loop:\n${built.logs.join("\n")}`);
  assert.strictEqual(built.timers.intervals.length, 1, "the liveness monitor is still armed");
});

test("a gateway that served for a minute after its restart is started again at once", { timeout: 10_000 }, async (t) => {
  t.mock.timers.enable({ apis: ["Date"] });
  const built = await openDashboard();
  die(built, null, "SIGSEGV");
  await restarted(built, 2);
  t.mock.timers.tick(60_000);
  die(built, null, "SIGSEGV");
  await restarted(built, 3);
});

test("the late exit of a replaced gateway starts nothing", { timeout: 10_000 }, async () => {
  const built = await openDashboard();
  die(built, null, "SIGSEGV");
  await restarted(built, 2);
  built.spawnCalls[0].child.emit("exit", null, "SIGKILL");
  await idle();
  assert.strictEqual(built.spawnCalls.length, 2, built.logs.join("\n"));
});

test("a gateway already on the port is adopted, never doubled", { timeout: 10_000 }, async () => {
  const built = await openDashboard();
  built.gateway.other = true;
  die(built, 1, null);
  await until(() => built.window.loads.length === 2, `the window reconnected:\n${built.logs.join("\n")}`);
  await idle();
  assert.ok(built.logs.some((line) => line.includes(RESTART_LINE)), built.logs.join("\n"));
  assert.strictEqual(built.spawnCalls.length, 1, "no second gateway");
});

test("a window that was closed gets no restart", { timeout: 10_000 }, async () => {
  const built = await openDashboard();
  built.window.destroyed = true;
  die(built, null, "SIGSEGV");
  await idle();
  assert.strictEqual(built.spawnCalls.length, 1, built.logs.join("\n"));
});

test("a gateway that restarts while the app quits stays down", { timeout: 10_000 }, async () => {
  const built = await openDashboard();
  built.quit.now = true;
  die(built, 80, null);
  await idle();
  assert.strictEqual(built.spawnCalls.length, 1, built.logs.join("\n"));
});

test("off Windows the gateway keeps its restarts to itself", { timeout: 10_000 }, async () => {
  const built = await openDashboard();
  assert.ok(!("KIROCREW_DESKTOP_RESTARTS" in built.spawnCalls[0][2].env));
});
