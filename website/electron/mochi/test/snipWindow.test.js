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
      this.webContents.mainFrame = { parent: null, url: "" };
      created.push(this);
    }
    loadURL(u) {
      this.loadedUrl = u;
      this.webContents.mainFrame.url = u;
    }
    show() { this.shown = true; }
    isVisible() { return this.shown === true; }
    focus() {}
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

const { createCaptureTrust } = require("../../capture-trust");

/** Replace setTimeout/clearTimeout so a deadline can be fired by hand. */
function fakeTimers() {
  const realSet = global.setTimeout;
  const realClear = global.clearTimeout;
  const pending = new Map();
  let next = 1;
  global.setTimeout = (fn, ms) => {
    const id = next++;
    pending.set(id, { fn, ms });
    return { id, unref() {} };
  };
  global.clearTimeout = (t) => {
    if (t) pending.delete(t.id);
  };
  return {
    pending,
    fireAll() {
      for (const [id, { fn }] of [...pending]) {
        pending.delete(id);
        fn();
      }
    },
    restore() {
      global.setTimeout = realSet;
      global.clearTimeout = realClear;
    },
  };
}

test("the crop window is granted one capture, not a stream of them", () => {
  const { mod, created } = loadModule();
  const timers = fakeTimers();
  try {
    mod.openSnipWindow("http://127.0.0.1:47011", "tok");
    const wc = created[0].webContents;
    const trust = createCaptureTrust({ fromFrame: (f) => (f === wc.mainFrame ? wc : undefined) });
    assert.strictEqual(trust({ frame: wc.mainFrame }), true, "the crop page's own capture");
    assert.strictEqual(trust({ frame: wc.mainFrame }), false, "a second request from the same window");
  } finally {
    mod.closeSnipWindow();
    timers.restore();
  }
});

test("a crop window that never asks to be shown is closed when its lifetime ends", () => {
  const { mod, created } = loadModule();
  const timers = fakeTimers();
  try {
    mod.openSnipWindow("http://127.0.0.1:47011", "tok");
    assert.strictEqual(mod.snipWindowIsOpen(), true);
    assert.strictEqual(timers.pending.size, 1, "opening arms one lifetime timer");
    const [{ ms }] = [...timers.pending.values()];
    assert.strictEqual(ms, mod.SNIP_LIFETIME_MS, "the timer runs for the crop window's lifetime");
    assert.strictEqual(mod.SNIP_LIFETIME_MS, 90_000, "90 s from open, as the spec and the PR state");
    timers.fireAll();
    assert.strictEqual(created[0].destroyed, true);
    assert.strictEqual(mod.snipWindowIsOpen(), false);
    // The shortcut works again: a new press opens a fresh window.
    mod.openSnipWindow("http://localhost:6777");
    assert.strictEqual(created.length, 2);
  } finally {
    mod.closeSnipWindow();
    timers.restore();
  }
});

test("asking to be shown does not lift the crop window's lifetime", () => {
  // The page holds its one live screen stream until the window is gone, so a
  // page that shows itself and draws nothing must still be closed.
  const { mod, created } = loadModule();
  const timers = fakeTimers();
  try {
    mod.openSnipWindow("http://127.0.0.1:47011", "tok");
    mod.showSnipWindow();
    assert.strictEqual(created[0].shown, true);
    assert.strictEqual(timers.pending.size, 1, "showing keeps the lifetime timer");
    timers.fireAll();
    assert.strictEqual(created[0].destroyed, true);
    assert.strictEqual(mod.snipWindowIsOpen(), false);
  } finally {
    mod.closeSnipWindow();
    timers.restore();
  }
});

test("asking to be shown does not move the crop window's deadline", () => {
  // The page decides when it asks to be shown, so a show that restarted the
  // timer would let a page keep its stream past 90 s from open.
  const { mod, created } = loadModule();
  const timers = fakeTimers();
  try {
    mod.openSnipWindow("http://127.0.0.1:47011", "tok");
    const atOpen = [...timers.pending.keys()];
    assert.strictEqual(atOpen.length, 1);
    mod.showSnipWindow();
    mod.showSnipWindow();
    assert.deepStrictEqual([...timers.pending.keys()], atOpen, "the open-time deadline stands");
    timers.fireAll();
    assert.strictEqual(created[0].destroyed, true);
  } finally {
    mod.closeSnipWindow();
    timers.restore();
  }
});

test("losing focus does not close the crop window; its lifetime does", () => {
  // A window manager or a macOS activation change can move focus away right
  // after show(); closing on that would end every crop before the drag.
  const { mod, created } = loadModule();
  const timers = fakeTimers();
  try {
    mod.openSnipWindow("http://localhost:6777");
    mod.showSnipWindow();
    assert.strictEqual(created[0].events.blur, undefined, "no blur handler");
    assert.strictEqual(created[0].destroyed, false);
    timers.fireAll();
    assert.strictEqual(created[0].destroyed, true);
    assert.strictEqual(timers.pending.size, 0, "closing clears the lifetime timer");
  } finally {
    mod.closeSnipWindow();
    timers.restore();
  }
});
