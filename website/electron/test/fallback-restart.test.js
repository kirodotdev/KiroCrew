"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const {
  FALLBACK_IDLE_BACKOFF_MS,
  FALLBACK_PAGE_MARKER,
  createFallbackPageRestart,
} = require("../runtime/gateway/fallback-restart");

const BACKEND = "http://localhost:5476";
const SPLASH = "file:///virtual/electron/loading.html";

function fakeWindow({ url = `${BACKEND}/`, heading = FALLBACK_PAGE_MARKER } = {}) {
  const listeners = {};
  const window = {
    destroyed: false,
    page: { url, heading },
    isDestroyed() { return this.destroyed; },
    webContents: {
      isDestroyed: () => false,
      getURL: () => window.page.url,
      executeJavaScript: async () => window.page.heading,
      on(event, fn) { (listeners[event] ||= []).push(fn); },
    },
    emit(event) { for (const fn of listeners[event] || []) fn(); },
    listenerCount(event) { return (listeners[event] || []).length; },
  };
  return window;
}

// `answers` is a list of idle-check replies, consumed in order; the last repeats.
function harness({
  window = fakeWindow(),
  main = undefined,
  ownership = "spawned",
  child = { exitCode: null },
  quitting = false,
  installing = false,
  secret = "s3cret",
  // A current gateway's answer: its commit answer counts cron runs, here none.
  answers = [{ status: 200, body: { idle: true, turns: 0, background: 0, cron_claims: 0 } }],
  restartResult = "restarting",
  canRestart = true,
  onAsk = () => {},
} = {}) {
  const asks = [];
  const restarts = [];
  const sleeps = [];
  const logs = [];
  const state = { quitting, child, ownership };
  let index = 0;
  const owner = createFallbackPageRestart({
    backendUrl: BACKEND,
    mainWindow: () => (main === undefined ? window : main),
    getGatewayOwnership: () => state.ownership,
    getGatewayProcess: () => state.child,
    quitting: () => state.quitting,
    isInstallingUpdate: () => installing,
    canRestartGateway: () => canRestart,
    restartGateway: (target, options) => {
      restarts.push({ target, options });
      // The restart paints its splash over the fallback page.
      if (restartResult === "restarting") target.page.url = SPLASH;
      return restartResult;
    },
    getSecret: () => secret,
    fetchFn: async (url, init) => {
      const body = JSON.parse(init.body);
      asks.push({ url, body, secret: init.headers["X-Internal-Secret"] });
      onAsk(body, window);
      if (body.release) return { status: 200, json: async () => ({ released: true }) };
      const answer = answers[Math.min(index, answers.length - 1)];
      index += 1;
      if (answer instanceof Error) throw answer;
      return { status: answer.status, json: async () => answer.body };
    },
    sleep: async (ms) => {
      sleeps.push(ms);
      if (sleeps.length >= 6) state.quitting = true; // end an endless wait
    },
    log: (message) => logs.push(message),
  });
  return { owner, window, state, asks, restarts, sleeps, logs };
}

const bodies = (asks) => asks.map((ask) => JSON.stringify(ask.body));

test("the marker is the backend's own fallback-page marker", () => {
  const urls = fs.readFileSync(
    path.join(__dirname, "..", "..", "..", "src", "kiro_crew", "dashboard", "urls.py"),
    "utf8",
  );
  assert.ok(urls.includes(`DASHBOARD_HTML_NOT_FOUND_MARKER = "${FALLBACK_PAGE_MARKER}"`));
});

// The restart asks `beforeStop` once its splash is up; true lets the stop run.
const stopGoesAhead = (h, index = 0) => h.restarts[index].options.beforeStop();

test("all three hold: reads, starts the restart, commits right before the stop", async () => {
  const h = harness();
  await h.owner.check(h.window);
  assert.deepEqual(bodies(h.asks), ["{}"], "no hold is taken before the splash is up");
  assert.equal(h.asks[0].url, `${BACKEND}/api/restart/when-idle`);
  assert.equal(h.asks[0].secret, "s3cret");
  assert.equal(h.restarts.length, 1);
  assert.equal(h.restarts[0].target, h.window);
  assert.equal(await stopGoesAhead(h), true);
  assert.deepEqual(bodies(h.asks), ["{}", '{"commit":true}']);
  assert.ok(h.asks.every((ask) => !("force" in ask.body)), "never forced");
  assert.equal(h.restarts[0].options.quiet, true, "never raises or focuses the window");
});

test("condition 1 false: a page that replaced the splash withdraws the stop before any hold", async () => {
  const h = harness();
  await h.owner.check(h.window);
  h.window.page.url = `${BACKEND}/settings`;
  h.window.page.heading = "Settings";
  assert.equal(await stopGoesAhead(h), false);
  assert.deepEqual(bodies(h.asks), ["{}"]);
});

test("condition 1 false: no fallback page in the main window, nothing is asked or restarted", async () => {
  for (const [label, options] of [
    ["the real dashboard", { window: fakeWindow({ heading: "" }) }],
    ["a dashboard page with another heading", { window: fakeWindow({ heading: "Settings" }) }],
    ["the splash", { window: fakeWindow({ url: "file:///virtual/electron/loading.html" }) }],
    ["another origin", { window: fakeWindow({ url: "http://localhost:5999/" }) }],
    ["a connection window", { main: fakeWindow() }],
  ]) {
    const h = harness(options);
    await h.owner.check(h.window);
    assert.deepEqual(h.asks, [], label);
    assert.deepEqual(h.restarts, [], label);
  }
  const destroyed = harness();
  destroyed.window.destroyed = true;
  await destroyed.owner.check(destroyed.window);
  assert.deepEqual(destroyed.restarts, [], "a closed window");
});

test("condition 1 false: a page that never answers the read is not the fallback page", async () => {
  const window = fakeWindow();
  window.webContents.executeJavaScript = () => Promise.reject(new Error("navigated away"));
  const h = harness({ window });
  await h.owner.check(window);
  assert.deepEqual(h.asks, []);
  assert.deepEqual(h.restarts, []);
});

test("condition 2 false: a gateway this app did not spawn is never asked, so never paused", async () => {
  for (const [label, options] of [
    ["adopted local gateway", { ownership: "reused-local" }],
    ["service gateway", { ownership: "reused-service" }],
    ["remote crew, tunnel or unknown holder", { ownership: "none" }],
    ["spawned child already exited", { child: { exitCode: 1 } }],
    ["no child", { child: null }],
    ["quitting", { quitting: true }],
    ["update install running", { installing: true }],
  ]) {
    const h = harness(options);
    await h.owner.check(h.window);
    assert.deepEqual(h.asks, [], label);
    assert.deepEqual(h.restarts, [], label);
  }
});

test("condition 3 false: a busy gateway is not restarted; it is asked again later", async () => {
  const busy = { status: 200, body: { idle: false, turns: 1, background: 0 } };
  const h = harness({ answers: [busy] });
  await h.owner.check(h.window);
  assert.deepEqual(h.restarts, [], "a running turn is never cut");
  assert.ok(h.asks.length >= 2, "asked again");
  assert.ok(!bodies(h.asks).includes('{"commit":true}'), "a busy read takes no hold");
  assert.deepEqual(h.sleeps.slice(0, 4), [...FALLBACK_IDLE_BACKOFF_MS]);
  assert.equal(h.sleeps[4], FALLBACK_IDLE_BACKOFF_MS.at(-1), "the last delay repeats");
});

test("condition 3 false: idle on the read, busy on the commit: the stop is withdrawn", async () => {
  const h = harness({
    answers: [
      { status: 200, body: { idle: true } },
      { status: 200, body: { idle: false, turns: 1, background: 0 } },
    ],
  });
  await h.owner.check(h.window);
  assert.equal(await stopGoesAhead(h), false, "a turn that started meanwhile is never cut");
  assert.deepEqual(bodies(h.asks), ["{}", '{"commit":true}', '{"release":true}']);
});

test("condition 3 false: a commit that took the hold but names held-off work releases it", async () => {
  const h = harness({
    answers: [
      { status: 200, body: { idle: true } },
      { status: 200, body: { idle: true, held_off: "cutover_in_progress" } },
    ],
  });
  await h.owner.check(h.window);
  assert.equal(await stopGoesAhead(h), false);
  assert.deepEqual(bodies(h.asks), ["{}", '{"commit":true}', '{"release":true}']);
});

test("condition 3 false: an idle commit over a claimed cron run withdraws the stop and is released", async () => {
  // A run waiting out its jitter is counted only in `cron_claims`; the stop would cancel it.
  const h = harness({
    answers: [
      { status: 200, body: { idle: true, turns: 0, background: 0 } },
      { status: 200, body: { idle: true, turns: 0, background: 0, cron_claims: 2 } },
    ],
  });
  await h.owner.check(h.window);
  assert.equal(await stopGoesAhead(h), false);
  assert.deepEqual(bodies(h.asks), ["{}", '{"commit":true}', '{"release":true}']);
  assert.ok(h.logs.some((line) => line.includes("2 cron run(s)")), h.logs.join("\n"));
});

test("condition 3 false: an idle commit with no cron count proves nothing and withdraws the stop", async () => {
  // An older gateway's commit answer leaves `cron_claims` out; this stop asks nobody.
  const h = harness({ answers: [{ status: 200, body: { idle: true, turns: 0, background: 0 } }] });
  await h.owner.check(h.window);
  assert.equal(await stopGoesAhead(h), false);
  assert.deepEqual(bodies(h.asks), ["{}", '{"commit":true}', '{"release":true}']);
  assert.ok(h.logs.some((line) => line.includes("does not count cron runs")), h.logs.join("\n"));
});

test("condition 3 false: a commit that timed out or failed withdraws the stop and is released", async () => {
  for (const failure of [new Error("The operation was aborted due to timeout"), { status: 503, body: {} }]) {
    const h = harness({ answers: [{ status: 200, body: { idle: true } }, failure] });
    await h.owner.check(h.window);
    assert.equal(await stopGoesAhead(h), false);
    assert.equal(bodies(h.asks).at(-1), '{"release":true}', "a late grant is not left paused");
  }
});

test("condition 1 false: a navigation over the splash while the commit is pending withdraws and releases", async () => {
  const h = harness({
    onAsk: (body, window) => { if (body.commit) window.page.url = `${BACKEND}/chat`; },
  });
  await h.owner.check(h.window);
  assert.equal(await stopGoesAhead(h), false);
  assert.deepEqual(bodies(h.asks), ["{}", '{"commit":true}', '{"release":true}']);
});

test("condition 2 false: a gateway child replaced while the commit is pending withdraws and releases", async () => {
  let state;
  const h = harness({ onAsk: (body) => { if (body.commit) state.child = { exitCode: null }; } });
  state = h.state;
  await h.owner.check(h.window);
  assert.equal(await stopGoesAhead(h), false);
  assert.equal(bodies(h.asks).at(-1), '{"release":true}');
});

test("condition 1 false: a page left between the idle read and the restart is not restarted", async () => {
  const h = harness({
    onAsk: (body, window) => { if (!body.commit && !body.release) window.page.heading = "Settings"; },
  });
  await h.owner.check(h.window);
  assert.deepEqual(h.restarts, []);
  assert.deepEqual(bodies(h.asks), ["{}"], "no hold taken");
});

test("a withdrawn restart waits before the next try", async () => {
  const h = harness({
    answers: [
      { status: 200, body: { idle: true } },
      { status: 200, body: { idle: false, turns: 1, background: 0 } },
      { status: 200, body: { idle: true } },
    ],
  });
  await h.owner.check(h.window);
  assert.equal(await stopGoesAhead(h), false);
  // The restart reconnected the window, which shows the fallback page again.
  h.window.page.url = `${BACKEND}/`;
  await h.owner.check(h.window);
  assert.deepEqual(h.sleeps, [FALLBACK_IDLE_BACKOFF_MS[0]]);
  assert.equal(h.restarts.length, 2);
});

test("condition 3 false: held-off work, a refused or failed check, or no secret: no restart", async () => {
  for (const [label, options] of [
    ["a cutover in progress", { answers: [{ status: 200, body: { idle: true, held_off: "cutover_in_progress" } }] }],
    ["403", { answers: [{ status: 403, body: { code: "restart_gate_not_local" } }] }],
    ["404 (no idle check)", { answers: [{ status: 404, body: {} }] }],
    ["503", { answers: [{ status: 503, body: {} }] }],
    ["network error", { answers: [new Error("ECONNRESET")] }],
    ["no secret", { secret: "" }],
  ]) {
    const h = harness(options);
    await h.owner.check(h.window);
    assert.deepEqual(h.restarts, [], label);
  }
});

test("the wait stops once the window leaves the fallback page", async () => {
  const h = harness({ answers: [{ status: 200, body: { idle: false, turns: 1, background: 0 } }] });
  const sleep = h.sleeps;
  const checking = h.owner.check(h.window);
  h.window.page.heading = "";
  await checking;
  assert.deepEqual(h.restarts, []);
  assert.ok(sleep.length <= 1);
});

test("a restart that cannot start takes no hold", async () => {
  for (const options of [{ canRestart: false }, { restartResult: "unavailable" }]) {
    const h = harness(options);
    await h.owner.check(h.window);
    assert.deepEqual(bodies(h.asks), ["{}"]);
  }
});

test("one automatic restart per incident; the real dashboard ends the incident", async () => {
  const h = harness();
  await h.owner.check(h.window);
  assert.equal(h.restarts.length, 1);
  assert.equal(await stopGoesAhead(h), true);
  // The gateway came back and still serves the fallback page.
  h.window.page.url = `${BACKEND}/`;
  await h.owner.check(h.window);
  assert.equal(h.restarts.length, 1, "no restart loop");
  // The real dashboard loads, then a later update prunes it again.
  h.window.page.heading = "";
  await h.owner.check(h.window);
  h.window.page.heading = FALLBACK_PAGE_MARKER;
  await h.owner.check(h.window);
  assert.equal(h.restarts.length, 2);
  assert.equal(await stopGoesAhead(h, 1), true);
});

test("watch checks now and after each later load, with one listener per window", async () => {
  const h = harness({ window: fakeWindow({ heading: "" }) });
  h.owner.watch(h.window);
  h.owner.watch(h.window);
  assert.equal(h.window.listenerCount("did-finish-load"), 1);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(h.restarts, []);
  h.window.page.heading = FALLBACK_PAGE_MARKER;
  h.window.emit("did-finish-load");
  for (let i = 0; i < 10; i += 1) await new Promise((resolve) => setImmediate(resolve));
  assert.equal(h.restarts.length, 1);
});
