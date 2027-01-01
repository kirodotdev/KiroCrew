"use strict";

// The order of a connect once the gateway answers. The splash covers every step
// up to the token, because past its fade the window is empty. From the token on
// it fades beside the token's exchange, and the dashboard loads as soon as that is
// over: nothing waits for the fade, which the load keeps on screen until it commits.

const { EventEmitter } = require("node:events");
const { test } = require("node:test");
const assert = require("node:assert/strict");

const { showLoadingThenConnect } = require("../runtime/gateway/connect-flow");
const { loadDashboardWithToken } = require("../token-retry");
const { flush } = require("./gateway-supervisor-test-helpers");

const BACKEND = "http://localhost:5476";

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

async function settle() {
  for (let i = 0; i < 10; i += 1) await flush();
}

/** A connect whose steps are recorded in `events`, each held until released. */
function connect({ options = {}, deps = {}, closeConnections, isDestroyed = () => false, exchangeOk = true } = {}) {
  const events = [];
  const mint = deferred();
  const remote = deferred();
  const exchange = deferred();
  const window = {
    isDestroyed,
    webContents: Object.assign(new EventEmitter(), {
      isDestroyed: () => false,
      async loadURL(url) { events.push(`load ${url}`); },
      session: {
        closeAllConnections: closeConnections || (async () => { events.push("close connections"); }),
        fetch: (url) => {
          events.push(`exchange ${url}`);
          return exchange.promise.then(() => ({ ok: exchangeOk, headers: new Headers(), text: async () => "the page" }));
        },
      },
    }),
  };
  const done = showLoadingThenConnect({
    BACKEND_URL: BACKEND,
    TOKEN_MINT_MAX_RETRIES: 3,
    glog() {},
    paintLoadingScreen: async () => { events.push("paint"); },
    revealWindowForConnect() {},
    // The later wait, with the page up, is for the end of the start.
    waitForBackend: async (_window, url) => { if (url) events.push("gateway answers"); },
    mintLocalTokenAtBoot: () => { events.push("mint"); return mint.promise; },
    fetchRemoteToken: () => { events.push("ssh"); return remote.promise.then((token) => ({ token })); },
    defaultedPort: () => "5476",
    fadeLoadingScreen: () => { events.push("fade"); },
    loadDashboardWithToken,
    dashboardEntryUrl: (url) => `${url}/`,
    mainWindow: () => window,
    startLivenessMonitor() {},
    localStartWaitMs: 120_000,
    ...deps,
  }, window, BACKEND, options);
  return { events, mint, remote, exchange, done };
}

test("the page waits for the sign-in and not for the fade", { timeout: 10_000 }, async () => {
  const run = connect();
  run.mint.resolve("token");
  await settle();
  assert.deepEqual(
    run.events,
    ["paint", "gateway answers", "mint", "fade", `exchange ${BACKEND}/?token=token`],
    "still signing in",
  );
  run.exchange.resolve();
  await run.done;
  assert.deepEqual(run.events.slice(5), [`load ${BACKEND}/`]);
});

test("a window closed during the sign-in loads nothing", { timeout: 10_000 }, async () => {
  let closed = false;
  const run = connect({ isDestroyed: () => closed });
  run.mint.resolve("token");
  await settle();
  closed = true;
  run.exchange.resolve();
  await run.done;
  assert.equal(run.events.at(-1), `exchange ${BACKEND}/?token=token`);
});

test("the splash stays until there is a token, minted here or fetched over SSH", { timeout: 10_000 }, async () => {
  const run = connect();
  await settle();
  assert.deepEqual(run.events, ["paint", "gateway answers", "mint"], "no fade while the mint runs");
  run.mint.resolve("");
  await settle();
  assert.deepEqual(run.events.slice(3), ["ssh"], "no fade while the SSH fetch runs");
  run.remote.resolve("remote");
  await settle();
  assert.deepEqual(run.events.slice(4), ["fade", `exchange ${BACKEND}/?token=remote`]);
  run.exchange.resolve();
  await run.done;
});

test("the sign-in and the fade follow the launch hook", { timeout: 10_000 }, async () => {
  const hook = deferred();
  const run = connect({ options: { beforeNavigate: () => { run.events.push("hook"); return hook.promise; } } });
  run.mint.resolve("token");
  run.exchange.resolve();
  await settle();
  assert.deepEqual(run.events, ["paint", "gateway answers", "hook"]);
  hook.resolve();
  await run.done;
  assert.deepEqual(run.events.slice(3), ["mint", "fade", `exchange ${BACKEND}/?token=token`, `load ${BACKEND}/`]);
});

test("a splash the caller already paints is waited for, not painted again", { timeout: 10_000 }, async () => {
  const splash = deferred();
  const run = connect({ options: { splash: splash.promise } });
  await settle();
  assert.deepEqual(run.events, [], "nothing is asked before the splash can show it");
  splash.resolve();
  run.mint.resolve("token");
  run.exchange.resolve();
  await run.done;
  assert.ok(!run.events.includes("paint"));
});

test("a refused page keeps its splash through the backoff", { timeout: 10_000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const statuses = [403, 200];
  const run = connect({
    deps: {
      http: {
        get(_url, onResponse) {
          queueMicrotask(() => onResponse({ statusCode: statuses.shift(), resume() {} }));
          return new EventEmitter();
        },
      },
      getRemoteHostConfig: () => null,
      probeGatewayPortOwner: async () => "kirocrew",
      classifyAuthBlock: () => "local",
      shouldRetryLocalTokenMint: () => true,
      tokenMintRetryDelayMs: () => 500,
    },
  });
  run.mint.resolve("");
  run.remote.resolve("");
  await settle();
  assert.deepEqual(run.events, ["paint", "gateway answers", "mint", "ssh"], "nothing fades without a token");
  t.mock.timers.tick(500);
  await run.done;
  assert.deepEqual(run.events.slice(4), ["mint", "ssh", `load ${BACKEND}/`]);
});

// A request that dialed `localhost` before the gateway listened can leave Chromium a
// connection to one loopback family. The sign-in would reuse it, the gateway would pin the
// session to that address, and the page's reads over the other family would be refused.
test("the launch's sign-in dials anew instead of reusing an early connection", { timeout: 10_000 }, async () => {
  const run = connect({ options: { splash: Promise.resolve() } });
  await settle();
  assert.deepEqual(run.events, ["gateway answers", "mint"], "nothing is closed before there is a token");
  run.mint.resolve("token");
  run.exchange.resolve();
  await run.done;
  assert.deepEqual(
    run.events.slice(2),
    ["close connections", "fade", `exchange ${BACKEND}/?token=token`, `load ${BACKEND}/`],
  );
});

test("a session that cannot close its connections still signs in", { timeout: 10_000 }, async () => {
  const lines = [];
  const run = connect({
    options: { splash: Promise.resolve() },
    deps: { glog: (line) => lines.push(line) },
    closeConnections: async () => { throw new Error("gone"); },
  });
  run.mint.resolve("token");
  run.exchange.resolve();
  await run.done;
  assert.equal(run.events.at(-1), `load ${BACKEND}/`);
  assert.deepEqual(lines, ["connect: could not close the early connections: gone"]);
});

test("a later connect leaves the other windows' connections alone", { timeout: 10_000 }, async () => {
  const run = connect({ options: { reconnect: true } });
  run.mint.resolve("token");
  run.exchange.resolve();
  await run.done;
  assert.equal(run.events.includes("close connections"), false);
});

/** The page of this launch is loaded already (early-page.js); `there` says whether it still is. */
function earlyPage(events, there = true) {
  return {
    signedIn: async ({ text }) => { events.push(`early page goes on: ${text}`); return there; },
    abandon: (reason) => { events.push(`early page over: ${reason}`); },
  };
}

test("a page that started beside the gateway is not loaded again", { timeout: 10_000 }, async () => {
  const events = [];
  const monitored = [];
  const run = connect({
    options: { splash: Promise.resolve(), early: earlyPage(events) },
    deps: { startLivenessMonitor: () => monitored.push("monitor") },
  });
  run.mint.resolve("token");
  await settle();
  assert.deepEqual(events, [], "it waits for the sign-in");
  run.exchange.resolve();
  await run.done;
  assert.deepEqual(events, ["early page goes on: the page"]);
  assert.equal(run.events.at(-1), `exchange ${BACKEND}/?token=token`);
  assert.deepEqual(monitored, ["monitor"]);
});

test("a page that is gone by the sign-in is loaded as on every other launch", { timeout: 10_000 }, async () => {
  const events = [];
  const run = connect({ options: { splash: Promise.resolve(), early: earlyPage(events, false) } });
  run.mint.resolve("token");
  run.exchange.resolve();
  await run.done;
  assert.deepEqual(events, ["early page goes on: the page"]);
  assert.equal(run.events.at(-1), `load ${BACKEND}/`);
});

test("a refused sign-in ends the early page and loads the page that says so", { timeout: 10_000 }, async () => {
  const events = [];
  const run = connect({ exchangeOk: false, options: { splash: Promise.resolve(), early: earlyPage(events) } });
  run.mint.resolve("token");
  run.exchange.resolve();
  await run.done;
  assert.deepEqual(events, ["early page over: the sign-in failed"]);
  assert.equal(run.events.at(-1), `load ${BACKEND}/`);
});

test("a gateway that does not come up ends the early page before the dialog", { timeout: 10_000 }, async () => {
  const events = [];
  let destroyed = false;
  const run = connect({
    isDestroyed: () => destroyed,
    options: { splash: Promise.resolve(), early: earlyPage(events) },
    deps: {
      waitForBackend: async () => { destroyed = true; throw new Error("the gateway exited"); },
    },
  });
  await run.done;
  assert.deepEqual(events, ["early page over: the gateway did not come up"]);
});

test("a launch without a token ends the early page before anything else", { timeout: 10_000 }, async () => {
  const events = [];
  const run = connect({
    options: { splash: Promise.resolve(), early: earlyPage(events) },
    deps: {
      http: { get: (_url, answer) => { events.push("probe"); answer({ statusCode: 200, resume() {} }); return { on() {} }; } },
    },
  });
  run.mint.resolve("");
  run.remote.resolve("");
  await run.done;
  assert.deepEqual(events, ["early page over: no sign-in token", "probe"]);
  assert.equal(run.events.at(-1), `load ${BACKEND}/`);
});
