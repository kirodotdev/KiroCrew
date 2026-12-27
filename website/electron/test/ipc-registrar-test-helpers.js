const { readFileSync: readSource } = require("./source-with-owners");
// Shared by ipc-registrar.test.js and its ipc-registrar.*.test.js parts. (Not a
// *.test.js file, so `node --test test/*.test.js` does not run it.)
//
// Holds the registrar load/harness scaffolding every ipc-registrar suite needs:
// the module sources read once at load, the preload channel scan, the fake store
// and hotkey stubs, loadRegistrar, harness, and the small per-channel helpers.

"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const Module = require("node:module");

const ROOT = path.join(__dirname, "..");
const MODULE_PATH = path.join(ROOT, "ipc-registrar.js");
const SOURCE = readSource(MODULE_PATH, "utf8");
const MAIN_SOURCE = readSource(path.join(ROOT, "main.js"), "utf8");
const GATEWAY_SOURCE = readSource(
  path.join(ROOT, "gateway-supervisor.js"),
  "utf8",
);

// The channels the preload scripts call, read from their source: every
// `ipcRenderer.invoke("x")` needs an `ipcMain.handle("x")` and every
// `ipcRenderer.send("x")` / `sendSync("x")` an `ipcMain.on("x")` somewhere in
// the main process. A channel passed through a variable is not seen here.
const PRELOAD_FILES = fs.readdirSync(ROOT)
  .filter((name) => name.endsWith(".js"))
  .filter((name) => /\bipcRenderer\b/.test(readSource(path.join(ROOT, name), "utf8")))
  .filter((name) => name !== "ipc-registrar.js");

function preloadChannels() {
  const invoked = new Set();
  const sent = new Set();
  for (const name of PRELOAD_FILES) {
    const text = readSource(path.join(ROOT, name), "utf8");
    for (const [, kind, channel] of text.matchAll(/ipcRenderer\.(invoke|send|sendSync)\(\s*"([^"]+)"/g)) {
      (kind === "invoke" ? invoked : sent).add(channel);
    }
  }
  return { invoked, sent };
}

// Channels the main process registers outside the registrar, read from source:
// `ipcMain.on("x")` / `webContents.ipc.on("x")` literals in every other
// electron module and every runtime owner (gateway-owned `boot-complete`,
// `navigate-ready`, the desktop agent's `desktop-agent:*`, ...).
function channelsRegisteredOutsideRegistrar() {
  const owned = new Set();
  const files = fs.readdirSync(ROOT)
    .filter((name) => name.endsWith(".js") && name !== "ipc-registrar.js" && !PRELOAD_FILES.includes(name));
  const runtimeDir = path.join(ROOT, "runtime");
  for (const area of fs.readdirSync(runtimeDir)) {
    for (const name of fs.readdirSync(path.join(runtimeDir, area))) {
      if (name.endsWith(".js")) files.push(path.join("runtime", area, name));
    }
  }
  for (const name of files) {
    const text = readSource(path.join(ROOT, name), "utf8");
    for (const [, channel] of text.matchAll(/\b(?:ipcMain|\.ipc)\.(?:on|once|handle)\(\s*"([^"]+)"/g)) {
      owned.add(channel);
    }
  }
  return owned;
}

function fakeStore(initial = {}) {
  const data = { ...initial };
  const writes = [];
  return {
    data,
    writes,
    path: "/virtual/config.json",
    get(key, fallback) {
      return Object.prototype.hasOwnProperty.call(data, key) ? data[key] : fallback;
    },
    set(key, value) {
      data[key] = value;
      writes.push([key, value]);
    },
  };
}

function makeHotkeyStub() {
  const state = {
    current: "",
    requested: "",
    logger: null,
    summonDeps: null,
    summonCalls: 0,
    binds: [],
    unregisters: 0,
  };
  const DEFAULT_GLOBAL_HOTKEY = "Test+Shift+K";
  return {
    state,
    module: {
      DEFAULT_GLOBAL_HOTKEY,
      // Stands in for the real check, which global-hotkey.test.js covers: ""
      // and anything starting "Alt+" pass, the rest is refused.
      parseRecordedHotkey(value) {
        return value === "" || (typeof value === "string" && value.startsWith("Alt+")) ? value : null;
      },
      createSummonHandler(deps) {
        state.summonDeps = deps;
        return () => { state.summonCalls += 1; };
      },
      bindGlobalHotkey(saved, handler) {
        state.binds.push({ saved, handler });
        state.current = typeof saved === "string" ? saved : DEFAULT_GLOBAL_HOTKEY;
        state.requested = state.current;
        return { accelerator: state.current, bound: !!state.current };
      },
      unregisterGlobalHotkey() {
        state.unregisters += 1;
        state.current = "";
      },
      currentGlobalHotkey() {
        return state.current;
      },
      requestedGlobalHotkey() {
        return state.requested;
      },
      setGlobalHotkeyLogger(logger) {
        state.logger = logger;
      },
    },
  };
}

/** Load a fresh registrar with every runtime-bearing dependency replaced. */
function loadRegistrar(initAutoUpdate) {
  const hotkey = makeHotkeyStub();
  const updaterPackage = { autoUpdater: { fake: "electron-updater" } };
  const originalLoad = Module._load;
  Module._load = function loadWithFakes(request, parent, isMain) {
    if (request === "electron") {
      throw new Error("ipc-registrar tests must never load real Electron");
    }
    if (request === "./global-hotkey" && parent?.filename === MODULE_PATH) {
      return hotkey.module;
    }
    if (request === "./auto-update" && parent?.filename === MODULE_PATH) {
      return { initAutoUpdate };
    }
    return originalLoad.call(this, request, parent, isMain);
  };

  delete require.cache[require.resolve(MODULE_PATH)];
  let createIpcRegistrar;
  try {
    ({ createIpcRegistrar } = require(MODULE_PATH));
  } finally {
    Module._load = originalLoad;
  }

  // electron-updater is intentionally required lazily inside registerUpdater.
  // Keep this seam scoped to that synchronous call so no other test sees it.
  function registerUpdater(registrar) {
    const previousLoad = Module._load;
    Module._load = function loadUpdaterFake(request, parent, isMain) {
      if (request === "electron-updater" && parent?.filename === MODULE_PATH) {
        return updaterPackage;
      }
      if (request === "electron") {
        throw new Error("ipc-registrar tests must never load real Electron");
      }
      return previousLoad.call(this, request, parent, isMain);
    };
    try {
      return registrar.registerUpdater();
    } finally {
      Module._load = previousLoad;
    }
  }

  return { createIpcRegistrar, hotkey, updaterPackage, registerUpdater };
}

function harness({
  initAutoUpdate = () => updaterHandle(),
  storeValues = {},
  backendUrl = "http://localhost:5476",
  port = 5476,
  wslOwner = { fake: "wsl-owner" },
  wslGatewayLocal = true,
  primaryPortOwner = "kirocrew",
  isCurrentBundleGateway = true,
  // What the supervisor answers for first-run setup's remote-crew exit.
  canSwitchToRemoteCrew = true,
  switchOutcome = "switching",
  crashScan,
  revealThrows = false,
  openPathResult = "",
  openPathThrows = false,
  // Called synchronously INSIDE the openPath mock, so a test can observe
  // process state that only holds for the duration of the native launch (the
  // narrowed launcher PATH openPathHardened installs and then restores).
  onOpenPath = null,
  // What the fake native folder dialog answers: a value, or a function of the
  // call's arguments so a test can hold the dialog open.
  dialogResult = { canceled: true, filePaths: [] },
  // Whether the fake shell.openExternal rejects, as when no browser is registered.
  openExternalRejects = false,
  externalTerminal = undefined,
  downloadExpectations = undefined,
  internalSecret = "",
  getRequiredChannel = undefined,
  relayCrewOpenerOverride = null,
  // The gateway credential chain main.js wires in, and Electron's net.fetch.
  fetchGatewayAuth = null,
  cookieHeader = null,
  netFetch = null,
  detectWsl = async () => ({
    available: true,
    distros: [],
    defaultDistro: null,
  }),
} = {}) {
  const order = [];
  const shellCalls = [];
  const crashScans = [];
  const secretReads = [];
  const windowCalls = [];
  const gatewayCalls = [];
  const appCalls = [];
  const notifications = [];
  const sentUpdates = [];
  const wslDetections = [];
  const dialogCalls = [];
  const handlers = new Map();
  const listeners = new Map();
  const store = fakeStore(storeValues);

  const ipcMain = {
    handle(channel, handler) {
      assert.equal(handlers.has(channel), false, `duplicate handle(${channel})`);
      handlers.set(channel, handler);
      order.push(`handle:${channel}`);
    },
    on(channel, listener) {
      assert.equal(listeners.has(channel), false, `duplicate on(${channel})`);
      listeners.set(channel, listener);
      order.push(`on:${channel}`);
    },
  };

  class FakeNotification {
    constructor(options) {
      this.options = options;
      this.events = new Map();
      this.shown = 0;
      notifications.push(this);
    }
    on(name, listener) { this.events.set(name, listener); }
    show() { this.shown += 1; }
  }

  const liveContents = {
    isDestroyed: () => false,
    send: (...args) => sentUpdates.push(args),
  };
  const destroyedContents = {
    isDestroyed: () => true,
    send: () => { throw new Error("destroyed WebContents must not receive state"); },
  };
  const electron = {
    app: {
      name: "Kiro Crew Test",
      isPackaged: true,
      getVersion: () => "9.8.7",
      focus: (...args) => appCalls.push(["focus", ...args]),
      setBadgeCount: (...args) => appCalls.push(["setBadgeCount", ...args]),
    },
    dialog: {
      fake: "dialog",
      showOpenDialog: async (...args) => {
        dialogCalls.push(args);
        return typeof dialogResult === "function" ? dialogResult(...args) : dialogResult;
      },
    },
    Notification: FakeNotification,
    ipcMain,
    shell: {
      showItemInFolder: (...args) => {
        shellCalls.push(["showItemInFolder", ...args]);
        if (revealThrows) throw new Error("Finder is unavailable");
      },
      openPath: async (...args) => {
        shellCalls.push(["openPath", ...args]);
        if (onOpenPath) onOpenPath();
        if (openPathThrows) throw new Error("shell.openPath blew up");
        return openPathResult;
      },
      openExternal: async (...args) => {
        shellCalls.push(["openExternal", ...args]);
        if (openExternalRejects) throw new Error("no browser registered");
      },
    },
    webContents: { getAllWebContents: () => [liveContents, destroyedContents] },
    ...(netFetch ? { net: { fetch: netFetch } } : {}),
    clipboard: {
      formats: [],
      clears: 0,
      text: "",
      writes: [],
      availableFormats() { return this.formats; },
      clear() { this.clears += 1; this.formats = []; this.text = ""; },
      readText() { return this.text; },
      readHTML() { return ""; },
      readRTF() { return ""; },
      readImage() {
        const raster = ["image/png", "image/jpeg", "image/tiff", "image/bmp"];
        const has = this.formats.some((f) => raster.includes(f));
        return { isEmpty: () => !has };
      },
      write(data) {
        this.writes.push(data);
        this.text = data.text || "";
        this.formats = [...(data.text ? ["text/plain"] : []), ...(data.image ? ["image/png"] : [])];
      },
    },
  };

  const recordWindow = (name, result = { from: name }) => (...args) => {
    windowCalls.push([name, ...args]);
    return result;
  };
  const windows = {
    getSummonWindow: recordWindow("getSummonWindow", null),
    focusedDashboardWindow: recordWindow("focusedDashboardWindow", null),
    focusedDashboardWebContents: recordWindow("focusedDashboardWebContents", null),
    getMainWindow: recordWindow("getMainWindow", null),
    createMainWindow: recordWindow("createMainWindow", { fake: "window" }),
    showMainWindow: recordWindow("showMainWindow", true),
    windowForWebContents: recordWindow("windowForWebContents", wslOwner),
    menu: {
      buildApplicationMenu: (...args) => {
        order.push("menu.buildApplicationMenu");
        return recordWindow("menu.buildApplicationMenu", { fake: "menu" })(...args);
      },
      items: recordWindow("menu.items"),
      execute: recordWindow("menu.execute"),
      setDevMode: recordWindow("menu.setDevMode"),
    },
    chrome: {
      setThemeAccent: recordWindow("chrome.setThemeAccent"),
      focusMode: recordWindow("chrome.focusMode"),
      watchFocusCursor: recordWindow("chrome.watchFocusCursor"),
      windowControl: recordWindow("chrome.windowControl"),
      setThemeMode: recordWindow("chrome.setThemeMode"),
      setTitlebarMode: recordWindow("chrome.setTitlebarMode"),
      getZoom: recordWindow("chrome.getZoom", 1.25),
      setZoom: recordWindow("chrome.setZoom", 1.5),
      stepZoom: recordWindow("chrome.stepZoom", 1.75),
    },
    browser: {},
    security: {
      configureSession: (...args) => {
        order.push("security.configureSession");
        return recordWindow("security.configureSession")(...args);
      },
      micDenied: recordWindow("security.micDenied"),
      isGatewayLocalForWindow: recordWindow(
        "security.isGatewayLocalForWindow",
        wslGatewayLocal,
      ),
    },
    diagnostics: {
      memorySample: recordWindow("diagnostics.memorySample"),
    },
    closeAction: {
      get: recordWindow("closeAction.get", "background"),
      set: (...args) => {
        windowCalls.push(["closeAction.set", ...args]);
        return args[0] === "quit" ? "quit" : "background";
      },
    },
    trayIcon: {
      get: recordWindow("trayIcon.get", { show: true, canHide: false }),
      set: (...args) => {
        windowCalls.push(["trayIcon.set", ...args]);
        return { show: args[0] !== false, canHide: true };
      },
    },
  };
  for (const name of [
    "open",
    "navigate",
    "setBounds",
    "setOverlay",
    "setInactive",
    "close",
    "getState",
    "trackSession",
    "setAgentAct",
    "setControlOwner",
    "getControl",
    "control",
    "annotate",
  ]) {
    windows.browser[name] = recordWindow(`browser.${name}`, { from: `browser.${name}` });
  }

  const recordGateway = (name, result) => (...args) => {
    gatewayCalls.push([name, ...args]);
    return result;
  };
  const gateway = {
    stopForUpdate: recordGateway("stopForUpdate", Promise.resolve("stopped")),
    onInstallDispatched: recordGateway("onInstallDispatched"),
    onInstallFailed: recordGateway("onInstallFailed"),
    probePrimaryPortOwner: recordGateway(
      "probePrimaryPortOwner",
      Promise.resolve(primaryPortOwner),
    ),
    isCurrentBundleGateway: recordGateway(
      "isCurrentBundleGateway",
      Promise.resolve(isCurrentBundleGateway),
    ),
    canSwitchToRemoteCrew: recordGateway("canSwitchToRemoteCrew", canSwitchToRemoteCrew),
    switchToRemoteCrew: recordGateway("switchToRemoteCrew", Promise.resolve(switchOutcome)),
  };
  const logs = [];
  const runWslDetection = (...args) => {
    wslDetections.push(args);
    return detectWsl(...args);
  };
  const loaded = loadRegistrar(initAutoUpdate);
  const registrar = loaded.createIpcRegistrar({
    electron,
    store,
    windows,
    gateway,
    backendUrl,
    port,
    detectWsl: runWslDetection,
    crashScan: crashScan === undefined ? undefined : () => {
      crashScans.push(true);
      return typeof crashScan === "function" ? crashScan() : crashScan;
    },
    glog: (line) => logs.push(line),
    ...(externalTerminal ? { externalTerminal } : {}),
    ...(downloadExpectations ? { downloadExpectations } : {}),
    ...(getRequiredChannel ? { getRequiredChannel } : {}),
    relayCrewOpenerOverride,
    fetchGatewayAuth,
    cookieHeader,
    // Like main.js's readInternalSecret: the secret belongs to one gateway
    // URL, so a read that names no URL gets nothing.
    readInternalSecret: (gatewayUrl) => {
      secretReads.push(gatewayUrl);
      return gatewayUrl === backendUrl ? internalSecret : "";
    },
    clipboardImageTimeoutMs: 20,
    // The desktop pets' screen-capture setting; its calls land in windowCalls.
    petContentProtection: {
      get: recordWindow("petContentProtection.get", true),
      set: (...args) => {
        windowCalls.push(["petContentProtection.set", ...args]);
        return args[0] !== false;
      },
    },
  });

  return {
    ...loaded,
    registrar,
    electron,
    windows,
    gateway,
    store,
    handlers,
    listeners,
    order,
    windowCalls,
    gatewayCalls,
    appCalls,
    notifications,
    sentUpdates,
    wslDetections,
    shellCalls,
    crashScans,
    secretReads,
    dialogCalls,
    logs,
  };
}

function updaterHandle(overrides = {}) {
  const calls = [];
  return {
    calls,
    disabled: undefined,
    getInfo: () => ({ version: "2.0.0", packaged: true }),
    check: () => calls.push("check"),
    download: () => calls.push("download"),
    install: async () => { calls.push("install"); },
    ...overrides,
  };
}

function lastCall(calls, name) {
  const found = [...calls].reverse().find((entry) => entry[0] === name);
  assert.ok(found, `expected ${name} call`);
  return found;
}

const WSL_RESTRICTED_ERROR = "wsl:detect is restricted to the local dashboard";

function wslEvent(url = "http://localhost:5476/system/services") {
  return {
    sender: { id: "wsl-dashboard-sender" },
    senderFrame: { url },
  };
}

// Senders the three-gate local-dashboard check refuses: [label, harness
// options, sender URL].
const PICK_REJECTIONS = [
  ["wrong origin", {}, "https://remote.example/chat"],
  ["remote window", { wslOwner: { fake: "remote-window" }, wslGatewayLocal: false }, undefined],
  ["foreign port owner", { primaryPortOwner: "foreign" }, undefined],
  ["unknown port owner", { primaryPortOwner: "unknown" }, undefined],
];

async function assertWslRejected(invoke) {
  await assert.rejects(invoke, (error) => {
    assert.equal(error && error.message, WSL_RESTRICTED_ERROR);
    return true;
  });
}

// Review list: every main-process IPC channel the renderer can reach. A new
// channel is a new surface renderer content can call, so it is added here on
// purpose; the preload cross-checks in ipc-registrar.test.js catch a channel
// that one side has and the other lacks.
const SHELL_HANDLES = [
  "app-menu:execute",
  "app-menu:items",
  "browser:annotate",
  "browser:close",
  "browser:get-state",
  "browser:navigate",
  "browser:open",
  "browser:set-bounds",
  "browser:set-inactive",
  "browser:set-overlay",
  "close-action:get",
  "close-action:set",
  "crash-reports:get",
  "crash-reports:reveal",
  "dashboard:can-pick-folder",
  "dashboard:open-file",
  "dashboard:pick-folder",
  "external-terminal:detect",
  "external-terminal:open",
  "first-run:can-use-remote-crew",
  "first-run:use-remote-crew",
  "gateway:can-restart",
  "gateway:restart",
  "global-hotkey:get",
  "global-hotkey:set",
  "image:copy-at",
  "local-gateway:get",
  "local-gateway:set",
  "minimize-to-tray:get",
  "minimize-to-tray:set",
  "pane:clear-http-cache",
  "pet-content-protection:get",
  "pet-content-protection:set",
  "relay-crew:close-all",
  "relay-crew:open",
  "relay-crew:open-pane",
  "relay-crew:open-requests",
  "relay-crew:pane-bounds",
  "relay-crew:pane-close",
  "relay-crew:pane-inactive",
  "relay-crew:pane-overlay",
  "relay-crew:prewarm-pane",
  "remote-crew:forward-pane-ports",
  "remote-crew:usage",
  "tray-icon:get",
  "tray-icon:set",
  "wakatime:open-in-browser",
  "wsl:detect",
  "zoom:get",
  "zoom:set",
  "zoom:step",
].sort();

const SHELL_LISTENERS = [
  "badge:set",
  "dev-mode-changed",
  "focus-mode-chrome",
  "focus-mode-watch-cursor",
  "memory-sample",
  "mic:denied",
  "theme-accent-changed",
  "theme-mode-changed",
  "theme-splash-changed",
  "titlebar-overlay-theme",
  "window-control",
].sort();

const UPDATE_HANDLES = [
  "update:can-relaunch",
  "update:check",
  "update:download",
  "update:get-info",
  "update:install",
  "update:relaunch",
  "update:set-auto-download",
  "update:set-channel",
].sort();

module.exports = {
  ROOT,
  MODULE_PATH,
  SOURCE,
  MAIN_SOURCE,
  GATEWAY_SOURCE,
  PRELOAD_FILES,
  SHELL_HANDLES,
  SHELL_LISTENERS,
  UPDATE_HANDLES,
  preloadChannels,
  channelsRegisteredOutsideRegistrar,
  fakeStore,
  makeHotkeyStub,
  loadRegistrar,
  harness,
  updaterHandle,
  lastCall,
  WSL_RESTRICTED_ERROR,
  wslEvent,
  assertWslRejected,
  PICK_REJECTIONS,
};
