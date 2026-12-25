/**
 * snipWindow: Mochi's full-screen crop window.
 *
 * Pins how the crop window goes on every Space: with `skipTransformProcessType`, so
 * Electron on macOS does not run its Dock show for it. That Dock show, while the app
 * is active, hands activation to the Dock and takes it back a moment later.
 */

const test = require("node:test");
const assert = require("node:assert");
const path = require("path");
const Module = require("module");

function stubElectron() {
  const created = [];

  class FakeWindow {
    constructor(opts) {
      this.opts = opts;
      this.destroyed = false;
      this.calls = [];
      this.events = {};
      this.webContents = { on() {}, once() {} };
      created.push(this);
    }
    loadURL(u) { this.loadedUrl = u; }
    setAlwaysOnTop(...args) { this.calls.push(["alwaysOnTop", ...args]); }
    setVisibleOnAllWorkspaces(...args) { this.calls.push(["allWorkspaces", ...args]); }
    on(name, fn) { this.events[name] = fn; }
    isDestroyed() { return this.destroyed; }
    destroy() { this.destroyed = true; this.events["closed"]?.(); }
  }

  const display = { bounds: { x: 0, y: 0, width: 1440, height: 900 } };
  return {
    created,
    electron: {
      BrowserWindow: FakeWindow,
      screen: {
        getCursorScreenPoint: () => ({ x: 10, y: 10 }),
        getDisplayNearestPoint: () => display,
      },
    },
  };
}

function loadModule() {
  const stub = stubElectron();
  const modPath = path.join(__dirname, "..", "snipWindow.js");
  delete require.cache[require.resolve(modPath)];
  const origLoad = Module._load;
  Module._load = function (request, parent, isMain) {
    if (request === "electron") return stub.electron;
    return origLoad(request, parent, isMain);
  };
  try {
    return { mod: require(modPath), ...stub };
  } finally {
    Module._load = origLoad;
  }
}

test("the crop window goes on every Space without changing the process type", () => {
  const { mod, created } = loadModule();
  mod.openSnipWindow("http://localhost:6777");

  assert.strictEqual(created.length, 1);
  assert.deepStrictEqual(
    created[0].calls.filter(([name]) => name === "allWorkspaces"),
    [["allWorkspaces", true, { skipTransformProcessType: true }]],
  );
  mod.closeSnipWindow();
});
