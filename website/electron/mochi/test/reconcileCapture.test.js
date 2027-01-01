"use strict";

/**
 * The reconcile tick and the chat panel's capture answer.
 *
 * This file loads mochi/index.js and mochi/panelWindow.js as they are. Each
 * module named in `standIns` below is a stand-in.
 * The test runs its ticks through the `mochi-instances:apply-now` handler
 * index.js registers; initMochi also starts one tick by itself and arms a
 * timer for more. index.js also gets a stand-in for `http`.
 * A panel page's capture request goes through a handler that
 * display-media.js's `createDisplayMediaHandler` builds from capture-trust.js's
 * `isSuspendedCaptureRequest`, a `createCaptureTrust` product whose `fromFrame`
 * returns the fake frame's own `wc`, a `getSources` that answers one screen, and
 * `platform: "linux"`.
 *
 * The rule the test asserts. A tick input is two things: what the host's
 * /api/apps answer says for Mochi (`enabled`, `disabled`, `hosted`, or no
 * usable answer: `unknown`), and where the pet's pointer leads (`self`: this
 * computer; `remote`: a live remote crew with Mochi on; `unreadable`: that
 * remote, with the instance list not readable).
 *   - `unknown`: the tick changes nothing.
 *   - `hosted`: the tick tears down.
 *   - `disabled`: the tick tears down, unless the crew it takes as shown is the
 *     remote and that crew counts as usable.
 *   - `enabled`: the tick takes the on path.
 * With `self` the crew taken as shown is this computer. With `remote` it is the
 * remote, and it counts as usable. With `unreadable` it is the crew shown
 * before the tick, and it counts as usable when the pet window is open.
 * After a teardown the panel's page gets nothing. After the on path it gets a
 * screen. After a tick that changes nothing it gets what it got before.
 * Rows: first ticks that read `enabled` with `self`; then one teardown input
 * with `self` (`disabled` or `hosted`); then each ordered pair of the inputs.
 */

const test = require("node:test");
const assert = require("node:assert");
const path = require("path");
const Module = require("module");

const { createCaptureTrust, isSuspendedCaptureRequest } = require("../../capture-trust");
const { createDisplayMediaHandler } = require("../../display-media");
const { MOCHI_APP } = require("../instanceGate");
const { MIGRATED_KEY, SELF_INSTANCE, setPetInstanceIn } = require("../machineStore");

const BASE = "http://localhost:6777";
const REMOTE = "remote-crew";
const REMOTE_PORT = 7001;
const INDEX = path.join(__dirname, "..", "index.js");
const PANEL = path.join(__dirname, "..", "panelWindow.js");

class FakeWebContents {
  constructor() { this.events = {}; }
  once(name, fn) { this.events[`once:${name}`] = fn; }
  on(name, fn) { this.events[name] = fn; }
  send() {}
  setWindowOpenHandler() {}
  isLoading() { return false; }
  isDestroyed() { return false; }
  isCrashed() { return false; }
  emit(name, ...args) { this.events[name]?.(...args); }
}

/** A stand-in request: `end()` answers at once with `status` and `body` as JSON. */
function answering(onResponse, status, body) {
  const req = {
    on() { return req; },
    destroy() {},
    end() {
      const text = JSON.stringify(body);
      onResponse({
        statusCode: status,
        resume() {},
        on(name, fn) { if (name === "data") fn(text); else if (name === "end") fn(); },
      });
    },
  };
  return req;
}

/**
 * Load index.js with its stand-ins, call `run` with the world, then put the
 * module loader and `setTimeout` back and clear the tick timers, whether the
 * load or `run` threw or not.
 */
async function withTick(run) {
  const created = [];
  const ipcHandlers = {};
  const stores = [];
  const tickTimers = [];
  /** What the stand-ins answer: the host's Mochi record, and whether the instance list can be read. */
  const gateway = { host: "enabled", listReadable: true };
  let petOpen = false;

  class FakeWindow {
    constructor() {
      this.visible = false;
      this.destroyed = false;
      this.loadedUrl = null;
      this.events = {};
      this.webContents = new FakeWebContents();
      created.push(this);
    }
    loadURL(u) { this.loadedUrl = u; }
    setVisibleOnAllWorkspaces() {}
    setAlwaysOnTop() {}
    once(name, fn) { this.events[name] = fn; }
    on(name, fn) { this.events[name] = fn; }
    show() { this.visible = true; }
    hide() { this.visible = false; }
    focus() {}
    isVisible() { return this.visible; }
    isDestroyed() { return this.destroyed; }
    destroy() { this.destroyed = true; }
    getBounds() { return { x: 0, y: 0, width: 320, height: 470 }; }
    setBounds() {}
  }

  class FakeStore {
    constructor(opts) {
      this.values = new Map(Object.entries((opts && opts.defaults) || {}));
      this.values.set(MIGRATED_KEY, true);
      this.path = path.join(__dirname, "no-such-store.json");
      stores.push(this);
    }
    get(key) { return this.values.get(key); }
    set(key, value) { this.values.set(key, value); }
  }

  /** The host gateway: /api/apps, /api/instances and the remote's connect route. */
  const requestGateway = (url, _options, onResponse) => {
    const route = new URL(url).pathname;
    if (route === "/api/apps") {
      if (gateway.host === "unknown") return answering(onResponse, 500, {});
      const record = { name: MOCHI_APP, enabled: gateway.host !== "disabled" };
      if (gateway.host === "hosted") record.manifest = { desktop: {} };
      return answering(onResponse, 200, [record]);
    }
    if (route === "/api/instances") {
      if (!gateway.listReadable) return answering(onResponse, 500, {});
      return answering(onResponse, 200, [{ id: REMOTE, local_port: REMOTE_PORT, status: { state: "connected" } }]);
    }
    if (route === `/api/instances/${REMOTE}/connect`) {
      return answering(onResponse, 200, { state: "connected", token: "remote-token", local_port: REMOTE_PORT });
    }
    return answering(onResponse, 404, {});
  };
  /** The remote crew's own /api/apps: Mochi is on there. */
  const httpStandIn = {
    request: (_url, _options, onResponse) => answering(onResponse, 200, [{ name: MOCHI_APP, enabled: true }]),
  };

  const nothing = () => {};
  const standIns = {
    electron: {
      app: { on: nothing, getPath: () => __dirname },
      autoUpdater: { on: nothing },
      BrowserWindow: FakeWindow,
      ipcMain: {
        on: (channel, fn) => { ipcHandlers[channel] = fn; },
        handle: (channel, fn) => { ipcHandlers[channel] = fn; },
      },
      screen: {
        getPrimaryDisplay: () => ({ workArea: { x: 0, y: 0, width: 1440, height: 900 } }),
        getDisplayMatching: () => ({ workArea: { x: 0, y: 0, width: 1440, height: 900 } }),
      },
      shell: { openExternal: nothing, showItemInFolder: nothing },
    },
    "electron-store": FakeStore,
    "../store-rename": { seedRenamedStore: nothing },
    "../store-file-mode": { STORE_FILE_MODE: 0o600, tightenStoreFileMode: nothing },
    "../gateway-request": { requestGateway },
    "./hostHandOff": { seedHostMachinePrefs: () => [] },
    "./petOverlays": {
      openPetWindow: () => { petOpen = true; },
      closePetWindow: () => { petOpen = false; },
      isPetWindowOpen: () => petOpen,
      rearmBlankedOverlays: nothing,
      hasBlankedOverlay: () => false,
      setPetWindowsHidden: nothing,
      setPetLogger: nothing,
    },
    "./avatarWindow": {
      closeAvatarWindowFromReconcile: nothing,
      setAvatarBaseUrl: nothing,
      resetAvatarChoiceGuard: nothing,
    },
    "./settingsWindow": { closeSettingsWindow: nothing, setSettingsBaseUrl: nothing },
    "./snipWindow": { closeSnipWindow: nothing },
    "./shortcuts": {
      ACCELERATORS: {},
      MOCHI_SHORTCUT_ACTIONS: [],
      setShortcutLogger: nothing,
      reserveMochiShortcuts: nothing,
      registerMochiShortcuts: () => null,
      areMochiShortcutsRegistered: () => false,
      currentMochiShortcuts: () => ({}),
      releaseMochiShortcuts: nothing,
    },
  };

  const handler = createDisplayMediaHandler({
    isTrustedRequest: createCaptureTrust({ fromFrame: (frame) => frame.wc }),
    isSuspendedRequest: isSuspendedCaptureRequest,
    getSources: async () => [{ id: "screen:0:0", name: "Entire Screen" }],
    platform: "linux",
  });

  const world = {
    /** Set what a tick reads from now on. */
    set(input) {
      gateway.host = input.host;
      gateway.listReadable = input.pointer !== "unreadable";
      setPetInstanceIn(stores[0], input.pointer === "self" ? SELF_INSTANCE : REMOTE);
    },
    /** Run one tick, after any tick in flight, through the handler index.js registered. */
    async tick() {
      await ipcHandlers["mochi-instances:apply-now"]();
    },
    /** Send one capture request from the page of the newest panel window that is not destroyed, and wait for its answer. */
    async ask() {
      const win = created.findLast((w) => !w.destroyed);
      assert.ok(win, "a panel window exists");
      const wc = win.webContents;
      wc.mainFrame ||= { url: win.loadedUrl, wc };
      let got = "no answer yet";
      await handler({ frame: wc.mainFrame }, (streams) => { got = streams.video ? "screen" : "nothing"; });
      return got;
    },
  };

  const origLoad = Module._load;
  const origSetTimeout = global.setTimeout;
  try {
    delete require.cache[require.resolve(INDEX)];
    delete require.cache[require.resolve(PANEL)];
    Module._load = function load(request, parent, isMain) {
      if (Object.hasOwn(standIns, request)) return standIns[request];
      if (request === "http" && parent && parent.filename === INDEX) return httpStandIn;
      return origLoad(request, parent, isMain);
    };
    // index.js arms its tick timer with a delay of seconds; the test arms none.
    global.setTimeout = function setTimeout(fn, delay, ...args) {
      const timer = origSetTimeout(fn, delay, ...args);
      if (delay >= 1000) tickTimers.push(timer);
      return timer;
    };
    require(INDEX).initMochi({
      backendUrl: BASE,
      fetchGatewayAuth: async () => ({ value: "token" }),
      glog: nothing,
      getMainWindow: () => null,
    });
    await run(world);
  } finally {
    // A tick in flight settles within one turn of the event loop: the stand-ins answer at once.
    await new Promise((resolve) => { setImmediate(resolve); });
    await new Promise((resolve) => { setImmediate(resolve); });
    for (const timer of tickTimers) clearTimeout(timer);
    global.setTimeout = origSetTimeout;
    Module._load = origLoad;
  }
}

const HOSTS = ["enabled", "disabled", "hosted", "unknown"];
const POINTERS = ["self", "remote", "unreadable"];
const INPUTS = HOSTS.flatMap((host) => POINTERS.map((pointer) => ({ host, pointer })));
const TEARDOWNS = [{ host: "disabled", pointer: "self" }, { host: "hosted", pointer: "self" }];
const label = (input) => `${input.host}/${input.pointer}`;

/** The rule in the header: what the page gets after a tick with `input`, and the state the next tick starts from. */
function afterTick(state, input) {
  if (input.host === "unknown") return state;
  const shown = input.pointer === "self" ? "self" : input.pointer === "remote" ? "remote" : state.shown;
  const usable = input.pointer === "remote" || (input.pointer === "unreadable" && state.petOpen);
  const teardown = input.host === "hosted" || (input.host === "disabled" && !(shown === "remote" && usable));
  if (teardown) return { answer: "nothing", shown: "self", petOpen: false };
  return { answer: "screen", shown, petOpen: true };
}

test("after the first enabled ticks and after each later tick, the panel's page gets what the rule in this file's header names, for each row: a teardown input, then each ordered pair of the tick inputs", async () => {
  for (const teardown of TEARDOWNS) {
    for (const first of INPUTS) {
      for (const second of INPUTS) {
        const row = [teardown, first, second];
        const name = row.map(label).join(" > ");
        await withTick(async (world) => {
          await world.tick();
          let state = { answer: "screen", shown: "self", petOpen: true };
          assert.strictEqual(await world.ask(), state.answer, `${name}: after the first ticks`);
          for (let at = 0; at < row.length; at += 1) {
            world.set(row[at]);
            await world.tick();
            state = afterTick(state, row[at]);
            assert.strictEqual(await world.ask(), state.answer, `${name}: after tick ${at + 1}`);
          }
        });
      }
    }
  }
});
