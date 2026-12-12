/**
 * The record of each companion overlay click-through change: one line per change,
 * naming the display, the two `setIgnoreMouseEvents` arguments and the cause, with
 * the hit-test cause limited to one line per second per overlay.
 */

const test = require("node:test");
const assert = require("node:assert");
const path = require("path");
const Module = require("module");

const { createOverlayInputLog } = require("../overlayInputLog");

// ── the limiter, with an injected clock ─────────────────────────────────────

test("a rare cause is written every time, with the display and both arguments", () => {
  const lines = [];
  const record = createOverlayInputLog((l) => lines.push(l), () => 0);
  const win = {};
  record(win, 2, true, { forward: true }, "create");
  record(win, 2, false, undefined, "drag_start");
  record(win, 2, true, { forward: true }, "drag_end");
  assert.deepStrictEqual(lines, [
    "companion overlay input: display=2 ignore=true forward=true cause=create",
    "companion overlay input: display=2 ignore=false forward=false cause=drag_start",
    "companion overlay input: display=2 ignore=true forward=true cause=drag_end",
  ]);
});

test("hit_test lines are limited to one per second per overlay, with a skipped count", () => {
  const lines = [];
  let now = 10_000;
  const record = createOverlayInputLog((l) => lines.push(l), () => now);
  const a = {};
  const b = {};
  record(a, 1, false, { forward: true }, "hit_test");
  now += 100;
  record(a, 1, true, { forward: true }, "hit_test");
  now += 100;
  record(a, 1, false, { forward: true }, "hit_test");
  // Another overlay has its own budget.
  record(b, 2, false, { forward: true }, "hit_test");
  // A rare cause on the same overlay is never held back.
  record(a, 1, true, { forward: true }, "inactive");
  now += 1000;
  record(a, 1, true, { forward: true }, "hit_test");
  assert.deepStrictEqual(lines, [
    "companion overlay input: display=1 ignore=false forward=true cause=hit_test skipped=0",
    "companion overlay input: display=2 ignore=false forward=true cause=hit_test skipped=0",
    "companion overlay input: display=1 ignore=true forward=true cause=inactive",
    "companion overlay input: display=1 ignore=true forward=true cause=hit_test skipped=2",
  ]);
});

test("an overlay with no known display is named unknown", () => {
  const lines = [];
  createOverlayInputLog((l) => lines.push(l))({}, null, true, { forward: true }, "blank");
  assert.deepStrictEqual(lines, [
    "companion overlay input: display=unknown ignore=true forward=true cause=blank",
  ]);
});

// ── the call sites in petOverlay.js ─────────────────────────────────────────

function stubElectron() {
  const created = [];
  class FakeWindow {
    constructor(opts) {
      this.opts = opts;
      this.destroyed = false;
      this.calls = [];
      this.webContents = {
        __win: this,
        on: (ev, cb) => { if (ev === "did-finish-load") cb(); },
        send: () => {},
        getZoomFactor: () => 1,
      };
      created.push(this);
    }
    setFocusable() {}
    setContentProtection() {}
    setIgnoreMouseEvents(...args) { this.calls.push(args); }
    setVisibleOnAllWorkspaces() {}
    loadURL() {}
    once() {}
    on() {}
    showInactive() {}
    isVisible() { return false; }
    isDestroyed() { return this.destroyed; }
    destroy() { this.destroyed = true; }
    getBounds() { return { x: this.opts.x, y: this.opts.y, width: this.opts.width, height: this.opts.height }; }
  }
  const electron = {
    app: { getPath: () => require("os").tmpdir(), on() {} },
    BrowserWindow: FakeWindow,
    screen: {
      getAllDisplays: () => [
        { id: 1, bounds: { x: 0, y: 0, width: 1440, height: 900 } },
        { id: 2, bounds: { x: 1440, y: 0, width: 1920, height: 1080 } },
      ],
      getPrimaryDisplay: () => ({ id: 1, bounds: { x: 0, y: 0, width: 1440, height: 900 } }),
      getCursorScreenPoint: () => ({ x: 100, y: 100 }),
    },
    ipcMain: { on() {} },
  };
  const realResolve = Module._resolveFilename;
  Module._resolveFilename = function (request, ...rest) {
    if (request === "electron") return "electron";
    return realResolve.call(this, request, ...rest);
  };
  require.cache.electron = { id: "electron", filename: "electron", loaded: true, exports: electron };
  return {
    created,
    restore() {
      Module._resolveFilename = realResolve;
      delete require.cache.electron;
    },
  };
}

function loadOverlay() {
  const dir = path.join(__dirname, "..");
  for (const f of ["petOverlay.js", "pageUrl.js"]) {
    delete require.cache[require.resolve(path.join(dir, f))];
  }
  return require(path.join(dir, "petOverlay.js"));
}

const inputLines = (lines) => lines.filter((l) => l.startsWith("companion overlay input:"));

test("each overlay mode change writes its line, and the calls are unchanged", () => {
  const stub = stubElectron();
  const overlay = loadOverlay();
  try {
    const lines = [];
    overlay.setOverlayLogger((l) => lines.push(l));
    overlay.setOverlayTarget("http://localhost:5476", "");
    overlay.openPetWindow();
    const [w1, w2] = stub.created;
    assert.deepStrictEqual(inputLines(lines), [
      "companion overlay input: display=1 ignore=true forward=true cause=create",
      "companion overlay input: display=2 ignore=true forward=true cause=create",
    ]);
    assert.deepStrictEqual(w1.calls, [[true, { forward: true }]], "create call unchanged");

    lines.length = 0;
    overlay.transferActiveToDisplay(2, 0, 0);
    overlay.transferActiveToDisplay(1, 0, 0);
    assert.ok(
      inputLines(lines).includes(
        "companion overlay input: display=2 ignore=true forward=true cause=transfer_away",
      ),
      "the display the avatar left is recorded",
    );

    lines.length = 0;
    overlay.startDragPolling(0, 0);
    overlay.stopDragPolling();
    assert.deepStrictEqual(inputLines(lines), [
      "companion overlay input: display=1 ignore=false forward=false cause=drag_start",
      "companion overlay input: display=2 ignore=false forward=false cause=drag_start",
      "companion overlay input: display=1 ignore=true forward=true cause=drag_end",
      "companion overlay input: display=2 ignore=true forward=true cause=drag_end",
    ]);
    assert.deepStrictEqual(w2.calls.at(-2), [false], "drag start still passes no options");

    lines.length = 0;
    overlay.setWindowHitbox(w1, { x: 50, y: 50, w: 128, h: 128 }, null);
    overlay.refreshOverlayInput(w1, { x: 100, y: 100 });
    assert.deepStrictEqual(inputLines(lines), [
      "companion overlay input: display=1 ignore=false forward=true cause=hit_test skipped=0",
    ]);
    assert.ok(lines.every((l) => !l.includes("100")), "no cursor position in a line");
  } finally {
    overlay.stopHitboxPoll();
    overlay.closePetWindow();
    stub.restore();
  }
});

test("a non-active overlay returned to click-through is recorded as inactive", () => {
  const stub = stubElectron();
  const overlay = loadOverlay();
  try {
    const lines = [];
    overlay.setOverlayLogger((l) => lines.push(l));
    overlay.setOverlayTarget("http://localhost:5476", "");
    overlay.openPetWindow();
    overlay.transferActiveToDisplay(1, 0, 0);
    // Creation leaves no cached mode, so the first poll writes display 2's.
    lines.length = 0;
    overlay.pollOverlayInputOnce();
    assert.ok(
      inputLines(lines).includes(
        "companion overlay input: display=2 ignore=true forward=true cause=inactive",
      ),
      inputLines(lines).join("\n"),
    );
  } finally {
    overlay.stopHitboxPoll();
    overlay.closePetWindow();
    stub.restore();
  }
});
