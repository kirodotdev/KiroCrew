"use strict";

// The desktop agent's seams in the rest of the shell: the tray menu's
// owner-agnostic extra items, the microphone prompt the panel never raises,
// the local-dashboard gate admitting the panel, the preload bridge, and the
// main.js composition (after the registrar, before the first window, released
// at quit).

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");

const { trayMenuTemplate, createCloseHideWiring } = require("../close-hide-notice");
const { createPermissionRequestHandler } = require("../permission-handler");
const { desktopAgentTrayItems } = require("../runtime/desktop-agent/tray-items");
const { harness: registrarHarness } = require("./ipc-registrar-test-helpers");
const { BOUNDED } = require("./desktop-agent-test-helpers");

const ROOT = path.join(__dirname, "..");
// Line endings normalized: a checkout with core.autocrlf reads "\r\n".
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8").split("\r\n").join("\n");
const OWNER_FILES = ["index.js", "hotkey.js", "panel-window.js", "tray-items.js", "ipc.js", "mic-owner.js", "run-stop.js"];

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

const PRELOAD = path.join(ROOT, "preload.js");
const API_METHODS = [
  "getConfig", "setConfig", "onShortcut", "reportState", "hidePanel",
  "getMicStatus", "askMic", "onShellStop", "onStopOtherVoice", "claimMic", "setPanelSize",
];

function loadPreload(options = {}) {
  // `remote` is what the shell answers the preload's remote check; given as
  // undefined, the check goes unanswered.
  const remote = "remote" in options ? options.remote : false;
  const platform = options.platform || "darwin";
  const exposed = {};
  const calls = [];
  const on = new Map();
  const fakeElectron = {
    contextBridge: { exposeInMainWorld: (key, api) => { exposed[key] = api; } },
    ipcRenderer: {
      send: (channel, ...args) => calls.push(["send", channel, ...args]),
      sendSync: (channel) => (channel === "dashboard:is-remote-gateway" ? remote : undefined),
      invoke: (channel, ...args) => {
        calls.push(["invoke", channel, ...args]);
        return Promise.resolve(`answer:${channel}`);
      },
      on: (channel, fn) => {
        if (!on.has(channel)) on.set(channel, new Set());
        on.get(channel).add(fn);
      },
      removeListener: (channel, fn) => on.get(channel)?.delete(fn),
    },
    webUtils: { getPathForFile: () => "" },
  };
  const emit = (channel) => {
    for (const fn of [...(on.get(channel) || [])]) fn({ sender: "ipc" }, "payload");
  };
  const origLoad = Module._load;
  const realPlatform = Object.getOwnPropertyDescriptor(process, "platform");
  Object.defineProperty(process, "platform", { ...realPlatform, value: platform });
  Module._load = function (request, ...rest) {
    if (request === "electron") return fakeElectron;
    return origLoad.call(this, request, ...rest);
  };
  try {
    delete require.cache[require.resolve(PRELOAD)];
    require(PRELOAD);
  } finally {
    Module._load = origLoad;
    Object.defineProperty(process, "platform", realPlatform);
  }
  return { api: exposed.desktopAgentAPI, calls, emit, listening: (channel) => (on.get(channel) || new Set()).size };
}

test("the preload exposes desktopAgentAPI with exactly the contract's methods, on macOS for a local gateway only", () => {
  const { api } = loadPreload();
  assert.deepEqual(Object.keys(api).sort(), [...API_METHODS].sort());
  assert.equal(loadPreload({ remote: true }).api, undefined);
  assert.equal(loadPreload({ remote: undefined }).api, undefined, "an unanswered check is remote");
  assert.equal(loadPreload({ platform: "linux" }).api, undefined);
  assert.equal(loadPreload({ platform: "win32" }).api, undefined);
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
  api.hidePanel("extra");
  await api.getMicStatus("extra");
  await api.askMic("extra");
  api.claimMic("extra");
  const notSizes = [120, "120", NaN, null, undefined, [160, 56], { height: 120 }, { width: 160 },
    { width: "160", height: 56 }, { width: 160, height: NaN }, { width: Infinity, height: 56 }];
  for (const size of notSizes) assert.equal(await api.setPanelSize(size), false, String(JSON.stringify(size)));
  assert.equal(await api.setPanelSize({ width: 160.5, height: 140, x: 3 }), "answer:desktop-agent:panel-size");
  await api.setPanelSize({ width: 0, height: 0 }, "extra");
  assert.deepEqual(calls, [
    ["invoke", "desktop-agent:get-config"],
    ["invoke", "desktop-agent:set-config", { enabled: true, hotkey: "Cmd+Shift+Space" }],
    ["invoke", "desktop-agent:set-config", { hotkey: "" }],
    ["invoke", "desktop-agent:set-config", null],
    ["invoke", "desktop-agent:set-config", null],
    ["invoke", "desktop-agent:state", { live: false, listening: true }],
    ["invoke", "desktop-agent:state", { live: false, listening: false }],
    ["send", "desktop-agent:hide"],
    ["invoke", "desktop-agent:mic-status"],
    ["invoke", "desktop-agent:ask-mic"],
    ["send", "desktop-agent:claim-mic"],
    ["invoke", "desktop-agent:panel-size", { width: 160.5, height: 140 }],
    ["invoke", "desktop-agent:panel-size", { width: 0, height: 0 }],
  ]);
});

test("a shortcut press before the page subscribes is kept once for its first subscriber", BOUNDED, async () => {
  const { api, emit } = loadPreload();
  emit("desktop-agent:shortcut");
  emit("desktop-agent:shortcut");
  const heard = [];
  let delivered;
  const first = new Promise((resolve) => { delivered = resolve; });
  const off = api.onShortcut((...args) => {
    heard.push(["a", ...args]);
    delivered();
  });
  assert.deepEqual(heard, [], "delivered after subscribe returns");
  await first;
  assert.deepEqual(heard, [["a"]], "two early presses arrive as one, with no payload");
  api.onShortcut(() => heard.push(["b"]));
  emit("desktop-agent:shortcut");
  assert.deepEqual(heard, [["a"], ["a"], ["b"]], "once subscribed, every subscriber hears every press");
  off();
  emit("desktop-agent:shortcut");
  assert.deepEqual(heard, [["a"], ["a"], ["b"], ["b"]]);
});

test("shell stop and stop-other-voice subscribe, carry no payload, and unsubscribe", () => {
  const { api, emit, listening } = loadPreload();
  for (const [method, channel] of [["onShellStop", "desktop-agent:shell-stop"], ["onStopOtherVoice", "desktop-agent:stop-other-voice"]]) {
    const heard = [];
    const off = api[method]((...args) => heard.push(args));
    emit(channel);
    assert.deepEqual(heard, [[]], method);
    off();
    emit(channel);
    assert.deepEqual(heard, [[]], `${method} after unsubscribe`);
    assert.equal(listening(channel), 0);
  }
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
  const firstWindow = main.indexOf("const mainWindow = windows.createMainWindow();");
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
  assert.match(main, /trayExtraItems: \(\) => desktopAgent\?\.trayItems\(\) \|\| \[\],/);
  const quit = main.slice(main.indexOf('app.on("will-quit"'));
  assert.match(quit.slice(0, quit.indexOf("});")), /desktopAgent\?\.dispose\(\);/);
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
