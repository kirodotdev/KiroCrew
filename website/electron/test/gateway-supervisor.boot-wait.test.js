"use strict";

// What a launch waits for before and after it starts its gateway: no listener
// lookup when the port itself refused the connection, a fast poll for the child
// this app spawned, and a splash that is already loading while both happen.

const { EventEmitter } = require("node:events");
const path = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert/strict");

const { readFileSync: readSource } = require("./source-with-owners");
const { flush, harness } = require("./gateway-supervisor-test-helpers");

const refusal = (code) => Object.assign(new Error(code), { code });
// What Node reports for a `localhost` that refuses on both loopback families.
const REFUSED = Object.assign(new AggregateError([refusal("ECONNREFUSED"), refusal("ECONNREFUSED")]), { code: "ECONNREFUSED" });

function failingHttp(error, asked = []) {
  return {
    get(url) {
      asked.push(url);
      const request = Object.assign(new EventEmitter(), { destroy() {} });
      queueMicrotask(() => request.emit("error", error));
      return request;
    },
  };
}

async function settle() {
  for (let i = 0; i < 10; i += 1) await flush();
}

/** A supervisor whose every health probe (`asked`) fails with `error`; `lookups` are its listener lookups. */
function launch(error, overrides = {}) {
  const lookups = [];
  const asked = [];
  const built = harness({
    httpMod: failingHttp(error, asked),
    execFileFn: (file, args, _options, callback) => { lookups.push([file, ...args].join(" ")); callback(null, "", ""); },
    ...overrides,
  });
  return { ...built, lookups, asked };
}

test("a refused connection starts the gateway without a listener lookup", { timeout: 10_000 }, async () => {
  const { supervisor, spawnCalls, lookups } = launch(REFUSED);
  assert.equal(await supervisor.start(), true);
  assert.equal(spawnCalls.length, 1);
  assert.deepEqual(lookups, []);
});

for (const [name, error] of [
  ["a timeout", new Error("no answer in 2000ms")],
  ["a server error", new Error("status 503")],
  ["one loopback family that did not refuse", Object.assign(
    new AggregateError([refusal("EADDRNOTAVAIL"), refusal("ECONNREFUSED")]), { code: "ECONNREFUSED" },
  )],
]) {
  test(`${name} still looks the listener up before it starts one`, { timeout: 10_000 }, async () => {
    const { supervisor, spawnCalls, lookups } = launch(error);
    assert.equal(await supervisor.start(), true);
    assert.equal(spawnCalls.length, 1);
    assert.match(lookups[0], /-iTCP:5476 -sTCP:LISTEN/);
  });
}

function splashWindow() {
  const window = {
    loads: [],
    sent: [],
    isDestroyed: () => false,
    show() {},
    webContents: {
      isDestroyed: () => false,
      loadFile() { return new Promise((resolve) => { window.loads.push(resolve); }); },
      send(channel, message) { window.sent.push([channel, message]); },
    },
  };
  return window;
}

test("the splash loads while the gateway starts, and shows the last status sent meanwhile", { timeout: 10_000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const window = splashWindow();
  const { supervisor, spawnCalls } = launch(REFUSED, { mainWindow: window });
  const splash = supervisor.paintLoadingScreen(window);
  assert.equal(await supervisor.start(), true);
  assert.equal(spawnCalls.length, 1, "the start does not wait for the splash");
  assert.deepEqual(window.sent, [], "nothing goes to the page the splash replaces");

  const connecting = supervisor.connect(window, undefined, { splash });
  window.loads[0]();
  await splash;
  assert.deepEqual(window.sent[0], ["status", "Starting gateway…"]);
  await settle();
  assert.equal(window.loads.length, 1, "the connect does not paint it again");
  assert.deepEqual(window.sent.at(-1), ["status", "Waiting for gateway… 0s of 120s"]);

  // The next poll finds the window closed, which ends the connect.
  window.isDestroyed = () => true;
  t.mock.timers.tick(25);
  await connecting;
});

for (const [name, url, spawned, interval] of [
  ["the gateway this app spawned", undefined, true, 25],
  ["a gateway this app did not start", undefined, false, 500],
  ["a connection window's gateway", "http://localhost:5999", true, 500],
]) {
  test(`the connect polls ${name} every ${interval} ms`, { timeout: 10_000 }, async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const window = splashWindow();
    const { supervisor, asked } = launch(REFUSED, { mainWindow: window });
    if (spawned) await supervisor.start();
    const connecting = supervisor.connect(window, url);
    window.loads[0]();
    await settle();
    const first = asked.length;
    t.mock.timers.tick(interval - 1);
    await settle();
    assert.equal(asked.length, first);
    t.mock.timers.tick(1);
    await settle();
    assert.equal(asked.length, first + 1);
    window.isDestroyed = () => true;
    t.mock.timers.tick(interval);
    await connecting;
  });
}

test("a credential published while the gateway is too busy to answer still signs in", { timeout: 10_000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  // The gateway answers /api/live, then its loop stalls: the first /api/ready
  // reading times out, and the credential is on disk when it answers again.
  let published = false;
  const answers = { "/api/live": () => [200, "{}"], "/api/token/local": () => [200, '{"token":"minted"}'] };
  const readings = [];
  const httpMod = {
    get(url, _options, onResponse) {
      const request = Object.assign(new EventEmitter(), { destroy() {} });
      const answer = answers[new URL(url).pathname];
      queueMicrotask(() => {
        if (spawnCalls.length === 0) { request.emit("error", REFUSED); return; }
        if (!answer) {
          readings.push(url);
          published = true;
          request.emit("timeout");
          return;
        }
        const [statusCode, body] = answer();
        const response = Object.assign(new EventEmitter(), { statusCode, resume() {} });
        onResponse(response);
        response.emit("data", body);
        response.emit("end");
      });
      return request;
    },
  };
  const missing = () => { throw Object.assign(new Error("ENOENT"), { code: "ENOENT" }); };
  const window = splashWindow();
  const exchanges = [];
  window.webContents.session = {
    fetch: async (url) => { exchanges.push(url); return { arrayBuffer: async () => {} }; },
  };
  // The page loads, and the window is closed right after, which ends the connect.
  window.webContents.loadURL = async (url) => { exchanges.push(`load ${url}`); window.isDestroyed = () => true; };
  const { supervisor, spawnCalls } = launch(null, {
    mainWindow: window,
    httpMod,
    execFileFn: (_file, _args, _options, callback) => { callback(null, "1234\n", ""); },
    fsMod: {
      constants: { X_OK: 1 },
      mkdirSync() {}, openSync: () => 41, closeSync() {}, existsSync: () => false,
      accessSync: missing, statSync: missing,
      readFileSync: (file) => (published && /gateway-5476-(127\.0\.0\.1|__1)\.secret$/.test(file) ? "a-secret" : missing()),
    },
  });
  assert.equal(await supervisor.start(), true);
  const connecting = supervisor.connect(window);
  window.loads[0]();
  await settle();
  assert.deepEqual(readings, ["http://localhost:5476/api/ready"], "asked once, with no credential to send yet");
  assert.deepEqual(exchanges, []);
  t.mock.timers.tick(25);
  await settle();
  await connecting;
  assert.deepEqual(exchanges, ["http://localhost:5476/?token=minted", "load http://localhost:5476/"]);
});

test("main.js spawns the gateway after the update steps and before it builds the window", () => {
  const source = readSource(path.join(__dirname, "..", "main.js"), "utf8");
  const order = [
    "await runStartupApply({",
    "await retryInstallAtStart(startupGatewayProbe)",
    "const gatewayStart = gateway.start();",
    "await Promise.race([gatewayStart, new Promise((resolve) => setTimeout(resolve, SPAWN_BEFORE_WINDOW_MS))]);",
    "windows.createMainWindow({ show: !askLaunch, behind: openedBehind })",
    "earlyPage?.start(mainWindow, { spawned: !askLaunch && gateway.getGatewayOwnership() === \"spawned\" })",
    "const splash = early ? Promise.resolve() : gateway.paintLoadingScreen(mainWindow);",
    "await gatewayStart;",
    "await gateway.connect(mainWindow, BACKEND_URL, {\n    hidden: askLaunch || openedBehind,\n    splash,\n    early,",
  ].map((text) => source.indexOf(text));
  assert.ok(order.every((at) => at >= 0), `every step is in main.js: ${order}`);
  assert.deepEqual(order, [...order].sort((a, b) => a - b));
  const limit = Number(/const SPAWN_BEFORE_WINDOW_MS = (\d+);/.exec(source)[1]);
  assert.ok(limit >= 160, `a computer half as fast as an M2 Mac, which needs up to 80 ms, still spawns first: ${limit}`);
  // Other platforms keep the page behind the gateway: neither its gain nor its cost is measured there.
  assert.match(source, /if \(process\.platform === "darwin"\) \{\s*earlyPage = gateway\.earlyPageFor\(\{/);
  assert.equal(source.split("earlyPageFor(").length - 1, 1);
});
