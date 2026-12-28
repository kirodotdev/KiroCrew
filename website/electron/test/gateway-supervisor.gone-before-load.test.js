"use strict";

// A gateway can answer /api/live and be gone before the dashboard loads: a
// child that exits while still starting. The failed load leaves Chromium's
// blank error page, so the connect must wait again, which ends on the failure
// dialog for a child that exited.

const { EventEmitter } = require("node:events");
const { test } = require("node:test");
const assert = require("node:assert");

const { showLoadingThenConnect } = require("../runtime/gateway/connect-flow");
const { loadDashboardWithToken } = require("../token-retry");
const { fakeDialogWindows, flush, harness } = require("./gateway-supervisor-test-helpers");

const BACKEND = "http://localhost:5476";

// `answer(url)` gives the status, or null for a refused connection.
function scriptedHttp(answer) {
  return {
    get(url, options, callback) {
      const onResponse = typeof options === "function" ? options : callback;
      const request = Object.assign(new EventEmitter(), { destroy() {} });
      queueMicrotask(() => {
        const status = answer(String(url));
        if (status === null) return request.emit("error", new Error("connection refused"));
        const response = Object.assign(new EventEmitter(), { statusCode: status, resume() {} });
        onResponse(response);
        response.emit("end");
      });
      return request;
    },
  };
}

const loadError = (code) => Object.assign(new Error(code), { code });

// `onLoad(contents)` is what loadURL returns: Electron's promise for the page.
function fakeWindow(onLoad = async () => {}) {
  const window = {
    loads: [],
    splashes: 0,
    isDestroyed: () => false,
    isMinimized: () => false,
    show() {},
    focus() {},
    webContents: Object.assign(new EventEmitter(), {
      isDestroyed: () => false,
      loadFile: async () => { window.splashes += 1; },
      loadURL(url) { window.loads.push(url); return onLoad(window.webContents); },
      send() {},
      session: { fetch: async () => ({ arrayBuffer: async () => {} }) },
    }),
  };
  return window;
}

for (const [when, exitsAtProbe, loads] of [
  ["before the last probe", true, []],
  ["after the last probe answered", false, [`${BACKEND}/`]],
]) {
  test(`a spawned gateway that exits ${when} gets the failure dialog, not a blank page`, { timeout: 10_000 }, async () => {
    let child = null;
    const exit = () => { child.exitCode = 1; child.emit("exit", 1, null); };
    const window = fakeWindow(async () => { exit(); throw loadError("ERR_CONNECTION_REFUSED"); });
    const { windows, FakeBrowserWindow } = fakeDialogWindows();
    let quits = 0;
    const built = harness({
      mainWindow: window,
      BrowserWindow: FakeBrowserWindow,
      requestQuit: () => { quits += 1; },
      httpMod: scriptedHttp((url) => {
        if (!child) return null;
        if (url.endsWith("/api/live") || !exitsAtProbe) return 200;
        exit();
        return null;
      }),
    });
    assert.strictEqual(await built.supervisor.start(), true);
    child = built.spawnCalls[0].child;

    const connecting = built.supervisor.connect(window);
    for (let i = 0; i < 80 && windows.length < 1; i += 1) await flush();
    assert.strictEqual(windows.length, 1, "the failure dialog opens");
    assert.deepStrictEqual(window.loads, loads);
    assert.strictEqual(window.splashes, 2, "the splash replaces the failed page");
    const shown = decodeURIComponent(windows[0].loaded[0]);
    assert.match(shown, /gateway failed to start/);
    assert.match(shown, /exited on launch \(code 1\)/);
    assert.match(shown, /Show launch log/);

    windows[0].click("quit");
    await connecting;
    assert.strictEqual(quits, 1);
  });
}

/** The connect with a token minted, each page load answered by `onLoad`. */
async function signedInConnect(onLoad, { target = BACKEND, main = true, onWait = () => {} } = {}) {
  const window = fakeWindow(onLoad);
  const seen = { waits: 0, monitors: 0, dialogs: [] };
  await showLoadingThenConnect({
    BACKEND_URL: BACKEND,
    TOKEN_MINT_MAX_RETRIES: 3,
    glog() {},
    paintLoadingScreen: (target) => target.webContents.loadFile(),
    revealWindowForConnect() {},
    revealForUserDecision() {},
    // The later wait, with the page up, is for the end of the start.
    waitForBackend: async (_window, url) => { if (url) { seen.waits += 1; onWait(seen.waits); } },
    mintLocalTokenAtBoot: async () => "token",
    fadeLoadingScreen: async () => {},
    loadDashboardWithToken,
    dashboardEntryUrl: (url) => `${url}/`,
    mainWindow: () => (main ? window : null),
    startLivenessMonitor: () => { seen.monitors += 1; },
    gatewayLogPath: () => "",
    readLogTail: () => "",
    shouldReclassifyAsInstalling: () => false,
    isPortInUse: () => false,
    currentAttemptLog: () => "",
    classifyStartFailure: () => "unreachable",
    isLiveSpawnedTimeout: () => false,
    canOfferLocalStart: () => false,
    remoteCrewAction: () => null,
    showGatewayErrorDialog: async (_window, options) => { seen.dialogs.push(options.title); return "quit"; },
    RETRY_ACTIONS: new Set(),
    quitApp() {},
  }, window, target);
  return { loads: window.loads.length, ...seen };
}

const refused = async () => { throw loadError("ERR_CONNECTION_REFUSED"); };

test("a signed-in load that fails waits for the gateway, then loads again", { timeout: 10_000 }, async () => {
  let loads = 0;
  const seen = await signedInConnect(() => { loads += 1; return loads === 1 ? refused() : Promise.resolve(); });
  assert.deepStrictEqual(seen, { loads: 2, waits: 2, monitors: 1, dialogs: [] });
});

test("a load another navigation replaced is not a failure", { timeout: 10_000 }, async () => {
  const seen = await signedInConnect(async () => { throw loadError("ERR_ABORTED"); });
  assert.deepStrictEqual(seen, { loads: 1, waits: 1, monitors: 1, dialogs: [] });
});

test("the handoff follows the page's commit, not the end of its load", { timeout: 5_000 }, async () => {
  const seen = await signedInConnect((contents) => {
    setImmediate(() => contents.emit("did-navigate"));
    return new Promise(() => {});
  });
  assert.deepStrictEqual(seen, { loads: 1, waits: 1, monitors: 1, dialogs: [] });
});

test("a page that neither commits nor fails still gets the liveness monitor", { timeout: 10_000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const seen = await signedInConnect(() => {
    setImmediate(() => t.mock.timers.tick(10_000));
    return new Promise(() => {});
  });
  assert.deepStrictEqual(seen, { loads: 1, waits: 1, monitors: 1, dialogs: [] });
});

test("a gateway that keeps dropping the dashboard ends on the dialog, not in a loop", { timeout: 10_000 }, async () => {
  const seen = await signedInConnect(refused);
  assert.deepStrictEqual(seen, { loads: 4, waits: 5, monitors: 0, dialogs: ["Kiro Crew — can't reach the gateway"] });
});

test("a child that exits on the last attempt is reported as that, not as unreachable", { timeout: 10_000 }, async () => {
  const seen = await signedInConnect(refused, {
    onWait: (waits) => { if (waits === 5) throw Object.assign(new Error("exited on launch (code 1)"), { kind: "failed" }); },
  });
  assert.deepStrictEqual(seen, { loads: 4, waits: 5, monitors: 0, dialogs: ["Kiro Crew — gateway failed to start"] });
});

test("a connection window, which has no monitor, still handles a load that fails late", { timeout: 10_000 }, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let loads = 0;
  const seen = await signedInConnect(() => {
    loads += 1;
    if (loads > 1) return Promise.resolve();
    return new Promise((_resolve, reject) => {
      setImmediate(() => {
        t.mock.timers.tick(60_000);
        setImmediate(() => reject(loadError("ERR_CONNECTION_RESET")));
      });
    });
  }, { target: "http://localhost:5999", main: false });
  assert.deepStrictEqual(seen, { loads: 2, waits: 2, monitors: 0, dialogs: [] });
});
