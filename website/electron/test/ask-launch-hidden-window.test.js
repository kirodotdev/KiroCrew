"use strict";

// A launch for the Ask app's `kirocrew://ask` keeps the dashboard window
// hidden until the person opens it (main.js reads `askLaunch()` once and
// passes it to both calls below). Driven through the real owners:
// window-lifecycle.js `createMainWindow({ show: false })`, and the gateway
// connect (runtime/gateway/connect-flow.js) with gateway-recovery.js's own
// reveal rule, which a cold launch otherwise answers with `win.show()`.

const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const { describe, it } = require("node:test");
const assert = require("node:assert/strict");

const { createWindowLifecycle } = require("../window-lifecycle");
const { showLoadingThenConnect } = require("../runtime/gateway/connect-flow");
const { revealWindowForConnect } = require("../gateway-recovery");
const { validOptions } = require("./window-lifecycle-test-helpers");
const { STORE_KEY: RELAUNCH_KEY } = require("../runtime/window/relaunch-windows");

const BACKEND = "http://localhost:5476";
// The person's saved frame: maximized on the last run.
const SAVED = { x: 10, y: 20, width: 900, height: 700, maximized: true, fullScreen: false, alwaysOnTop: false };

function dashboardContents() {
  const wc = new EventEmitter();
  const session = Object.assign(new EventEmitter(), {
    webRequest: { onBeforeSendHeaders() {}, onBeforeRequest() {}, onCompleted() {}, onErrorOccurred() {} },
  });
  return Object.assign(wc, {
    ipc: { on() {} },
    debugger: { isAttached: () => false, attach() {}, detach() {}, sendCommand: async () => {} },
    isDestroyed: () => false,
    mainFrame: { url: `${BACKEND}/` },
    getURL() { return this.mainFrame.url; },
    session,
    setWindowOpenHandler() {},
    insertCSS: async () => {},
    executeJavaScript: async () => "",
    send() {},
    getZoomFactor: () => 1,
    focus() {},
    close() {},
  });
}

/** A main window as createWindow builds it, recording what changes its frame. */
function windowHarness({ saved = SAVED, quitting = false, remembered, onMainWindowCreated } = {}) {
  const made = [];
  class BaseWindow extends EventEmitter {
    constructor(opts) {
      super();
      this.opts = opts;
      this.calls = [];
      this.maximized = false;
      this.fullScreen = false;
      this.contentView = { addChildView() {}, removeChildView() {} };
      made.push(this);
    }
    static getAllWindows() { return made; }
    static getFocusedWindow() { return null; }
    isDestroyed() { return false; }
    isFullScreen() { return this.fullScreen; }
    isMaximized() { return this.maximized; }
    isAlwaysOnTop() { return false; }
    maximize() { this.calls.push("maximize"); this.maximized = true; }
    setFullScreen(on) { this.calls.push(`setFullScreen:${on}`); this.fullScreen = on; }
    getNormalBounds() { return { x: 10, y: 20, width: 900, height: 700 }; }
    getBounds() { return this.getNormalBounds(); }
    getContentBounds() { return { x: 0, y: 0, width: 900, height: 700 }; }
    setTitle() {}
    setBackgroundColor() {}
    setWindowButtonPosition() {}
    setTitleBarOverlay() {}
  }
  class WebContentsView {
    constructor() { this.webContents = dashboardContents(); }
    setBackgroundColor() {}
    setBounds() {}
    setVisible() {}
  }
  const data = { windowState: { ...saved } };
  // The connection windows a relaunch left (runtime/window/relaunch-windows.js).
  if (remembered) data[RELAUNCH_KEY] = remembered;
  const writes = [];
  const lifecycle = createWindowLifecycle(validOptions({
    electron: {
      BaseWindow,
      WebContentsView,
      Menu: { buildFromTemplate: () => ({ popup() {} }), getApplicationMenu: () => null },
      shell: { openExternal: async () => {} },
      dialog: { showMessageBox: async () => ({ response: 1 }) },
      nativeTheme: { shouldUseDarkColors: false, themeSource: "system", on() {} },
      screen: { getAllDisplays: () => [{ workArea: { x: 0, y: 0, width: 1920, height: 1080 } }], on() {} },
      app: { name: "Kiro Crew", getVersion: () => "0.8.0", getPath: () => "/virtual/logs", getAppMetrics: () => [], on() {} },
    },
    store: {
      get: (key) => data[key],
      set: (key, value) => { writes.push(key); data[key] = value; },
      delete: (key) => { delete data[key]; },
    },
    isQuitting: () => quitting,
    platform: "darwin",
    env: {},
    ...(onMainWindowCreated ? { onMainWindowCreated } : {}),
  }));
  return { lifecycle, data, writes, made, saved: (key) => writes.filter((name) => name === key).length };
}

// main.js arms its Windows session-end stop on each main window through this hook.
describe("the main window's created hook", () => {
  it("is told about every main window as it is built, a rebuilt one too", () => {
    const told = [];
    const h = windowHarness({ onMainWindowCreated: (win) => told.push(win) });
    const first = h.lifecycle.createMainWindow({ show: false });
    const second = h.lifecycle.createMainWindow();
    assert.deepEqual(told, [first, second]);
  });

  it("a hook that throws does not stop the window being built", () => {
    const h = windowHarness({ onMainWindowCreated: () => { throw new Error("hook broke"); } });
    const win = h.lifecycle.createMainWindow();
    assert.equal(h.made[0], win);
  });
});

describe("the main window of a launch for the Ask app", () => {
  it("is built hidden, its saved maximized frame waiting for the first show", () => {
    const h = windowHarness();
    const win = h.lifecycle.createMainWindow({ show: false });
    assert.equal(win.opts.show, false);
    assert.equal(win.opts.fullscreen, undefined, "a fullscreen constructor option would show it");
    assert.deepEqual(win.calls, [], "nothing maximizes it before it shows");
    win.emit("show");
    assert.deepEqual(win.calls, ["maximize"]);
  });

  it("saves nothing over the person's frame until it has shown, quit included", () => {
    const h = windowHarness({ quitting: true });
    const win = h.lifecycle.createMainWindow({ show: false });
    h.lifecycle.persistMainWindowState();
    // A quit closes the window, which saves its frame for the next launch.
    win.emit("close", { preventDefault() {} });
    assert.equal(h.saved("windowState"), 0);
    assert.deepEqual(h.data.windowState, SAVED, "the saved maximized frame is kept");

    win.emit("show");
    h.lifecycle.persistMainWindowState();
    assert.equal(h.saved("windowState"), 1, "once shown, its frame is the person's again");
    assert.equal(h.data.windowState.maximized, true);
  });

  it("is built shown when the person asked to see it before it existed", () => {
    // A Dock click or a relaunch while the boot still waits (an update apply,
    // the move-to-Applications dialog) reaches no window; the one built after
    // it is the window they asked for.
    const h = windowHarness({ quitting: true });
    h.lifecycle.noteShowRequest();
    const win = h.lifecycle.createMainWindow({ show: false });
    assert.equal("show" in win.opts, false, "built shown");
    assert.deepEqual(win.calls, ["maximize"], "its saved frame is taken at once");
    win.emit("close", { preventDefault() {} });
    assert.equal(h.saved("windowState"), 1, "and its frame is the person's");
    const next = h.lifecycle.createMainWindow({ show: false });
    assert.equal(next.opts.show, false, "the request is used by that one build");
  });

  it("a show request once the window exists changes nothing in it", () => {
    // The caller shows an existing window itself; a hidden one stays hidden
    // until a handler that shows it runs, and no later build keeps the request.
    const h = windowHarness();
    const win = h.lifecycle.createMainWindow({ show: false });
    h.lifecycle.noteShowRequest();
    assert.deepEqual(win.calls, []);
    h.lifecycle.persistMainWindowState();
    assert.equal(h.saved("windowState"), 0, "still never shown");
    assert.equal(h.lifecycle.createMainWindow({ show: false }).opts.show, false);
  });

  it("brings back the connection windows a relaunch left only once it first shows", () => {
    // A relaunch with connection windows open whose new launch is for the Ask
    // app: they wait for the main window, so none opens behind the person.
    const h = windowHarness({ remembered: [7778, 7779] });
    const win = h.lifecycle.createMainWindow({ show: false });
    h.lifecycle.connectionWindows.restore();
    assert.deepEqual(h.made, [win], "no connection window before the main one shows");
    win.emit("show");
    assert.equal(h.made.length, 3, "both come back at its first show");
    win.emit("hide");
    win.emit("show");
    assert.equal(h.made.length, 3, "and only once");
  });

  it("a shown launch brings back the connection windows at once", () => {
    const h = windowHarness({ remembered: [7778, 7779] });
    const win = h.lifecycle.createMainWindow();
    h.lifecycle.connectionWindows.restore();
    assert.equal(h.made.length, 3);
    assert.equal(h.made[0], win);
  });

  it("a shown launch takes its frame at once and saves it as before", () => {
    const h = windowHarness({ quitting: true });
    const win = h.lifecycle.createMainWindow();
    assert.equal("show" in win.opts, false);
    assert.deepEqual(win.calls, ["maximize"]);
    win.emit("close", { preventDefault() {} });
    assert.equal(h.saved("windowState"), 1);
    assert.equal(h.data.windowState.maximized, true);
  });
});

/** The connect's collaborators: the gateway answers and a token is minted. */
function connectDeps(overrides = {}) {
  const seen = [];
  const deps = {
    BACKEND_URL: BACKEND,
    glog: () => {},
    paintLoadingScreen: async () => { seen.push("splash"); },
    revealWindowForConnect,
    revealForUserDecision: () => { seen.push("reveal-for-decision"); },
    leaveImmersiveModes: () => {},
    waitForBackend: async () => {},
    mintLocalToken: async () => "token",
    fetchRemoteToken: async () => ({ token: "" }),
    fadeLoadingScreen: async () => {},
    loadDashboardWithToken: async () => { seen.push("dashboard"); },
    dashboardEntryUrl: (url) => `${url}/`,
    mainWindow: () => null,
    startLivenessMonitor: () => {},
    ...overrides,
  };
  return { deps, seen };
}

function connectWindow() {
  const calls = [];
  return {
    calls,
    webContents: { isDestroyed: () => false },
    isDestroyed: () => false,
    show: () => calls.push("show"),
    showInactive: () => calls.push("showInactive"),
    focus: () => calls.push("focus"),
  };
}

describe("the gateway connect of a launch for the Ask app", () => {
  it("loads the dashboard into the hidden window without showing it", async () => {
    const { deps, seen } = connectDeps();
    const win = connectWindow();
    await showLoadingThenConnect(deps, win, BACKEND, { hidden: true });
    assert.deepEqual(seen, ["splash", "dashboard"]);
    assert.deepEqual(win.calls, [], "the person opens it themselves");
  });

  it("a cold launch with no Ask link still shows the window", async () => {
    const { deps, seen } = connectDeps();
    const win = connectWindow();
    await showLoadingThenConnect(deps, win, BACKEND, {});
    assert.deepEqual(seen, ["splash", "dashboard"]);
    assert.deepEqual(win.calls, ["show"]);
  });

  it("a state that needs the person still reveals the hidden window", async () => {
    const win = connectWindow();
    const { deps, seen } = connectDeps({
      waitForBackend: async () => { throw Object.assign(new Error("no gateway"), { kind: "failed" }); },
      gatewayLogPath: () => "/virtual/logs/gateway-launch.log",
      readLogTail: () => "",
      fs: {},
      shouldReclassifyAsInstalling: () => false,
      isPortInUse: () => false,
      currentAttemptLog: (tail) => tail,
      classifyStartFailure: () => "failed",
      PORT: 5476,
      canOfferLocalStart: () => false,
      remoteCrewAction: () => null,
      // The person quits from the failure dialog.
      showGatewayErrorDialog: async () => "quit",
      RETRY_ACTIONS: new Set(["retry"]),
      quitApp: () => { seen.push("quit"); },
      mainWindow: () => win,
    });
    await showLoadingThenConnect(deps, win, BACKEND, { hidden: true });
    assert.deepEqual(seen, ["splash", "reveal-for-decision", "quit"]);
    assert.deepEqual(win.calls, []);
  });
});

describe("main.js on a launch for the Ask app", () => {
  const MAIN = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8").replace(/\r\n/g, "\n");

  it("tells the window owner about a Dock click or a relaunch that comes before the window", () => {
    // Registered with the single-instance lock, before whenReady: the boot
    // awaits an update apply and a dialog before it builds the window.
    const ready = MAIN.indexOf("app.whenReady().then(async () => {");
    const relaunch = MAIN.indexOf('app.on("second-instance", (_event, argv) => {');
    assert.ok(relaunch !== -1 && relaunch < ready);
    const body = MAIN.slice(relaunch, MAIN.indexOf("\n  });", relaunch));
    const link = body.indexOf("if (deepLinks && deepLinks.handleArgv(argv)) return;");
    const noted = body.indexOf("windows?.noteShowRequest();");
    assert.ok(link !== -1 && noted > link, "a relaunch with no link is a show request");
    assert.ok(noted < body.indexOf("windows?.showMainWindow({ focus: true });"));
    const dock = MAIN.indexOf('app.on("activate", () => windows?.noteShowRequest());');
    assert.ok(dock !== -1 && dock > relaunch && dock < ready, "a Dock click before the window is one too");
    assert.equal(MAIN.split("noteShowRequest(").length - 1, 2, "nothing else calls it");
  });

  it("a Dock click or a reopen shows the hidden window during the boot, not only after it", () => {
    const built = MAIN.indexOf("windows.createMainWindow({ show: !askLaunch })");
    const early = MAIN.indexOf('if (askLaunch) app.on("activate", () => windows.activateMainWindow());');
    const boot = MAIN.indexOf("await gateway.start();", built);
    assert.ok(built !== -1 && early !== -1 && boot !== -1);
    assert.ok(built < early && early < boot, "registered once the window exists, before the boot awaits");
    assert.match(
      MAIN,
      /if \(!askLaunch\) \{\s*app\.on\("activate", \(\) => \{\s*windows\.activateMainWindow\(\);\s*\}\);\s*\}/,
      "every other launch keeps the late registration, and an Ask launch registers once",
    );
  });
});
