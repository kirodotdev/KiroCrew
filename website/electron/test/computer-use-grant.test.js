"use strict";

// The bridge that asks macOS for Computer Use's two grants: only the local
// dashboard's top document, only right after a real input in that window, only
// for a gateway this app spawned and still serves, only on macOS, and at most
// once per grant per run. Every refusal asks nothing. After an ask, the grant's
// pane opens and the permission guide shows. The readings it answers the setup
// card never prompt.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const {
  registerComputerUseGrant,
  createGrantReadings,
  CHANNEL,
  STATE_CHANNEL,
  GRANT_ANSWERS,
  PANE_URLS,
  RECENT_INPUT_MS,
} = require("../computer-use-grant");
const { EXTERNAL_URLS } = require("../external-scheme");
const { loadPreload } = require("./desktop-agent-test-helpers");

const ROOT = path.join(__dirname, "..");
const PRELOAD_SOURCE = fs.readFileSync(path.join(ROOT, "preload.js"), "utf8");
const MAIN_SOURCE = fs.readFileSync(path.join(ROOT, "main.js"), "utf8");
const MODULE_SOURCE = fs.readFileSync(path.join(ROOT, "computer-use-grant.js"), "utf8");

/** A WebContents double that can receive `input-event` like the real one. */
function fakeWebContents() {
  const listeners = new Map();
  const mainFrame = { url: "http://localhost:5476/settings/computer-use" };
  return {
    mainFrame,
    on(name, fn) {
      if (!listeners.has(name)) listeners.set(name, []);
      listeners.get(name).push(fn);
    },
    emitInput(type) {
      for (const fn of listeners.get("input-event") || []) fn({}, { type });
    },
    listenerCount: (name) => (listeners.get(name) || []).length,
  };
}

/** What the fake `getSources` resolves: every read of it but `then` is recorded. */
function watchedSources(reads) {
  return new Proxy([{ id: "screen:1:0", thumbnail: {} }], {
    get(target, key, receiver) {
      if (key !== "then") reads.push(String(key));
      return Reflect.get(target, key, receiver);
    },
  });
}

function harness({
  gate = async () => {},
  ownership = "spawned",
  listener = async () => true,
  trusted = false,
  screen = "denied",
  sources = undefined,
  platform = "darwin",
  moduleClock = false,
  openPane = undefined,
  showGuide = undefined,
} = {}) {
  const handlers = new Map();
  const appListeners = [];
  const prompts = [];
  const lines = [];
  const enumerations = [];
  const sourceReads = [];
  const panes = [];
  const guides = [];
  const mediaReads = [];
  let clock = 1_000_000;
  const systemPreferences = {
    isTrustedAccessibilityClient(prompt) {
      prompts.push(prompt);
      return typeof trusted === "function" ? trusted(prompt) : trusted;
    },
    getMediaAccessStatus(type) {
      mediaReads.push(type);
      return typeof screen === "function" ? screen(type) : screen;
    },
  };
  registerComputerUseGrant({
    ipcMain: { handle: (channel, fn) => handlers.set(channel, fn) },
    app: { on: (name, fn) => appListeners.push({ name, fn }) },
    assertLocalDashboard: gate,
    getGatewayOwnership: () => ownership,
    ownsLocalListener: listener,
    systemPreferences,
    desktopCapturer: {
      getSources(options) {
        enumerations.push(options);
        if (typeof sources === "function") return sources(options);
        return Promise.resolve(watchedSources(sourceReads));
      },
    },
    platform,
    openPane: openPane || ((url) => panes.push(url)),
    showGuide: showGuide || ((grant, asker) => guides.push([grant, asker])),
    log: (line) => lines.push(line),
    ...(moduleClock ? {} : { now: () => clock }),
  });
  const created = (wc) => {
    for (const { name, fn } of appListeners) if (name === "web-contents-created") fn({}, wc);
  };
  const sender = fakeWebContents();
  created(sender);
  // An explicit `undefined` grant is passed through, not defaulted.
  const invoke = (...args) => {
    const grant = args.length > 0 ? args[0] : "accessibility";
    return handlers.get(CHANNEL)({ sender, senderFrame: sender.mainFrame, ...(args[1] || {}) }, grant);
  };
  const state = (extra = {}) => handlers.get(STATE_CHANNEL)({ sender, senderFrame: sender.mainFrame, ...extra });
  return {
    handlers,
    prompts,
    lines,
    enumerations,
    sourceReads,
    panes,
    guides,
    mediaReads,
    sender,
    created,
    invoke,
    state,
    advance: (ms) => { clock += ms; },
    click: () => sender.emitInput("mouseUp"),
  };
}

const ACCESSIBILITY_PANE = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility";
const SCREEN_PANE = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture";

test("the preload bridge is one call with one word, macOS only, withheld from remote windows", () => {
  assert.match(
    PRELOAD_SOURCE,
    /if \(!REMOTE_GATEWAY && process\.platform === "darwin"\) contextBridge\.exposeInMainWorld\("computerUseGrantAPI", \{\s*ask:\s*\(grant\)\s*=>\s*ipcRenderer\.invoke\("computer-use:ask-grant", grant\),\s*state:\s*\(\)\s*=>\s*ipcRenderer\.invoke\("computer-use:grant-state"\),\s*onChanged:/,
  );
  assert.equal(CHANNEL, "computer-use:ask-grant");
  assert.equal(STATE_CHANNEL, "computer-use:grant-state");
  assert.match(MODULE_SOURCE, /ipcMain\.handle\("computer-use:ask-grant",\s*async\s*\(event,\s*grant\)\s*=>/);
  assert.match(MODULE_SOURCE, /ipcMain\.handle\("computer-use:grant-state",\s*async\s*\(event\)\s*=>/);
});

test("the bridge hears a change in the readings with no payload, and unsubscribes", async () => {
  const { exposed, calls, emit, listening } = loadPreload();
  const api = exposed.computerUseGrantAPI;
  assert.deepEqual(Object.keys(api).sort(), ["ask", "onChanged", "state"]);
  const heard = [];
  const off = api.onChanged((...args) => heard.push(args));
  emit("computer-use:grant-changed");
  assert.deepEqual(heard, [[]], "the page re-reads through state; the payload stays in the preload");
  off();
  emit("computer-use:grant-changed");
  assert.deepEqual(heard, [[]]);
  assert.equal(listening("computer-use:grant-changed"), 0);
  assert.deepEqual(calls, [], "subscribing reads and asks nothing");
  for (const options of [{ remote: true }, { platform: "linux" }, { platform: "win32" }]) {
    assert.equal(loadPreload(options).exposed.computerUseGrantAPI, undefined, JSON.stringify(options));
  }
});

test("main registers it behind the registrar's gate before the first dashboard window", () => {
  const registered = MAIN_SOURCE.indexOf("registerComputerUseGrant({");
  const firstWindow = MAIN_SOURCE.indexOf("windows.createMainWindow()");
  assert.ok(registered > 0 && firstWindow > registered, "registered before createMainWindow");
  const call = MAIN_SOURCE.slice(registered, MAIN_SOURCE.indexOf("});", registered));
  assert.match(call, /assertLocalDashboard: ipcRegistrar\.assertLocalDashboard,/);
  assert.match(call, /getGatewayOwnership: \(\) => gateway\.getGatewayOwnership\(\),/);
  assert.match(call, /ownsLocalListener: \(\) => gateway\.ownsLocalListener\(\),/);
});

test("a click on the local dashboard of a spawned gateway asks once, then says it already asked", async () => {
  const h = harness();
  h.click();
  assert.equal(await h.invoke(), "asked");
  assert.deepEqual(h.prompts, [false, true], "reads without a prompt, then asks");
  h.advance(500);
  h.click();
  assert.equal(await h.invoke(), "already_asked");
  assert.deepEqual(h.prompts, [false, true, false], "the second click reads and never asks");
  assert.deepEqual(h.lines, ["computer use grant: asked", "computer use grant: already_asked"]);
});

test("a grant this app already holds is never asked for", async () => {
  const h = harness({ trusted: true });
  h.click();
  assert.equal(await h.invoke(), "already_granted");
  assert.deepEqual(h.prompts, [false]);
});

test("a sender the local-dashboard gate refuses never reaches the ask", async () => {
  const gated = [];
  const h = harness({
    gate: async (_event, channel) => {
      gated.push(channel);
      throw new Error(`${channel} is restricted to the local dashboard`);
    },
  });
  h.click();
  await assert.rejects(() => h.invoke(), { message: "computer-use:ask-grant is restricted to the local dashboard" });
  assert.deepEqual(gated, [CHANNEL]);
  assert.deepEqual(h.prompts, []);
});

test("a frame inside the dashboard window is refused like any other sender", async () => {
  const h = harness();
  h.click();
  await assert.rejects(
    () => h.invoke("accessibility", { senderFrame: { url: h.sender.mainFrame.url } }),
    { message: "computer-use:ask-grant is restricted to the local dashboard" },
  );
  await assert.rejects(() => h.invoke("accessibility", { senderFrame: null }));
  assert.deepEqual(h.prompts, []);
});

test("a call with no real input in the window, or an old one, asks nothing", async () => {
  const h = harness();
  assert.equal(await h.invoke(), "no_click");
  h.click();
  h.advance(RECENT_INPUT_MS + 1);
  assert.equal(await h.invoke(), "no_click");
  h.sender.emitInput("mouseMove");
  h.sender.emitInput("mouseWheel");
  assert.equal(await h.invoke(), "no_click", "a move or a scroll is not a press");
  assert.deepEqual(h.prompts, []);
});

test("a press stamped after the call arrived asks nothing", async () => {
  const h = harness();
  h.click();
  h.advance(-5000);
  assert.equal(await h.invoke(), "no_click");
  assert.deepEqual(h.prompts, []);
});

test("the input window is timed on the monotonic clock unless one is injected", async () => {
  const own = Object.prototype.hasOwnProperty.call(performance, "now");
  const real = performance.now;
  let clock = 1_000_000;
  performance.now = () => clock;
  try {
    const h = harness({ moduleClock: true });
    h.click();
    clock += RECENT_INPUT_MS + 1;
    assert.equal(await h.invoke(), "no_click");
    h.click();
    assert.equal(await h.invoke(), "asked");
  } finally {
    if (own) performance.now = real;
    else delete performance.now;
  }
});

test("an input in another window does not count for the sender", async () => {
  const h = harness();
  const other = fakeWebContents();
  h.created(other);
  other.emitInput("mouseUp");
  assert.equal(await h.invoke(), "no_click");
  assert.deepEqual(h.prompts, []);
});

test("a key press counts as a press, the way a keyboard activates a button", async () => {
  for (const type of ["rawKeyDown", "keyDown", "keyUp", "mouseDown"]) {
    const h = harness();
    h.sender.emitInput(type);
    assert.equal(await h.invoke(), "asked", type);
  }
});

test("an input that lands while the gate runs does not stand in for a missing click", async () => {
  let h;
  h = harness({ gate: async () => { h.click(); } });
  assert.equal(await h.invoke(), "no_click");
  assert.deepEqual(h.prompts, []);
});

test("a gateway this app did not spawn, or no longer serves, is never asked for", async () => {
  for (const ownership of ["none", "reused-local", "reused-service"]) {
    const h = harness({ ownership });
    h.click();
    assert.equal(await h.invoke(), "not_owner", ownership);
    assert.deepEqual(h.prompts, []);
  }
  const notListening = harness({ listener: async () => false });
  notListening.click();
  assert.equal(await notListening.invoke(), "not_owner");
  const unreadable = harness({ listener: async () => { throw new Error("lsof failed"); } });
  unreadable.click();
  assert.equal(await unreadable.invoke(), "not_owner");
  assert.deepEqual([...notListening.prompts, ...unreadable.prompts], []);
});

test("only macOS and only the two grant words ask", async () => {
  for (const platform of ["win32", "linux"]) {
    for (const grant of ["accessibility", "screen_recording"]) {
      const h = harness({ platform });
      h.click();
      assert.equal(await h.invoke(grant), "unsupported", platform);
      assert.deepEqual([h.prompts, h.enumerations, h.panes, h.guides], [[], [], [], []]);
    }
  }
  for (const grant of [
    "Accessibility",
    "Screen_Recording",
    "screen-recording",
    "",
    undefined,
    null,
    1,
    ["accessibility"],
    ["screen_recording"],
    { grant: "accessibility" },
  ]) {
    const h = harness();
    h.click();
    assert.equal(await h.invoke(grant), "unsupported", JSON.stringify(grant));
    assert.deepEqual([h.prompts, h.enumerations, h.panes, h.guides], [[], [], [], []]);
  }
});

test("a read that throws answers unsupported and asks nothing", async () => {
  const h = harness({ trusted: () => { throw new Error("no AX"); } });
  h.click();
  assert.equal(await h.invoke(), "unsupported");
  assert.deepEqual(h.prompts, [false]);
});

test("an ask that throws still counts as the one ask of the run", async () => {
  const h = harness({ trusted: (prompt) => { if (prompt) throw new Error("gone"); return false; } });
  h.click();
  assert.equal(await h.invoke(), "unsupported");
  h.click();
  assert.equal(await h.invoke(), "already_asked");
  assert.deepEqual(h.prompts, [false, true, false]);
});

test("two calls that overlap ask at most once", async () => {
  const h = harness();
  h.click();
  const answers = await Promise.all([h.invoke(), h.invoke()]);
  assert.deepEqual(answers.sort(), ["already_asked", "asked"]);
  assert.equal(h.prompts.filter((p) => p === true).length, 1);
});

test("every answer the module can give is in the closed list the page maps", () => {
  const returned = new Set([...MODULE_SOURCE.matchAll(/return "([a-z_]+)";/g)].map((m) => m[1]));
  assert.deepEqual([...returned].sort(), [...GRANT_ANSWERS].sort());
});

test("each WebContents is watched once", () => {
  const h = harness();
  h.created(h.sender);
  assert.equal(h.sender.listenerCount("input-event"), 1);
});

// ── Screen Recording ──

test("a Screen Recording grant this app already holds is never asked for", async () => {
  const h = harness({ screen: "granted" });
  h.click();
  assert.equal(await h.invoke("screen_recording"), "already_granted");
  assert.deepEqual(h.enumerations, []);
  assert.deepEqual([h.panes, h.guides], [[], []]);
});

test("Screen Recording is asked with one zero-size screen enumeration whose result is never read", async () => {
  const h = harness({ screen: "not-determined" });
  h.click();
  assert.equal(await h.invoke("screen_recording"), "asked");
  assert.deepEqual(h.enumerations, [{ types: ["screen"], thumbnailSize: { width: 0, height: 0 } }]);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(h.sourceReads, [], "the sources the call answered are dropped unread");
  assert.deepEqual(h.mediaReads, ["screen"]);
  assert.deepEqual(h.prompts, [], "the Accessibility reading is not touched");
});

test("a second Screen Recording ask in this run says it already asked and enumerates nothing", async () => {
  const h = harness();
  h.click();
  assert.equal(await h.invoke("screen_recording"), "asked");
  h.advance(500);
  h.click();
  assert.equal(await h.invoke("screen_recording"), "already_asked");
  assert.equal(h.enumerations.length, 1);
});

test("the two grants are asked once each, independently", async () => {
  const h = harness();
  h.click();
  assert.equal(await h.invoke("accessibility"), "asked");
  assert.equal(await h.invoke("screen_recording"), "asked");
  assert.equal(await h.invoke("accessibility"), "already_asked");
  assert.equal(await h.invoke("screen_recording"), "already_asked");
  assert.deepEqual(h.prompts.filter((p) => p === true), [true]);
  assert.equal(h.enumerations.length, 1);
});

test("an enumeration that throws answers unsupported and still counts as the ask", async () => {
  const h = harness({ sources: () => { throw new Error("no capturer"); } });
  h.click();
  assert.equal(await h.invoke("screen_recording"), "unsupported");
  assert.equal(await h.invoke("screen_recording"), "already_asked");
  assert.equal(h.enumerations.length, 1);
});

test("an enumeration that rejects still answers asked, and its rejection is dropped", async () => {
  const unhandled = [];
  const onUnhandled = (reason) => unhandled.push(reason);
  process.on("unhandledRejection", onUnhandled);
  try {
    const h = harness({ sources: () => Promise.reject(new Error("denied")) });
    h.click();
    assert.equal(await h.invoke("screen_recording"), "asked");
    await new Promise((resolve) => setImmediate(resolve));
  } finally {
    process.removeListener("unhandledRejection", onUnhandled);
  }
  assert.deepEqual(unhandled, []);
});

test("a Screen Recording reading that throws or reads unknown answers unsupported and asks nothing", async () => {
  for (const screen of [() => { throw new Error("no TCC"); }, "unknown", null]) {
    const h = harness({ screen });
    h.click();
    assert.equal(await h.invoke("screen_recording"), "unsupported");
    assert.deepEqual(h.enumerations, []);
  }
});

test("a Screen Recording refusal asks nothing", async () => {
  const noClick = harness();
  assert.equal(await noClick.invoke("screen_recording"), "no_click");
  const notOwner = harness({ ownership: "reused-local" });
  notOwner.click();
  assert.equal(await notOwner.invoke("screen_recording"), "not_owner");
  for (const h of [noClick, notOwner]) {
    assert.deepEqual([h.enumerations, h.mediaReads, h.panes, h.guides], [[], [], [], []]);
  }
});

// ── the pane and the guide ──

test("the pane URLs are the two the external-scheme allowlist holds", () => {
  assert.equal(PANE_URLS.accessibility, ACCESSIBILITY_PANE);
  assert.equal(PANE_URLS.screen_recording, SCREEN_PANE);
  assert.deepEqual([...EXTERNAL_URLS].sort(), [ACCESSIBILITY_PANE, SCREEN_PANE].sort());
});

test("after an ask, now or earlier in this run, the grant's pane opens and its guide shows for the asker", async () => {
  for (const grant of ["accessibility", "screen_recording"]) {
    const h = harness();
    h.click();
    assert.equal(await h.invoke(grant), "asked");
    assert.equal(await h.invoke(grant), "already_asked");
    assert.deepEqual(h.panes, [PANE_URLS[grant], PANE_URLS[grant]], grant);
    // The guide tells the document that asked each change in the readings.
    assert.deepEqual(h.guides, [[grant, h.sender], [grant, h.sender]], grant);
  }
});

test("no pane opens and no guide shows for a grant already on or a refused click", async () => {
  const cases = [
    [harness({ trusted: true }), "accessibility", "already_granted", true],
    [harness({ screen: "granted" }), "screen_recording", "already_granted", true],
    [harness(), "accessibility", "no_click", false],
    [harness({ ownership: "none" }), "screen_recording", "not_owner", true],
    [harness({ platform: "linux" }), "accessibility", "unsupported", true],
  ];
  for (const [h, grant, answer, click] of cases) {
    if (click) h.click();
    assert.equal(await h.invoke(grant), answer);
    assert.deepEqual([h.panes, h.guides], [[], []], answer);
  }
});

test("a pane or a guide that fails does not change the answer", async () => {
  const h = harness({
    openPane: () => { throw new Error("no LaunchServices"); },
    showGuide: () => { throw new Error("no window"); },
  });
  h.click();
  assert.equal(await h.invoke("accessibility"), "asked");
  assert.ok(h.lines.some((line) => line.startsWith("computer use grant: pane failed")));
  assert.ok(h.lines.some((line) => line.startsWith("computer use grant: guide failed")));
});

// ── the readings ──

test("the grant state answers this app's own readings and never prompts", async () => {
  const h = harness({ trusted: true, screen: "granted" });
  assert.deepEqual(await h.state(), { accessibility: "granted", screen_recording: "granted" });
  const missing = harness({ trusted: false, screen: "denied" });
  assert.deepEqual(await missing.state(), { accessibility: "missing", screen_recording: "missing" });
  for (const r of [h, missing]) {
    assert.deepEqual(r.prompts, [false], "the Accessibility reading never asks");
    assert.deepEqual(r.enumerations, [], "the Screen Recording reading never enumerates");
  }
});

test("the grant state is the local dashboard's top document's only", async () => {
  const gated = [];
  const h = harness({ gate: async (_event, channel) => { gated.push(channel); } });
  await assert.rejects(() => h.state({ senderFrame: { url: h.sender.mainFrame.url } }), {
    message: "computer-use:grant-state is restricted to the local dashboard",
  });
  assert.deepEqual(gated, [STATE_CHANNEL]);
  const refused = harness({ gate: async () => { throw new Error("refused"); } });
  await assert.rejects(() => refused.state(), { message: "refused" });
  assert.deepEqual([refused.prompts, refused.mediaReads], [[], []]);
});

test("Screen Recording reads restart once it turns granted after a reading in this run said otherwise", async () => {
  let screen = "denied";
  const h = harness({ screen: () => screen, trusted: true });
  assert.equal((await h.state()).screen_recording, "missing");
  screen = "granted";
  assert.equal((await h.state()).screen_recording, "restart");
  const fresh = harness({ screen: "granted", trusted: true });
  assert.equal((await fresh.state()).screen_recording, "granted", "granted from the first reading needs no restart");
});

test("unreadable readings answer unknown, and off macOS nothing is read", () => {
  const broken = createGrantReadings({
    platform: "darwin",
    systemPreferences: {
      isTrustedAccessibilityClient: () => { throw new Error("no AX"); },
      getMediaAccessStatus: () => "unknown",
    },
  });
  assert.deepEqual(broken.state(), { accessibility: "unknown", screen_recording: "unknown" });
  const reads = [];
  const linux = createGrantReadings({
    platform: "linux",
    systemPreferences: {
      isTrustedAccessibilityClient: (p) => { reads.push(p); return true; },
      getMediaAccessStatus: (t) => { reads.push(t); return "granted"; },
    },
  });
  assert.deepEqual(linux.state(), { accessibility: "unknown", screen_recording: "unknown" });
  assert.deepEqual(reads, []);
});

test("main shares one set of readings between the grant channels and the guide", () => {
  const registered = MAIN_SOURCE.indexOf("registerComputerUseGrant({");
  const call = MAIN_SOURCE.slice(registered, MAIN_SOURCE.indexOf("});", registered));
  assert.match(call, /desktopCapturer: electron\.desktopCapturer,/);
  assert.match(call, /readings: grantReadings,/);
  assert.match(call, /openPane: \(url\) => openExternalSafely\(shell\.openExternal, url, glog\),/);
  assert.match(call, /showGuide: \(grant, asker\) => permissionGuide\.show\(grant, asker\),/);
  assert.match(MAIN_SOURCE, /readState: \(\) => grantReadings\.state\(\),/);
});
