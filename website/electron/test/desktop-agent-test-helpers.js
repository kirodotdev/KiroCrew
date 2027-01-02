"use strict";

// Shared by the desktop-agent-*.test.js files (not itself a *.test.js file, so
// `node --test test/*.test.js` does not run it). Fakes for the Electron pieces
// runtime/desktop-agent/ is handed, and a harness that composes the real owner
// around them.

const path = require("node:path");
const Module = require("node:module");
const { EventEmitter } = require("node:events");

const { createShortcutReservations } = require("../shell-shortcut-reservations");
const { parseRecordedHotkey } = require("../global-hotkey");
const { watchRealInput } = require("../computer-use-grant");
const { init } = require("../runtime/desktop-agent/index");
const { createTrayFace } = require("../runtime/desktop-agent/tray-face");

const BACKEND_URL = "http://localhost:5476";

/**
 * The ceiling for a test that awaits one of these fakes' own signals (a load,
 * a gate call, a prompt): a signal that never comes fails that test by name
 * instead of holding the whole run.
 */
const BOUNDED = Object.freeze({ timeout: 5_000 });
// The app in front in the harness, the same at an ask's arrival and when it shows.
const FRONT_APP = "ASN:0x0-0x1a2b3c:";

/** A WebContents double: events, sends, the per-contents `ipc`, and a session. */
function fakeWebContents({ url = `${BACKEND_URL}/chat` } = {}) {
  const listeners = new Map();
  const ipcListeners = new Map();
  const wc = {
    url,
    sent: [],
    loads: [],
    fetches: [],
    destroyed: false,
    /** The zoom Chromium keeps for the page's origin. */
    zoom: 1,
    getZoomFactor: () => wc.zoom,
    windowOpenHandler: null,
    mainFrame: { url },
    on(name, fn) {
      if (!listeners.has(name)) listeners.set(name, []);
      listeners.get(name).push(fn);
      return wc;
    },
    once(name, fn) {
      const wrapped = (...args) => {
        wc.off(name, wrapped);
        fn(...args);
      };
      return wc.on(name, wrapped);
    },
    off(name, fn) {
      listeners.set(name, (listeners.get(name) || []).filter((f) => f !== fn));
      return wc;
    },
    emit(name, ...args) {
      for (const fn of [...(listeners.get(name) || [])]) fn(...args);
    },
    listenerCount: (name) => (listeners.get(name) || []).length,
    send(channel, ...args) {
      wc.sent.push([channel, ...args]);
    },
    /** The input this app sent the page, each as `type x,y`. */
    input: [],
    // As Electron does, it is heard before the page has it, as the person's own is.
    sendInputEvent(one) {
      let kept = true;
      wc.emit("before-mouse-event", { preventDefault: () => { kept = false; } }, one);
      if (kept) wc.input.push(`${one.type} ${one.x},${one.y}${one.clickCount > 1 ? ` click ${one.clickCount}` : ""}`);
    },
    ipc: {
      on(channel, fn) {
        ipcListeners.set(channel, fn);
      },
    },
    askSync(channel) {
      const event = { returnValue: undefined };
      ipcListeners.get(channel)(event);
      return event.returnValue;
    },
    setWindowOpenHandler(fn) {
      wc.windowOpenHandler = fn;
    },
    session: {
      fetch: async (target) => {
        wc.fetches.push(target);
        return { arrayBuffer: async () => new ArrayBuffer(0) };
      },
    },
    loadURL(target) {
      wc.loads.push(target);
      wc.url = target;
      wc.resolveLoaded(target);
    },
    getURL: () => wc.url,
    isDestroyed: () => wc.destroyed,
  };
  /** Resolves with the URL of the first loadURL, the signal a load test waits on. */
  wc.loaded = new Promise((resolve) => { wc.resolveLoaded = resolve; });
  return wc;
}

/** A BrowserWindow double that records how it was made and shown. */
function fakeBrowserWindowClass() {
  const made = [];
  class FakeBrowserWindow {
    constructor(options) {
      this.options = options;
      this.calls = [];
      this.visible = false;
      this.focused = false;
      this.destroyed = false;
      this.handlers = new Map();
      this.bounds = { x: options.x, y: options.y, width: options.width, height: options.height };
      this.webContents = fakeWebContents({ url: "" });
      made.push(this);
    }
    record(name, ...args) {
      this.calls.push([name, ...args]);
    }
    on(name, fn) {
      if (!this.handlers.has(name)) this.handlers.set(name, []);
      this.handlers.get(name).push(fn);
    }
    emit(name, ...args) {
      for (const fn of this.handlers.get(name) || []) fn(...args);
    }
    setAlwaysOnTop(...args) { this.record("setAlwaysOnTop", ...args); }
    setVisibleOnAllWorkspaces(...args) { this.record("setVisibleOnAllWorkspaces", ...args); }
    setContentProtection(...args) { this.record("setContentProtection", ...args); }
    setBounds(bounds, animate) {
      if (animate === undefined) this.record("setBounds", bounds);
      else this.record("setBounds", bounds, animate);
      this.bounds = bounds;
      this.emit("resize");
    }
    getBounds() { return { ...this.bounds }; }
    invalidateShadow() { this.record("invalidateShadow"); }
    setIgnoreMouseEvents(...args) { this.record("setIgnoreMouseEvents", ...args); }
    // As Electron does, a window that shows emits `show`.
    showInactive() {
      this.record("showInactive");
      const was = this.visible;
      this.visible = true;
      if (!was) this.emit("show");
    }
    show() { this.record("show"); this.visible = true; }
    // As macOS does, a window that takes the keys says so within the call.
    focus() {
      this.record("focus");
      const had = this.focused;
      this.focused = true;
      if (!had) this.keys(true);
    }
    // The keys go to the app in front. A window that has none says nothing.
    blur() {
      this.record("blur");
      if (this.focused) this.keys(false);
    }
    /** The keys come by a click, or go. *tells*: which say so, both unless given. */
    keys(on, tells = [this.webContents, this]) {
      this.focused = on;
      for (const from of tells) from.emit(on ? "focus" : "blur");
    }
    // As Electron does, a window that hides emits `hide`.
    hide() {
      this.record("hide");
      const was = this.visible;
      this.visible = false;
      if (was) this.emit("hide");
    }
    isVisible() { return this.visible; }
    isFocused() { return this.focused; }
    isFocusable() { return true; }
    isDestroyed() { return this.destroyed; }
    destroy() {
      if (this.destroyed) return;
      this.destroyed = true;
      this.webContents.destroyed = true;
      this.emit("closed");
    }
  }
  return { FakeBrowserWindow, made };
}

/** globalShortcut double: `taken` names chords another program holds. */
function fakeGlobalShortcut({ taken = [], throws = [] } = {}) {
  const registered = new Map();
  const log = [];
  return {
    registered,
    log,
    taken: new Set(taken),
    register(accelerator, fn) {
      log.push(["register", accelerator]);
      if (throws.includes(accelerator)) throw new Error("bad accelerator");
      if (this.taken.has(accelerator) || registered.has(accelerator)) return false;
      registered.set(accelerator, fn);
      return true;
    },
    unregister(accelerator) {
      log.push(["unregister", accelerator]);
      registered.delete(accelerator);
    },
    unregisterAll() {
      throw new Error("the desktop agent must never unregister every chord");
    },
  };
}

/**
 * The gateway the shell's own requests reach (run-stop.js), as a `fetch`
 * double. Unheld, a stop answers with a stopped run and a state read with a
 * *run* one, idle unless the test says otherwise. `hold()` makes every later request wait for the test: `next()`
 * resolves with the next request, which the test answers with
 * `respond({ ok, status, body })` or `fail()`.
 */
function fakeGatewayFetch(run = "idle") {
  const calls = [];
  const unclaimed = [];
  const waiting = [];
  let held = false;
  let read = run;
  const answer = (call) => (call.method === "POST"
    ? { body: { run: { state: "stopped", reason: "person", target_app: "" } } }
    : { body: { run: { state: read, reason: "", target_app: "" }, open: read === "running" } });
  function fetchFn(url, init = {}) {
    const call = { url: new URL(url), method: init.method || "GET", signal: init.signal, cookie: init.headers?.Cookie || "" };
    calls.push(call);
    const answered = new Promise((resolve, reject) => {
      call.respond = ({ ok = true, status = ok ? 200 : 500, body = {} } = {}) => {
        // A token is exchanged for a session, as the gateway does it.
        const set = ok && call.url.searchParams.has("token") ? ["mc_token_7788=session-1; HttpOnly; Path=/; SameSite=Lax"] : [];
        resolve({ ok, status, headers: { getSetCookie: () => set }, json: async () => body });
      };
      call.fail = (err = new TypeError("fetch failed")) => reject(err);
    });
    if (!held) call.respond(answer(call));
    else if (waiting.length) waiting.shift()(call);
    else unclaimed.push(call);
    return answered;
  }
  return {
    fetchFn,
    calls,
    hold() { held = true; },
    /** What a state read answers for the run from now on. */
    reads(state) { read = state; },
    next: () => (unclaimed.length
      ? Promise.resolve(unclaimed.shift())
      : new Promise((resolve) => { waiting.push(resolve); })),
    /** The requests as `METHOD /path`, each signed in, none naming another origin. */
    seen: () => calls.map((call) => `${call.method} ${call.url.pathname}`),
  };
}

/**
 * Electron's `screen` double: the pointer and the display under it (its `id`,
 * `internal`, `bounds` and `workArea`), which a test moves, any other
 * displays (`others`, each in Electron's `Display` shape), and its display
 * events, which a test emits.
 */
function fakeScreen() {
  const listeners = new Map();
  const copy = (display) => ({ ...display, bounds: { ...display.bounds }, workArea: { ...display.workArea } });
  const screen = {
    pointer: { x: 2000, y: 300 },
    id: 2,
    internal: false,
    bounds: { x: 1440, y: 0, width: 1920, height: 1080 },
    workArea: { x: 1440, y: 25, width: 1920, height: 1055 },
    others: [],
    underPointer: () => copy({ id: screen.id, internal: screen.internal, bounds: screen.bounds, workArea: screen.workArea }),
    getCursorScreenPoint: () => ({ ...screen.pointer }),
    getDisplayNearestPoint: () => screen.underPointer(),
    getAllDisplays: () => [screen.underPointer(), ...screen.others.map(copy)],
    on(name, fn) {
      if (!listeners.has(name)) listeners.set(name, []);
      listeners.get(name).push(fn);
      return screen;
    },
    removeListener(name, fn) {
      const list = listeners.get(name) || [];
      const at = list.indexOf(fn);
      if (at >= 0) list.splice(at, 1);
      return screen;
    },
    emit(name, ...args) {
      for (const fn of [...(listeners.get(name) || [])]) fn({}, ...args);
    },
    listenerCount: (name) => (listeners.get(name) || []).length,
  };
  return screen;
}

/** Electron's `nativeImage` double: each image remembers the path it came from. */
function fakeNativeImage({ empty = () => false } = {}) {
  const loads = [];
  return {
    loads,
    createFromPath(file) {
      loads.push(file);
      const image = {
        path: file,
        template: false,
        setTemplateImage(on) { image.template = on; },
        isEmpty: () => empty(file),
      };
      return image;
    },
  };
}

/** A menu bar item double: the images and tooltips put on it, in order. */
function fakeTray() {
  const tray = {
    images: [],
    tips: [],
    destroyed: false,
    setImage(image) { tray.images.push(image.path); },
    setToolTip(tip) { tray.tips.push(tip); },
    isDestroyed: () => tray.destroyed,
  };
  return tray;
}

function fakeStore(initial = {}) {
  const data = { ...initial };
  const writes = [];
  return {
    data,
    writes,
    get: (key) => data[key],
    set(key, value) {
      data[key] = value;
      writes.push([key, value]);
    },
  };
}

/**
 * Compose the real desktop agent owner around fakes. `local` is the set of
 * senders the stand-in local-dashboard gate admits (plus any surface the owner
 * admits itself, as the registrar's gate does).
 */
function harness({
  platform = "darwin",
  ownership = "spawned",
  listener = async () => true,
  storeValues = {},
  taken = [],
  throws = [],
  run,
  openInApp,
  micStatus = "not-determined",
  askAnswer = true,
  openAskApp,
  hasAskApp,
  // Whether the gateway says the feature preview is on; null leaves the read
  // to the owner's own request (run-stop.js).
  preview = async () => true,
  frontApp = async () => FRONT_APP,
  // The files of this app's gateway cover the listeners; given, the shell keeps a session.
  holdsListener,
} = {}) {
  const handlers = new Map();
  const listeners = new Map();
  const appListeners = [];
  const lines = [];
  const gated = [];
  const local = new WeakSet();
  const admitted = new WeakMap();
  const allContents = [];
  const asks = [];
  let clock = 1_000_000;
  let trayRebuilds = 0;
  // The menu bar item, which a test can turn off (null) or make again, and the
  // real face owner around it.
  const menuBar = { tray: fakeTray() };
  const images = fakeNativeImage();
  let frontReads = 0;
  /** Bundles the shell opened, to bring their app to the front. */
  const opened = [];
  // `probe`, when set, stands in for the port probe the registrar's gate awaits
  // after its other checks: a test holds a call at the gate with it.
  const state = { ownership, listener, micStatus, askAnswer, preview, token: "minted-token", probe: null };
  const gateway = fakeGatewayFetch(run);
  let mints = 0;
  const { FakeBrowserWindow, made } = fakeBrowserWindowClass();
  const screen = fakeScreen();
  const globalShortcut = fakeGlobalShortcut({ taken, throws });
  const reservations = createShortcutReservations({ platform: "darwin" });
  const store = fakeStore(storeValues);
  // Electron's `app`: the real-input watch listens on it. `dock` lists any
  // activation-policy or Dock call, in order; the desktop agent makes none.
  const dock = [];
  const app = {
    on: (name, fn) => appListeners.push({ name, fn }),
    // As macOS answers: also while the panel has the keys over another app, which stays in front.
    isActive: () => state.inFront === true || made.some((one) => one.focused),
    setActivationPolicy: (policy) => dock.push(["setActivationPolicy", policy]),
    dock: { show: () => { dock.push(["dock.show"]); } },
  };
  const inputWatch = watchRealInput({ app, now: () => clock });
  // Electron's `powerMonitor`: the panel listens for the screen lock on it.
  const powerMonitor = new EventEmitter();
  const created = (wc) => {
    allContents.push(wc);
    for (const { name, fn } of appListeners) if (name === "web-contents-created") fn({}, wc);
  };
  /** The main window, open and without the keys. */
  class FakeMainWindow extends EventEmitter {
    constructor() { super(); Object.assign(this, { focused: false, focusable: true, destroyed: false }); }
    isFocused() { return this.focused; }
    isVisible() { return true; }
    isFocusable() { return this.focusable; }
    isDestroyed() { return this.destroyed; }
    setFocusable(on) { this.focusable = on; }
    focus() {
      this.focused = this.focusable;
      if (this.focused) this.emit("focus");
    }
    show() { this.focus(); }
  }
  const main = new FakeMainWindow();
  const windows = [main];
  const BaseWindow = { getAllWindows: () => [...windows, ...made] };
  const OriginalWindow = FakeBrowserWindow;
  class TrackedWindow extends OriginalWindow {
    constructor(options) {
      super(options);
      created(this.webContents);
    }
  }
  /** The app in front, when it is another one: *state.behind*, unless this app is. */
  const inFront = () => (state.behind && state.inFront !== true ? { bundle: state.behind } : null);
  const agent = init({
    electron: {
      app,
      ipcMain: {
        handle: (channel, fn) => handlers.set(channel, fn),
        on: (channel, fn) => listeners.set(channel, fn),
      },
      globalShortcut,
      BaseWindow,
      BrowserWindow: TrackedWindow,
      screen,
      webContents: { getAllWebContents: () => allContents.filter((wc) => !wc.destroyed) },
      powerMonitor,
      systemPreferences: {
        getMediaAccessStatus: (kind) => {
          if (kind !== "microphone") throw new Error(`asked for ${kind}`);
          if (typeof state.micStatus === "function") return state.micStatus();
          return state.micStatus;
        },
        askForMediaAccess: async (kind) => {
          asks.push(kind);
          if (typeof state.askAnswer === "function") return state.askAnswer();
          return state.askAnswer;
        },
      },
    },
    store,
    platform,
    backendUrl: BACKEND_URL,
    preloadPath: "/virtual/electron/preload.js",
    mintLocalToken: async () => {
      mints += 1;
      return state.token;
    },
    holdsListener,
    fetchFn: gateway.fetchFn,
    previewOn: preview ? () => state.preview() : undefined,
    assertLocalDashboard: async (event, channel) => {
      gated.push(channel);
      const sender = event && event.sender;
      if (!sender || !(local.has(sender) || admitted.has(sender))) {
        throw new Error(`${channel} is restricted to the local dashboard`);
      }
      if (state.probe) await state.probe(channel);
    },
    admitLocalSurface: (wc, win) => {
      admitted.set(wc, win);
      return () => admitted.delete(wc);
    },
    isLocalSurface: (win) => Boolean(win) && !win.isDestroyed() && win._mcBackendUrl === BACKEND_URL,
    getGatewayOwnership: () => state.ownership,
    ownsLocalListener: () => state.listener(),
    inputWatch,
    parseRecordedHotkey,
    reservations,
    openInApp,
    refreshTrayMenu: () => { trayRebuilds += 1; },
    trayFace: createTrayFace({ getTray: () => menuBar.tray, nativeImage: images, dir: "/virtual/electron", platform }),
    hasTray: () => menuBar.tray !== null,
    openAskApp,
    hasAskApp,
    openPath: async (target) => { opened.push(target); return ""; },
    frontNow: () => {
      state.keysAtRead = made.at(-1).focused;
      return inFront();
    },
    readFront: async ({ behind = false } = {}) => {
      state.looks = (state.looks || 0) + 1;
      const app = behind ? { bundle: state.behind } : inFront();
      await state.answered;
      return app;
    },
    runs: async () => (await state.behindRuns) !== false,
    frontApp: () => {
      frontReads += 1;
      return frontApp();
    },
    log: (line) => lines.push(line),
  });

  /** A dashboard document the gate admits, already watched for input. */
  function dashboard({ admit = true, url = `${BACKEND_URL}/settings/computer-use` } = {}) {
    const wc = fakeWebContents({ url });
    if (admit) local.add(wc);
    created(wc);
    return wc;
  }
  const eventFor = (sender, overrides = {}) => ({ sender, senderFrame: sender && sender.mainFrame, ...overrides });
  const invoke = (channel, sender, ...args) => handlers.get(channel)(eventFor(sender), ...args);
  const send = (channel, sender, ...args) => listeners.get(channel)(eventFor(sender), ...args);
  const panel = () => made.at(-1) || null;

  return {
    agent,
    powerMonitor,
    handlers,
    listeners,
    lines,
    gated,
    made,
    panel,
    dock,
    main,
    /** Another window of this app opens, with the keys. */
    opens: () => { const one = new FakeMainWindow(); windows.push(one); one.focus(); },
    screen,
    store,
    globalShortcut,
    reservations,
    asks,
    opened,
    /** Electron's app tells *name*. */
    appSays: (name) => { for (const one of appListeners) if (one.name === name) one.fn({}); },
    state,
    dashboard,
    eventFor,
    invoke,
    send,
    gateway,
    mints: () => mints,
    advance: (ms) => { clock += ms; },
    trayRebuilds: () => trayRebuilds,
    frontReads: () => frontReads,
    menuBar,
    /** The faces the menu bar item took, by name, in order. */
    trayFaces: () => (menuBar.tray ? menuBar.tray.images.map(faceOfImage) : []),
  };
}

/** The face an image path names (`.../agent-<face>Template.png`, or the
 *  item's own `.../trayTemplate.png` for `rest`). */
const faceOfImage = (file) => (String(file).endsWith("/trayTemplate.png") ? "rest" : String(file).split("/agent-").pop().split("Template.png")[0]);

const PRELOAD = path.join(__dirname, "..", "preload.js");

/**
 * The dashboard preload, loaded against a fake `electron`: `exposed` holds every
 * bridge it exposed, `api` the desktop agent's. `emit(channel)` delivers a
 * main-process send with a payload; `listening(channel)` counts its listeners.
 * `options.invoke(channel, ...args)`, when given, is what main answers an invoke, and
 * `options.sync` what it answers each synchronous read, by channel.
 */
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
      sendSync: (channel) => (channel === "dashboard:is-remote-gateway" ? remote : options.sync?.[channel]),
      invoke: (channel, ...args) => {
        calls.push(["invoke", channel, ...args]);
        return Promise.resolve(options.invoke ? options.invoke(channel, ...args) : `answer:${channel}`);
      },
      on: (channel, fn) => {
        if (!on.has(channel)) on.set(channel, new Set());
        on.get(channel).add(fn);
      },
      removeListener: (channel, fn) => on.get(channel)?.delete(fn),
    },
    webUtils: { getPathForFile: () => "" },
  };
  const emit = (channel, payload = "payload") => {
    for (const fn of [...(on.get(channel) || [])]) fn({ sender: "ipc" }, payload);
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
  return { exposed, api: exposed.desktopAgentAPI, calls, emit, listening: (channel) => (on.get(channel) || new Set()).size };
}

module.exports = {
  BACKEND_URL,
  BOUNDED,
  FRONT_APP,
  fakeWebContents,
  fakeBrowserWindowClass,
  fakeScreen,
  fakeGatewayFetch,
  fakeGlobalShortcut,
  fakeStore,
  fakeNativeImage,
  fakeTray,
  faceOfImage,
  harness,
  loadPreload,
};
