"use strict";

// The bridge that asks macOS for Computer Use's Accessibility grant: only the
// local dashboard's top document, only right after a real input in that window,
// only for a gateway this app spawned and still serves, only on macOS, and at
// most once per run. Every refusal asks nothing.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const { registerComputerUseGrant, CHANNEL, GRANT_ANSWERS, RECENT_INPUT_MS } = require("../computer-use-grant");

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

function harness({
  gate = async () => {},
  ownership = "spawned",
  listener = async () => true,
  trusted = false,
  platform = "darwin",
  moduleClock = false,
} = {}) {
  const handlers = new Map();
  const appListeners = [];
  const prompts = [];
  const lines = [];
  let clock = 1_000_000;
  registerComputerUseGrant({
    ipcMain: { handle: (channel, fn) => handlers.set(channel, fn) },
    app: { on: (name, fn) => appListeners.push({ name, fn }) },
    assertLocalDashboard: gate,
    getGatewayOwnership: () => ownership,
    ownsLocalListener: listener,
    systemPreferences: {
      isTrustedAccessibilityClient(prompt) {
        prompts.push(prompt);
        return typeof trusted === "function" ? trusted(prompt) : trusted;
      },
    },
    platform,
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
  return {
    handlers,
    prompts,
    lines,
    sender,
    created,
    invoke,
    advance: (ms) => { clock += ms; },
    click: () => sender.emitInput("mouseUp"),
  };
}

test("the preload bridge is one call with one word, macOS only, withheld from remote windows", () => {
  assert.match(
    PRELOAD_SOURCE,
    /if \(!REMOTE_GATEWAY && process\.platform === "darwin"\) contextBridge\.exposeInMainWorld\("computerUseGrantAPI", \{\s*ask:\s*\(grant\)\s*=>\s*ipcRenderer\.invoke\("computer-use:ask-grant", grant\),\s*\}\);/,
  );
  assert.equal(CHANNEL, "computer-use:ask-grant");
  assert.match(MODULE_SOURCE, /ipcMain\.handle\("computer-use:ask-grant",\s*async\s*\(event,\s*grant\)\s*=>/);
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

test("only macOS and only the Accessibility word ask", async () => {
  for (const platform of ["win32", "linux"]) {
    const h = harness({ platform });
    h.click();
    assert.equal(await h.invoke(), "unsupported", platform);
    assert.deepEqual(h.prompts, []);
  }
  for (const grant of ["screen_recording", "Accessibility", "", undefined, null, 1, ["accessibility"], { grant: "accessibility" }]) {
    const h = harness();
    h.click();
    assert.equal(await h.invoke(grant), "unsupported", JSON.stringify(grant));
    assert.deepEqual(h.prompts, []);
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
