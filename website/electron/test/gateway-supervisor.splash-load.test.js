"use strict";

// The splash shows a status or ready message only once it has loaded. One sent
// while loading.html is still loading reaches the page being replaced, and the
// splash then shows its default "Starting gateway…" after "Connected ✓". A
// connect to a gateway that already answers sends both at once, so it waits for
// the splash load to end first.

const { EventEmitter } = require("node:events");
const { test } = require("node:test");
const assert = require("node:assert");

const { flush, harness } = require("./gateway-supervisor-test-helpers");

// A connection-window URL: the connect then starts no liveness monitor, whose
// real interval this harness does not inject.
const TARGET = "http://localhost:5999";

// A gateway that is already up: every request, the health probe and the
// dashboard probe alike, answers 200 at once.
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
      response.emit("end");
    });
    return request;
  },
};

// Each loadFile stays pending until the test settles it, as a real load does
// until the page has loaded or the navigation was replaced.
function splashWindow() {
  const window = {
    loads: [],
    sent: [],
    isDestroyed: () => false,
    show() {},
    webContents: {
      isDestroyed: () => false,
      loadFile(file) {
        let settle;
        const promise = new Promise((resolve, reject) => { settle = { resolve, reject }; });
        window.loads.push({ file: String(file), ...settle });
        return promise;
      },
      loadURL(url) { window.sent.push(["loadURL", url]); },
      send(channel, message) { window.sent.push([channel, message]); },
    },
  };
  return window;
}

for (const [outcome, settle] of [
  ["loaded", (load) => load.resolve()],
  ["replaced by a later navigation", (load) => load.reject(new Error("ERR_ABORTED (-3)"))],
]) {
  // Bounded: a connect that never settles fails here instead of hanging the suite.
  test(`the connect waits for the splash load to end (${outcome}) before messaging it`, { timeout: 10_000 }, async () => {
    const window = splashWindow();
    const built = harness({ mainWindow: window, httpMod: answeringHttp });

    const connecting = built.supervisor.connect(window, TARGET);
    for (let i = 0; i < 5; i += 1) await flush();
    assert.strictEqual(window.loads.length, 1);
    assert.match(window.loads[0].file, /loading\.html$/);
    assert.deepStrictEqual(window.sent, [], "nothing goes to the page the splash replaces");

    settle(window.loads[0]);
    await connecting;
    const statuses = window.sent.filter(([channel]) => channel === "status").map(([, message]) => message);
    assert.strictEqual(statuses.at(-1), "Connected ✓");
    assert.deepStrictEqual(window.sent.at(-1), ["loadURL", `${TARGET}/`]);
  });
}

// The primary boot clears the upgrade cache in this hook, so it runs once the
// gateway answers and before the dashboard navigation, and a failure in it still
// lets the dashboard load.
for (const [outcome, hook] of [
  ["resolves", async () => {}],
  ["throws", async () => { throw new Error("clear failed"); }],
]) {
  test(`a beforeNavigate hook that ${outcome} runs between the health wait and the navigation`, { timeout: 10_000 }, async () => {
    const window = splashWindow();
    const requests = [];
    const recordingHttp = { get: (url, ...rest) => { requests.push(String(url)); return answeringHttp.get(url, ...rest); } };
    const built = harness({ mainWindow: window, httpMod: recordingHttp });
    let seenAtHook = null;
    const beforeNavigate = async () => {
      seenAtHook = { requests: [...requests], sent: [...window.sent] };
      return hook();
    };

    const connecting = built.supervisor.connect(window, TARGET, { beforeNavigate });
    for (let i = 0; i < 5; i += 1) await flush();
    window.loads[0].resolve();
    await connecting;

    assert.ok(seenAtHook, "the hook ran");
    assert.ok(seenAtHook.requests.some((url) => url.endsWith("/api/live")), "after the gateway answered");
    assert.ok(!seenAtHook.sent.some(([channel]) => channel === "loadURL"), "before the dashboard navigation");
    assert.deepStrictEqual(window.sent.at(-1), ["loadURL", `${TARGET}/`]);
    assert.strictEqual(built.logs.includes("before navigate: clear failed"), outcome === "throws");
  });
}

// The supervisor's beforeDashboardLoad (main.js's upgrade cache clear) runs for
// every load of its own gateway, a reconnect included, so a gateway that updated
// while the window stayed open has the old build's cache dropped too. Another
// gateway's window never runs it, and a connect that names its own hook runs
// that one instead.
test("beforeDashboardLoad runs before each load of the supervisor's own gateway only", { timeout: 10_000 }, async () => {
  const window = splashWindow();
  const ran = [];
  const built = harness({
    port: 5999,
    backendUrl: TARGET,
    httpMod: answeringHttp,
    beforeDashboardLoad: async () => { ran.push(["hook", window.sent.some(([channel]) => channel === "loadURL")]); },
  });
  const connectOnce = async (url, options) => {
    window.sent.length = 0;
    const connecting = built.supervisor.connect(window, url, options);
    for (let i = 0; i < 5; i += 1) await flush();
    window.loads.at(-1).resolve();
    await connecting;
  };

  await connectOnce(TARGET);
  await connectOnce(TARGET, { reconnect: true });
  assert.deepStrictEqual(ran, [["hook", false], ["hook", false]], "before the navigation, on each load");
  assert.deepStrictEqual(window.sent.at(-1), ["loadURL", `${TARGET}/`]);

  await connectOnce("http://localhost:6001");
  assert.strictEqual(ran.length, 2, "another gateway's window does not run it");

  let own = 0;
  await connectOnce(TARGET, { beforeNavigate: async () => { own += 1; } });
  assert.strictEqual(own, 1);
  assert.strictEqual(ran.length, 2, "a connect's own hook replaces it");
});
