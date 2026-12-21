/**
 * The companion's panel window: how it goes on every Space.
 *
 * Electron is STUBBED: this pins the calls the module makes, not the compositor.
 * On macOS, `setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true })`
 * without `skipTransformProcessType` turns the app into an accessory, and the
 * panel keeps that on purpose: it is a plain window, not a panel, and a plain
 * window of a regular app does not show over another app's full-screen Space.
 * So every show puts the app back in the Dock, and a panel that goes before it
 * shows gives the tile back if it is still gone.
 */

const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const os = require("os");
const path = require("path");
const Module = require("module");

/** Minimal Electron stand-in: enough to open the panel and observe its calls. */
function stubElectron() {
  const created = [];
  const dock = [];
  let dockVisible = true;

  class FakeWindow {
    constructor(opts) {
      this.opts = opts;
      this.destroyed = false;
      this.shown = false;
      this.calls = [];
      this.allWorkspaces = [];
      this._once = {};
      this._on = {};
      const contentsEvents = {};
      this.webContents = {
        send: () => {},
        getURL: () => "",
        loading: true,
        isLoading() { return this.loading; },
        on: (ev, cb) => { contentsEvents[ev] = cb; },
        emit: (ev, ...args) => contentsEvents[ev]?.(...args),
      };
      created.push(this);
    }
    loadURL() {}
    setVisibleOnAllWorkspaces(...args) {
      this.allWorkspaces.push(args);
      // As Electron on macOS: over full screen without skipTransformProcessType,
      // the app becomes an accessory and its Dock tile goes.
      const opts = args[1] || {};
      if (args[0] && opts.visibleOnFullScreen && !opts.skipTransformProcessType) dockVisible = false;
    }
    setAlwaysOnTop(...args) { this.calls.push(["alwaysOnTop", ...args]); }
    setBounds(b) { this.calls.push(["setBounds", b]); }
    show() { this.shown = true; this.calls.push(["show"]); }
    showInactive() { this.shown = true; this.calls.push(["showInactive"]); }
    focus() { this.calls.push(["focus"]); }
    once(ev, cb) { this._once[ev] = cb; }
    on(ev, cb) { this._on[ev] = cb; }
    fire(ev) { const cb = this._once[ev]; delete this._once[ev]; if (cb) cb(); }
    isDestroyed() { return this.destroyed; }
    // Electron's destroy() skips 'close' but always emits 'closed'.
    destroy() {
      if (this.destroyed) return;
      this.destroyed = true;
      this._on.closed?.();
    }
  }

  const display = {
    id: 1,
    bounds: { x: 0, y: 0, width: 1440, height: 900 },
    workArea: { x: 0, y: 25, width: 1440, height: 875 },
  };
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), "cc-panel-test-"));
  const electron = {
    app: {
      getPath: () => userDataDir,
      on() {},
      setActivationPolicy: (policy) => {
        dock.push(policy);
        if (policy === "regular") dockVisible = true;
      },
      dock: {
        show: () => { dock.push("dock.show"); dockVisible = true; },
        hide: () => dock.push("dock.hide"),
        isVisible: () => dockVisible,
      },
    },
    BrowserWindow: FakeWindow,
    screen: {
      getAllDisplays: () => [display],
      getPrimaryDisplay: () => display,
      getDisplayNearestPoint: () => display,
      getCursorScreenPoint: () => ({ x: 0, y: 0 }),
    },
    ipcMain: { on() {}, handle() {}, removeHandler() {} },
  };

  const realResolve = Module._resolveFilename;
  Module._resolveFilename = function (request, ...rest) {
    if (request === "electron") return "electron";
    return realResolve.call(this, request, ...rest);
  };
  require.cache.electron = { id: "electron", filename: "electron", loaded: true, exports: electron };

  return {
    created,
    dock,
    get dockVisible() { return dockVisible; },
    /** Another companion window took the tile, or gave it back. */
    setDockVisible(v) { dockVisible = v; },
    restore() {
      Module._resolveFilename = realResolve;
      delete require.cache.electron;
      fs.rmSync(userDataDir, { recursive: true, force: true });
    },
  };
}

/** The panel module and the overlay module it reads, loaded against the current stub. */
function loadPanel() {
  const dir = path.join(__dirname, "..");
  for (const f of ["panelWindow.js", "petOverlay.js", "pageUrl.js"]) {
    delete require.cache[require.resolve(path.join(dir, f))];
  }
  return require(path.join(dir, "panelWindow.js"));
}

/** Open the panel as on macOS, for the rest of test `t`; the test closes it and restores. */
function openPanelOnMac(t) {
  const orig = process.platform;
  Object.defineProperty(process, "platform", { value: "darwin", configurable: true });
  t.after(() => Object.defineProperty(process, "platform", { value: orig, configurable: true }));
  const stub = stubElectron();
  const panel = loadPanel();
  panel.setPanelTarget("http://localhost:5476", "");
  const win = panel.openPanelWindow({ x: 200, y: 200, width: 128, height: 128 });
  return { stub, panel, win };
}

test("the panel keeps the process type change to show over full-screen apps, and every show puts the Dock tile back", (t) => {
  const { stub, panel, win } = openPanelOnMac(t);
  try {
    assert.ok(win, "the panel opened");
    assert.deepStrictEqual(win.allWorkspaces, [[true, { visibleOnFullScreen: true }]]);
    assert.deepStrictEqual(stub.dock, [], "nothing is put back before the panel shows");
    win.fire("ready-to-show");
    assert.strictEqual(win.shown, true, "shown once its first frame is ready");
    assert.ok(win.calls.some((c) => c[0] === "focus"), "a click on the companion opened it, so it takes the keys");
    assert.deepStrictEqual(stub.dock, ["regular", "dock.show"]);

    // Opened again: re-placed and brought forward, not rebuilt, and on every Space once.
    assert.strictEqual(panel.openPanelWindow({ x: 600, y: 200, width: 128, height: 128 }), win);
    assert.strictEqual(stub.created.length, 1);
    assert.strictEqual(win.allWorkspaces.length, 1);
    assert.deepStrictEqual(stub.dock, ["regular", "dock.show", "regular", "dock.show"]);
  } finally {
    panel.closePanelWindow();
    stub.restore();
  }
});

test("a panel closed before ready-to-show gives the Dock tile back once", (t) => {
  const { stub, panel, win } = openPanelOnMac(t);
  try {
    assert.strictEqual(stub.dockVisible, false, "the panel on every Space took the Dock tile");
    // A second click on the companion while the panel loads: panel-close destroys it.
    panel.closePanelWindow();
    assert.strictEqual(win.shown, false, "it never showed");
    assert.strictEqual(stub.dockVisible, true, "the Dock tile is back");
    assert.deepStrictEqual(stub.dock, ["regular", "dock.show"]);
  } finally {
    panel.closePanelWindow();
    stub.restore();
  }
});

test("a panel closed before ready-to-show makes no Dock call when the tile is already back", (t) => {
  const { stub, panel } = openPanelOnMac(t);
  try {
    stub.setDockVisible(true); // an overlay's put-back ran meanwhile
    panel.closePanelWindow();
    assert.deepStrictEqual(stub.dock, [], "a Dock show moves activation away from an active app");
  } finally {
    panel.closePanelWindow();
    stub.restore();
  }
});

test("a panel shown by ready-to-show puts the tile back once, and closing it adds no Dock call", (t) => {
  const { stub, panel, win } = openPanelOnMac(t);
  try {
    win.fire("ready-to-show");
    assert.deepStrictEqual(stub.dock, ["regular", "dock.show"]);
    // Another window took the tile: that window gives it back, not this panel.
    stub.setDockVisible(false);
    panel.closePanelWindow();
    assert.deepStrictEqual(stub.dock, ["regular", "dock.show"]);
  } finally {
    panel.closePanelWindow();
    stub.restore();
  }
});

test("a panel whose renderer dies before ready-to-show gives the tile back once no load is left", (t) => {
  const { stub, panel, win } = openPanelOnMac(t);
  try {
    // Gone during the navigation: Electron starts a new renderer and the load goes on.
    win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
    assert.deepStrictEqual(stub.dock, [], "ready-to-show still comes");
    // Gone with no load left: ready-to-show never comes (measured, Electron 44).
    win.webContents.loading = false;
    win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
    assert.deepStrictEqual(stub.dock, ["regular", "dock.show"]);
    panel.closePanelWindow();
    assert.deepStrictEqual(stub.dock, ["regular", "dock.show"], "the close finds the tile back");
  } finally {
    panel.closePanelWindow();
    stub.restore();
  }
});
