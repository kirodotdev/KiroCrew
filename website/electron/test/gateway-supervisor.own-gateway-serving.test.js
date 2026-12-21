"use strict";

// The supervisor tells its caller each time the main window connects to the
// gateway on this app's own port. A spawn is announced before the child
// listens, so a check that needs the child to hold the port (main.js re-checks
// the desktop agent's shortcut) answers no at the spawn and must run again once
// the gateway serves: at boot and after every respawn.

const { EventEmitter } = require("node:events");
const { test } = require("node:test");
const assert = require("node:assert");

const { fakeTimers, harness } = require("./gateway-supervisor-test-helpers");

// A gateway that is already up: the health probe and the dashboard probe both
// answer 200 at once, so the connect reaches its handoff with no auth.
const answeringHttp = {
  get(_url, options, callback) {
    const onResponse = typeof options === "function" ? options : callback;
    const request = new EventEmitter();
    request.destroy = () => {};
    queueMicrotask(() => {
      const response = new EventEmitter();
      response.statusCode = 200;
      response.resume = () => {};
      onResponse(response);
      response.emit("data", "");
      response.emit("end");
    });
    return request;
  },
};

function dashboardWindow() {
  const window = {
    loads: [],
    isDestroyed: () => false,
    show() {},
    webContents: {
      isDestroyed: () => false,
      loadFile: async () => {},
      loadURL(url) { window.loads.push(url); },
      send() {},
    },
  };
  return window;
}

// Bounded: a connect that never settles fails here instead of holding the run.
test("each connect of the main window to its own gateway is announced", { timeout: 10_000 }, async () => {
  const window = dashboardWindow();
  let serving = 0;
  const built = harness({
    mainWindow: window,
    httpMod: answeringHttp,
    timers: fakeTimers(),
    onOwnGatewayServing: () => { serving += 1; },
  });
  await built.supervisor.connect(window);
  assert.deepStrictEqual(window.loads, ["http://localhost:5476/"], "the connect reached its handoff");
  assert.strictEqual(serving, 1, "the boot connect is announced");
  // The reconnect every respawn ends with goes through the same handoff.
  await built.supervisor.connect(window, undefined, { reconnect: true });
  assert.strictEqual(serving, 2, "a reconnect after a respawn is announced again");
});

test("a connection window's connect is not the own gateway serving", { timeout: 10_000 }, async () => {
  const main = dashboardWindow();
  const other = dashboardWindow();
  let serving = 0;
  const built = harness({
    mainWindow: main,
    httpMod: answeringHttp,
    timers: fakeTimers(),
    onOwnGatewayServing: () => { serving += 1; },
  });
  await built.supervisor.connect(other);
  await built.supervisor.connect(main, "http://localhost:5999");
  assert.strictEqual(serving, 0);
});

test("a listener that throws never breaks the connect", { timeout: 10_000 }, async () => {
  const window = dashboardWindow();
  const built = harness({
    mainWindow: window,
    httpMod: answeringHttp,
    timers: fakeTimers(),
    onOwnGatewayServing: () => { throw new Error("owner gone"); },
  });
  await built.supervisor.connect(window);
  assert.deepStrictEqual(window.loads, ["http://localhost:5476/"]);
});
