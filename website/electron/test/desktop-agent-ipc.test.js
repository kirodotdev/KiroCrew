"use strict";

// The desktop agent's IPC channels (runtime/desktop-agent/ipc.js) and its
// microphone owner (mic-owner.js): every channel refuses a sender outside the
// local dashboard and a frame inside it, the panel's own sends are honored only
// from the panel and in order, the setup step asks macOS for the microphone
// only from a real click, and a mic claim tells every other dashboard document
// to stop its voice input.

const { test } = require("node:test");
const assert = require("node:assert/strict");

const { BACKEND_URL, BOUNDED, fakeWebContents, harness } = require("./desktop-agent-test-helpers");
const { registerDesktopAgentIpc, refusedConfig } = require("../runtime/desktop-agent/ipc");
const { createMicOwner, MIC_STATUSES } = require("../runtime/desktop-agent/mic-owner");
const { SUGGESTED_HOTKEY } = require("../runtime/desktop-agent/hotkey");
const { TRAY_FACES } = require("../runtime/desktop-agent/tray-face");
const { ENABLED_KEY, HOTKEY_KEY, ICON_SIZE_KEY } = require("../runtime/desktop-agent/index");

const INVOKES = {
  "desktop-agent:get-config": { args: [], refusal: refusedConfig() },
  "desktop-agent:set-config": {
    args: [{ enabled: true, hotkey: SUGGESTED_HOTKEY }],
    refusal: { ok: false, error: "unavailable" },
  },
  "desktop-agent:mic-status": { args: [], refusal: "unknown" },
  "desktop-agent:ask-mic": { args: [], refusal: { granted: false, error: "unavailable" } },
  "desktop-agent:open-ask-app": { args: [], refusal: false },
  "desktop-agent:panel-size": { args: [{ width: 160, height: 120 }], refusal: false },
  "desktop-agent:state": { args: [{ live: true, listening: false }], refusal: false },
  "desktop-agent:is-panel-shown": { args: [], refusal: false },
  "desktop-agent:press-again": { args: [], refusal: false },
  "desktop-agent:pointer-at": { args: [], refusal: null },
  "desktop-agent:open-in-app": { args: [{ route: "/chat?sid=login" }], refusal: null },
};
const SENDS = [
  "desktop-agent:hide", "desktop-agent:give-keys", "desktop-agent:pass-clicks", "desktop-agent:claim-mic", "desktop-agent:keep-icon-size",
];
/** Asked synchronously, so always answered. */
const ICON_SIZE = "desktop-agent:icon-size";
const STATE = "desktop-agent:state";

const click = (wc, type = "mouseDown") => wc.emit("input-event", {}, { type });

/** A panel that is shown and has loaded, and the harness around it. */
async function withPanel(options) {
  const h = harness(options);
  assert.deepEqual(
    await h.invoke("desktop-agent:set-config", h.dashboard(), { enabled: true, hotkey: SUGGESTED_HOTKEY }),
    { ok: true, error: "" },
  );
  h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  const panel = h.panel();
  await panel.webContents.loaded;
  panel.webContents.emit("did-finish-load");
  return { h, panel, wc: panel.webContents };
}

test("the owner registers exactly the contract's channels", () => {
  const h = harness();
  assert.deepEqual([...h.handlers.keys()].sort(), Object.keys(INVOKES).sort());
  assert.deepEqual([...h.listeners.keys()].sort(), [...SENDS, ICON_SIZE].sort());
});

test("every invoke refuses a sender outside the local dashboard with its own no, and changes nothing", BOUNDED, async () => {
  const h = harness({ micStatus: "granted" });
  const outsider = h.dashboard({ admit: false, url: "https://example.com/" });
  click(outsider);
  for (const [channel, { args, refusal }] of Object.entries(INVOKES)) {
    assert.deepEqual(await h.invoke(channel, outsider, ...args), refusal, channel);
    assert.ok(h.gated.includes(channel), `${channel} went through the gate`);
  }
  assert.deepEqual(await h.handlers.get("desktop-agent:get-config")({}), refusedConfig(), "no sender at all");
  assert.deepEqual(await h.handlers.get("desktop-agent:get-config")(undefined), refusedConfig());
  assert.deepEqual(h.store.writes, []);
  assert.equal(h.globalShortcut.registered.size, 0);
  assert.deepEqual(h.asks, []);
});

test("every invoke refuses a frame inside a dashboard window", BOUNDED, async () => {
  const h = harness({ micStatus: "granted" });
  const settings = h.dashboard();
  click(settings);
  const frame = { url: `${BACKEND_URL}/frame` };
  for (const [channel, { args, refusal }] of Object.entries(INVOKES)) {
    const answer = await h.handlers.get(channel)(h.eventFor(settings, { senderFrame: frame }), ...args);
    assert.deepEqual(answer, refusal, channel);
    const none = await h.handlers.get(channel)(h.eventFor(settings, { senderFrame: null }), ...args);
    assert.deepEqual(none, refusal, `${channel} without a frame`);
  }
  assert.deepEqual(h.store.writes, []);
  assert.equal(h.globalShortcut.registered.size, 0);
});

test("every send and the state are ignored from outside the dashboard, from a frame, and from a dashboard window that is not the panel", BOUNDED, async () => {
  const { h, panel, wc } = await withPanel();
  const other = h.dashboard();
  const outsider = h.dashboard({ admit: false, url: "https://example.com/" });
  const frameEvent = h.eventFor(wc, { senderFrame: { url: `${BACKEND_URL}/frame` } });
  for (const sender of [outsider, other, null]) {
    for (const channel of SENDS) await h.send(channel, sender, { live: true, listening: true });
    assert.equal(await h.invoke(STATE, sender, { live: true, listening: true }), false, "a state not taken answers false");
  }
  for (const channel of SENDS) await h.listeners.get(channel)(frameEvent, { live: true });
  assert.equal(await h.handlers.get(STATE)(frameEvent, { live: true }), false);
  assert.equal(panel.visible, true, "hide from anyone but the panel does nothing");
  assert.equal(h.agent.trayItems().length, 1, "a state from anyone but the panel does nothing");
  assert.deepEqual(other.sent, [], "a claim from anyone but the panel stops nobody");
  assert.deepEqual(wc.sent.map(([channel]) => channel), ["desktop-agent:shortcut"], "only the press reached the panel");
});

test("the panel's own sends are honored, and its state is answered true once applied", BOUNDED, async () => {
  const { h, panel, wc } = await withPanel();
  const other = h.dashboard();
  assert.equal(await h.invoke(STATE, wc, { live: true, listening: true }), true);
  assert.equal(h.agent.trayItems().length, 2);
  await h.send("desktop-agent:claim-mic", wc);
  assert.deepEqual(other.sent, [["desktop-agent:stop-other-voice"]]);
  await h.send("desktop-agent:hide", wc);
  assert.equal(panel.visible, false);
});

test("an open in the app is the panel's alone and answers whether the window showed it", BOUNDED, async () => {
  const opens = [];
  let shows = true;
  const openInApp = (request) => {
    opens.push(request);
    return shows;
  };
  const { h, wc } = await withPanel({ openInApp, run: "running" });
  const other = h.dashboard();
  const outsider = h.dashboard({ admit: false, url: "https://example.com/" });
  const OPEN = "desktop-agent:open-in-app";
  const request = { id: "o1", route: "/chat?sid=login" };
  for (const sender of [outsider, other, null]) {
    // null, not false: a page that is not the panel leaves the answer to the panel.
    assert.equal(await h.invoke(OPEN, sender, request), null);
  }
  const frameEvent = h.eventFor(wc, { senderFrame: { url: `${BACKEND_URL}/frame` } });
  assert.equal(await h.handlers.get(OPEN)(frameEvent, request), null);
  assert.deepEqual(opens, [], "nothing but the panel's top document opens anything");
  assert.equal(await h.invoke(OPEN, wc, request), true);
  shows = false;
  assert.equal(await h.invoke(OPEN, wc, { id: "o2", route: "/settings" }), false);
  assert.deepEqual(opens, [request, { id: "o2", route: "/settings" }]);
});

test("an open the gateway no longer allows, or cannot be asked about, opens nothing", BOUNDED, async () => {
  const OPEN = "desktop-agent:open-in-app";
  const request = { id: "o1", route: "/chat?sid=login" };
  for (const run of ["paused", "stopped", "idle"]) {
    const opened = [];
    const { h, wc } = await withPanel({ run, openInApp: (asked) => opened.push(asked) > 0 });
    assert.equal(await h.invoke(OPEN, wc, request), false, run);
    assert.deepEqual(opened, [], run);
  }
  // The person pauses while the open waits: the gateway is asked at the open's own turn.
  const opens = [];
  const { h, wc } = await withPanel({ run: "running", openInApp: (asked) => opens.push(asked) > 0 });
  h.gateway.hold();
  const paused = h.invoke(OPEN, wc, request);
  const read = await h.gateway.next();
  assert.equal(`${read.method} ${read.url.pathname}`, "GET /api/computer-use/desktop-agent");
  assert.equal(read.url.searchParams.get("open"), "o1", "asked about this very open");
  read.respond({ body: { run: { state: "running" }, open: false } });
  assert.equal(await paused, false);
  const lost = h.invoke(OPEN, wc, request);
  (await h.gateway.next()).fail();
  assert.equal(await lost, false);
  assert.deepEqual(opens, []);
  const going = h.invoke(OPEN, wc, request);
  (await h.gateway.next()).respond({ body: { run: { state: "running" }, open: true } });
  assert.equal(await going, true);
  assert.deepEqual(opens, [request]);
});

test("an open that names no id is asked about none and opens nothing", BOUNDED, async () => {
  const opens = [];
  const { h, wc } = await withPanel({ run: "running", openInApp: (asked) => opens.push(asked) > 0 });
  for (const id of [undefined, "", 7]) {
    assert.equal(await h.invoke("desktop-agent:open-in-app", wc, { id, route: "/chat?sid=login" }), false);
  }
  assert.deepEqual(opens, []);
});

test("without an opener, or with one that throws, an open from the panel answers false", BOUNDED, async () => {
  for (const options of [{ run: "running" }, { run: "running", openInApp: () => { throw new Error("gone"); } }]) {
    const { h, wc } = await withPanel(options);
    assert.equal(await h.invoke("desktop-agent:open-in-app", wc, { id: "o1", route: "/chat?sid=a" }), false);
  }
});

test("a malformed state is ignored and answers false", BOUNDED, async () => {
  const { h, wc } = await withPanel();
  assert.equal(await h.invoke(STATE, wc, { live: true }), true);
  for (const state of [null, undefined, "live", 1, true]) {
    assert.equal(await h.invoke(STATE, wc, state), false, String(state));
    assert.equal(h.agent.trayItems().length, 2, String(state));
  }
  // Only a true live is live.
  assert.equal(await h.invoke(STATE, wc, { live: "true" }), true);
  assert.equal(h.agent.trayItems().length, 1);
});

test("the state's menu bar face is one of a closed list; any other is rest", BOUNDED, async () => {
  const { h } = await withPanel();
  const panel = h.panel();
  const wc = panel.webContents;
  const faces = [];
  const put = async (state) => {
    assert.equal(await h.invoke(STATE, wc, state), true, JSON.stringify(state));
    faces.push(h.trayFaces().at(-1));
  };
  // Each face of the list once, rest last so the unknown ones below start from
  // a face other than rest.
  const order = [...TRAY_FACES.filter((face) => face !== "rest"), "rest"];
  for (const tray of order) await put({ live: true, tray });
  assert.deepEqual(faces, order);
  await put({ live: false, tray: "done" });
  faces.length = 0;
  for (const tray of [undefined, "Done", "working", "unknown", 3, null, { face: "done" }]) {
    await put({ live: true, tray });
    await put({ live: false, tray });
  }
  assert.deepEqual(faces, Array.from({ length: 14 }, () => "rest"));
  // A face from anyone but the panel puts nothing on the item.
  const before = h.trayFaces().length;
  assert.equal(await h.invoke(STATE, h.dashboard(), { live: false, tray: "done" }), false);
  assert.equal(h.trayFaces().length, before);
});

test("the panel's sends apply in the order they arrived, whatever the gate's timing", BOUNDED, async () => {
  const applied = [];
  const handlers = new Map();
  const listeners = new Map();
  const panel = fakeWebContents();
  const gates = [];
  let onGate = null;
  const gateCalled = (i) => (gates.length > i
    ? Promise.resolve()
    : new Promise((resolve) => { onGate = resolve; }));
  registerDesktopAgentIpc({
    ipcMain: { handle: (c, fn) => handlers.set(c, fn), on: (c, fn) => listeners.set(c, fn) },
    // Each check waits until the test answers it.
    assertLocalDashboard: () => new Promise((resolve) => {
      gates.push(resolve);
      if (onGate) {
        onGate();
        onGate = null;
      }
    }),
    inputWatch: { arrival: () => ({ arrived: 0, input: undefined }) },
    agent: {
      reportState: (state) => applied.push(state.live ? "live" : "idle"),
      hidePanel: () => applied.push("hide"),
      claimMic: () => applied.push("claim"),
      isPanelContents: (wc) => wc === panel,
    },
  });
  const event = { sender: panel, senderFrame: panel.mainFrame };
  const turns = [
    handlers.get(STATE)(event, { live: true }),
    listeners.get("desktop-agent:claim-mic")(event),
    handlers.get(STATE)(event, { live: false }),
    listeners.get("desktop-agent:hide")(event),
  ];
  await gateCalled(0);
  // One macrotask turn drains every microtask: a later send that did not wait
  // its turn would have reached the gate by now.
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(gates.length, 1, "a later send's check waits for the earlier one");
  for (let i = 0; i < turns.length; i += 1) {
    await gateCalled(i);
    gates[i]();
    await turns[i];
  }
  assert.deepEqual(applied, ["live", "claim", "idle", "hide"]);
  assert.deepEqual(await Promise.all(turns), [true, true, true, true], "each answers once applied");
});

test("a gate or an owner that fails answers the channel's no and never rejects", BOUNDED, async () => {
  const handlers = new Map();
  const listeners = new Map();
  const lines = [];
  const sender = fakeWebContents();
  registerDesktopAgentIpc({
    ipcMain: { handle: (c, fn) => handlers.set(c, fn), on: (c, fn) => listeners.set(c, fn) },
    assertLocalDashboard: async () => {},
    inputWatch: { arrival: () => { throw new Error("watch gone"); } },
    agent: {
      getConfig: () => { throw new Error("store gone"); },
      setConfig: async () => { throw new Error("store gone"); },
      micStatus: () => { throw new Error("prefs gone"); },
      askMic: async () => { throw new Error("prefs gone"); },
      reportState: () => { throw new Error("tray gone"); },
      hidePanel: () => { throw new Error("panel gone"); },
      claimMic: () => { throw new Error("list gone"); },
      isPanelContents: () => true,
    },
    log: (line) => lines.push(line),
  });
  const event = { sender, senderFrame: sender.mainFrame };
  for (const [channel, { args, refusal }] of Object.entries(INVOKES)) {
    // The panel itself asks here, so its failed open is a no (false), not "ask the panel".
    const no = channel === "desktop-agent:open-in-app" ? false : refusal;
    assert.deepEqual(await handlers.get(channel)(event, ...args), no, channel);
  }
  for (const channel of SENDS) await listeners.get(channel)(event, { live: true });
  assert.ok(lines.length >= 7, "every failure is logged");
  listeners.get(ICON_SIZE)(event);
  assert.equal(event.returnValue, null, "a read that fails is answered too");
});

// --- the icon's size ----------------------------------------------------------

const KEEP = "desktop-agent:keep-icon-size";
/** What *sender*'s document is answered. */
function iconSizeFor(h, sender) {
  const event = h.eventFor(sender);
  h.listeners.get(ICON_SIZE)(event);
  return event.returnValue;
}

test("the panel's document reads the icon's size and what it can be; any other one reads null", BOUNDED, async () => {
  const { h, wc } = await withPanel();
  assert.deepEqual(iconSizeFor(h, wc), { size: 112, least: 36, most: 224, usual: 112 });
  assert.equal(iconSizeFor(h, h.dashboard()), null);
  assert.equal(iconSizeFor(h, h.dashboard({ admit: false, url: "https://example.com/" })), null);
});

test("the size the panel keeps is stored, and is the size after a restart", BOUNDED, async () => {
  const { h, wc } = await withPanel();
  await h.send(KEEP, wc, 180);
  assert.equal(h.store.data[ICON_SIZE_KEY], 180);
  assert.equal(iconSizeFor(h, wc).size, 180);
  const again = await withPanel({ storeValues: { [ICON_SIZE_KEY]: 180 } });
  assert.equal(iconSizeFor(again.h, again.wc).size, 180);
});

test("only a size the person can choose is stored, and only from the panel", BOUNDED, async () => {
  const { h, wc } = await withPanel();
  const writes = h.store.writes.length;
  for (const bad of [35, 225, 112.5, NaN, "180", null, undefined, { size: 180 }]) await h.send(KEEP, wc, bad);
  await h.send(KEEP, h.dashboard(), 180);
  assert.equal(h.store.writes.length, writes);
});

test("a stored size that is missing or wrong is the usual one, and the panel opens", BOUNDED, async () => {
  for (const bad of [undefined, null, "180", 20, 5000, 112.5, NaN, {}]) {
    const { h, panel, wc } = await withPanel({ storeValues: { [ICON_SIZE_KEY]: bad } });
    assert.equal(iconSizeFor(h, wc).size, 112, String(bad));
    assert.equal(panel.options.width, 112, String(bad));
  }
});

test("the panel itself passes the gate, and reads the settings", BOUNDED, async () => {
  const { h, wc } = await withPanel();
  assert.deepEqual(await h.invoke("desktop-agent:get-config", wc), {
    enabled: true, hotkey: SUGGESTED_HOTKEY, suggested: SUGGESTED_HOTKEY, offered: true, owned: true, askApp: false, registered: SUGGESTED_HOTKEY, menuBarIcon: true, stopsOutside: true,
  });
});

test("askMic refuses without a recent real click, and never asks macOS", BOUNDED, async () => {
  const h = harness();
  const settings = h.dashboard();
  const ask = () => h.invoke("desktop-agent:ask-mic", settings);
  assert.deepEqual(await ask(), { granted: false, error: "no_recent_input" }, "no input at all");
  click(settings, "mouseMove");
  assert.deepEqual(await ask(), { granted: false, error: "no_recent_input" }, "a pointer move is not a click");
  click(settings);
  h.advance(2001);
  assert.deepEqual(await ask(), { granted: false, error: "no_recent_input" }, "a click too long ago");
  // A click in another window says nothing about this one.
  const other = h.dashboard();
  click(other);
  assert.deepEqual(await ask(), { granted: false, error: "no_recent_input" });
  assert.deepEqual(h.asks, []);
});

test("askMic after a real click asks macOS once, and overlapping asks share the prompt", BOUNDED, async () => {
  let answer;
  const pending = new Promise((resolve) => { answer = resolve; });
  let asked;
  const prompted = new Promise((resolve) => { asked = resolve; });
  const h = harness({
    askAnswer: () => {
      asked();
      return pending;
    },
  });
  const settings = h.dashboard();
  click(settings);
  h.advance(500);
  const first = h.invoke("desktop-agent:ask-mic", settings);
  await prompted;
  click(settings, "keyDown");
  const second = h.invoke("desktop-agent:ask-mic", settings);
  // One macrotask turn drains every microtask: the second ask reaches the
  // owner while the first prompt is still open.
  await new Promise((resolve) => setImmediate(resolve));
  answer(true);
  assert.deepEqual(await first, { granted: true, error: "" });
  assert.deepEqual(await second, { granted: true, error: "" });
  assert.deepEqual(h.asks, ["microphone"]);
});

test("askMic answers a decided grant without a prompt", BOUNDED, async () => {
  for (const [micStatus, expected] of [
    ["granted", { granted: true, error: "" }],
    ["denied", { granted: false, error: "" }],
    ["restricted", { granted: false, error: "" }],
    ["unknown", { granted: false, error: "unavailable" }],
    ["something-new", { granted: false, error: "unavailable" }],
  ]) {
    const h = harness({ micStatus });
    const settings = h.dashboard();
    click(settings);
    assert.deepEqual(await h.invoke("desktop-agent:ask-mic", settings), expected, micStatus);
    assert.deepEqual(h.asks, [], micStatus);
  }
});

test("askMic is unavailable when the gateway is not this app's, or macOS fails the ask", BOUNDED, async () => {
  for (const options of [{ ownership: "reused-local" }, { platform: "linux" }]) {
    const h = harness(options);
    const settings = h.dashboard();
    click(settings);
    assert.deepEqual(await h.invoke("desktop-agent:ask-mic", settings), { granted: false, error: "unavailable" });
    assert.deepEqual(h.asks, []);
  }
  const h = harness({ askAnswer: () => Promise.reject(new Error("tcc")) });
  const settings = h.dashboard();
  click(settings);
  assert.deepEqual(await h.invoke("desktop-agent:ask-mic", settings), { granted: false, error: "unavailable" });
  // The failed ask does not stick: the next click asks again.
  h.state.askAnswer = false;
  click(settings);
  assert.deepEqual(await h.invoke("desktop-agent:ask-mic", settings), { granted: false, error: "" });
  assert.deepEqual(h.asks, ["microphone", "microphone"]);
});

test("the mic status is read without a prompt, and anything unreadable is unknown", BOUNDED, async () => {
  for (const status of ["granted", "denied", "not-determined", "restricted"]) {
    const h = harness({ micStatus: status });
    assert.equal(await h.invoke("desktop-agent:mic-status", h.dashboard()), status);
    assert.deepEqual(h.asks, []);
  }
  const odd = harness({ micStatus: "maybe" });
  assert.equal(await odd.invoke("desktop-agent:mic-status", odd.dashboard()), "unknown");
  const broken = harness({ micStatus: () => { throw new Error("prefs gone"); } });
  assert.equal(await broken.invoke("desktop-agent:mic-status", broken.dashboard()), "unknown");
  const linux = harness({ platform: "linux", micStatus: "granted" });
  assert.equal(await linux.invoke("desktop-agent:mic-status", linux.dashboard()), "unknown");
  assert.deepEqual(MIC_STATUSES, ["granted", "denied", "not-determined", "restricted", "unknown"]);
});

test("a mic claim tells every other dashboard document to stop, and never the claimant or another site", BOUNDED, async () => {
  const { h, wc } = await withPanel();
  const chat = h.dashboard({ url: `${BACKEND_URL}/chat` });
  const settings = h.dashboard();
  const elsewhere = h.dashboard({ admit: false, url: "https://example.com/" });
  const blank = h.dashboard({ admit: false, url: "about:blank" });
  const gone = h.dashboard();
  gone.destroyed = true;
  const broken = h.dashboard();
  broken.send = () => { throw new Error("mid teardown"); };
  await h.send("desktop-agent:claim-mic", wc);
  assert.deepEqual(chat.sent, [["desktop-agent:stop-other-voice"]]);
  assert.deepEqual(settings.sent, [["desktop-agent:stop-other-voice"]]);
  assert.deepEqual(wc.sent.filter(([c]) => c === "desktop-agent:stop-other-voice"), [], "never the claimant");
  assert.deepEqual(elsewhere.sent, []);
  assert.deepEqual(blank.sent, []);
  assert.deepEqual(gone.sent, []);
});

test("the mic holder is the last claimant until it goes away", () => {
  const all = [];
  const mic = createMicOwner({
    webContents: { getAllWebContents: () => all },
    systemPreferences: {},
    platform: "darwin",
    backendUrl: BACKEND_URL,
  });
  const a = fakeWebContents();
  const b = fakeWebContents();
  all.push(a, b);
  mic.claim(a);
  assert.equal(mic.holder(), a);
  assert.deepEqual(b.sent, [["desktop-agent:stop-other-voice"]]);
  mic.claim(b);
  assert.equal(mic.holder(), b);
  a.emit("destroyed");
  assert.equal(mic.holder(), b, "an earlier claimant going away leaves the holder");
  b.emit("destroyed");
  assert.equal(mic.holder(), null);
  mic.claim(null);
  mic.claim("not a renderer");
  assert.equal(mic.holder(), null);
});

test("a renderer that claims the mic again and again is watched for going away once", () => {
  const all = [];
  const mic = createMicOwner({
    webContents: { getAllWebContents: () => all },
    systemPreferences: {},
    platform: "darwin",
    backendUrl: BACKEND_URL,
  });
  const panel = fakeWebContents();
  const other = fakeWebContents();
  all.push(panel, other);
  // The panel claims on every listen and is reused for the app's whole run.
  for (let i = 0; i < 25; i += 1) mic.claim(panel);
  assert.equal(panel.listenerCount("destroyed"), 1);
  mic.claim(other);
  mic.claim(panel);
  assert.equal(panel.listenerCount("destroyed"), 1);
  assert.equal(other.listenerCount("destroyed"), 1);
  assert.equal(mic.holder(), panel);
  panel.emit("destroyed");
  assert.equal(mic.holder(), null, "the one watcher still clears the holder");
});

test("settings written through the channel are the contract's keys", BOUNDED, async () => {
  const h = harness();
  await h.invoke("desktop-agent:set-config", h.dashboard(), { enabled: true, hotkey: SUGGESTED_HOTKEY });
  assert.deepEqual(h.store.writes, [[ENABLED_KEY, true], [HOTKEY_KEY, SUGGESTED_HOTKEY]]);
  assert.equal(ENABLED_KEY, "desktopAgent.enabled");
  assert.equal(HOTKEY_KEY, "desktopAgent.hotkey");
});

// The gate awaits a port probe; the panel pays it once per document.
const SIZE = "desktop-agent:panel-size";
const PANEL_URL = `${BACKEND_URL}/desktop-agent`;

/** How many times the gate ran while *fn* did. */
async function gateRuns(h, fn) {
  const from = h.gated.length;
  await fn();
  return h.gated.length - from;
}
const report = (h, wc, live = false) => h.invoke(STATE, wc, { live, listening: false });

test("the panel's first call from a document goes through the gate, and its later ones from it take that answer", BOUNDED, async () => {
  const { h, panel, wc } = await withPanel();
  const other = h.dashboard();
  assert.equal(await gateRuns(h, () => report(h, wc)), 1);
  assert.equal(await gateRuns(h, async () => {
    assert.equal(await report(h, wc, true), true);
    assert.equal(await h.invoke(SIZE, wc, { width: 160, height: 240 }), true);
    await h.send("desktop-agent:claim-mic", wc);
    await h.send("desktop-agent:hide", wc);
  }), 0);
  assert.equal(h.agent.trayItems().length, 2, "applied all the same");
  assert.equal(panel.bounds.width, 160);
  assert.deepEqual(other.sent, [["desktop-agent:stop-other-voice"]]);
  assert.equal(panel.visible, false);
  // A frame inside the panel is still refused, and the other channels still go through the gate.
  assert.equal(await h.handlers.get(STATE)(h.eventFor(wc, { senderFrame: { url: `${BACKEND_URL}/frame` } }), { live: true }), false);
  assert.equal(await gateRuns(h, () => h.invoke("desktop-agent:get-config", wc)), 1);
});

test("a new document of the panel goes through the gate again: a navigation, its commit, a renderer that died", BOUNDED, async () => {
  const { h, wc } = await withPanel();
  await report(h, wc);
  assert.equal(await gateRuns(h, () => report(h, wc)), 0);
  // A navigation inside the document, or of a frame in it, keeps the document.
  wc.emit("did-start-navigation", {}, `${PANEL_URL}#steps`, true, true);
  wc.emit("did-start-navigation", {}, `${BACKEND_URL}/frame`, false, false);
  assert.equal(await gateRuns(h, () => report(h, wc)), 0);
  wc.emit("did-start-navigation", {}, PANEL_URL, false, true);
  assert.equal(await gateRuns(h, () => report(h, wc)), 1, "a navigation of the top frame starts a new document");
  assert.equal(await gateRuns(h, () => report(h, wc)), 0);
  wc.emit("did-navigate", {}, PANEL_URL, 200, "OK");
  assert.equal(await gateRuns(h, () => report(h, wc)), 1, "and so does its commit");
  assert.equal(await gateRuns(h, () => report(h, wc)), 0);
  wc.emit("render-process-gone", {}, { reason: "crashed" });
  assert.equal(await report(h, wc), false, "the dead document is not the panel's");
  h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  const next = h.panel().webContents;
  assert.notEqual(next, wc, "the next show makes a new window");
  await next.loaded;
  next.emit("did-finish-load");
  assert.equal(await gateRuns(h, () => report(h, next)), 1, "a new window's document goes through the gate");
  assert.equal(await gateRuns(h, () => report(h, next)), 0);
});

test("a call that arrived before a navigation goes through the gate, and its answer is not the next document's", BOUNDED, async () => {
  const { h, wc } = await withPanel();
  await report(h, wc);
  const runs = gateRuns(h, async () => {
    const took = report(h, wc, true);
    wc.emit("did-start-navigation", {}, PANEL_URL, false, true);
    assert.equal(await took, true);
  });
  assert.equal(await runs, 1);
  assert.equal(await gateRuns(h, () => report(h, wc)), 1, "the new document's first call goes through the gate");
  assert.equal(await gateRuns(h, () => report(h, wc)), 0);
});

test("a refusal is never kept: the panel's next call goes through the gate again", BOUNDED, async () => {
  const { h, wc } = await withPanel();
  h.state.probe = async () => { throw new Error("port held by another program"); };
  for (let i = 0; i < 2; i += 1) {
    assert.equal(await gateRuns(h, async () => assert.equal(await report(h, wc, true), false)), 1);
  }
  assert.equal(h.agent.trayItems().length, 1, "nothing refused was applied");
  h.state.probe = null;
  assert.equal(await gateRuns(h, async () => assert.equal(await report(h, wc, true), true)), 1);
  assert.equal(await gateRuns(h, () => report(h, wc, true)), 0);
});

test("a document that changed while the gate ran is not taken for the one after it", BOUNDED, async () => {
  const { h, wc } = await withPanel();
  let open = () => {};
  let held;
  const holding = new Promise((resolve) => { held = resolve; });
  h.state.probe = () => new Promise((resolve) => {
    open = resolve;
    held();
  });
  const took = report(h, wc);
  await holding;
  h.state.probe = null;
  wc.emit("did-start-navigation", {}, PANEL_URL, false, true);
  wc.emit("did-navigate", {}, PANEL_URL, 200, "OK");
  open();
  await took;
  assert.equal(await gateRuns(h, () => report(h, wc)), 1, "the new document's first call goes through the gate");
  assert.equal(await gateRuns(h, () => report(h, wc)), 0);
});

test("once the panel's document passed the gate, its state and its size wait on no probe", BOUNDED, async () => {
  const { h, panel, wc } = await withPanel();
  await report(h, wc);
  let probes = 0;
  // A probe that never answers: a call that waited on it would never be answered.
  h.state.probe = () => {
    probes += 1;
    return new Promise(() => {});
  };
  const state = report(h, wc, true);
  const size = h.invoke(SIZE, wc, { width: 320, height: 98 });
  assert.deepEqual([await state, await size], [true, true]);
  assert.equal(probes, 0);
  assert.equal(panel.bounds.height, 98, "the window took the size");
  h.state.probe = null;
});
