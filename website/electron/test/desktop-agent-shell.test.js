"use strict";

// The desktop agent's seams in the rest of the shell: the tray menu's
// owner-agnostic extra items, the menu bar item's face, the microphone prompt
// the panel never raises, the local-dashboard gate admitting the panel, the
// preload bridge, and the main.js composition (after the registrar, before
// the first window, released at quit).

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const { trayMenuTemplate, createCloseHideWiring } = require("../close-hide-notice");
const { createPermissionRequestHandler } = require("../permission-handler");
const { desktopAgentTrayItems } = require("../runtime/desktop-agent/tray-items");
const { harness: registrarHarness } = require("./ipc-registrar-test-helpers");
const { BOUNDED, fakeTray, harness, loadPreload } = require("./desktop-agent-test-helpers");
const { SUGGESTED_HOTKEY } = require("../runtime/desktop-agent/hotkey");

const ROOT = path.join(__dirname, "..");
// Line endings normalized: a checkout with core.autocrlf reads "\r\n".
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8").split("\r\n").join("\n");
const OWNER_FILES = [
  "index.js", "hotkey.js", "panel-window.js", "tray-items.js", "tray-face.js", "ipc.js", "mic-owner.js", "run-stop.js",
  "ask-app.js", "open-in-app.js",
];

// --- tray -------------------------------------------------------------------

const handlers = {
  appName: "Kiro Crew",
  stopsGateway: true,
  onShow() {},
  onNewConnection() {},
  onOpenConfig() {},
  onQuit() {},
};

test("the tray menu is unchanged without extra items", () => {
  const base = trayMenuTemplate(handlers);
  assert.deepEqual(base.map((item) => item.label || item.type), [
    "Show Kiro Crew",
    "separator",
    "New Connection Window…",
    "separator",
    "Open Config File",
    "separator",
    "Quit Kiro Crew and Stop Background Sessions",
  ]);
  for (const extraItems of [undefined, [], null, "Ask", { label: "Ask" }]) {
    assert.deepEqual(trayMenuTemplate({ ...handlers, extraItems }), base, String(extraItems));
  }
});

test("extra items sit under Show, in their own section", () => {
  const ask = { label: "Ask Kiro Crew", click() {} };
  const stop = { label: "Stop", click() {} };
  const menu = trayMenuTemplate({ ...handlers, extraItems: [ask, stop] });
  assert.deepEqual(menu.map((item) => item.label || item.type), [
    "Show Kiro Crew",
    "separator",
    "Ask Kiro Crew",
    "Stop",
    "separator",
    "New Connection Window…",
    "separator",
    "Open Config File",
    "separator",
    "Quit Kiro Crew and Stop Background Sessions",
  ]);
  assert.equal(menu[2], ask);
  assert.equal(menu[3], stop);
});

test("the tray wiring reads the extra items on every rebuild, and a failing owner adds none", () => {
  const lines = [];
  let extra = () => [];
  const tray = { setContextMenu(menu) { this.menu = menu; } };
  const wiring = createCloseHideWiring({
    app: { name: "Kiro Crew" },
    Menu: { buildFromTemplate: (template) => ({ template }) },
    Notification: undefined,
    store: { get: () => undefined, set() {} },
    platform: "darwin",
    log: (line) => lines.push(line),
    stopsGatewayOnQuit: () => true,
    getMainWindow: () => null,
    getTray: () => tray,
    showMainWindow: () => false,
    onShow() {}, onNewConnection() {}, onOpenConfig() {}, onQuit() {},
    trayExtraItems: () => extra(),
  });
  wiring.refreshTrayMenu();
  const plain = tray.menu.template.map((item) => item.label || item.type);
  extra = () => [{ label: "Ask Kiro Crew" }];
  wiring.refreshTrayMenu();
  assert.equal(tray.menu.template[2].label, "Ask Kiro Crew");
  extra = () => { throw new Error("owner gone"); };
  wiring.refreshTrayMenu();
  assert.deepEqual(tray.menu.template.map((item) => item.label || item.type), plain);
  assert.ok(lines.some((line) => line.includes("tray: extra items failed")));
});

test("the desktop agent's tray items: none while off, Ask with its chord, Stop during a run", () => {
  const onAsk = () => {};
  const onStop = () => {};
  for (const shown of [false, undefined, "true", 1]) {
    for (const live of [false, undefined, "true", 1]) {
      assert.deepEqual(desktopAgentTrayItems({ shown, accelerator: "Cmd+Shift+Space", live, onAsk, onStop }), []);
    }
    // A live run keeps its Stop with the agent turned off: only its end takes it away.
    const stopOnly = desktopAgentTrayItems({ shown, accelerator: "Cmd+Shift+Space", live: true, onAsk, onStop });
    assert.deepEqual(stopOnly.map((item) => item.label), ["Stop"]);
  }
  const idle = desktopAgentTrayItems({ shown: true, accelerator: "", live: false, onAsk, onStop });
  assert.deepEqual(idle.map((item) => item.label), ["Ask Kiro Crew"]);
  assert.equal("accelerator" in idle[0], false);
  const running = desktopAgentTrayItems({ shown: true, accelerator: "Cmd+Shift+Space", live: true, onAsk, onStop });
  assert.deepEqual(running.map((item) => item.label), ["Ask Kiro Crew", "Stop"]);
  assert.equal(running[0].accelerator, "Cmd+Shift+Space");
  assert.equal(running[0].registerAccelerator, false);
  // On screen with nothing live the item hides, with no chord: the shortcut listens.
  const onHide = () => {};
  const shown = desktopAgentTrayItems({ shown: true, accelerator: "Cmd+Shift+Space", live: false, onScreen: true, onAsk, onHide, onStop });
  assert.deepEqual(shown.map((item) => [item.label, "accelerator" in item]), [["Hide Ask Kiro Crew", false]]);
  assert.deepEqual(desktopAgentTrayItems({ shown: false, accelerator: "", live: false, onScreen: true, onAsk, onHide, onStop }), []);
});

// --- the menu bar face and the tray's Ask ------------------------------------

/** The agent turned on, its panel shown by a press and loaded. */
async function shownPanel() {
  const h = harness();
  await h.invoke("desktop-agent:set-config", h.dashboard(), { enabled: true, hotkey: SUGGESTED_HOTKEY });
  h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  return { h, win, wc: win.webContents };
}

/** What the panel's document heard, its window's hide and show notices left out. */
const channels = (wc) => wc.sent.map(([channel]) => channel).filter((channel) => !["desktop-agent:panel-hidden", "desktop-agent:panel-shown"].includes(channel));
const focuses = (win) => win.calls.filter(([name]) => name === "focus").length;
const report = async (h, wc, state) => assert.equal(await h.invoke("desktop-agent:state", wc, state), true);

test("the tray's Ask with an unread ending summons, as the shortcut does", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  await report(h, wc, { live: true, listening: false, tray: "rest" });
  await report(h, wc, { live: false, listening: false, tray: "done" });
  win.hide();
  const before = focuses(win);
  h.agent.trayItems()[0].click();
  assert.deepEqual(channels(wc), ["desktop-agent:shortcut", "desktop-agent:shortcut"]);
  assert.equal(focuses(win), before + 1);
  assert.deepEqual(h.trayFaces(), ["rest", "done"]);
});

test("the owner keeps the panel's last face and puts it on a tray made again", BOUNDED, async () => {
  const { h, wc } = await shownPanel();
  await report(h, wc, { live: false, listening: false, tray: "done" });
  assert.equal(h.menuBar.tray.tips.at(-1), "Kiro Crew: Done");
  // The person turns the icon off and on: the tray rebuilds its menu from
  // the owner's items, and the new item takes the face.
  h.menuBar.tray = null;
  h.agent.trayItems();
  h.menuBar.tray = fakeTray();
  h.agent.trayItems();
  assert.deepEqual(h.trayFaces(), ["done"]);
  assert.deepEqual(h.menuBar.tray.tips, ["Kiro Crew: Done"]);
  h.agent.trayItems();
  assert.deepEqual(h.trayFaces(), ["done"], "the same face again changes nothing");
});

test("with the agent off and nothing live the face is rest; a lost panel's face goes with it", BOUNDED, async () => {
  const { h, win, wc } = await shownPanel();
  await report(h, wc, { live: false, listening: false, tray: "notdone" });
  await h.invoke("desktop-agent:set-config", h.dashboard(), { enabled: false });
  await h.invoke("desktop-agent:set-config", h.dashboard(), { enabled: true });
  assert.deepEqual(h.trayFaces(), ["rest", "notdone", "rest", "notdone"], "off is rest, on again the panel's face");
  // A document that kept a face the shell does not expect during a run (any
  // face from the list is taken) loses it with the document.
  await report(h, wc, { live: true, listening: false, tray: "done" });
  h.gateway.hold();
  const shown = h.trayFaces().length;
  wc.emit("render-process-gone", {}, { reason: "crashed" });
  assert.deepEqual(h.trayFaces().slice(shown), ["rest"], "the lost panel's face is gone while its run's stop is on its way");
  h.agent.trayItems()[0].click();
  const stop = await h.gateway.next();
  stop.respond({ body: { run: { state: "stopped", reason: "person", target_app: "" } } });
  await h.agent.whenStopSettled();
  assert.equal(h.trayFaces().at(-1), "rest");
  assert.notEqual(h.panel(), win, "Ask made a new panel for the one that died");
});

// --- the microphone prompt ----------------------------------------------------

const APP = { getURL: () => "http://localhost:5476/desktop-agent" };
const audio = { mediaTypes: ["audio"] };

function decide(handler, wc) {
  return new Promise((resolve) => handler(wc, "media", resolve, audio));
}

test("a window that may not ask never raises the macOS microphone prompt", BOUNDED, async () => {
  for (const mayAskForMic of [() => false, () => "yes", () => { throw new Error("owner gone"); }]) {
    const asked = [];
    const audits = [];
    const handler = createPermissionRequestHandler({
      isAppOrigin: () => true,
      onDeny: (...args) => audits.push(args[1]),
      getMicAccessStatus: () => "not-determined",
      askForMicAccess: async () => { asked.push(true); return true; },
      mayAskForMic,
    });
    assert.equal(await decide(handler, APP), false);
    assert.deepEqual(asked, []);
    assert.deepEqual(audits, ["media:tcc-not-asked"]);
  }
});

test("the microphone check is asked about the requesting window, and only when macOS would prompt", BOUNDED, async () => {
  const seen = [];
  let asked = 0;
  const handler = createPermissionRequestHandler({
    isAppOrigin: () => true,
    onDeny: () => {},
    getMicAccessStatus: () => "not-determined",
    askForMicAccess: async () => { asked += 1; return true; },
    mayAskForMic: (wc) => { seen.push(wc); return true; },
  });
  assert.equal(await decide(handler, APP), true);
  assert.deepEqual(seen, [APP]);
  assert.equal(asked, 1);
  // A decided grant needs no prompt, so the panel's own capture still works.
  const granted = createPermissionRequestHandler({
    isAppOrigin: () => true,
    onDeny: () => {},
    getMicAccessStatus: () => "granted",
    askForMicAccess: async () => true,
    mayAskForMic: () => false,
  });
  assert.equal(await decide(granted, APP), true);
});

test("the shell routes the panel's microphone requests to the not-asked answer", () => {
  const main = read("main.js");
  assert.match(main, /mayAskForMic: \(wc\) => desktopAgent\?\.isPanelContents\(wc\) !== true,/);
  assert.match(read("window-lifecycle.js"), /createSessionSecurity\(\{[\s\S]*?mayAskForMic,[\s\S]*?\}\)/);
  assert.match(read("runtime/window/session-security.js"), /createPermissionRequestHandler\(\{[\s\S]*?mayAskForMic,/);
});

// --- the local-dashboard gate -------------------------------------------------

test("the registrar's gate admits the panel while it is admitted, and no other window-less sender", BOUNDED, async () => {
  const h = registrarHarness({ wslOwner: null });
  const panelWin = { fake: "panel" };
  h.windows.security.isGatewayLocalForWindow = (win) => win === panelWin;
  const frame = { url: "http://localhost:5476/desktop-agent" };
  const panel = { mainFrame: frame };
  const stranger = { mainFrame: frame };
  const gate = (sender) => h.registrar.assertLocalDashboard({ sender, senderFrame: frame }, "desktop-agent:get-config");

  await assert.rejects(gate(panel), /restricted to the local dashboard/, "not before it is admitted");
  const unadmit = h.registrar.admitLocalSurface(panel, panelWin);
  await gate(panel);
  await assert.rejects(gate(stranger), /restricted to the local dashboard/);
  // A different origin is refused before the window is even looked up.
  await assert.rejects(
    h.registrar.assertLocalDashboard({ sender: panel, senderFrame: { url: "https://example.com/" } }, "x"),
    /restricted to the local dashboard/,
  );
  unadmit();
  await assert.rejects(gate(panel), /restricted to the local dashboard/, "a closed panel leaves the gate");
  assert.equal(typeof h.registrar.admitLocalSurface(null, panelWin), "function");
  assert.equal(typeof h.registrar.admitLocalSurface(panel, null), "function");
  await assert.rejects(gate(panel), /restricted to the local dashboard/, "a bad admit admits nothing");
});

// --- the preload bridge -------------------------------------------------------

const API_METHODS = [
  "getConfig", "setConfig", "openAskApp", "onShortcut", "onSummon", "onOpenField", "reportState", "hidePanel", "giveKeys", "pressAgain", "pointerAt", "passClicks",
  "getMicStatus", "askMic", "onShellStop", "onPanelHidden", "onPanelShown", "isPanelShown", "onFirstClick", "onStopOtherVoice", "claimMic",
  "setPanelSize", "openInApp", "iconSize", "keepIconSize",
];

test("the preload exposes desktopAgentAPI with exactly the contract's methods, on macOS for a local gateway only", () => {
  const { api } = loadPreload();
  assert.deepEqual(Object.keys(api).sort(), [...API_METHODS, "pinsPanelOrigin", "bringsUpRuns"].sort());
  assert.equal(loadPreload({ remote: true }).api, undefined);
  assert.equal(loadPreload({ remote: undefined }).api, undefined, "an unanswered check is remote");
  assert.equal(loadPreload({ platform: "linux" }).api, undefined);
  assert.equal(loadPreload({ platform: "win32" }).api, undefined);
});

test("the preload tells where the activating click went down and came up, and unsubscribes", () => {
  const { api, emit, listening } = loadPreload();
  const heard = [];
  const off = api.onFirstClick((at) => heard.push(at));
  emit("desktop-agent:first-click", { down: true, x: 52.5, y: 18, when: 7, extra: "x" });
  emit("desktop-agent:first-click", undefined);
  assert.deepEqual(heard, [{ down: true, x: 52.5, y: 18, when: 7 }, { down: false, x: NaN, y: NaN, when: NaN }]);
  off();
  assert.equal(listening("desktop-agent:first-click"), 0);
});

test("the preload declares the pinned origin this shell keeps, as a literal true", () => {
  // The two halves ship together: panel-window.js keeps the top-left corner
  // (desktop-agent-island.test.js), and the page places its face at the left
  // edge only when the preload says so. An older shell has no such line, so
  // the page keeps the centered growth that shell's window has.
  assert.strictEqual(loadPreload().api.pinsPanelOrigin, true);
  assert.strictEqual(loadPreload().api.bringsUpRuns, true);
});

test("the preload answers the icon's size at once, as the app keeps it now", () => {
  const sync = { "desktop-agent:icon-size": { size: 180, least: 36, most: 224, usual: 112 } };
  const { api } = loadPreload({ sync });
  assert.equal(api.iconSize().size, 180);
  sync["desktop-agent:icon-size"] = { ...sync["desktop-agent:icon-size"], size: 60 };
  assert.equal(api.iconSize().size, 60);
  sync["desktop-agent:icon-size"] = null;
  assert.equal(api.iconSize(), null, "a dashboard window");
});

test("the preload's open carries an id, a route and an end, and nothing else", BOUNDED, async () => {
  const { api, calls } = loadPreload();
  for (const bad of [null, "/chat", { id: "o", route: "/chat" }, { id: "o", route: 1, expiresAt: 5 }, { route: "/chat", expiresAt: 5 }]) {
    assert.equal(await api.openInApp(bad), false, JSON.stringify(bad));
  }
  assert.equal(
    await api.openInApp({ id: "o", route: "/chat", expiresAt: 5, extra: "x" }),
    "answer:desktop-agent:open-in-app",
  );
  assert.deepEqual(calls, [["invoke", "desktop-agent:open-in-app", { id: "o", route: "/chat", expiresAt: 5 }]]);
});

test("the preload's calls carry only what the contract names", BOUNDED, async () => {
  const { api, calls } = loadPreload();
  assert.equal(await api.getConfig("extra"), "answer:desktop-agent:get-config");
  await api.setConfig({ enabled: true, hotkey: "Cmd+Shift+Space", other: 1 });
  await api.setConfig({ hotkey: "" });
  await api.setConfig("Cmd+Shift+Space");
  await api.setConfig(null);
  // The state answers what the main process answers: true once it applied it.
  assert.equal(await api.reportState({ live: 1, listening: true, extra: "x" }), "answer:desktop-agent:state");
  await api.reportState(undefined);
  // The face goes on as a string; the main process reads it from its closed list.
  await api.reportState({ live: true, listening: false, tray: "done" });
  await api.reportState({ live: true, tray: 3 });
  api.hidePanel("extra");
  api.hidePanel(true);
  api.giveKeys("extra");
  await api.pressAgain("extra");
  assert.equal(await api.pointerAt("extra"), "answer:desktop-agent:pointer-at");
  api.passClicks(true);
  api.passClicks("yes");
  await api.getMicStatus("extra");
  await api.askMic("extra");
  assert.equal(await api.openAskApp("/Applications/Other.app"), "answer:desktop-agent:open-ask-app");
  api.claimMic("extra");
  const notSizes = [120, "120", NaN, null, undefined, [160, 56], { height: 120 }, { width: 160 },
    { width: "160", height: 56 }, { width: 160, height: NaN }, { width: Infinity, height: 56 }];
  for (const size of notSizes) assert.equal(await api.setPanelSize(size), false, String(JSON.stringify(size)));
  assert.equal(await api.setPanelSize({ width: 160.5, height: 140, x: 3 }), "answer:desktop-agent:panel-size");
  await api.setPanelSize({ width: 0, height: 0 }, "extra");
  await api.setPanelSize({ width: 300, height: 180, icon: 180, x: 3 });
  await api.setPanelSize({ width: 300, height: 180, icon: "180" });
  api.keepIconSize(180, "extra");
  assert.equal(await api.isPanelShown("extra"), "answer:desktop-agent:is-panel-shown");
  assert.deepEqual(calls, [
    ["invoke", "desktop-agent:get-config"],
    ["invoke", "desktop-agent:set-config", { enabled: true, hotkey: "Cmd+Shift+Space" }],
    ["invoke", "desktop-agent:set-config", { hotkey: "" }],
    ["invoke", "desktop-agent:set-config", null],
    ["invoke", "desktop-agent:set-config", null],
    ["invoke", "desktop-agent:state", { live: false, listening: true }],
    ["invoke", "desktop-agent:state", { live: false, listening: false }],
    ["invoke", "desktop-agent:state", { live: true, listening: false, tray: "done" }],
    ["invoke", "desktop-agent:state", { live: true, listening: false }],
    ["send", "desktop-agent:hide", false],
    ["send", "desktop-agent:hide", true],
    ["send", "desktop-agent:give-keys"],
    ["invoke", "desktop-agent:press-again"],
    ["invoke", "desktop-agent:pointer-at"],
    ["send", "desktop-agent:pass-clicks", true],
    ["send", "desktop-agent:pass-clicks", false],
    ["invoke", "desktop-agent:mic-status"],
    ["invoke", "desktop-agent:ask-mic"],
    ["invoke", "desktop-agent:open-ask-app"],
    ["send", "desktop-agent:claim-mic"],
    ["invoke", "desktop-agent:panel-size", { width: 160.5, height: 140 }],
    ["invoke", "desktop-agent:panel-size", { width: 0, height: 0 }],
    ["invoke", "desktop-agent:panel-size", { width: 300, height: 180, icon: 180 }],
    ["invoke", "desktop-agent:panel-size", { width: 300, height: 180 }],
    ["send", "desktop-agent:keep-icon-size", 180],
    ["invoke", "desktop-agent:is-panel-shown"],
  ]);
});

for (const [method, channel] of [["onShortcut", "desktop-agent:shortcut"], ["onSummon", "desktop-agent:summon"]]) {
  test(`${method}: an arrival before the page subscribes is kept once for its first subscriber`, BOUNDED, async () => {
    const { api, emit } = loadPreload();
    emit(channel);
    emit(channel);
    const heard = [];
    let delivered;
    const first = new Promise((resolve) => { delivered = resolve; });
    const off = api[method]((...args) => {
      heard.push(["a", ...args]);
      delivered();
    });
    assert.deepEqual(heard, [], "delivered after subscribe returns");
    await first;
    assert.deepEqual(heard, [["a"]], "two early arrivals arrive as one, with no payload");
    api[method](() => heard.push(["b"]));
    emit(channel);
    assert.deepEqual(heard, [["a"], ["a"], ["b"]], "once subscribed, every subscriber hears every arrival");
    off();
    emit(channel);
    assert.deepEqual(heard, [["a"], ["a"], ["b"], ["b"]]);
  });
}

test("a summon never reaches a shortcut subscriber, nor a shortcut a summon subscriber", BOUNDED, async () => {
  const { api, emit } = loadPreload();
  const heard = [];
  api.onShortcut(() => heard.push("shortcut"));
  api.onSummon(() => heard.push("summon"));
  emit("desktop-agent:summon");
  emit("desktop-agent:shortcut");
  assert.deepEqual(heard, ["summon", "shortcut"]);
});

test("shell stop, panel hidden, panel shown and stop-other-voice subscribe, carry no payload, and unsubscribe", () => {
  const { api, emit, listening } = loadPreload();
  for (const [method, channel] of [
    ["onShellStop", "desktop-agent:shell-stop"],
    ["onPanelHidden", "desktop-agent:panel-hidden"],
    ["onPanelShown", "desktop-agent:panel-shown"],
    ["onStopOtherVoice", "desktop-agent:stop-other-voice"],
  ]) {
    const heard = [];
    // The preload's own listener (a hide drops a kept press) stays.
    const before = listening(channel);
    const off = api[method]((...args) => heard.push(args));
    emit(channel);
    assert.deepEqual(heard, [[]], method);
    off();
    emit(channel);
    assert.deepEqual(heard, [[]], `${method} after unsubscribe`);
    assert.equal(listening(channel), before);
  }
});

test("a press kept for the page is dropped when the panel hides or the screen locks first; a summon is not", BOUNDED, async () => {
  const { api, emit } = loadPreload();
  emit("desktop-agent:shortcut");
  emit("desktop-agent:summon");
  emit("desktop-agent:panel-hidden");
  const heard = [];
  let delivered;
  const summoned = new Promise((resolve) => { delivered = resolve; });
  api.onShortcut(() => heard.push("shortcut"));
  api.onSummon(() => {
    heard.push("summon");
    delivered();
  });
  await summoned;
  await Promise.resolve();
  assert.deepEqual(heard, ["summon"]);
  emit("desktop-agent:shortcut");
  assert.deepEqual(heard, ["summon", "shortcut"], "a press after the page subscribed still arrives");
});

// --- composition and packaging --------------------------------------------------

test("main.js composes the owner after the registrar and before the first window, and releases it at quit", () => {
  const main = read("main.js");
  assert.match(main, /const \{ init: initDesktopAgent \} = require\("\.\/runtime\/desktop-agent\/index"\);/);
  assert.match(main, /desktopAgent: \{ enabled: false, hotkey: "" \},/, "store defaults: off, no chord");
  const registrar = main.indexOf("const ipcRegistrar = createIpcRegistrar(");
  const watch = main.indexOf("const realInput = watchRealInput({ app });");
  const grant = main.indexOf("registerComputerUseGrant({", watch);
  const init = main.indexOf("desktopAgent = initDesktopAgent({");
  const firstWindow = main.indexOf("const mainWindow = windows.createMainWindow(");
  const connect = main.indexOf("await gateway.connect(mainWindow, ");
  for (const [name, at] of Object.entries({ registrar, watch, grant, init, firstWindow, connect })) {
    assert.notEqual(at, -1, name);
  }
  assert.ok(registrar < init && watch < grant && grant < init && init < firstWindow, "composed in order");
  assert.ok(init < connect, "composed before the boot connect announces the gateway serving");
  // Re-checked when the spawned child changes and again once it serves, at
  // boot and after every respawn: a spawn is announced before it listens.
  assert.match(main, /onOwnedGatewayChange: \(\) => \{ windows\?\.refreshTrayMenu\(\); void desktopAgent\?\.refresh\(\); \},/);
  assert.match(main, /onOwnGatewayServing: \(\) => \{ void desktopAgent\?\.refresh\(\); \},/);
  const initCall = main.slice(init, main.indexOf("\n  });\n", init));
  assert.match(initCall, /inputWatch: realInput,/, "one real-input watch for both setup asks");
  assert.match(initCall, /assertLocalDashboard: ipcRegistrar\.assertLocalDashboard,/);
  assert.match(initCall, /admitLocalSurface: ipcRegistrar\.admitLocalSurface,/);
  assert.match(initCall, /getGatewayOwnership: \(\) => gateway\.getGatewayOwnership\(\),/);
  assert.match(initCall, /ownsLocalListener: \(\) => gateway\.ownsLocalListener\(\),/);
  assert.match(initCall, /reservations: shellShortcutReservations,/);
  assert.match(main, /const \{ createTrayFace \} = require\("\.\/runtime\/desktop-agent\/tray-face"\);/);
  assert.match(initCall, /trayFace: createTrayFace\(\{\s*getTray: \(\) => windows\.getTray\(\),\s*nativeImage: electron\.nativeImage,\s*dir: __dirname,\s*platform: process\.platform,\s*appName: app\.name,/);
  assert.match(main, /trayExtraItems: \(\) => desktopAgent\?\.trayItems\(\) \|\| \[\],/);
  const quit = main.slice(main.indexOf('app.on("will-quit"'));
  assert.match(quit.slice(0, quit.indexOf("});")), /desktopAgent\?\.dispose\(\);/);
  assert.match(main, /onTrayRemoved: \(\) => \{ void desktopAgent\?\.refresh\(\); \},/);
  assert.match(read("window-lifecycle.js"), /tray = null;\s*onTrayRemoved\(\);/);
  assert.match(read("window-lifecycle.js"), /createCloseHideWiring\(\{[\s\S]*?trayExtraItems,[\s\S]*?\}\)/);
});

test("the owner files ship, and none reaches Electron, the disk or its own path itself", () => {
  const pkg = JSON.parse(read("package.json"));
  for (const file of OWNER_FILES) {
    const rel = `runtime/desktop-agent/${file}`;
    assert.ok(pkg.build.files.includes(rel), `${rel} is packaged`);
    const source = read(rel);
    for (const banned of ['require("electron")', 'require("fs")', 'require("path")', 'require("node:fs")', "__dirname"]) {
      assert.equal(source.includes(banned), false, `${rel} must not use ${banned}`);
    }
  }
  const usage = pkg.build.mac.extendInfo.NSMicrophoneUsageDescription;
  assert.ok(usage.includes("Ask Kiro Crew shortcut"), "the mic usage string names the shortcut");
});
