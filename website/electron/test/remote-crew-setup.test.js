const { readFileSync: readSource } = require("./source-with-owners");
"use strict";

const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert");

const {
  MISSING_HOST_ERROR,
  parseRemoteCrewFields,
  remoteCrewAction,
  remoteCrewDraft,
  saveRemoteCrewConfig,
} = require("../remote-crew-setup");
const { DEFAULT_REMOTE_BIN } = require("../remote-token");

const SUPERVISOR_PATH = path.join(__dirname, "..", "gateway-supervisor.js");
const { createGatewaySupervisor } = require(SUPERVISOR_PATH);
const { createWindowLifecycle } = require("../window-lifecycle");

// The gateway supervisor's source: the runtime/gateway/ owners that define code
// these pins read, then the facade, as one text because the pins hold over all of
// it.
const SUPERVISOR_FILES = [
  "runtime/gateway/home-lock.js",
  "runtime/gateway/successor-handoff.js",
  "runtime/gateway/failure-dialog.js",
  "runtime/gateway/holder-decision.js",
  "runtime/gateway/shutdown.js",
  "runtime/gateway/reconnect.js",
  "gateway-supervisor.js",
];

function fakeStore(initial = {}) {
  const data = { ...initial };
  return {
    data,
    get(key, fallback) {
      return Object.prototype.hasOwnProperty.call(data, key) ? data[key] : fallback;
    },
    set(key, value) { data[key] = value; },
  };
}

// Every state the failure dialog can be in, with the action each one owes. A
// client-only launch is the whole condition, because only a crew elsewhere can
// answer this port; whether one is stored decides add from edit. Whether the
// dialog can retry at all is the dialog's own condition, asserted where it
// renders the action.
const ACTION_CASES = [
  {
    name: "client-only launch with nothing stored asks for a first address",
    state: { localGatewayOff: true, remoteHost: "" },
    expected: "add",
  },
  {
    name: "a stored address that nothing answers stays correctable",
    state: { localGatewayOff: true, remoteHost: "myhost" },
    expected: "edit",
  },
  {
    name: "a whitespace host is not an address",
    state: { localGatewayOff: true, remoteHost: "   " },
    expected: "add",
  },
  {
    name: "an absent host field reads the same as an empty one",
    state: { localGatewayOff: true },
    expected: "add",
  },
  {
    name: "a crashed local gateway is not answered by a crew address",
    state: { localGatewayOff: false, remoteHost: "" },
    expected: null,
  },
  {
    name: "a port conflict is not answered by a crew address either",
    state: { localGatewayOff: false, remoteHost: "myhost" },
    expected: null,
  },
  { name: "an empty state offers nothing", state: {}, expected: null },
];

test("remoteCrewAction answers every dialog state", () => {
  for (const { name, state, expected } of ACTION_CASES) {
    assert.strictEqual(remoteCrewAction(state), expected, name);
  }
  assert.strictEqual(remoteCrewAction(), null, "no argument offers nothing");
});

test("parseRemoteCrewFields reads a save and rejects a dismissal", () => {
  assert.strictEqual(parseRemoteCrewFields(null), null);
  assert.strictEqual(parseRemoteCrewFields(""), null);
  assert.strictEqual(parseRemoteCrewFields("Remote crew for port 5476"), null);
  assert.strictEqual(parseRemoteCrewFields("{not json"), null);
  assert.strictEqual(parseRemoteCrewFields("[\"host\"]"), null);
  assert.strictEqual(parseRemoteCrewFields("{\"host\": null}").host, "");

  assert.deepStrictEqual(
    parseRemoteCrewFields(JSON.stringify({
      host: "  myhost  ",
      binPath: " ~/.local/bin/kirocrew ",
      remotePort: " 5477 ",
      remotePath: " ~/.toolbox/bin ",
    })),
    {
      host: "myhost",
      binPath: "~/.local/bin/kirocrew",
      remotePort: "5477",
      remotePath: "~/.toolbox/bin",
      manageTunnel: false,
    },
  );
  // Only a literal true opts in: a truthy string from a tampered form does not.
  assert.strictEqual(parseRemoteCrewFields(JSON.stringify({ host: "h", manageTunnel: true })).manageTunnel, true);
  assert.strictEqual(parseRemoteCrewFields(JSON.stringify({ host: "h", manageTunnel: "yes" })).manageTunnel, false);
});

test("saveRemoteCrewConfig stores a validated crew under the launch port", () => {
  const store = fakeStore();
  const result = saveRemoteCrewConfig(store, 5476, {
    host: "myhost.example.com",
    binPath: "~/.local/bin/kirocrew",
    remotePort: "5477",
    remotePath: "~/.toolbox/bin:/usr/bin",
  });

  assert.deepStrictEqual(result, { saved: true, error: null });
  assert.deepStrictEqual(store.data.remoteHosts, {
    5476: {
      host: "myhost.example.com",
      binPath: "~/.local/bin/kirocrew",
      remotePort: "5477",
      remotePath: "~/.toolbox/bin:/usr/bin",
      manageTunnel: false,
    },
  });
});

test("saveRemoteCrewConfig saves an SSH config alias with an underscore", () => {
  for (const host of ["my_host", "_box", "host_1.example.com"]) {
    const store = fakeStore();
    assert.deepStrictEqual(saveRemoteCrewConfig(store, 5476, { host }), { saved: true, error: null }, host);
    assert.strictEqual(store.data.remoteHosts[5476].host, host);
  }
});

test("saveRemoteCrewConfig records the managed-tunnel opt-in, and clears it when unchecked", () => {
  const store = fakeStore();
  saveRemoteCrewConfig(store, 5477, { host: "devbox", manageTunnel: true });
  assert.strictEqual(store.data.remoteHosts[5477].manageTunnel, true);
  saveRemoteCrewConfig(store, 5477, { host: "devbox" });
  assert.strictEqual(store.data.remoteHosts[5477].manageTunnel, false);
});

test("saveRemoteCrewConfig defaults the binary path and keeps a stored name", () => {
  const store = fakeStore({ remoteHosts: { 5476: { defaultName: "My Crew" } } });
  const result = saveRemoteCrewConfig(store, "5476", { host: "clouddesk" });

  assert.deepStrictEqual(result, { saved: true, error: null });
  assert.deepStrictEqual(store.data.remoteHosts["5476"], {
    defaultName: "My Crew",
    host: "clouddesk",
    binPath: DEFAULT_REMOTE_BIN,
    remotePort: "",
    remotePath: "",
    manageTunnel: false,
  });
});

// A rejected form must leave the launch untouched: a half-written entry would
// make the next attempt dial a crew the user never finished naming.
const REFUSED_CASES = [
  { name: "no host", fields: {}, port: 5476, error: MISSING_HOST_ERROR },
  { name: "whitespace host", fields: { host: "  " }, port: 5476, error: MISSING_HOST_ERROR },
  { name: "invalid host", fields: { host: "my host!" }, port: 5476 },
  { name: "binary path traversal", fields: { host: "myhost", binPath: "../kirocrew" }, port: 5476 },
  { name: "non-numeric remote port", fields: { host: "myhost", remotePort: "http" }, port: 5476 },
  { name: "out-of-range remote port", fields: { host: "myhost", remotePort: "99999" }, port: 5476 },
  { name: "remote PATH traversal", fields: { host: "myhost", remotePath: "../bin" }, port: 5476 },
  // Port 80 is the one port the per-port lookup cannot key on, so a crew stored
  // there would be read as a gateway on this machine.
  { name: "unselectable port 80", fields: { host: "myhost" }, port: 80 },
  { name: "port zero", fields: { host: "myhost" }, port: 0 },
  { name: "non-numeric port", fields: { host: "myhost" }, port: "5476-old" },
];

test("saveRemoteCrewConfig writes nothing when the form is refused", () => {
  for (const { name, fields, port, error } of REFUSED_CASES) {
    const store = fakeStore();
    const result = saveRemoteCrewConfig(store, port, fields);
    assert.strictEqual(result.saved, false, name);
    assert.ok(result.error, `${name} states a reason`);
    if (error) assert.strictEqual(result.error, error, name);
    assert.strictEqual(store.data.remoteHosts, undefined, `${name} leaves the store alone`);
  }
});

test("the failure dialog offers the crew form and retries once it is saved", () => {
  const source = SUPERVISOR_FILES
    .map((file) => readSource(path.join(__dirname, "..", file), "utf8"))
    .join("\n");

  assert.match(
    source,
    /remoteCrew === "edit" \? "Edit" : "Add"/,
    "the button label names which of the two actions this is",
  );
  assert.match(
    source,
    /<div class="row">[^]*?\$\{remoteSetupButton\}/,
    "the dialog's action row renders the button it built",
  );
  assert.match(
    source,
    /crewAction: remoteCrewAction\(/,
    "the call site decides the action with the enumerated helper",
  );
  assert.match(
    source,
    /const remoteCrew = noRetry \? null : crewAction;/,
    "the dialog withholds the action when it cannot retry",
  );
  assert.match(
    source,
    /action === "configure-remote"[^]*?saveRemoteCrewConfig\(store, PORT, fields\)/,
    "the handler stores the collected fields for the launch port",
  );
  assert.match(
    source,
    /draft = fields;/,
    "a refused save reopens the form on what the user typed",
  );
  assert.match(
    source,
    /const RETRY_ACTIONS = new Set\(\[[^\]]*"configure-remote"[^\]]*\]\);/,
    "a saved crew is one of the retry actions",
  );
  assert.match(
    source,
    /if \(RETRY_ACTIONS\.has\(action\)\) \{\s*gatewayStartFailure = null;/,
    "a saved crew falls into the existing retry path",
  );
});

test("one parser and one writer serve both surfaces", () => {
  const lifecycle = readSource(
    path.join(__dirname, "..", "window-lifecycle.js"),
    "utf8",
  );
  // Scoped to this prompt's own body: the file holds other prompts that parse
  // their own, different payloads, and those are none of this change's business.
  const start = lifecycle.indexOf("async function promptRemoteHost()");
  const end = lifecycle.indexOf("async function refreshToken()", start);
  assert.ok(start > 0 && end > start, "the remote-host prompt was located");
  const prompt = lifecycle.slice(start, end);

  assert.match(
    prompt,
    /parseRemoteCrewFields\(savedTitle\)/,
    "the dashboard form decodes through the shared parser",
  );
  assert.doesNotMatch(
    prompt,
    /JSON\.parse\(/,
    "and holds no second inline parse of the same payload",
  );
  assert.match(
    prompt,
    /saveRemoteCrewConfig\(store, focusedPort, fields\)/,
    "and writes through the shared validated writer",
  );
  assert.doesNotMatch(
    prompt,
    /\bbin:/,
    "and reports the binary path under the name the parser reads",
  );
});

test("remoteCrewDraft normalizes whatever the form reopens on", () => {
  assert.deepStrictEqual(
    remoteCrewDraft(),
    { host: "", binPath: "", remotePort: "", remotePath: "", manageTunnel: false },
  );
  assert.deepStrictEqual(
    remoteCrewDraft({ host: "myhost", remotePort: 5477 }),
    { host: "myhost", binPath: "", remotePort: "5477", remotePath: "", manageTunnel: false },
  );
  assert.deepStrictEqual(
    remoteCrewDraft({ defaultName: "My Crew" }),
    { host: "", binPath: "", remotePort: "", remotePath: "", manageTunnel: false },
  );
});

test("remoteCrewDraft opens on the tunnel default only where no choice was stated", () => {
  const on = { tunnelByDefault: true };
  assert.strictEqual(remoteCrewDraft({}, on).manageTunnel, true, "a crew being added");
  assert.strictEqual(
    remoteCrewDraft({ host: "myhost", binPath: "kirocrew" }, on).manageTunnel,
    true,
    "a crew saved before the option existed",
  );
  assert.strictEqual(
    remoteCrewDraft({ host: "myhost", manageTunnel: false }, on).manageTunnel,
    false,
    "a stated opt-out is kept",
  );
  assert.strictEqual(remoteCrewDraft({ manageTunnel: true }).manageTunnel, true);
});

test("saving the dialog's form unticked ends the fallback forward, and Retry does not reopen it", async () => {
  const crew = { host: "devbox", binPath: "kirocrew", remotePort: "", remotePath: "", manageTunnel: false };
  const { supervisor, hostWindow, tunnels } = captureDialogHtml(
    { runLocalGateway: false, remoteHosts: { 5476: crew } },
    // dialog -> open the form -> save it unticked -> the Retry's dialog -> quit
    ["mc-action:configure-remote", JSON.stringify({ host: "devbox", manageTunnel: false }), "mc-action:quit"],
    // The listener probe finds the port free, so the launch keeps a fallback.
    { execFileFn: (_file, _args, _options, callback) => callback(null, "", "") },
  );
  await supervisor.start();
  assert.strictEqual(tunnels.length, 1, "the launch keeps a fallback forward");
  await supervisor.connect(hostWindow);
  assert.ok(tunnels[0].child.killed, "the save that stays unticked ends it");
  assert.strictEqual(tunnels.length, 1, "and the Retry's probe opens no new one");
});

test("the error dialog's Add Remote Crew form opens with the tunnel ticked", async () => {
  const { supervisor, hostWindow, loaded } = captureDialogHtml(
    { runLocalGateway: false },
    ["mc-action:configure-remote", null, "mc-action:quit"],
  );
  await supervisor.start();
  await supervisor.connect(hostWindow);
  assert.match(loaded[1], /id="mt" checked/, "a new crew must not be saved without its forward");
});

// The dialog's markup is the product here, so these drive the REAL dialog
// through the supervisor with a fake BrowserWindow and read what it loaded.
// A structural assertion cannot tell a button that is built from one that is
// rendered.
function captureDialogHtml(storeData, actions = ["mc-action:quit"], options = {}) {
  const loaded = [];
  const queue = [...actions];
  const messageBoxes = [];
  const tunnels = [];
  const BrowserWindowFake = class {
    constructor(options) {
      this.options = options;
      this.handlers = {};
    }

    setMenu() {}

    isDestroyed() { return false; }

    on(event, handler) {
      (this.handlers[event] = this.handlers[event] || []).push(handler);
      return this;
    }

    loadURL(url) {
      const prefix = "data:text/html;charset=utf-8,";
      loaded.push(decodeURIComponent(url.slice(prefix.length)));
      const title = queue.shift();
      // A queued null is a window closed without reporting anything, which is
      // how the form says it was dismissed.
      if (title !== null && title !== undefined) {
        for (const handler of this.handlers["page-title-updated"] || []) {
          handler({}, title);
        }
      }
      for (const handler of this.handlers.closed || []) handler();
    }
  };

  const hostWindow = {
    destroyed: false,
    isDestroyed() { return this.destroyed; },
    isMinimized() { return false; },
    restore() {},
    show() {},
    focus() {},
    destroy() { this.destroyed = true; },
    on() {}, once() {}, removeListener() {},
    webContents: {
      isDestroyed() { return false; },
      loadFile() {}, loadURL() {}, send() {},
      on() {}, once() {}, removeListener() {},
    },
  };

  const store = fakeStore(storeData);
  const supervisor = createGatewaySupervisor({
    app: { isPackaged: false, getVersion: () => "0.8.0", quit() {}, focus() {} },
    store,
    BrowserWindow: BrowserWindowFake,
    nativeTheme: { shouldUseDarkColors: false },
    dialog: {
      async showMessageBox(_parent, options) {
        messageBoxes.push(options);
        return { response: 0 };
      },
    },
    shell: { showItemInFolder() {} },
    ipcMain: { on() {}, removeListener() {} },
    port: 5476,
    home: "/virtual/kirocrew-home",
    getMainWindow: () => null,
    isQuitting: () => false,
    requestQuit() {},
    cancelPendingTrayHide() {},
    exitImmersiveModes() {},
    log() {}, warn() {}, error() {},
    logPath: () => "/virtual/logs/gateway-launch.log",
    fsMod: {
      constants: { X_OK: 1 },
      mkdirSync() {}, openSync() { return 41; }, closeSync() {},
      accessSync() { const e = new Error("not found"); e.code = "ENOENT"; throw e; },
      existsSync() { return false; },
      readFileSync() { throw new Error("no launch log"); },
    },
    osMod: { homedir: () => "/virtual/home" },
    pathMod: path.posix,
    httpMod: {
      get(_url, _options, callback) {
        const request = new EventEmitter();
        request.destroy = () => {};
        if (typeof callback === "function") { /* never answers */ }
        queueMicrotask(() => request.emit("error", new Error("connection refused")));
        return request;
      },
    },
    // A stored crew nothing answers gets the app's own forward (tunnel-keeper.js);
    // that keeper is the only child this client-only harness may start.
    spawnFn(_bin, args) {
      if (!Array.isArray(args) || args[0] !== "desktop") {
        throw new Error("spawn must not run: the local gateway is off");
      }
      const child = new EventEmitter();
      child.stdout = new EventEmitter();
      child.stderr = new EventEmitter();
      child.stdin = Object.assign(new EventEmitter(), { end() {}, write() {} });
      child.killed = false;
      child.kill = () => { child.killed = true; };
      tunnels.push(Object.assign([...args], { child }));
      return child;
    },
    // The forward never answers here, so its readiness polls end at once.
    setTimeoutFn: (fn, ms) => (ms === 500 ? setImmediate(fn) : setTimeout(fn, ms)),
    execFileFn: options.execFileFn
      || (() => { throw new Error("execFile must not run in this harness"); }),
    execFileSyncFn() { throw new Error("execFileSync must not run in this harness"); },
    processRef: {
      platform: "test",
      arch: "x64",
      env: { KIROCREW_HOME: "/virtual/kirocrew-home" },
      resourcesPath: "/virtual/resources",
      kill() { throw new Error("process kill must not run in this harness"); },
    },
    dirname: "/virtual/electron",
  });

  return { supervisor, hostWindow, loaded, messageBoxes, store, tunnels };
}

async function dialogHtmlFor(storeData) {
  const { supervisor, hostWindow, loaded } = captureDialogHtml(storeData);
  await supervisor.start();
  await supervisor.connect(hostWindow);
  assert.strictEqual(loaded.length, 1, "exactly one dialog was rendered");
  return loaded[0];
}

test("the client-only dialog offers add with nothing stored and edit with an address", async () => {
  const empty = await dialogHtmlFor({ runLocalGateway: false });
  assert.match(empty, /act\('configure-remote'\)/, "the empty state offers the crew form");
  assert.match(empty, /Add Remote Crew/, "it reads as naming a first crew");
  assert.doesNotMatch(empty, /Edit Remote Crew/, "there is nothing to edit yet");
  assert.match(empty, /act\('enable-retry'\)/, "the local-gateway escape hatch is still there");
  assert.match(empty, /no gateway on port 5476/, "the title names the port");
  assert.match(empty, /choose Add Remote Crew to name it/, "the body names the action");

  const configured = await dialogHtmlFor({
    runLocalGateway: false,
    remoteHosts: { 5476: { host: "myhost", binPath: "~/.local/bin/kirocrew" } },
  });
  // A stored address that nothing answers may simply be wrong, so the form has
  // to stay reachable here or a typo recreates the dead end this change fixes.
  assert.match(configured, /act\('configure-remote'\)/, "the form stays reachable");
  assert.match(configured, /Edit Remote Crew/, "it reads as correcting the address");
  assert.doesNotMatch(configured, /Add Remote Crew/, "not as naming a new one");
  assert.doesNotMatch(
    configured,
    /act\('enable-retry'\)/,
    "starting a local gateway on a crew's port stays withheld",
  );
  assert.match(configured, /nothing answering at myhost/, "the title names the crew");
  assert.match(configured, /choose Edit Remote Crew to correct it/, "the body names the action");
});

test("a refused save reopens the form on the typed values, not on the empty store", async () => {
  const typed = {
    host: "my host",
    binPath: "~/.local/bin/kirocrew",
    remotePort: "5477",
    remotePath: "~/.toolbox/bin",
  };
  const { supervisor, hostWindow, loaded, messageBoxes, store } = captureDialogHtml(
    { runLocalGateway: false },
    // dialog -> open the form -> save an invalid host -> dismiss -> quit
    ["mc-action:configure-remote", JSON.stringify(typed), null, "mc-action:quit"],
  );
  await supervisor.start();
  await supervisor.connect(hostWindow);

  assert.strictEqual(loaded.length, 4, "dialog, form, reopened form, dialog again");
  const form = loaded[1];
  assert.match(form, /Leave blank for ~\/\.local\/bin\/kirocrew/, "the binary path explains its default");
  assert.match(form, /Leave blank if it is also 5476/, "the two ports are explained");
  assert.match(form, /Leave blank for ~\/\.toolbox\/bin/, "the remote PATH explains its default");

  const reopened = loaded[2];
  assert.match(reopened, /value="my host"/, "the rejected host comes back");
  assert.match(reopened, /value="~\/\.local\/bin\/kirocrew"/, "so does the binary path");
  assert.match(reopened, /value="5477"/, "so does the remote port");
  assert.match(reopened, /value="~\/\.toolbox\/bin"/, "so does the remote PATH");

  assert.strictEqual(messageBoxes.length, 1, "the refusal is reported once");
  assert.strictEqual(messageBoxes[0].title, "Invalid Input");
  assert.strictEqual(
    store.data.remoteHosts,
    undefined,
    "a refused save writes nothing to the store",
  );
});

// The dashboard's own "Set Remote Host" prompt writes the same store, so it
// takes the same validated path. Driving it here is what proves the two
// surfaces cannot drift apart again.
function lifecycleHarness(tabPort, savedFields, { platform = "test", ownGateway = false } = {}) {
  const store = fakeStore({});
  const messageBoxes = [];
  const forms = [];
  const syncs = [];
  const edits = [];
  const tab = {
    _mcBackendUrl: `http://localhost:${tabPort}`,
    isDestroyed: () => false,
  };
  const PromptWindowFake = class {
    constructor() { this.handlers = {}; }

    setMenu() {}

    on(event, handler) {
      (this.handlers[event] = this.handlers[event] || []).push(handler);
      return this;
    }

    // Production attaches its listeners AFTER calling loadURL, because a real
    // load is asynchronous. Firing inline would reach no listener at all.
    loadURL(url) {
      forms.push(decodeURIComponent(url.replace(/^data:text\/html;charset=utf-8,/, "")));
      setImmediate(() => {
        for (const handler of this.handlers["page-title-updated"] || []) {
          handler({}, JSON.stringify(savedFields));
        }
        for (const handler of this.handlers.closed || []) handler();
      });
    }
  };

  const lifecycle = createWindowLifecycle({
    electron: {
      BaseWindow: { getFocusedWindow: () => tab },
      BrowserWindow: PromptWindowFake,
      nativeTheme: { shouldUseDarkColors: false },
      dialog: {
        showMessageBox(_parent, options) {
          messageBoxes.push(options);
          return Promise.resolve({ response: 0 });
        },
      },
    },
    store,
    backendUrl: "http://localhost:5476",
    port: 5476,
    mintLocalToken: async () => "",
    fetchRemoteToken: async () => ({ token: "" }),
    requestQuit() {},
    connectWindow: async () => {},
    syncTunnel: () => { syncs.push(true); },
    onConnectionEdited: () => { edits.push(true); },
    stopsGatewayOnQuit: () => ownGateway,
    platform,
  });

  return { lifecycle, store, messageBoxes, forms, syncs, edits };
}

// The close handler runs on the tick after loadURL, so the assertions wait for
// it rather than for promptRemoteHost, which returns before the save lands.
const settle = () => new Promise((resolve) => { setImmediate(resolve); });

test("the dashboard prompt stores a crew through the shared validated writer", async () => {
  const { lifecycle, store, messageBoxes } = lifecycleHarness("5478", {
    host: "clouddesk",
    binPath: "",
    remotePort: "",
    remotePath: "",
  });
  await lifecycle.promptRemoteHost();
  await settle();

  assert.deepStrictEqual(store.data.remoteHosts["5478"], {
    host: "clouddesk",
    binPath: DEFAULT_REMOTE_BIN,
    remotePort: "",
    remotePath: "",
    manageTunnel: false,
  });
  assert.strictEqual(messageBoxes.at(-1).type, "info");
});

test("the dashboard prompt carries the managed-tunnel opt-in to the store", async () => {
  const { lifecycle, store } = lifecycleHarness("5478", {
    host: "clouddesk",
    binPath: "",
    remotePort: "5476",
    remotePath: "",
    manageTunnel: true,
  });
  await lifecycle.promptRemoteHost();
  await settle();

  assert.strictEqual(store.data.remoteHosts["5478"].manageTunnel, true);
});

test("Set Remote Host offers the tunnel option on the launch port and applies it at once", async () => {
  const { lifecycle, store, forms, syncs } = lifecycleHarness("5476", {
    host: "clouddesk",
    manageTunnel: false,
  });
  await lifecycle.promptRemoteHost();
  await settle();

  assert.match(forms[0], /id="mt"/, "the launch port's form must offer the off switch");
  assert.strictEqual(store.data.remoteHosts["5476"].manageTunnel, false);
  assert.strictEqual(syncs.length, 1, "a save must re-apply the tunnel choice without a relaunch");
});

test("a save says that the window stays on this app's own gateway until a quit", async () => {
  // The port stays with that gateway, so neither the window nor a tunnel can move to the crew.
  const stays = "This window still shows Kiro Crew on this computer. To connect to clouddesk, ";
  const restart = `${stays}quit Kiro Crew and open it again.`;
  const ownTunnel = `${stays}quit Kiro Crew, start your own tunnel to it on port 5476, then open Kiro Crew again.`;
  for (const [tabPort, ownGateway, manageTunnel, platform, expected] of [
    ["5476", true, true, "test", restart],
    ["5476", true, false, "test", ownTunnel],
    ["5476", true, false, "win32", restart],
    ["5476", false, true, "test", ""],
    ["5478", true, true, "test", ""],
  ]) {
    const { lifecycle, messageBoxes } = lifecycleHarness(
      tabPort, { host: "clouddesk", manageTunnel }, { ownGateway, platform },
    );
    await lifecycle.promptRemoteHost();
    await settle();

    const { message, detail } = messageBoxes.at(-1);
    assert.strictEqual(message, `Remote host for :${tabPort} set to clouddesk`);
    assert.strictEqual(detail, expected, `${tabPort}, own gateway: ${ownGateway}, tunnel: ${manageTunnel}, ${platform}`);
  }
});

test("a secondary window's saved connection still tells the sharing host", async () => {
  const { lifecycle, syncs, edits } = lifecycleHarness("5478", { host: "devbox" });
  await lifecycle.promptRemoteHost();
  await settle();

  assert.strictEqual(syncs.length, 0, "only the launch port re-applies the tunnel");
  assert.strictEqual(edits.length, 1, "every window's save re-sends the sharing connections");
});

test("Set Remote Host opens with the tunnel ticked for a crew being added", async () => {
  const { lifecycle, forms } = lifecycleHarness("5476", null);
  await lifecycle.promptRemoteHost();
  await settle();
  assert.match(forms[0], /id="mt" style="width:auto" checked/);
});

test("Set Remote Host leaves the option out for other tabs and on Windows", async () => {
  for (const [tabPort, platform] of [["5478", "test"], ["5476", "win32"]]) {
    const { lifecycle, forms, syncs } = lifecycleHarness(tabPort, { host: "clouddesk" }, { platform });
    await lifecycle.promptRemoteHost();
    await settle();
    assert.doesNotMatch(forms[0], /id="mt"/, `${tabPort}/${platform} must not offer it`);
    if (tabPort !== "5476") assert.strictEqual(syncs.length, 0);
  }
});

test("the dashboard prompt refuses a crew on a port the lookup cannot key", async () => {
  // A tab on port 80 reports an empty URL port, which is exactly the key the
  // per-port lookup cannot find again.
  const { lifecycle, store, messageBoxes } = lifecycleHarness("", {
    host: "clouddesk",
    binPath: "",
    remotePort: "",
    remotePath: "",
  });
  await lifecycle.promptRemoteHost();
  await settle();

  assert.strictEqual(store.data.remoteHosts, undefined, "nothing is stored");
  assert.strictEqual(messageBoxes.at(-1).title, "Invalid Input");
});

test("the local-gateway row and its guide name the menu item and the tunnel option verbatim (#3810)", () => {
  // The Settings row names the menu item in every language, and the user guide
  // tells a client-only user which option to switch on there. Both labels are
  // English-only, so a rename here must not leave either pointing at a control
  // that no longer exists. en-XA is the generated pseudolocale and mangles it
  // by design.
  const { TUNNEL_OPTION_LABEL } = require("../remote-crew-setup");
  const menuSource = readSource(path.join(__dirname, "..", "app-menu.js"), "utf8");
  const MENU_LABEL = /label: "(Set Remote Host…)"/.exec(menuSource)?.[1];
  assert.ok(MENU_LABEL, "app-menu.js no longer has a Set Remote Host… item");
  const dir = path.join(__dirname, "..", "..", "src", "i18n", "locales");
  for (const file of fs.readdirSync(dir).filter((f) => f.endsWith(".json") && f !== "en-XA.json" && f !== "en.manual.json")) {
    const catalog = JSON.parse(readSource(path.join(dir, file), "utf8"));
    const text = catalog.pages.settings.developerPanel.turn_it_off_only_when_a_gateway_already_answers_summary;
    // The menu item the copy sends the user to; read from the menu source so
    // renaming it there fails here.
    assert.ok(text.includes(MENU_LABEL), `${file} does not quote "${MENU_LABEL}"`);
  }
  const guide = readSource(path.join(__dirname, "..", "..", "..", "src", "kiro_crew", "docs", "dashboard.md"), "utf8");
  const row = guide.split("\n- **").find((item) => item.startsWith("Run a local gateway**"))?.replace(/\s+/g, " ");
  assert.ok(row, "dashboard.md no longer explains Run a local gateway");
  for (const label of [MENU_LABEL, TUNNEL_OPTION_LABEL]) assert.ok(row.includes(label), `dashboard.md does not quote "${label}"`);
});

test("the local-gateway guide link targets a heading that exists in the remote guide (#3810)", () => {
  const panel = readSource(path.join(__dirname, "..", "..", "src", "pages", "settings", "DeveloperPanel.tsx"), "utf8");
  const anchor = /LOCAL_GATEWAY_TUNNEL_GUIDE = '[^'#]*remote-and-mobile\.md#([a-z0-9-]+)'/.exec(panel)[1];
  const guide = readSource(path.join(__dirname, "..", "..", "..", "docs", "guides", "remote-and-mobile.md"), "utf8");
  // GitHub's slug: lowercase, drop punctuation except hyphens, spaces to hyphens.
  const slugs = guide.split("\n").filter((l) => /^#{1,6} /.test(l))
    .map((l) => l.replace(/^#+ /, "").toLowerCase().replace(/[^\p{L}\p{N} -]/gu, "").replace(/ /g, "-"));
  assert.ok(slugs.includes(anchor), `no heading in remote-and-mobile.md slugs to #${anchor}`);
});
