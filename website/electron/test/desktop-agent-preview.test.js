"use strict";

// The Ask Kiro Crew feature preview in the shell. The gateway answers for the
// switch (`preview` in its State); off, or an answer that cannot be read, is
// not offered: no chord held, no tray item, no panel, whatever the
// electron-store holds. A live run keeps its Stop until it ends.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const { BOUNDED, harness } = require("./desktop-agent-test-helpers");
const { ENABLED_KEY, HOTKEY_KEY, PREVIEW_READ_MS, PREVIEW_RETRY_MS, PANEL_LOAD_MS } = require("../runtime/desktop-agent/index");
const { SUGGESTED_HOTKEY } = require("../runtime/desktop-agent/hotkey");
const { STATE_PATH, STOP_PATH } = require("../runtime/desktop-agent/run-stop");

const GET = "desktop-agent:get-config";
const SET = "desktop-agent:set-config";
const STORED = { [ENABLED_KEY]: true, [HOTKEY_KEY]: SUGGESTED_HOTKEY };
const labels = (h) => h.agent.trayItems().map((item) => item.label);
const held = (h) => [...h.globalShortcut.registered.keys()];

/** What the preview reads when it is not on (a read with no answer is false too, see below). */
const NOT_ON = {
  off: async () => false,
  "not a boolean": async () => "true",
};

test("an upgrade with the shortcut stored on shows nothing until the preview is on, and keeps what is stored", BOUNDED, async () => {
  for (const [name, preview] of Object.entries(NOT_ON)) {
    const h = harness({ storeValues: STORED, preview });
    await h.agent.refresh();
    assert.deepEqual(held(h), [], name);
    assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), true, `${name}: kept for the person who chose it`);
    assert.deepEqual(labels(h), [], name);
    assert.equal(h.agent.ask(), false, name);
    assert.equal(h.made.length, 0, `${name}: no panel window`);
    const { enabled, hotkey, offered } = await h.invoke(GET, h.dashboard());
    assert.deepEqual({ enabled, hotkey, offered }, { enabled: true, hotkey: SUGGESTED_HOTKEY, offered: false }, name);
    assert.equal(h.agent.previewOff(), true, name);
    assert.deepEqual(h.store.writes, [], `${name}: the stored settings are not touched`);

    h.state.preview = async () => true;
    assert.equal((await h.invoke(GET, h.dashboard())).offered, true, name);
    assert.deepEqual(held(h), [SUGGESTED_HOTKEY], `${name}: the stored shortcut is back`);
    assert.deepEqual(labels(h), ["Ask Kiro Crew"], name);
    assert.equal(h.agent.ask(), true, name);
    assert.equal(h.agent.previewOff(), false, name);
    assert.deepEqual(h.store.writes, [], name);
  }
});

test("with the preview off the shortcut cannot be turned on, and turning it off still applies", BOUNDED, async () => {
  const h = harness({ preview: NOT_ON.off });
  assert.deepEqual(await h.invoke(SET, h.dashboard(), { enabled: true, hotkey: SUGGESTED_HOTKEY }), { ok: false, error: "unavailable" });
  assert.deepEqual(h.store.writes, []);
  const stored = harness({ storeValues: STORED, preview: NOT_ON.off });
  assert.deepEqual(await stored.invoke(SET, stored.dashboard(), { enabled: false }), { ok: true, error: "" });
  assert.equal(stored.store.data[ENABLED_KEY], false);
});

test("turning the preview off hides an idle panel and releases the shortcut", BOUNDED, async () => {
  const h = harness({ storeValues: STORED });
  await h.agent.refresh();
  assert.equal(h.agent.ask(), true);
  const win = h.panel();
  assert.equal(win.visible, true);
  h.state.preview = NOT_ON.off;
  await h.invoke(GET, h.dashboard());
  assert.equal(win.visible, false);
  assert.deepEqual(held(h), []);
  assert.deepEqual(labels(h), []);
});

/** A run live in the panel, then the preview read as *preview*. */
async function liveThen(preview) {
  const h = harness({ storeValues: STORED });
  await h.agent.refresh();
  h.agent.ask();
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  assert.equal(await h.invoke("desktop-agent:state", win.webContents, { live: true }), true);
  h.state.preview = preview;
  await h.agent.refresh();
  return { h, win };
}

test("a run live when the preview goes off keeps the panel and the tray's Stop until it ends", BOUNDED, async () => {
  for (const [name, preview] of Object.entries(NOT_ON)) {
    const { h, win } = await liveThen(preview);
    assert.equal(win.visible, true, `${name}: the panel and its Stop stay`);
    assert.deepEqual(labels(h), ["Stop"], `${name}: Stop, and no new Ask`);
    assert.deepEqual(held(h), [], name);
    h.agent.trayItems()[0].click();
    await h.agent.whenStopSettled();
    assert.deepEqual(h.gateway.seen(), [`POST ${STOP_PATH}`], name);
    assert.equal(await h.invoke("desktop-agent:state", win.webContents, { live: false }), true);
    assert.equal(win.visible, false, `${name}: the panel goes with the run`);
    assert.deepEqual(labels(h), [], name);
  }
});

test("a lost panel's stop that failed is tried again with the preview off", BOUNDED, async () => {
  const { h, win } = await liveThen(NOT_ON.off);
  h.state.token = "";
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  await h.agent.whenStopSettled();
  assert.deepEqual(labels(h), ["Stop"], "nothing says the run ended yet");
  h.state.token = "minted-token";
  h.gateway.reads("running");
  await h.agent.refresh();
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), [`GET ${STATE_PATH}`, `POST ${STOP_PATH}`]);
  assert.deepEqual(labels(h), []);
});

test("every check that finds the preview off releases the shortcut, so no press is swallowed", BOUNDED, async () => {
  for (const check of ["desktop-agent:open-ask-app", "desktop-agent:ask-mic"]) {
    const h = harness({ storeValues: STORED, openAskApp: async () => true });
    await h.agent.refresh();
    assert.deepEqual(held(h), [SUGGESTED_HOTKEY], check);
    h.state.preview = NOT_ON.off;
    const answer = await h.invoke(check, h.dashboard());
    assert.equal(answer === false || answer.granted === false, true, check);
    assert.deepEqual(held(h), [], check);
  }
});

test("a gateway this app does not run is not the preview being off", BOUNDED, async () => {
  let reads = 0;
  const h = harness({ ownership: "none", storeValues: STORED, preview: async () => { reads += 1; return true; } });
  await h.agent.refresh();
  assert.equal(h.agent.previewOff(), false, "the link keeps opening the setup page");
  assert.equal(reads, 0, "another gateway is not asked");
  h.state.ownership = "spawned";
  h.state.preview = NOT_ON.off;
  await h.agent.refresh();
  assert.equal(h.agent.previewOff(), true);
  h.agent.dispose();
  assert.equal(h.agent.previewOff(), false);
});

/** Fake timers for the shell's own reads, and a tick that lets the read it starts finish. */
function clock(t) {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  return async (ms) => {
    t.mock.timers.tick(ms);
    for (let turn = 0; turn < 20; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  };
}

test("a change nobody tells the shell of is heard at its own next read, both ways, with one read each time", BOUNDED, async (t) => {
  const after = clock(t);
  let answer = true;
  let reads = 0;
  const h = harness({ storeValues: STORED, preview: async () => { reads += 1; return answer; } });
  await h.agent.refresh();
  assert.deepEqual(held(h), [SUGGESTED_HOTKEY]);
  // An edited config file turned it off.
  answer = false;
  await after(PREVIEW_READ_MS - 1);
  assert.equal(reads, 1);
  await after(1);
  assert.equal(reads, 2);
  assert.deepEqual([held(h), labels(h)], [[], []]);
  answer = true;
  await after(PREVIEW_READ_MS);
  assert.deepEqual([held(h), labels(h)], [[SUGGESTED_HOTKEY], ["Ask Kiro Crew"]]);
  // A read told of starts the time over: never two timers.
  await after(PREVIEW_READ_MS / 2);
  await h.agent.refresh();
  assert.equal(reads, 4);
  await after(PREVIEW_READ_MS / 2);
  assert.equal(reads, 4);
  await after(PREVIEW_READ_MS / 2);
  assert.equal(reads, 5);
  h.agent.dispose();
  await after(PREVIEW_READ_MS * 3);
  assert.equal(reads, 5, "nothing is read once disposed");
});

test("a read with no answer releases the shortcut and is tried again sooner, with a growing pause", BOUNDED, async (t) => {
  const after = clock(t);
  let answer = null;
  let reads = 0;
  const h = harness({ storeValues: STORED, preview: async () => { reads += 1; return answer; } });
  await h.agent.refresh();
  assert.deepEqual(held(h), []);
  for (const [pause, count] of [[PREVIEW_RETRY_MS, 2], [PREVIEW_RETRY_MS * 2, 3], [PREVIEW_RETRY_MS * 4, 4]]) {
    await after(pause - 1);
    assert.equal(reads, count - 1);
    await after(1);
    assert.equal(reads, count);
  }
  for (let n = 0; n < 4; n += 1) await after(PREVIEW_READ_MS);
  assert.equal(reads, 8, "never further apart than the slow read");
  answer = true;
  await after(PREVIEW_READ_MS);
  assert.deepEqual(held(h), [SUGGESTED_HOTKEY]);
  await after(PREVIEW_READ_MS - 1);
  assert.equal(reads, 9, "slow again after an answer");
});

test("a lost panel's stop is tried again at the shell's own read, though the preview stays off", BOUNDED, async (t) => {
  const after = clock(t);
  const { h, win } = await liveThen(NOT_ON.off);
  h.state.token = "";
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  await h.agent.whenStopSettled();
  await after(PREVIEW_READ_MS);
  assert.deepEqual(labels(h), ["Stop"], "the gateway is still away");
  h.state.token = "minted-token";
  h.gateway.reads("running");
  await after(PREVIEW_READ_MS);
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), [`GET ${STATE_PATH}`, `POST ${STOP_PATH}`]);
  assert.deepEqual(labels(h), []);
});

test("a stop tried again later asks first: a run that ended meanwhile gets none, so a newer turn of the chat goes on", BOUNDED, async () => {
  const { createRunStopper } = require("../runtime/desktop-agent/run-stop");
  for (const [state, stops, settled] of [["idle", 0, true], ["running", 1, true], ["paused", 1, true], ["new_state", 0, false], [null, 0, false]]) {
    const asked = [];
    const stopper = createRunStopper({
      backendUrl: "http://127.0.0.1:7788",
      mintLocalToken: async () => "token",
      fetchFn: async (_url, init) => {
        asked.push(init.method);
        if (state === null) throw new TypeError("fetch failed");
        return { ok: true, json: async () => ({ run: { state: init.method === "POST" ? "stopped" : state } }) };
      },
    });
    assert.equal(await stopper.stop({ mayHaveEnded: true }), settled, String(state));
    assert.equal(asked.filter((method) => method === "POST").length, stops, state);
  }
});

test("a stop is not done while a request waits for its turn, which would start by itself", BOUNDED, async () => {
  const { createRunStopper } = require("../runtime/desktop-agent/run-stop");
  const stopWith = async (mayHaveEnded, before, after) => {
    const asked = [];
    const stopper = createRunStopper({
      backendUrl: "http://127.0.0.1:7788",
      mintLocalToken: async () => "token",
      fetchFn: async (_url, init) => {
        asked.push(init.method);
        const stopped = asked.includes("POST");
        return { ok: true, json: async () => ({ run: { state: stopped ? "stopped" : "idle" }, waiting: stopped ? after : before }) };
      },
    });
    return [await stopper.stop({ mayHaveEnded }), asked.filter((method) => method === "POST").length];
  };
  assert.deepEqual(await stopWith(true, 1, 0), [true, 1], "the retried stop goes out for what waits");
  assert.deepEqual(await stopWith(true, 0, 0), [true, 0], "nothing waits and nothing runs");
  assert.deepEqual(await stopWith(false, 1, 1), [false, 1], "one still waits after the stop");
});

test("a live run's lost panel has its stop tried again though the shortcut was cleared", BOUNDED, async (t) => {
  const after = clock(t);
  const { h, win } = await liveThen(async () => true);
  assert.deepEqual(await h.invoke(SET, h.dashboard(), { enabled: false }), { ok: true, error: "" });
  h.state.token = "";
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  await h.agent.whenStopSettled();
  assert.deepEqual(labels(h), ["Stop"]);
  h.state.token = "minted-token";
  h.gateway.reads("running");
  await after(PREVIEW_READ_MS);
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), [`GET ${STATE_PATH}`, `POST ${STOP_PATH}`]);
  assert.deepEqual(labels(h), []);
});

test("the shell's own read touches nothing while the answer stays, and runs only for a turned-on agent on its own gateway", BOUNDED, async (t) => {
  const after = clock(t);
  let reads = 0;
  const preview = async () => { reads += 1; return true; };
  const h = harness({ storeValues: STORED, preview });
  await h.agent.refresh();
  const before = h.trayRebuilds();
  await after(PREVIEW_READ_MS);
  assert.equal(reads, 2);
  assert.equal(h.trayRebuilds(), before, "an open tray menu is not rebuilt");
  assert.deepEqual(await h.invoke(SET, h.dashboard(), { enabled: false }), { ok: true, error: "" });
  await after(PREVIEW_READ_MS * 3);
  assert.equal(reads, 2, "turned off: nothing waits on the answer");
  assert.deepEqual(await h.invoke(SET, h.dashboard(), { enabled: true }), { ok: true, error: "" });
  await after(PREVIEW_READ_MS);
  assert.equal(reads, 4, "on again: the change's own read, then the slow one");
  h.state.ownership = "reused-local";
  await after(PREVIEW_READ_MS * 3);
  assert.equal(reads, 4, "another gateway is not asked");
});

test("a listener that could not be read for a moment gives the shortcut back at the shell's next read", BOUNDED, async (t) => {
  const after = clock(t);
  let reads = 0;
  const h = harness({ storeValues: STORED, preview: async () => { reads += 1; return true; } });
  await h.agent.refresh();
  assert.deepEqual(held(h), [SUGGESTED_HOTKEY]);
  const { listener } = h.state;
  h.state.listener = async () => false;
  await after(PREVIEW_READ_MS);
  assert.deepEqual([held(h), reads], [[], 1], "released, and a gateway not verified is not asked");
  h.state.listener = listener;
  await after(PREVIEW_RETRY_MS);
  assert.deepEqual([held(h), reads], [[SUGGESTED_HOTKEY], 2]);
});

test("the config says whether this app runs the gateway, apart from the preview", BOUNDED, async () => {
  for (const [ownership, preview, offered, owned] of [
    ["spawned", true, true, true],
    ["spawned", false, false, true],
    ["reused-local", true, false, false],
    ["reused-service", true, false, false],
  ]) {
    const h = harness({ ownership, preview: async () => preview });
    const config = await h.invoke(GET, h.dashboard());
    assert.deepEqual([config.offered, config.owned], [offered, owned], `${ownership} ${preview}`);
  }
});

test("a stored shortcut another program holds as the preview comes on stays reserved for the person", BOUNDED, async () => {
  const h = harness({ storeValues: STORED, preview: NOT_ON.off, taken: [SUGGESTED_HOTKEY] });
  await h.agent.refresh();
  assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), true);
  h.state.preview = async () => true;
  await h.agent.refresh();
  assert.deepEqual(held(h), []);
  assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), true);
  assert.equal(h.globalShortcut.log.filter(([call]) => call === "register").length, 1, "asked for once");
});

test("the shell reads the preview from the gateway's State: only a literal true is on", BOUNDED, async () => {
  const run = { state: "idle", reason: "", target_app: "" };
  for (const [answer, on] of [
    [{ body: { run, preview: true } }, true],
    [{ body: { run, preview: false } }, false],
    [{ body: { run } }, false],
    [{ body: { run, preview: "true" } }, false],
    [{ body: null }, false],
    [{ ok: false, status: 503 }, false],
    [null, false],
  ]) {
    const h = harness({ storeValues: STORED, preview: null });
    h.gateway.hold();
    const refreshed = h.agent.refresh();
    const read = await h.gateway.next();
    if (answer) read.respond(answer);
    else read.fail();
    await refreshed;
    assert.deepEqual(held(h), on ? [SUGGESTED_HOTKEY] : [], JSON.stringify(answer));
    assert.deepEqual(h.gateway.seen(), [`GET ${STATE_PATH}`]);
  }
  const unsigned = harness({ storeValues: STORED, preview: null });
  unsigned.state.token = "";
  await unsigned.agent.refresh();
  assert.deepEqual(held(unsigned), []);
});

test("a routine that is due soon has the panel's page loaded at once and nothing shown, and only then", BOUNDED, async () => {
  const run = { state: "idle", reason: "", target_app: "" };
  for (const [body, enabled, loaded] of [
    [{ run, preview: true, routine_due: true }, true, 1],
    [{ run, preview: true, routine_due: false }, true, 0],
    [{ run, preview: true }, true, 0],
    [{ run, preview: false, routine_due: true }, true, 0],
    [{ run, preview: true, routine_due: true }, false, 0],
  ]) {
    const name = JSON.stringify([body, enabled]);
    const h = harness({ storeValues: { ...STORED, [ENABLED_KEY]: enabled }, preview: null });
    for (let read = 0; read < 2; read += 1) {
      h.gateway.hold();
      const refreshed = h.agent.refresh({ quiet: read > 0 });
      (await h.gateway.next()).respond({ body });
      await refreshed;
      assert.equal(h.made.length, loaded, `${name}: one window at most`);
    }
    assert.equal(h.made.some((win) => win.visible), false, name);
    h.agent.dispose();
  }
});

test("the panel's page is loaded a moment after the agent can be used, and nothing is shown", BOUNDED, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const run = { state: "idle", reason: "", target_app: "" };
  for (const [preview, enabled, loaded] of [[true, true, 1], [false, true, 0], [true, false, 0]]) {
    const name = JSON.stringify({ preview, enabled });
    const h = harness({ storeValues: { ...STORED, [ENABLED_KEY]: enabled }, preview: null });
    const read = async (quiet) => {
      h.gateway.hold();
      const refreshed = h.agent.refresh({ quiet });
      (await h.gateway.next()).respond({ body: { run, preview } });
      await refreshed;
    };
    await read(false);
    await read(true);
    t.mock.timers.tick(PANEL_LOAD_MS - 1);
    assert.equal(h.made.length, 0, `${name}: the app's own page starts first`);
    t.mock.timers.tick(1);
    assert.equal(h.made.length, loaded, name);
    // One whose page went away meanwhile is there again at the next read.
    if (loaded) {
      h.panel().webContents.emit("render-process-gone", {}, { reason: "crashed" });
      await read(true);
      assert.equal(h.made.length, 2, name);
    }
    assert.equal(h.made.some((win) => win.visible), false, `${name}: nothing shows`);
    h.agent.dispose();
  }
  const early = harness({ storeValues: STORED });
  await early.agent.refresh();
  early.agent.dispose();
  t.mock.timers.tick(PANEL_LOAD_MS);
  assert.equal(early.made.length, 0, "none after the app's quit");
});

test("a page that was loaded hidden hears that nobody sees it, until the panel shows and no lock covers it", BOUNDED, async () => {
  const h = harness({ storeValues: STORED, preview: null });
  h.gateway.hold();
  const refreshed = h.agent.refresh();
  (await h.gateway.next()).respond({ body: { run: { state: "idle" }, preview: true, routine_due: true } });
  await refreshed;
  const wc = h.panel().webContents;
  await wc.loaded;
  const shown = () => h.invoke("desktop-agent:is-panel-shown", wc);
  assert.equal(await shown(), false);
  assert.equal(h.agent.ask(), true);
  assert.equal(await shown(), true);
  h.powerMonitor.emit("lock-screen");
  assert.equal(await shown(), false);
  h.powerMonitor.emit("unlock-screen");
  assert.equal(await shown(), true);
  h.panel().hide();
  assert.equal(await shown(), false);
});

test("a page for a routine that failed to load is loaded again at the next read, in the same window", BOUNDED, async () => {
  const h = harness({ storeValues: STORED, preview: null });
  h.gateway.hold();
  const read = async () => {
    const refreshed = h.agent.refresh({ quiet: true });
    (await h.gateway.next()).respond({ body: { run: { state: "idle" }, preview: true, routine_due: true } });
    await refreshed;
    await new Promise((resolve) => { setImmediate(resolve); });
  };
  await read();
  const wc = h.panel().webContents;
  const loads = () => wc.loads.length;
  await wc.loaded;
  assert.equal(loads(), 1);
  for (const [code, main, then] of [[-3, true, 1], [-102, false, 1], [-102, true, 2]]) {
    wc.emit("did-fail-load", {}, code, "", "", main);
    await read();
    assert.equal(loads(), then, `${code} ${main}`);
  }
  await read();
  assert.equal(loads(), 2, "the one that is on its way is left alone");
  wc.emit("did-fail-load", {}, -102, "", "", true);
  assert.equal(h.agent.ask(), true);
  await new Promise((resolve) => { setImmediate(resolve); });
  assert.equal(loads(), 3, "and by the person who opens the panel then");
  assert.equal(h.made.length, 1);
});

test("a page that is loaded and never reports is loaded again as the panel is opened, or for a routine", BOUNDED, async (t) => {
  let now = 1_000;
  t.mock.method(performance, "now", () => now);
  const due = async (h) => {
    const refreshed = h.agent.refresh({ quiet: true });
    (await h.gateway.next()).respond({ body: { run: { state: "idle" }, preview: true, routine_due: true } });
    await refreshed;
  };
  const opened = async (h) => { assert.equal(h.agent.ask(), true); };
  for (const [name, open] of [["the person", opened], ["a routine", due]]) {
    const h = harness({ storeValues: STORED, preview: null });
    h.gateway.hold();
    await due(h);
    const wc = h.panel().webContents;
    const again = async () => {
      wc.sent.length = 0;
      await open(h);
      await new Promise((resolve) => { setImmediate(resolve); });
      return wc.loads.length;
    };
    await wc.loaded;
    now += 60_000;
    assert.equal(await again(), 1, `${name}: still loading`);
    wc.emit("did-finish-load");
    now += 5_000;
    assert.equal(await again(), 1, `${name}: it has a moment to start`);
    now += 60_000;
    assert.equal(await again(), 2, `${name}: it is no working panel`);
    assert.deepEqual(wc.sent.filter(([channel]) => channel === "desktop-agent:shortcut"), [], `${name}: the press waits for the new page`);
    assert.equal(await again(), 2, `${name}: the new one is on its way`);
    wc.emit("did-finish-load");
    assert.equal(await h.invoke("desktop-agent:state", wc, { live: false }), true);
    now += 60_000;
    assert.equal(await again(), 2, `${name}: one that reported stays`);
    assert.equal(h.made.length, 1, name);
    h.agent.dispose();
  }
});

test("no page is loaded for a routine while a lost panel's run is still being stopped", BOUNDED, async () => {
  const h = harness({ storeValues: STORED, preview: null });
  const read = async () => {
    const refreshed = h.agent.refresh({ quiet: true });
    (await h.gateway.next()).respond({ body: { run: { state: "running" }, preview: true, routine_due: true } });
    await refreshed;
  };
  h.gateway.hold();
  await read();
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  assert.equal(await h.invoke("desktop-agent:state", win.webContents, { live: true }), true);
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  const stop = await h.gateway.next();
  await read();
  assert.equal(h.made.length, 1, "not beside the stop that is out");
  stop.respond({ body: { run: { state: "stopped" } } });
  await h.agent.whenStopSettled();
});

/** The answer to a request signed in with a token: its session, and what is not one. */
const SIGNED_IN = [
  "mc_token_7788=session-1; HttpOnly; Max-Age=72000; Path=/; SameSite=Lax",
  'mc_token=""; Max-Age=0; Path=/',
  "mc_refresh_7788=refresh-1; HttpOnly; Max-Age=2592000; Path=/api/auth; SameSite=Lax",
];

test("the shell's own reads sign in once: the session is kept in memory until it is refused or the gateway is not this app's", BOUNDED, async () => {
  const { createRunStopper } = require("../runtime/desktop-agent/run-stop");
  const asked = [];
  let refuse = false;
  let slow = false;
  let ours = true;
  let minted = 0;
  const lines = [];
  const stopper = createRunStopper({
    backendUrl: "http://127.0.0.1:7788",
    mintLocalToken: async () => `token-${++minted}`,
    holdsListener: () => ours,
    log: (line) => lines.push(line),
    fetchFn: async (url, init) => {
      const token = new URL(url).searchParams.get("token");
      const cookie = init.headers ? init.headers.Cookie : null;
      asked.push(token || cookie);
      if (slow) throw new DOMException("timed out", "TimeoutError");
      const ok = Boolean(token) || !refuse;
      return { ok, status: ok ? 200 : 401, headers: { getSetCookie: () => (token ? SIGNED_IN : []) }, json: async () => ({ preview: true }) };
    },
  });
  for (let n = 0; n < 3; n += 1) assert.equal(await stopper.previewOn(), true);
  const session = "mc_token_7788=session-1";
  assert.deepEqual(asked.splice(0), ["token-1", session, session]);
  refuse = true;
  assert.equal(await stopper.previewOn(), true, "a refused session signs in again in the same read");
  assert.deepEqual(asked.splice(0), [session, "token-2"]);
  refuse = false;
  slow = true;
  assert.equal(await stopper.previewOn(), null, "a read that failed is told at once");
  slow = false;
  assert.equal(await stopper.previewOn(), true);
  assert.deepEqual(asked.splice(0), [session, session], "and keeps the session");
  stopper.signOut();
  await stopper.previewOn();
  assert.deepEqual(asked.splice(0), ["token-3"]);
  ours = false;
  await stopper.previewOn();
  assert.deepEqual(asked.splice(0), ["token-4"], "a listener that may be another program's gets no session");
  await stopper.stop();
  assert.equal(asked[0], "token-5", "a stop signs in by itself");
  assert.equal(/session-1|refresh-1|token-/.test(lines.join()), false, "no credential in the log");
});

test("a hidden panel is told when the preview goes off, so a reply being read out ends", BOUNDED, async () => {
  const h = harness({ storeValues: STORED });
  await h.agent.refresh();
  h.agent.ask();
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  assert.equal(await h.invoke("desktop-agent:state", win.webContents, { live: false }), true);
  win.hide();
  const told = () => win.webContents.sent.filter(([channel]) => channel === "desktop-agent:panel-hidden").length;
  const before = told();
  h.state.preview = NOT_ON.off;
  await h.agent.refresh();
  assert.equal(told(), before + 1);
  await h.agent.refresh();
  assert.equal(told(), before + 1, "once");
});

test("a shortcut another program let go of is held again at the shell's own next read", BOUNDED, async (t) => {
  const after = clock(t);
  const h = harness({ storeValues: STORED, taken: [SUGGESTED_HOTKEY] });
  await h.agent.refresh();
  const before = h.trayRebuilds();
  await after(PREVIEW_READ_MS);
  assert.deepEqual([held(h), h.trayRebuilds()], [[], before], "still taken: an open tray menu is not rebuilt");
  h.globalShortcut.taken.clear();
  await after(PREVIEW_READ_MS);
  assert.deepEqual(held(h), [SUGGESTED_HOTKEY]);
});

test("main.js hands the link the preview's answer except in an LTS build, and the link's row is the one the page draws", () => {
  const read = (...rel) => fs.readFileSync(path.join(__dirname, "..", ...rel), "utf8");
  assert.match(read("main.js"), /holdsListener: \(url\) => readInternalSecret\(url\) !== "",/);
  assert.match(read("main.js"), /previewOff: \(\) => !IS_LTS_BUILD && desktopAgent\?\.previewOff\(\) === true,/);
  const { DESKTOP_AGENT_PREVIEW_ROUTE } = require("../deep-link");
  const id = new URL(DESKTOP_AGENT_PREVIEW_ROUTE, "http://localhost").searchParams.get("highlight");
  assert.ok(read("..", "src", "pages", "settings", "FeaturePreviewsSection.tsx").includes(`settingId="${id}"`));
});
