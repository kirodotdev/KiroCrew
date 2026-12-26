const { test } = require("node:test");
const assert = require("node:assert");
const {
  sanitizeWindowState,
  captureWindowState,
  trackFrameDrift,
  isVisibleOn,
  DEFAULT_BOUNDS,
} = require("../window-state");

const DISPLAY = { workArea: { x: 0, y: 0, width: 1920, height: 1080 } };
const OPTS = { displays: [DISPLAY], defaults: { width: 1280, height: 860 }, minSize: { width: 550, height: 600 } };

// ── sanitizeWindowState: missing / malformed ──

test("missing saved state -> default size, not fullscreen, no position", () => {
  const s = sanitizeWindowState(undefined, OPTS);
  assert.strictEqual(s.width, 1280);
  assert.strictEqual(s.height, 860);
  assert.strictEqual(s.fullScreen, false);
  assert.strictEqual(s.x, undefined);
  assert.strictEqual(s.y, undefined);
});

test("null saved state -> defaults", () => {
  const s = sanitizeWindowState(null, OPTS);
  assert.strictEqual(s.width, DEFAULT_BOUNDS.width);
  assert.strictEqual(s.fullScreen, false);
});

// ── sanitizeWindowState: the "super tiny" guard ──

test("below-minimum saved size is rejected -> defaults (kills the tiny window)", () => {
  const s = sanitizeWindowState({ x: 100, y: 100, width: 120, height: 80 }, OPTS);
  assert.strictEqual(s.width, 1280);
  assert.strictEqual(s.height, 860);
});

test("zero / NaN / non-finite size is rejected -> defaults", () => {
  for (const bad of [
    { width: 0, height: 0 },
    { width: NaN, height: 700 },
    { width: 800, height: Infinity },
    { width: "900", height: 700 },
  ]) {
    const s = sanitizeWindowState({ x: 10, y: 10, ...bad }, OPTS);
    assert.strictEqual(s.width, 1280, `bad=${JSON.stringify(bad)}`);
    assert.strictEqual(s.height, 860);
  }
});

test("size exactly at the minimum is kept", () => {
  const s = sanitizeWindowState({ x: 50, y: 50, width: 550, height: 600 }, OPTS);
  assert.strictEqual(s.width, 550);
  assert.strictEqual(s.height, 600);
});

// ── sanitizeWindowState: position visibility ──

test("valid on-screen position is preserved", () => {
  const s = sanitizeWindowState({ x: 200, y: 150, width: 1000, height: 700 }, OPTS);
  assert.strictEqual(s.x, 200);
  assert.strictEqual(s.y, 150);
  assert.strictEqual(s.width, 1000);
});

test("off-screen position (disconnected monitor) is dropped, size kept", () => {
  const s = sanitizeWindowState({ x: -5000, y: -5000, width: 1000, height: 700 }, OPTS);
  assert.strictEqual(s.x, undefined);
  assert.strictEqual(s.y, undefined);
  assert.strictEqual(s.width, 1000);
  assert.strictEqual(s.height, 700);
});

test("no display info -> position is dropped (let OS center)", () => {
  const s = sanitizeWindowState({ x: 100, y: 100, width: 1000, height: 700 }, { ...OPTS, displays: [] });
  assert.strictEqual(s.x, undefined);
  assert.strictEqual(s.y, undefined);
});

// ── sanitizeWindowState: fullscreen carry-through ──

test("fullScreen flag is carried through with normal bounds intact", () => {
  const s = sanitizeWindowState({ x: 10, y: 10, width: 1000, height: 700, fullScreen: true }, OPTS);
  assert.strictEqual(s.fullScreen, true);
  // Normal bounds are still the restore size, never a fullscreen frame.
  assert.strictEqual(s.width, 1000);
  assert.strictEqual(s.height, 700);
});

test("fullScreen is coerced to a boolean", () => {
  assert.strictEqual(sanitizeWindowState({ width: 1000, height: 700, fullScreen: 1 }, OPTS).fullScreen, true);
  assert.strictEqual(sanitizeWindowState({ width: 1000, height: 700 }, OPTS).fullScreen, false);
});

test("restoreFullScreen:false drops a saved fullscreen and keeps the normal bounds", () => {
  const saved = { x: 10, y: 10, width: 1000, height: 700, fullScreen: true };
  const s = sanitizeWindowState(saved, { ...OPTS, restoreFullScreen: false });
  assert.strictEqual(s.fullScreen, false);
  assert.strictEqual(s.width, 1000);
  assert.strictEqual(s.height, 700);
  assert.strictEqual(s.x, 10);
  assert.strictEqual(s.y, 10);
});

test("restoreFullScreen:true still restores a saved fullscreen", () => {
  const saved = { width: 1000, height: 700, fullScreen: true };
  assert.strictEqual(sanitizeWindowState(saved, { ...OPTS, restoreFullScreen: true }).fullScreen, true);
});

test("the main window restores a saved fullscreen on macOS only", () => {
  // Windows and Linux fullscreen has no caption buttons and no menu bar, so a
  // relaunch into it leaves F11 as the only, unseen, way out.
  const source = require("node:fs")
    .readFileSync(require("node:path").join(__dirname, "..", "window-lifecycle.js"), "utf8")
    .replace(/\r\n/g, "\n");
  const createWindow = source.match(/function createWindow\([^)]*\) \{([\s\S]*?)\n  \}\n/);
  assert.ok(createWindow, "createWindow missing");
  assert.match(
    createWindow[1],
    /sanitizeWindowState\([\s\S]*?restoreFullScreen:\s*IS_MAC,[\s\S]*?\}\);/,
    "createWindow must pass restoreFullScreen: IS_MAC to sanitizeWindowState",
  );
});

// ── sanitizeWindowState: Keep on Top carry-through ──

test("alwaysOnTop flag round-trips with bounds intact", () => {
  const s = sanitizeWindowState({ x: 10, y: 10, width: 1000, height: 700, alwaysOnTop: true }, OPTS);
  assert.strictEqual(s.alwaysOnTop, true);
  assert.strictEqual(s.width, 1000);
});

test("legacy saved state without the alwaysOnTop key -> false", () => {
  assert.strictEqual(sanitizeWindowState({ width: 1000, height: 700 }, OPTS).alwaysOnTop, false);
  assert.strictEqual(sanitizeWindowState(undefined, OPTS).alwaysOnTop, false);
  // Coerced to a boolean, like fullScreen.
  assert.strictEqual(sanitizeWindowState({ width: 1000, height: 700, alwaysOnTop: 1 }, OPTS).alwaysOnTop, true);
});

test("captureWindowState reads isAlwaysOnTop; absent method -> false", () => {
  const s = captureWindowState(fakeWin({ normal: { x: 1, y: 2, width: 900, height: 700 }, alwaysOnTop: true }));
  assert.strictEqual(s.alwaysOnTop, true);
  const bare = {
    isDestroyed: () => false,
    isFullScreen: () => false,
    getNormalBounds: () => ({ x: 0, y: 0, width: 900, height: 700 }),
  };
  assert.strictEqual(captureWindowState(bare).alwaysOnTop, false);
});

test("round-trip: a pinned window restores pinned", () => {
  const win = fakeWin({ normal: { x: 100, y: 80, width: 1100, height: 760 }, alwaysOnTop: true });
  const restored = sanitizeWindowState(captureWindowState(win), OPTS);
  assert.strictEqual(restored.alwaysOnTop, true);
});

// ── isVisibleOn ──

test("isVisibleOn: window mostly on a second display is visible", () => {
  const displays = [DISPLAY, { workArea: { x: 1920, y: 0, width: 1920, height: 1080 } }];
  assert.strictEqual(isVisibleOn(displays, { x: 2000, y: 100, width: 1000, height: 700 }), true);
});

test("isVisibleOn: only a sliver on-screen is NOT visible", () => {
  // 1px of overlap, below the 80px margin.
  assert.strictEqual(isVisibleOn([DISPLAY], { x: 1919, y: 100, width: 1000, height: 700 }), false);
});

// ── captureWindowState ──

function fakeWin({
  normal,
  // By default getBounds returns a different (fullscreen) frame to prove
  // captureWindowState prefers getNormalBounds.
  bounds = { x: 0, y: 0, width: 3840, height: 2160 },
  fullScreen = false,
  alwaysOnTop = false,
  maximized = false,
  destroyed = false,
}) {
  return {
    isDestroyed: () => destroyed,
    isFullScreen: () => fullScreen,
    isAlwaysOnTop: () => alwaysOnTop,
    isMaximized: () => maximized,
    getNormalBounds: () => normal,
    getBounds: () => bounds,
  };
}

test("captureWindowState uses getNormalBounds, not the fullscreen frame", () => {
  const win = fakeWin({ normal: { x: 12, y: 34, width: 1000, height: 700 }, fullScreen: true });
  const s = captureWindowState(win);
  assert.deepStrictEqual(s, { x: 12, y: 34, width: 1000, height: 700, fullScreen: true, alwaysOnTop: false, maximized: false });
});

test("captureWindowState returns null for a destroyed window", () => {
  assert.strictEqual(captureWindowState(fakeWin({ normal: { width: 1000, height: 700 }, destroyed: true })), null);
});

test("captureWindowState returns null for null window", () => {
  assert.strictEqual(captureWindowState(null), null);
});

test("captureWindowState returns null when bounds are degenerate", () => {
  const win = { isDestroyed: () => false, isFullScreen: () => false, getNormalBounds: () => ({ x: 0, y: 0, width: NaN, height: 700 }) };
  assert.strictEqual(captureWindowState(win), null);
});

// ── round-trip: capture -> persist -> sanitize ──

test("round-trip: a fullscreen window restores fullscreen with its normal size", () => {
  const win = fakeWin({ normal: { x: 100, y: 80, width: 1100, height: 760 }, fullScreen: true });
  const saved = captureWindowState(win);
  const restored = sanitizeWindowState(saved, OPTS);
  assert.strictEqual(restored.fullScreen, true);
  assert.strictEqual(restored.width, 1100);
  assert.strictEqual(restored.height, 760);
  assert.strictEqual(restored.x, 100);
  assert.strictEqual(restored.y, 80);
});

// ── maximized carry-through ──

test("round-trip: a maximized window restores maximized with its normal bounds", () => {
  // getNormalBounds() is the frame before the maximize: it stays the restore size.
  const win = fakeWin({ normal: { x: 100, y: 80, width: 1000, height: 700 }, maximized: true });
  const saved = JSON.parse(JSON.stringify(captureWindowState(win)));
  const restored = sanitizeWindowState(saved, { ...OPTS, restoreFullScreen: false });
  assert.deepStrictEqual(restored, {
    x: 100, y: 80, width: 1000, height: 700, fullScreen: false, alwaysOnTop: false, maximized: true,
  });
});

test("a fullscreen window is not recorded as maximized", () => {
  const win = fakeWin({ normal: { width: 1000, height: 700 }, fullScreen: true, maximized: true });
  assert.strictEqual(captureWindowState(win).maximized, false);
});

// Under X11 a window maximized right after it is built (or by the window
// manager) reports the maximized frame from getNormalBounds().
const MAX_FRAME = { x: 0, y: 19, width: 1600, height: 981 };

test("a second quit while maximized keeps the saved restore size", () => {
  const saved = { x: 100, y: 80, width: 1000, height: 700, fullScreen: false, alwaysOnTop: false, maximized: true };
  const restored = sanitizeWindowState(saved, { ...OPTS, restoreFullScreen: false });
  assert.strictEqual(restored.maximized, true);
  const win = fakeWin({ normal: MAX_FRAME, bounds: MAX_FRAME, maximized: true });
  assert.deepStrictEqual(captureWindowState(win, { saved }), {
    x: 100, y: 80, width: 1000, height: 700, fullScreen: false, alwaysOnTop: false, maximized: true,
  });
});

test("a maximized window's own restore frame wins over the saved frame", () => {
  const win = fakeWin({ normal: { x: 100, y: 80, width: 1000, height: 700 }, bounds: MAX_FRAME, maximized: true });
  const s = captureWindowState(win, { saved: { x: 5, y: 5, width: 900, height: 650 } });
  assert.deepStrictEqual([s.x, s.y, s.width, s.height], [100, 80, 1000, 700]);
});

test("a window that is not maximized never takes the saved frame", () => {
  const frame = { x: 40, y: 30, width: 1200, height: 800 };
  const win = fakeWin({ normal: frame, bounds: frame });
  const s = captureWindowState(win, { saved: { x: 100, y: 80, width: 1000, height: 700 } });
  assert.deepStrictEqual([s.x, s.y, s.width, s.height, s.maximized], [40, 30, 1200, 800, false]);
});

test("a maximized window with no usable saved frame keeps its reported bounds", () => {
  const win = fakeWin({ normal: MAX_FRAME, bounds: MAX_FRAME, maximized: true });
  for (const saved of [undefined, null, {}, { width: "1000", height: 700 }]) {
    const s = captureWindowState(win, { saved });
    assert.deepStrictEqual([s.x, s.y, s.width, s.height], [0, 19, 1600, 981]);
  }
});

test("the main window maximizes after construction when its saved state says so", () => {
  const source = require("node:fs")
    .readFileSync(require("node:path").join(__dirname, "..", "window-lifecycle.js"), "utf8")
    .replace(/\r\n/g, "\n");
  const createWindow = source.match(/function createWindow\([^)]*\) \{([\s\S]*?)\n  \}\n/);
  assert.ok(createWindow, "createWindow missing");
  const body = createWindow[1];
  const built = body.indexOf("mainWindow = new BaseWindow(opts);");
  const maximized = body.indexOf("if (state.maximized) mainWindow.maximize();");
  assert.ok(built >= 0, "createWindow must build the main window");
  assert.ok(maximized > built, "createWindow must maximize the built window when state.maximized");
});

test("the main window state is captured with the state saved last", () => {
  const source = require("node:fs")
    .readFileSync(require("node:path").join(__dirname, "..", "window-lifecycle.js"), "utf8")
    .replace(/\r\n/g, "\n");
  const persist = source.match(/function persistMainWindowState\(\) \{([\s\S]*?)\n  \}\n/);
  assert.ok(persist, "persistMainWindowState missing");
  assert.match(persist[1], /saved: store\.get\("windowState"\)/);
});

// ── trackFrameDrift ──

function driftWin(frame) {
  return Object.assign(new (require("node:events").EventEmitter)(), { getNormalBounds: () => frame });
}

test("trackFrameDrift: a difference too large to be drift is not measured as drift", () => {
  const frame = { x: 0, y: 0, width: 1600, height: 900 };
  const correct = trackFrameDrift(driftWin(frame), { x: 0, y: 0, width: 1800, height: 900 }, () => 1.25);
  assert.deepStrictEqual(correct(frame), frame);
});

test("trackFrameDrift: a large change on one axis keeps a small one on another", () => {
  const built = { x: 0, y: 0, width: 1000, height: 700 };
  const resized = { x: 0, y: 0, width: 1400, height: 710 };
  assert.deepStrictEqual(trackFrameDrift(driftWin(resized), built, () => 1.25)(resized), resized);

  // Drift measured before it still comes off: the next launch adds it again.
  const correct = trackFrameDrift(driftWin(resized), built, () => 1.25);
  assert.deepStrictEqual(correct({ x: 0, y: 0, width: 1004, height: 706 }), built);
  assert.deepStrictEqual(correct(resized), { x: 0, y: 0, width: 1396, height: 704 });
});

test("trackFrameDrift: at scale 1 a small change by another program is saved as it is", () => {
  const built = { x: 100, y: 0, width: 1000, height: 700 };
  const moved = { ...built, x: 110 };
  assert.deepStrictEqual(trackFrameDrift(driftWin(built), built, () => 1)(moved), moved);
  // Moved before the first sample.
  assert.deepStrictEqual(trackFrameDrift(driftWin(moved), built, () => 1)(moved), moved);

  const wider = { ...built, width: 1008 };
  const win = driftWin(wider);
  const correct = trackFrameDrift(win, built, () => 1);
  assert.deepStrictEqual(correct(wider), wider);
  win.emit("will-resize");
  const dragged = { ...built, width: 1200, height: 800 };
  assert.deepStrictEqual(correct(dragged), dragged);
});

test("trackFrameDrift: drift from one fractional scale is not used at another", () => {
  const built = { x: 0, y: 0, width: 1000, height: 700 };
  const there = { x: 2000, y: 0, width: 1600, height: 900 };
  const win = driftWin({ x: 0, y: 0, width: 1004, height: 706 });
  const correct = trackFrameDrift(win, built, (frame) => (frame.x < 1920 ? 1.25 : 1.5));
  assert.deepStrictEqual(correct(there), there);
});

test("trackFrameDrift: a move made before the first save does not hide the size drift", () => {
  const win = driftWin({ x: 0, y: 0, width: 1004, height: 706 });
  const correct = trackFrameDrift(win, { x: 0, y: 0, width: 1000, height: 700 }, () => 1.25);
  assert.deepStrictEqual(correct({ x: 300, y: 0, width: 1004, height: 706 }), { x: 300, y: 0, width: 1000, height: 700 });
});

test("trackFrameDrift: a window built with no position keeps its reported one", () => {
  const frame = { x: 322, y: 110, width: 1284, height: 866 };
  const correct = trackFrameDrift(driftWin(frame), { width: 1280, height: 860 }, () => 1.25);
  assert.deepStrictEqual(correct(frame), { x: 322, y: 110, width: 1280, height: 860 });
});

test("trackFrameDrift: a window shrunk to the minimum stays restorable", () => {
  const win = driftWin({ x: 0, y: 0, width: 1004, height: 706 });
  const correct = trackFrameDrift(win, { x: 0, y: 0, width: 1000, height: 700 }, () => 1.25);
  win.emit("will-resize");
  assert.deepStrictEqual(correct({ x: 0, y: 0, width: 550, height: 600 }), { x: 0, y: 0, width: 550, height: 600 });
});

// ── captureWindowState: transient (app-raised) fullscreen ──

test("transientFullScreen records fullScreen:false even while the window IS fullscreen", () => {
  // A fullscreen raised by html-fullscreen.js for a <video> is the app's doing,
  // not a window preference. Persisting it would relaunch into a fullscreen
  // Space the user never chose if the app quit or crashed mid-playback — the
  // restore path this module's header calls the "blacked out" failure.
  const win = fakeWin({ normal: { x: 5, y: 6, width: 1100, height: 800 }, fullScreen: true });
  const s = captureWindowState(win, { transientFullScreen: true });
  assert.strictEqual(s.fullScreen, false);
  // Geometry is unaffected — only the flag is suppressed.
  assert.deepStrictEqual(
    { x: s.x, y: s.y, width: s.width, height: s.height },
    { x: 5, y: 6, width: 1100, height: 800 },
  );
});

test("a USER fullscreen is still persisted (the flag is not blanket-suppressed)", () => {
  const win = fakeWin({ normal: { width: 1000, height: 700 }, fullScreen: true });
  assert.strictEqual(captureWindowState(win, { transientFullScreen: false }).fullScreen, true);
  assert.strictEqual(captureWindowState(win, {}).fullScreen, true);
  assert.strictEqual(captureWindowState(win).fullScreen, true, "default must stay backward compatible");
});

test("transientFullScreen cannot invent a fullscreen that is not happening", () => {
  const win = fakeWin({ normal: { width: 1000, height: 700 }, fullScreen: false });
  assert.strictEqual(captureWindowState(win, { transientFullScreen: true }).fullScreen, false);
});
