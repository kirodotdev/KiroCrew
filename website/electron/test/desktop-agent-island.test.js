"use strict";

// The desktop agent panel's size (runtime/desktop-agent/panel-window.js
// `fitSize`, over ipc.js `desktop-agent:panel-size`): the page measures what
// it shows (the icon, and the pill beside it) and reports
// its width and height, and the window takes them clamped, whole pixels
// rounded up: the width to [PANEL_MIN_WIDTH, PANEL_MAX_WIDTH] and the height
// to [PANEL_MIN_HEIGHT, PANEL_MAX_HEIGHT], the orb of a page from before it grew the
// least of both. The top-left corner, the orb's spot (panel-placement.js), never
// moves: every face grows right and down from the orb. The window takes a
// size at once (the page animates its
// own surface inside it) and answers once it has, so the page grows its
// surface only into room the window has. Anything but two finite numbers,
// and a report from anything but the panel's own top document, changes
// nothing and answers false.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const { BACKEND_URL, BOUNDED, fakeBrowserWindowClass, fakeWebContents, harness } = require("./desktop-agent-test-helpers");
const {
  clampPanelSize, createPanelWindow, panelBounds, DISPLAY_EVENTS,
  PANEL_FIRST_SIZE, PANEL_MAX_HEIGHT, PANEL_MAX_WIDTH, PANEL_MIN_HEIGHT, PANEL_MIN_WIDTH, PANEL_ORB_SIZE,
} = require("../runtime/desktop-agent/panel-window");
const { SUGGESTED_HOTKEY } = require("../runtime/desktop-agent/hotkey");
const { ICON_SIZE_KEY } = require("../runtime/desktop-agent/index");

const SIZE = "desktop-agent:panel-size";
/** The harness pointer's display: 1920 wide from x 1440, its menu bar 25 tall.
 *  The orb is centered on it, 8 under the menu bar. */
const LEFT = 1440 + 1920 / 2 - PANEL_ORB_SIZE / 2;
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
/** The bounds a size takes on the harness display: the top-left corner fixed. */
const at = (width, height) => ({ x: LEFT, y: TOP, width, height });

test("the size clamp: whole pixels rounded up, each dimension within its min and max", () => {
  assert.deepEqual([PANEL_MIN_WIDTH, PANEL_MAX_WIDTH, PANEL_MIN_HEIGHT, PANEL_MAX_HEIGHT], [36, 584, 36, 360]);
  assert.equal(PANEL_ORB_SIZE, 112);
  assert.deepEqual(PANEL_FIRST_SIZE, { width: 112, height: 112 }, "the first size is the orb");
  const cases = [
    [{ width: 36, height: 36 }, { width: 36, height: 36 }],
    [{ width: 35.2, height: 35.2 }, { width: 36, height: 36 }],
    [{ width: 70, height: 36 }, { width: 70, height: 36 }],
    [{ width: 340, height: 36 }, { width: 340, height: 36 }],
    [{ width: 160, height: 140 }, { width: 160, height: 140 }],
    [{ width: 160.2, height: 120.2 }, { width: 161, height: 121 }],
    [{ width: 35, height: 35 }, { width: 36, height: 36 }],
    [{ width: 0, height: 0 }, { width: 36, height: 36 }],
    [{ width: -40, height: -40 }, { width: 36, height: 36 }],
    [{ width: 339.5, height: 359.5 }, { width: 340, height: 360 }],
    [{ width: 341, height: 361 }, { width: 341, height: 360 }],
    [{ width: 584, height: 54 }, { width: 584, height: 54 }],
    [{ width: 585, height: 54 }, { width: 584, height: 54 }],
    [{ width: 10_000, height: 10_000 }, { width: 584, height: 360 }],
    [{ width: 200, height: 10_000 }, { width: 200, height: 360 }],
    [{ width: 10_000, height: 100 }, { width: 584, height: 100 }],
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

test("the page draws the orb at the size the shell centers it at", () => {
  const css = fs.readFileSync(path.join(__dirname, "../../src/pages/desktop-agent/desktopAgentIsland.css"), "utf8");
  const zoom = Number(css.match(/--da-orb-zoom: ([\d.]+);/)[1]);
  assert.equal(css.includes("--da-orb: calc(36px * var(--da-orb-zoom));"), true);
  assert.equal(Math.round(36 * zoom * 1000) / 1000, PANEL_ORB_SIZE);
});

/** The bounds of a size with an orb of *orb*, centered on the harness display. */
const around = (orb, width, height) => ({ x: 1440 + 1920 / 2 - orb / 2, y: TOP, width, height });

test("the panel opens as large as the orb the person chose, before its page told a size", BOUNDED, async () => {
  const { win } = await shownPanel({ storeValues: { [ICON_SIZE_KEY]: 200 } });
  assert.deepEqual(win.bounds, around(200, 200, 200));
});

test("a new size of the orb keeps its middle and its top, and any size at that one keeps the corner", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  for (const [orb, width, height] of [[224, 584, 360], [224, 224, 224], [180, 180, 180], [180, 540, 200], [36, 36, 44]]) {
    assert.equal(await h.invoke(SIZE, wc, { width, height, icon: orb }), true);
    assert.deepEqual(win.bounds, around(orb, width, height), `${orb}: ${width} by ${height}`);
  }
  // On the display the panel is on, not the one the pointer went to.
  h.screen.others = [h.screen.underPointer()];
  Object.assign(h.screen, { id: 3, bounds: { x: 0, y: 0, width: 1440, height: 900 }, workArea: { x: 0, y: 25, width: 1440, height: 875 } });
  await h.invoke(SIZE, wc, { width: 120, height: 120, icon: 120 });
  assert.deepEqual(win.bounds, around(120, 120, 120));
});

test("a page that says no size of the orb, or a wrong one, is placed for the usual one", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel({ storeValues: { [ICON_SIZE_KEY]: 200 } });
  for (const icon of [undefined, 12, 5000, "200", NaN]) {
    await h.invoke(SIZE, wc, { width: 392, height: 112, icon });
    assert.deepEqual(win.bounds, at(392, 112), String(icon));
  }
});

test("each step of a drag draws the shadow again, and moves no window", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  const room = { width: 584, height: 360, icon: 224 };
  await h.invoke(SIZE, wc, room);
  const from = win.calls.length;
  await h.invoke(SIZE, wc, room);
  await h.invoke(SIZE, wc, room);
  assert.deepEqual(win.calls.slice(from).map(([name]) => name), ["invalidateShadow", "invalidateShadow"]);
});

test("a page from before the orb grew has a window as small as its own orb", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  await h.invoke(SIZE, wc, { width: 36, height: 36 });
  assert.deepEqual(win.bounds, at(36, 36), "at the same corner, with no room beside it that takes clicks");
});

test("a size is placed with its top-left corner at the orb's spot: it grows right and down", () => {
  const area = { x: 0, y: 32, width: 1512, height: 950 };
  const origin = { x: 738, y: 40 };
  assert.deepEqual(panelBounds(area, origin), { x: 738, y: 40, width: 112, height: 112 }, "the orb before the page told a size");
  for (const [width, height] of [[112, 112], [36, 36], [266, 112], [392, 112], [472, 112], [472, 160], [472, 360]]) {
    assert.deepEqual(panelBounds(area, origin, { width, height }), { x: 738, y: 40, width, height }, `${width}x${height}`);
  }
  assert.deepEqual(panelBounds({ x: -1920, y: 25, width: 1920, height: 1055 }, { x: -978, y: 33 }, { width: 161, height: 56 }), {
    x: -978, y: 33, width: 161, height: 56,
  });
  // Never wider than a small work area nor past its right edge, and only as
  // tall as the room under the orb's spot: a face too wide for the room right of the orb moves left only as far
  // as that edge needs.
  const small = { x: 0, y: 0, width: 400, height: 300 };
  assert.deepEqual(panelBounds(small, { x: 182, y: 33 }, { width: 200, height: 100 }), { x: 182, y: 33, width: 200, height: 100 });
  assert.deepEqual(panelBounds(small, { x: 182, y: 33 }, { width: 340, height: 100 }), { x: 60, y: 33, width: 340, height: 100 });
  assert.deepEqual(panelBounds(small, { x: 182, y: 33 }, { width: 340, height: 360 }), { x: 60, y: 33, width: 340, height: 267 });
  assert.deepEqual(panelBounds({ x: 0, y: 0, width: 200, height: 20 }, { x: 82, y: 8 }, { width: 340, height: 36 }), {
    x: 0, y: 8, width: 200, height: 12,
  });
});

test("the panel takes the page's size, clamped, with its top-left corner where it was", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  assert.deepEqual(win.bounds, at(PANEL_ORB_SIZE, PANEL_ORB_SIZE), "the orb until the page says more");
  const from = win.calls.length;
  await h.invoke(SIZE, wc, { width: 70, height: 36 });
  assert.deepEqual(win.bounds, at(70, 36), "the orb and Stop");
  await h.invoke(SIZE, wc, { width: 160, height: 140 });
  assert.deepEqual(win.bounds, at(160, 140));
  await h.invoke(SIZE, wc, { width: 340, height: 300 });
  assert.deepEqual(win.bounds, at(340, 300), "the opened island");
  await h.invoke(SIZE, wc, { width: 900, height: 900 });
  assert.deepEqual(win.bounds, at(PANEL_MAX_WIDTH, PANEL_MAX_HEIGHT));
  await h.invoke(SIZE, wc, { width: 12, height: 12 });
  assert.deepEqual(win.bounds, at(PANEL_MIN_WIDTH, PANEL_MIN_HEIGHT));
  await h.invoke(SIZE, wc, { width: 160.4, height: 96.4 });
  assert.deepEqual(win.bounds, at(161, 97));
  for (const [, bounds] of fits(win, from)) {
    assert.equal(bounds.y, TOP, "the top edge stays fixed");
    assert.equal(bounds.x, LEFT, "the left edge stays fixed: the face grows to the right");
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
    agent: { isPanelContents: () => true, fitPanel: (size) => { fitted.push(size); } },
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
  assert.deepEqual(win.bounds, at(PANEL_ORB_SIZE, PANEL_ORB_SIZE));
  assert.ok(h.gated.includes(SIZE), "the report went through the local-dashboard gate");
  assert.equal(await h.invoke(SIZE, wc, size), true);
  assert.deepEqual(win.bounds, at(160, 300), "the panel itself is heard");
});

test("the window takes a size at once and answers once it has: the page animates its own surface", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  const from = win.calls.length;
  for (const [width, height] of [[160, 150], [340, 250], [200, 100]]) {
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

test("the panel shown again keeps the page's size, with the orb at the top center of the display under the pointer", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  await h.invoke(SIZE, wc, { width: 160, height: 240 });
  await h.send("desktop-agent:hide", wc);
  h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  assert.equal(win.visible, true);
  assert.deepEqual(win.bounds, at(160, 240));
});

test("a display added, removed or changed while the panel shows keeps it on its display while that display is there", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  await h.invoke(SIZE, wc, { width: 160, height: 240 });
  // The pointer moved to the built-in display; the panel's display is still there.
  const external = h.screen.underPointer();
  Object.assign(h.screen, {
    id: 1,
    internal: true,
    bounds: { x: 0, y: 0, width: 1512, height: 982 },
    workArea: { x: 0, y: 32, width: 1512, height: 950 },
    pointer: { x: 700, y: 400 },
    others: [external],
  });
  for (const name of DISPLAY_EVENTS) {
    h.screen.emit(name);
    assert.deepEqual(win.bounds, at(160, 240), `${name}: it stays where it is`);
  }
  // Its display changed resolution: placed again on it, the orb at its new center.
  h.screen.others = [{
    ...external,
    bounds: { x: 1512, y: 0, width: 2560, height: 1440 },
    workArea: { x: 1512, y: 30, width: 2560, height: 1410 },
  }];
  await new Promise((resolve) => setImmediate(resolve));
  wc.sent.length = 0;
  h.screen.emit("display-metrics-changed");
  assert.deepEqual(win.bounds, { x: 1512 + 1280 - PANEL_ORB_SIZE / 2, y: 30 + 8, width: 160, height: 240 });
  // A move at the same size tells the page nothing, so the shell does.
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(wc.sent, [["desktop-agent:panel-shown"]]);
  // Undocked: its display is gone, so it goes to the display under the pointer.
  h.screen.others = [];
  h.screen.emit("display-removed");
  const builtInOrb = { x: 1512 / 2 - PANEL_ORB_SIZE / 2, y: 32 + 8 };
  assert.deepEqual(win.bounds, { ...builtInOrb, width: 160, height: 240 });
  // A later fit keeps the new display's top-left corner.
  await h.invoke(SIZE, wc, { width: 340, height: 300 });
  assert.deepEqual(win.bounds, { ...builtInOrb, width: 340, height: 300 });
  // The menu bar hides (a full-screen app): the height it had keeps the orb under where it was.
  h.screen.workArea = { x: 0, y: 0, width: 1512, height: 982 };
  h.screen.emit("display-metrics-changed");
  assert.deepEqual(win.bounds, { ...builtInOrb, width: 340, height: 300 });
  // Hidden, it waits for the next show, which places it under the pointer anyway.
  await h.send("desktop-agent:hide", wc);
  const from = win.calls.length;
  h.screen.emit("display-added");
  assert.equal(fits(win, from).length, 0);
  h.agent.dispose();
  for (const name of DISPLAY_EVENTS) {
    assert.equal(h.screen.listenerCount(name), 0, `${name} is no longer watched once disposed`);
  }
});

test("a display change on a screen that cannot list its displays places a shown panel under the pointer", () => {
  const { FakeBrowserWindow, made } = fakeBrowserWindowClass();
  const listeners = new Map();
  let display = { id: 7, bounds: { x: 0, y: 0, width: 1440, height: 900 }, workArea: { x: 0, y: 25, width: 1440, height: 875 } };
  const panel = createPanelWindow({
    BrowserWindow: FakeBrowserWindow,
    screen: {
      getCursorScreenPoint: () => ({ x: 0, y: 0 }),
      getDisplayNearestPoint: () => display,
      on: (name, fn) => listeners.set(name, fn),
    },
    platform: "darwin",
    backendUrl: BACKEND_URL,
    preloadPath: "/p.js",
    mintLocalToken: async () => "",
    isLocalSurface: () => true,
    admitLocalSurface: () => () => {},
  });
  panel.show();
  assert.deepEqual(made[0].bounds, { x: 720 - PANEL_ORB_SIZE / 2, y: 33, width: PANEL_ORB_SIZE, height: PANEL_ORB_SIZE });
  display = { id: 8, bounds: { x: 1440, y: 0, width: 1920, height: 1080 }, workArea: { x: 1440, y: 30, width: 1920, height: 1050 } };
  listeners.get("display-removed")({});
  assert.deepEqual(made[0].bounds, { x: 1440 + 960 - PANEL_ORB_SIZE / 2, y: 38, width: PANEL_ORB_SIZE, height: PANEL_ORB_SIZE });
  panel.dispose();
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
  // A display with no menu bar seen: the orb under where one would be.
  assert.deepEqual(win.calls.filter(([name]) => name === "setBounds").at(-1), [
    "setBounds", { x: 720 - PANEL_ORB_SIZE / 2, y: 25 + 8, width: 160, height: 200 },
  ]);
  assert.equal(win.calls.some(([name]) => name === "invalidateShadow"), false);
  assert.equal(panel.fitSize({ width: "160", height: 200 }), false);
  assert.equal(panel.fitSize({ width: 160, height: 200 }), false, "the same size moves nothing");
  panel.dispose();
  assert.equal(panel.fitSize({ width: 300, height: 300 }), false, "no window, nothing to fit");
});

for (const [zoom, orb, card] of [[1.5, 168, { width: 510, height: 300 }], [0.8, 90, { width: 272, height: 160 }]]) {
  test(`at ${zoom * 100}% the window holds the page's CSS pixels as they are drawn, with the orb centered`, BOUNDED, async () => {
    const { h, win, wc } = await shownPanel();
    wc.zoom = zoom;
    assert.equal(await h.invoke(SIZE, wc, { width: PANEL_ORB_SIZE, height: PANEL_ORB_SIZE }), true);
    const x = Math.round(1440 + 1920 / 2 - orb / 2);
    assert.deepEqual(win.bounds, { x, y: TOP, width: orb, height: orb });
    assert.equal(await h.invoke(SIZE, wc, { width: 340, height: 200 }), true);
    assert.deepEqual(win.bounds, { x, y: TOP, ...card }, "the corner stays");
    // The page tells the same size again as the zoom changes.
    wc.zoom = 1;
    assert.equal(await h.invoke(SIZE, wc, { width: 340, height: 200 }), true);
    assert.deepEqual(win.bounds, at(340, 200));
    // Hidden while it changes: the next show places it at the zoom it has.
    await h.send("desktop-agent:hide", wc);
    wc.zoom = zoom;
    h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
    assert.deepEqual(win.bounds, { x, y: TOP, ...card });
  });
}

test("a display that holds less than the size at the page's zoom answers the room in CSS pixels", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  wc.zoom = 3;
  assert.equal(await h.invoke(SIZE, wc, { width: 340, height: 100 }), true);
  const room = await h.invoke(SIZE, wc, { width: 340, height: 360 });
  assert.equal(room.width, 340);
  assert.equal(room.height, Math.floor(win.bounds.height / 3));
  assert.equal(win.bounds.y, TOP, "the orb stays under the menu bar");
  assert.ok(room.height < 360 && win.bounds.height < 1080, JSON.stringify(room));
});

// --- the clear corners --------------------------------------------------------

const PASS = "desktop-agent:pass-clicks";
const passes = (win) => win.calls.filter(([name]) => name === "setIgnoreMouseEvents").map(([, ...args]) => args);

test("clicks pass through while the page says the pointer is over a clear corner, and the moves still reach it", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  await h.send(PASS, wc, true);
  await h.send(PASS, wc, true);
  assert.deepEqual(passes(win), [[true, { forward: true }]], "set once");
  await h.send(PASS, wc, "yes");
  assert.deepEqual(passes(win).at(-1), [false], "only a literal true passes them");
});

test("a page that is not the panel's cannot make its clicks pass", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  await h.send(PASS, fakeWebContents(), true);
  h.listeners.get(PASS)({ sender: wc, senderFrame: { url: `${BACKEND_URL}/frame` } }, true);
  assert.deepEqual(passes(win), []);
});

test("a panel that hid, or whose document went, takes its clicks again", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  await h.send(PASS, wc, true);
  await h.send("desktop-agent:hide", wc);
  assert.deepEqual(passes(win).at(-1), [false]);
  h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  await h.send(PASS, wc, true);
  wc.emit("did-start-navigation", {}, `${BACKEND_URL}/desktop-agent`, false, true);
  assert.deepEqual(passes(win).at(-1), [false]);
});
