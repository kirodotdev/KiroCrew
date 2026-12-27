"use strict";

// The restart off the "Dashboard HTML not found" page asks the gateway three things:
// a read, the commit before the stop, and the release when the stop does not go ahead.
// A Linux gateway can refuse this app over TCP, so each goes over the gateway's socket
// when it has one.

const { EventEmitter } = require("node:events");
const { test } = require("node:test");
const assert = require("node:assert/strict");

const { FALLBACK_PAGE_MARKER } = require("../runtime/gateway/fallback-restart");
const {
  fakeTimers, flush, harness, ownerProbe, switchableHttp,
} = require("./gateway-supervisor-test-helpers");

const SOCKET = "/virtual/kirocrew-home/dashboard-5476.sock";
// Idle at the read, busy at the commit: the restart is withdrawn and the hold released.
const ANSWERS = { "{}": { idle: true }, '{"commit":true}': { idle: false }, '{"release":true}': { released: true } };

// The fallback page on the first load, the dashboard on the reconnect.
function fallbackWindow() {
  let url = "";
  let loads = 0;
  return {
    isDestroyed: () => false,
    isMinimized: () => false,
    show() {},
    focus() {},
    webContents: {
      on() {},
      isDestroyed: () => false,
      getURL: () => url,
      executeJavaScript: async () => (loads === 1 ? FALLBACK_PAGE_MARKER : ""),
      loadFile: async (file) => { url = `file://${file}`; },
      loadURL(target) { url = target; loads += 1; },
      send() {},
    },
  };
}

async function asksOf({ hasSocket }) {
  const asks = [];
  const health = switchableHttp({ status: 200 });
  const httpMod = {
    get: (url, options, callback) => health.get(url, {}, callback || options),
    request({ socketPath, headers }, callback) {
      const request = new EventEmitter();
      request.end = (body) => queueMicrotask(() => {
        asks.push({ over: socketPath, body, secret: headers["X-Internal-Secret"] });
        const response = new EventEmitter();
        response.statusCode = 200;
        callback(response);
        response.emit("data", Buffer.from(JSON.stringify(ANSWERS[body])));
        response.emit("end");
      });
      return request;
    },
  };
  let spawned = null;
  const window = fallbackWindow();
  const built = harness({
    mainWindow: window,
    timers: fakeTimers(),
    httpMod: { ...httpMod, get: (...args) => (spawned && spawned.length ? httpMod : refusing).get(...args) },
    execFileFn: ownerProbe("", { listening: false }),
    readInternalSecret: () => "s",
    fetchFn: async (_url, init) => {
      asks.push({ over: "tcp", body: init.body, secret: init.headers["X-Internal-Secret"] });
      return { status: 200, json: async () => ANSWERS[init.body] };
    },
    processRef: {
      platform: "linux",
      arch: "x64",
      env: { KIROCREW_HOME: "/virtual/kirocrew-home" },
      resourcesPath: "/virtual/resources",
      kill() { throw new Error("process kill must not run in this test"); },
    },
    fsMod: {
      constants: { X_OK: 1 },
      mkdirSync() {},
      accessSync() { throw Object.assign(new Error("not found"), { code: "ENOENT" }); },
      existsSync: () => false,
      openSync: () => 41,
      closeSync() {},
      readFileSync() { throw Object.assign(new Error("not found"), { code: "ENOENT" }); },
      statSync(file) {
        if (hasSocket && file === SOCKET) return { isSocket: () => true };
        throw Object.assign(new Error("not found"), { code: "ENOENT" });
      },
    },
  });
  spawned = built.spawnCalls;
  assert.equal(await built.supervisor.start(), true, built.logs.join("\n"));
  await built.supervisor.connect(window);
  for (let i = 0; i < 200 && asks.length < 3; i += 1) await flush();
  return asks;
}

// Nothing listens before the gateway is spawned.
const refusing = switchableHttp({ status: null });

for (const [name, hasSocket, over] of [
  ["over the gateway's socket when it has one", true, SOCKET],
  ["over TCP when it has none", false, "tcp"],
]) {
  test(`the fallback page's restart asks ${name}`, { timeout: 10_000 }, async () => {
    assert.deepEqual(
      await asksOf({ hasSocket }),
      Object.keys(ANSWERS).map((body) => ({ over, body, secret: "s" })),
    );
  });
}
