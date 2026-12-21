"use strict";

// The desktop agent panel's size (runtime/desktop-agent/panel-window.js
// `fitSize`, over ipc.js `desktop-agent:panel-size`): the page measures what
// it shows (the input pill, the run's mark, the opened island) and reports
// its width and height, and the window takes them clamped, whole pixels
// rounded up: the width to [PANEL_MIN_WIDTH, PANEL_MAX_WIDTH] and the height
// to [PANEL_MIN_HEIGHT, PANEL_MAX_HEIGHT]. The top edge and the horizontal
// center never move. The window takes a size at once (the page animates its
// own surface inside it) and answers once it has, so the page grows its
// surface only into room the window has. Anything but two finite numbers,
// and a report from anything but the panel's own top document, changes
// nothing and answers false.

const { test } = require("node:test");
const assert = require("node:assert/strict");

const { BACKEND_URL, BOUNDED, fakeBrowserWindowClass, harness } = require("./desktop-agent-test-helpers");
const {
  clampPanelSize, createPanelWindow, panelBounds,
  PANEL_MAX_HEIGHT, PANEL_MAX_WIDTH, PANEL_MIN_HEIGHT, PANEL_MIN_WIDTH,
} = require("../runtime/desktop-agent/panel-window");
const { SUGGESTED_HOTKEY } = require("../runtime/desktop-agent/hotkey");

const SIZE = "desktop-agent:panel-size";
/** The harness pointer's display: its work area starts at x 1440, y 25, 1920 wide. */
const CENTER = 1440 + 1920 / 2;
const TOP = 25 + 8;

/** A panel that is shown and has loaded, and the harness around it. */
async function shownPanel(options) {
  const h = harness(options);
  assert.deepEqual(
    await h.invoke("desktop-agent:set-config", h.dashboard(), { enabled: true, hotkey: SUGGESTED_HOTKEY }),
    { ok: true, error: "" },
  );
  h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  return { h, win, wc: win.webContents };
}

/** Every setBounds the window took after it was first placed. */
const fits = (win, from) => win.calls.slice(from).filter(([name]) => name === "setBounds");
/** The bounds a size takes on the harness display: top edge and center fixed. */
const at = (width, height) => ({ x: Math.round(CENTER - width / 2), y: TOP, width, height });

test("the size clamp: whole pixels rounded up, each dimension within its min and max", () => {
  assert.deepEqual([PANEL_MIN_WIDTH, PANEL_MAX_WIDTH, PANEL_MIN_HEIGHT, PANEL_MAX_HEIGHT], [120, 480, 56, 360]);
  const cases = [
    [{ width: 480, height: 56 }, { width: 480, height: 56 }],
    [{ width: 160, height: 140 }, { width: 160, height: 140 }],
    [{ width: 160.2, height: 120.2 }, { width: 161, height: 121 }],
    [{ width: 119, height: 55 }, { width: 120, height: 56 }],
    [{ width: 0, height: 0 }, { width: 120, height: 56 }],
    [{ width: -40, height: -40 }, { width: 120, height: 56 }],
    [{ width: 479.5, height: 359.5 }, { width: 480, height: 360 }],
    [{ width: 481, height: 361 }, { width: 480, height: 360 }],
    [{ width: 10_000, height: 10_000 }, { width: 480, height: 360 }],
    [{ width: 200, height: 10_000 }, { width: 200, height: 360 }],
    [{ width: 10_000, height: 100 }, { width: 480, height: 100 }],
  ];
  for (const [value, want] of cases) assert.deepEqual(clampPanelSize(value), want, JSON.stringify(value));
  const bad = [
    NaN, 120, "120", null, undefined, true, [], [120, 56], {},
    { width: 120 }, { height: 56 }, { width: "120", height: 56 }, { width: 120, height: "56" },
    { width: NaN, height: 56 }, { width: 120, height: Infinity }, { width: -Infinity, height: 56 },
    { width: null, height: 56 }, { width: 120, height: undefined },
  ];
  for (const value of bad) assert.equal(clampPanelSize(value), null, String(JSON.stringify(value)));
});

test("a size is placed with the top edge and the horizontal center of the work area", () => {
  const area = { x: 0, y: 0, width: 1440, height: 900 };
  assert.deepEqual(panelBounds(area), { x: 480, y: 8, width: 480, height: 56 });
  assert.deepEqual(panelBounds(area, { width: 160, height: 140 }), { x: 640, y: 8, width: 160, height: 140 });
  assert.deepEqual(panelBounds({ x: -1920, y: 0, width: 1920, height: 1080 }, { width: 161, height: 56 }), {
    x: Math.round(-1920 + (1920 - 161) / 2), y: 8, width: 161, height: 56,
  });
  // Never wider or taller than a small work area.
  assert.deepEqual(panelBounds({ x: 0, y: 0, width: 400, height: 300 }, { width: 480, height: 360 }), { x: 0, y: 0, width: 400, height: 300 });
});

test("the panel takes the page's size, clamped, with its top edge and center where they were", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  assert.deepEqual(win.bounds, at(PANEL_MAX_WIDTH, PANEL_MIN_HEIGHT), "the input pill until the page says more");
  const from = win.calls.length;
  await h.invoke(SIZE, wc, { width: 160, height: 140 });
  assert.deepEqual(win.bounds, at(160, 140), "the mark");
  await h.invoke(SIZE, wc, { width: 480, height: 300 });
  assert.deepEqual(win.bounds, at(480, 300), "the opened island");
  await h.invoke(SIZE, wc, { width: 900, height: 900 });
  assert.deepEqual(win.bounds, at(PANEL_MAX_WIDTH, PANEL_MAX_HEIGHT));
  await h.invoke(SIZE, wc, { width: 12, height: 12 });
  assert.deepEqual(win.bounds, at(PANEL_MIN_WIDTH, PANEL_MIN_HEIGHT));
  await h.invoke(SIZE, wc, { width: 160.4, height: 96.4 });
  assert.deepEqual(win.bounds, at(161, 97));
  for (const [, bounds] of fits(win, from)) {
    assert.equal(bounds.y, TOP, "the top edge stays fixed");
    assert.ok(Math.abs(bounds.x + bounds.width / 2 - CENTER) <= 0.5, "the center stays fixed");
  }
  // The same size again moves nothing.
  const before = win.calls.length;
  await h.invoke(SIZE, wc, { width: 161, height: 97 });
  await h.invoke(SIZE, wc, { width: 160.2, height: 96.2 });
  assert.equal(fits(win, before).length, 0);
});

test("a size that is not two finite numbers is ignored, and only the two numbers reach the window", BOUNDED, async () => {
  const fitted = [];
  const { h, win, wc } = await shownPanel();
  await h.invoke(SIZE, wc, { width: 200, height: 200 });
  const from = win.calls.length;
  for (const value of [NaN, 300, "300", null, undefined, {}, [300, 300], true, { width: 300 }, { height: 300 },
    { width: "300", height: 300 }, { width: 300, height: NaN }, { width: Infinity, height: 300 }]) {
    await h.invoke(SIZE, wc, value);
  }
  assert.equal(fits(win, from).length, 0);
  assert.deepEqual(win.bounds, at(200, 200));
  // A report carrying more than the size passes on the size alone.
  const { registerDesktopAgentIpc } = require("../runtime/desktop-agent/ipc");
  const handlers = new Map();
  registerDesktopAgentIpc({
    ipcMain: { handle: (channel, fn) => handlers.set(channel, fn), on: () => {} },
    assertLocalDashboard: () => {},
    inputWatch: { watch: () => () => {} },
    agent: { isPanelContents: () => true, fitPanel: (size) => fitted.push(size) },
  });
  const frame = { url: `${BACKEND_URL}/desktop-agent` };
  const event = { sender: { mainFrame: frame }, senderFrame: frame };
  for (const value of [{ width: "1", height: 2 }, { width: 1, height: NaN }, { width: 1 }, null]) {
    assert.equal(await handlers.get(SIZE)(event, value), false);
  }
  assert.deepEqual(fitted, [], "the shell never hands the window a size that is not two numbers");
  assert.equal(await handlers.get(SIZE)(event, { width: 1, height: 2, x: 3, extra: "no" }), true);
  assert.deepEqual(fitted, [{ width: 1, height: 2 }]);
});

test("only the panel's own top document sets its size", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  const other = h.dashboard();
  const outsider = h.dashboard({ admit: false, url: "https://example.com/" });
  const from = win.calls.length;
  const size = { width: 160, height: 300 };
  for (const sender of [other, outsider, null]) await h.invoke(SIZE, sender, size);
  assert.equal(await h.handlers.get(SIZE)(h.eventFor(wc, { senderFrame: { url: `${BACKEND_URL}/frame` } }), size), false);
  assert.equal(await h.handlers.get(SIZE)(h.eventFor(wc, { senderFrame: null }), size), false);
  assert.equal(fits(win, from).length, 0);
  assert.deepEqual(win.bounds, at(PANEL_MAX_WIDTH, PANEL_MIN_HEIGHT));
  assert.ok(h.gated.includes(SIZE), "the report went through the local-dashboard gate");
  assert.equal(await h.invoke(SIZE, wc, size), true);
  assert.deepEqual(win.bounds, at(160, 300), "the panel itself is heard");
});

test("the window takes a size at once and answers once it has: the page animates its own surface", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  const from = win.calls.length;
  for (const [width, height] of [[160, 150], [480, 250], [200, 100]]) {
    assert.equal(await h.invoke(SIZE, wc, { width, height }), true);
    assert.deepEqual(win.bounds, at(width, height), "taken by the time the answer comes");
  }
  for (const call of fits(win, from)) assert.equal(call.length, 2, "never an animated setBounds");
  assert.equal(await h.invoke(SIZE, wc, { width: 200, height: 100 }), true, "a size the window has is taken too");
});

/** The panel's IPC alone, with a gate the test opens, and the sizes the window
 *  took. With *documents*, the panel names its document, so it pays the gate
 *  once per document; `gateCalls()` counts the gate's runs. */
function heldPanelIpc({ documents = false } = {}) {
  const { registerDesktopAgentIpc } = require("../runtime/desktop-agent/ipc");
  const handlers = new Map();
  const listeners = new Map();
  const held = [];
  const fitted = [];
  let calls = 0;
  const frame = { url: `${BACKEND_URL}/desktop-agent` };
  const panelContents = { mainFrame: frame };
  registerDesktopAgentIpc({
    ipcMain: { handle: (channel, fn) => handlers.set(channel, fn), on: (channel, fn) => listeners.set(channel, fn) },
    assertLocalDashboard: () => new Promise((resolve) => {
      calls += 1;
      held.push(resolve);
    }),
    inputWatch: { arrival: () => ({ arrived: 0, input: undefined }) },
    agent: {
      isPanelContents: (wc) => wc === panelContents,
      ...(documents ? { panelDocument: (wc) => (wc === panelContents ? 1 : null) } : {}),
      fitPanel: (size) => { fitted.push(size); },
      reportState: () => {},
    },
  });
  const event = (sender = panelContents) => ({ sender, senderFrame: sender.mainFrame });
  /** Opens every gate call waiting now, then lets the queue run on. */
  const open = async () => {
    for (let round = 0; round < 20; round += 1) {
      while (held.length) held.shift()();
      await new Promise((resolve) => setImmediate(resolve));
    }
  };
  return { handlers, listeners, fitted, event, open, gateCalls: () => calls };
}

test("a burst of sizes while the panel's calls wait costs one fit: the newest, and the older ones answer false", BOUNDED, async () => {
  const { handlers, fitted, event, open } = heldPanelIpc();
  // A state report holds the queue at the gate, as a slow port probe does.
  handlers.get("desktop-agent:state")(event(), { live: true, listening: false });
  const answers = [];
  const ask = (size, from) => {
    const index = answers.length;
    answers.push(undefined);
    handlers.get(SIZE)(from || event(), size).then((value) => { answers[index] = { value, fitted: fitted.length }; });
  };
  ask({ width: 160, height: 54 });
  ask({ width: 480, height: 200 });
  ask({ width: 480, height: 300 });
  // A size from anything but the panel's top document replaces nothing.
  const frame = { url: `${BACKEND_URL}/frame` };
  ask({ width: 120, height: 56 }, { sender: { mainFrame: frame }, senderFrame: frame });
  await open();
  assert.deepEqual(fitted, [{ width: 480, height: 300 }], "one resize for the burst, to the newest size");
  assert.deepEqual(answers.map((a) => a && a.value), [false, false, true, false]);
  assert.equal(answers[2].fitted, 1, "the newest answers only once the window took it");
});

test("a size that arrives while an older one is at the gate takes its place: the window never draws the older", BOUNDED, async () => {
  const { handlers, fitted, event, open } = heldPanelIpc();
  // The surface reached the capsule, and the done mark asks for more room at once.
  const shrink = handlers.get(SIZE)(event(), { width: 146, height: 56 });
  // The shrink's turn has begun: it is at the gate, so the grow queues for its own.
  await new Promise((resolve) => setImmediate(resolve));
  const grow = handlers.get(SIZE)(event(), { width: 320, height: 98 });
  await open();
  assert.deepEqual([await shrink, await grow], [false, true]);
  assert.deepEqual(fitted, [{ width: 320, height: 98 }], "the window goes from the island to the done mark");
});

test("a size that takes the place of one at the gate pays no gate of its own, and neither do the panel's later calls", BOUNDED, async () => {
  const { handlers, fitted, event, open, gateCalls } = heldPanelIpc({ documents: true });
  const shrink = handlers.get(SIZE)(event(), { width: 146, height: 56 });
  await new Promise((resolve) => setImmediate(resolve));
  const grow = handlers.get(SIZE)(event(), { width: 320, height: 98 });
  await open();
  assert.deepEqual([await shrink, await grow], [false, true]);
  assert.deepEqual(fitted, [{ width: 320, height: 98 }]);
  assert.equal(gateCalls(), 1, "one probe for the document");
  assert.equal(await handlers.get("desktop-agent:state")(event(), { live: true }), true);
  assert.equal(await handlers.get(SIZE)(event(), { width: 480, height: 300 }), true);
  assert.equal(gateCalls(), 1);
});

test("a size that arrives once the window took the one before waits for its own turn", BOUNDED, async () => {
  const { handlers, fitted, event, open } = heldPanelIpc();
  const first = handlers.get(SIZE)(event(), { width: 146, height: 56 });
  await open();
  const second = handlers.get(SIZE)(event(), { width: 320, height: 98 });
  await open();
  assert.deepEqual([await first, await second], [true, true]);
  assert.deepEqual(fitted, [{ width: 146, height: 56 }, { width: 320, height: 98 }]);
});

test("a size from anything but the panel's top document takes no place at the gate", BOUNDED, async () => {
  const { handlers, fitted, event, open } = heldPanelIpc();
  const first = handlers.get(SIZE)(event(), { width: 146, height: 56 });
  await new Promise((resolve) => setImmediate(resolve));
  const frame = { url: `${BACKEND_URL}/frame` };
  const other = handlers.get(SIZE)({ sender: { mainFrame: frame }, senderFrame: frame }, { width: 480, height: 300 });
  await open();
  assert.deepEqual([await first, await other], [true, false]);
  assert.deepEqual(fitted, [{ width: 146, height: 56 }]);
});

test("the window's shadow is drawn again after each fit on macOS, a size it already has included", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  const from = win.calls.length;
  await h.invoke(SIZE, wc, { width: 160, height: 210 });
  assert.deepEqual(win.calls.slice(from).map(([name]) => name), ["setBounds", "invalidateShadow"]);
  // The surface can change shape inside a window that keeps its size.
  const again = win.calls.length;
  await h.invoke(SIZE, wc, { width: 160, height: 210 });
  assert.deepEqual(win.calls.slice(again).map(([name]) => name), ["invalidateShadow"]);
});

test("the panel shown again keeps the page's size, at the top center of the display under the pointer", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  await h.invoke(SIZE, wc, { width: 160, height: 240 });
  await h.send("desktop-agent:hide", wc);
  h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  assert.equal(win.visible, true);
  assert.deepEqual(win.bounds, at(160, 240));
});

test("a display added, removed or changed while the panel shows places it again under the pointer, at its size", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  await h.invoke(SIZE, wc, { width: 160, height: 240 });
  // Undocked: only the built-in display is left, and the pointer is on it.
  const builtIn = { x: 0, y: 38, width: 1512, height: 944 };
  const on = (area, width, height) => ({ x: Math.round(area.x + (area.width - width) / 2), y: area.y + 8, width, height });
  for (const name of ["display-removed", "display-added", "display-metrics-changed"]) {
    h.screen.workArea = { ...builtIn, y: builtIn.y + (name === "display-metrics-changed" ? 10 : 0) };
    h.screen.pointer = { x: 700, y: 400 };
    h.screen.emit(name);
    assert.deepEqual(win.bounds, on(h.screen.workArea, 160, 240), name);
  }
  // A later fit keeps the new display's top edge and center.
  await h.invoke(SIZE, wc, { width: 480, height: 300 });
  assert.deepEqual(win.bounds, on(h.screen.workArea, 480, 300));
  // Hidden, it waits for the next show, which places it under the pointer anyway.
  await h.send("desktop-agent:hide", wc);
  const from = win.calls.length;
  h.screen.workArea = { x: 1440, y: 25, width: 1920, height: 1055 };
  h.screen.emit("display-added");
  assert.equal(fits(win, from).length, 0);
  h.agent.dispose();
  for (const name of ["display-removed", "display-added", "display-metrics-changed"]) {
    assert.equal(h.screen.listenerCount(name), 0, `${name} is no longer watched once disposed`);
  }
});

test("off macOS a fit draws no shadow", () => {
  const { FakeBrowserWindow, made } = fakeBrowserWindowClass();
  const panel = createPanelWindow({
    BrowserWindow: FakeBrowserWindow,
    screen: { getCursorScreenPoint: () => ({ x: 0, y: 0 }), getDisplayNearestPoint: () => ({ workArea: { x: 0, y: 0, width: 1440, height: 900 } }) },
    platform: "linux",
    backendUrl: BACKEND_URL,
    preloadPath: "/p.js",
    mintLocalToken: async () => "",
    isLocalSurface: () => true,
    admitLocalSurface: () => () => {},
  });
  panel.show();
  assert.equal(panel.fitSize({ width: 160, height: 200 }), true);
  const win = made[0];
  assert.deepEqual(win.calls.filter(([name]) => name === "setBounds").at(-1), [
    "setBounds", { x: 640, y: 8, width: 160, height: 200 },
  ]);
  assert.equal(win.calls.some(([name]) => name === "invalidateShadow"), false);
  assert.equal(panel.fitSize({ width: "160", height: 200 }), false);
  assert.equal(panel.fitSize({ width: 160, height: 200 }), false, "the same size moves nothing");
  panel.dispose();
  assert.equal(panel.fitSize({ width: 300, height: 300 }), false, "no window, nothing to fit");
});
