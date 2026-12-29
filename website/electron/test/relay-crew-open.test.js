"use strict";

const { test, afterEach } = require("node:test");
const assert = require("node:assert/strict");

const { createRelayCrewOpener } = require("../relay-crew-open");
const { createRelayCrewRenewal } = require("../relay-crew-renewal");
const { createTokenHolder } = require("../relay-crew-window");

const ID = "a1b2c3d4e5f6g7h8i9j0k1";
const OTHER = "z9y8x7w6v5u4t3s2r1q0p9";
const TOKEN = "relay-access-token-SENSITIVE-abcdef";
const CREW_URL = `https://${ID}.relay.example.test`;
const GRANT = { accessToken: TOKEN, expiresAt: 1300, renewInSeconds: 240, serverDate: 1000 };

// A stand-in for D's RelayCrewWindow (interface-D), including the
// onVisibilityChange hook D's held fix adds.
function fakeWindowModule() {
  const opened = [];
  const openWindow = (opts) => {
    const w = {
      opts, focused: 0, closed: false, cbs: { status: [], closed: [], visibility: [], unreachable: [], action: [], chord: [], theme: [], loaded: [], header: [] },
      endpointId: opts.endpointId,
      notices: [],
      reload() {},
      showNotice(text) { w.notices.push(text); },
      onUnreachable: (cb) => w.cbs.unreachable.push(cb),
      onNoticeAction: (cb) => w.cbs.action.push(cb),
      onChord: (cb) => w.cbs.chord.push(cb),
      onThemeDark: (cb) => w.cbs.theme.push(cb),
      onLoaded: (cb) => w.cbs.loaded.push(cb),
      onHeaderDrawn: (cb) => w.cbs.header.push(cb),
      focus() { w.focused += 1; },
      close() { if (!w.closed) { w.closed = true; w.cbs.closed.forEach((cb) => cb()); } },
      isClosed: () => w.closed,
      onMainFrameStatus: (cb) => w.cbs.status.push(cb),
      onClosed: (cb) => w.cbs.closed.push(cb),
      onVisibilityChange: (cb) => w.cbs.visibility.push(cb),
    };
    opened.push(w);
    liveWindows.push(w);
    return w;
  };
  return { opened, openWindow };
}

// Every fake window a test opened, closed after it so no renewal timer outlives it.
const liveWindows = [];
afterEach(() => { for (const w of liveWindows.splice(0)) w.close(); });

function setup({ answers, createRenewal = createRelayCrewRenewal, openWindow, partitionCleared } = {}) {
  const requests = [];
  const markers = [];
  const logs = [];
  const queue = [...(answers || [{ ok: true, grant: GRANT, crewUrl: CREW_URL, relayDomain: "relay.example.test", name: "Team Crew" }])];
  const win = fakeWindowModule();
  // Panes have the window's handle shape, so the same fake stands in for them.
  const panes = fakeWindowModule();
  // The automatic Check again's timers, fired by hand: `{ fn, ms }` while pending.
  const timers = {
    pending: new Set(),
    setTimeout(fn, ms) { const t = { fn, ms }; timers.pending.add(t); return t; },
    clearTimeout(t) { timers.pending.delete(t); },
    fire() { const [t] = timers.pending; timers.pending.delete(t); t.fn(); },
    waits: () => [...timers.pending].map((t) => t.ms),
  };
  const opener = createRelayCrewOpener({
    timers,
    partitionCleared,
    requestToken: async (id, signInMarker) => {
      requests.push(id);
      markers.push(signInMarker === undefined ? null : signInMarker);
      return queue.length > 1 ? queue.shift() : queue[0];
    },
    openWindow: openWindow || win.openWindow,
    openPane: panes.openWindow,
    createRenewal,
    createTokenHolder,
    log: (line) => logs.push(line),
  });
  return { opener, requests, markers, logs, win, panes, timers };
}

function assertNoSecrets(values) {
  for (const v of values) {
    const s = JSON.stringify(v);
    assert.equal(s.includes(TOKEN), false, s);
    assert.equal(s.includes(CREW_URL), false, s);
    assert.equal(s.includes("Team Crew"), false, s);
  }
}

test("mints before the window opens, titles it with the Crew's name, and answers only ok", async () => {
  const s = setup();
  const r = await s.opener.open(ID);
  assert.deepEqual(r, { ok: true });
  assert.deepEqual(s.requests, [ID]);
  assert.equal(s.win.opened.length, 1);
  const { opts } = s.win.opened[0];
  assert.equal(opts.endpointId, ID);
  assert.equal(opts.crewUrl, CREW_URL);
  assert.equal(opts.relayDomain, "relay.example.test");
  assert.equal(opts.title, "Team Crew");
  assert.equal(opts.getToken(), TOKEN, "the window reads E's holder");
  assertNoSecrets([r, ...s.logs]);
  assert.deepEqual(s.logs.filter((l) => l.includes("open ->")), [`relay crew ${ID}: open -> opened`]);
  s.win.opened[0].close();
  assert.equal(opts.getToken(), null, "closing the window clears the token");
});

test("a refused first mint opens no window and answers the raw client code", async () => {
  for (const [code, want] of [
    ["CREW_OFFLINE", "CREW_OFFLINE"],
    ["RELAY_VIEWER_OFF", "RELAY_VIEWER_OFF"],
    ["UNAVAILABLE", "UNAVAILABLE"],
    ["THROTTLED", "THROTTLED"],
    ["BAD_ANSWER", "BAD_ANSWER"],
  ]) {
    const s = setup({ answers: [{ ok: false, code, retryAfter: null }] });
    assert.deepEqual(await s.opener.open(ID), { ok: false, error: want }, code);
    assert.equal(s.win.opened.length, 0, code);
  }
});

test("an endpoint ID that fails the grammar is refused with no mint", async () => {
  const s = setup();
  for (const bad of ["", "ABC", `${ID}.x`, 7, null]) {
    assert.deepEqual(await s.opener.open(bad), { ok: false, error: "INVALID_ENDPOINT" });
  }
  assert.deepEqual(s.requests, []);
});

test("an open Crew is focused, not opened twice, and a double click mints once", async () => {
  const s = setup();
  const [a, b] = await Promise.all([s.opener.open(ID), s.opener.open(ID)]);
  assert.deepEqual([a, b], [{ ok: true }, { ok: true }]);
  assert.deepEqual(s.requests, [ID]);
  assert.deepEqual(await s.opener.open(ID), { ok: true });
  assert.equal(s.win.opened.length, 1);
  assert.equal(s.win.opened[0].focused, 1);
  assert.deepEqual(s.requests, [ID], "focusing mints nothing");
  assert.ok(s.logs.includes(`relay crew ${ID}: open -> focused`));

  await s.opener.open(OTHER);
  assert.equal(s.win.opened.length, 2, "another Crew gets its own window");

  s.win.opened[0].close();
  assert.deepEqual(await s.opener.open(ID), { ok: true });
  assert.equal(s.win.opened.length, 3, "a closed Crew opens again");
  for (const w of s.win.opened) w.close();
});

test("the window's visibility drives E's setHidden", async () => {
  const hidden = [];
  let attached = null;
  const createRenewal = ({ holder }) => ({
    start: async () => { holder.set(TOKEN); return { ok: true }; },
    attach: (w) => { attached = w; },
    setHidden: (h) => hidden.push(h),
    stop() {},
  });
  const s = setup({ createRenewal });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  assert.ok(attached);
  assert.equal(w.cbs.visibility.length, 1);
  w.cbs.visibility[0](true);
  w.cbs.visibility[0](false);
  assert.deepEqual(hidden, [true, false]);
});

test("renewal reads RELAY_VIEWER_OFF as a stop and UNAVAILABLE as a retry", async () => {
  const mints = [];
  const createRenewal = ({ mint }) => ({
    start: async () => {
      mints.push(await mint());
      mints.push(await mint());
      mints.push(await mint());
      return { ok: true };
    },
    attach() {}, setHidden() {}, stop() {},
  });
  const s = setup({
    createRenewal,
    answers: [
      { ok: false, code: "RELAY_VIEWER_OFF", retryAfter: null },
      { ok: false, code: "UNAVAILABLE", retryAfter: null },
      { ok: false, code: "THROTTLED", retryAfter: 3 },
    ],
  });
  await s.opener.open(ID);
  assert.deepEqual(mints, [
    { code: "NOT_SET_UP", retryAfter: null },
    { code: "UNREACHABLE", retryAfter: null },
    { code: "THROTTLED", retryAfter: 3 },
  ]);
});

test("a window that can't open stops renewal and answers UNAVAILABLE", async () => {
  let stopped = 0;
  const createRenewal = ({ holder }) => ({
    start: async () => { holder.set(TOKEN); return { ok: true }; },
    attach() {}, setHidden() {},
    stop: () => { stopped += 1; holder.clear(); },
  });
  const s = setup({
    createRenewal,
    openWindow: () => { throw new Error("relay crew: invalid endpoint or crew URL"); },
  });
  const r = await s.opener.open(ID);
  assert.deepEqual(r, { ok: false, error: "UNAVAILABLE" });
  assert.equal(stopped, 1);
  assertNoSecrets([r, ...s.logs]);
});

test("the preload bridge carries only the endpoint ID, a rect and its viewport, a flag, Do Not Disturb or a bell request, and closeAll carries nothing", () => {
  const src = require("node:fs").readFileSync(require("node:path").join(__dirname, "..", "preload.js"), "utf8");
  const block = src.match(/exposeInMainWorld\("relayCrewAPI", \{([\s\S]*?)\n\}\);/);
  assert.ok(block, "preload.js exposes relayCrewAPI");
  assert.equal(
    block[1].trim(),
    'open: (endpointId) => ipcRenderer.invoke("relay-crew:open", String(endpointId || "")),\n'
      + '  closeAll: () => ipcRenderer.invoke("relay-crew:close-all"),\n'
      + '  openPane: (endpointId, rect, viewport, ownHeader) => ipcRenderer.invoke("relay-crew:open-pane", String(endpointId || ""), rect, viewport, ownHeader === true),\n'
      + '  prewarmPane: (endpointId, rect, viewport, ownHeader) => ipcRenderer.invoke("relay-crew:prewarm-pane", String(endpointId || ""), rect, viewport, ownHeader === true),\n'
      + '  setPaneBounds: (endpointId, rect, viewport) => ipcRenderer.invoke("relay-crew:pane-bounds", String(endpointId || ""), rect, viewport),\n'
      + '  setPaneOverlay: (endpointId, active) => ipcRenderer.invoke("relay-crew:pane-overlay", String(endpointId || ""), !!active),\n'
      + '  setPaneInactive: (endpointId, inactive) => ipcRenderer.invoke("relay-crew:pane-inactive", String(endpointId || ""), !!inactive),\n'
      + '  closePane: (endpointId) => ipcRenderer.invoke("relay-crew:pane-close", String(endpointId || "")),\n'
      + '  // What waits on the person on an open pane\'s Crew, for the bell: one request from a\n'
      + '  // closed list main checks. Resolves { status, body }, never a token or an address.\n'
      + '  inbox: (endpointId, method, path, body) => ipcRenderer.invoke("relay-crew:inbox", String(endpointId || ""), String(method || ""), String(path || ""), body),\n'
      + '  setPaneDnd: (endpointId, until, manual) => ipcRenderer.invoke("relay-crew:pane-dnd", String(endpointId || ""), until, manual === true),\n'
      + '  // This shell sends a pane\'s `loaded` event, so the dashboard may wait for it.\n'
      + '  paneLoadEvents: true,\n'
      + '  onPaneEvent: (cb) => {\n'
      + '    const handler = (_e, m) => cb({\n'
      + '      type: String(m?.type || ""),\n'
      + '      endpointId: String(m?.endpointId || ""),\n'
      + '      index: Number.isInteger(m?.index) ? m.index : -1,\n'
      + '      dark: typeof m?.dark === "boolean" ? m.dark : null,\n'
      + '      header: m?.type === "header" && m?.header === true,\n'
      + '    });\n'
      + '    ipcRenderer.on("relay-crew:pane-event", handler);\n'
      + '    return () => ipcRenderer.removeListener("relay-crew:pane-event", handler);\n'
      + '  },\n'
      + '  onOpenRequest: (cb) => {\n'
      + '    const handler = (_e, endpointId) => { if (typeof endpointId === "string") cb(endpointId); };\n'
      + '    if (openRequestHandler) ipcRenderer.removeListener("relay-crew:open-request", openRequestHandler);\n'
      + '    openRequestHandler = handler;\n'
      + '    ipcRenderer.on("relay-crew:open-request", handler);\n'
      + '    void ipcRenderer.invoke("relay-crew:open-requests", true, ++openRequestSeq).catch(() => {});\n'
      + '    return () => {\n'
      + '      if (openRequestHandler !== handler) return;\n'
      + '      openRequestHandler = null;\n'
      + '      ipcRenderer.removeListener("relay-crew:open-request", handler);\n'
      + '      void ipcRenderer.invoke("relay-crew:open-requests", false, ++openRequestSeq).catch(() => {});\n'
      + '    };\n'
      + '  },',
  );
});

test("opening a Crew whose renewal stopped mints again and reloads, and a refusal answers its code", async () => {
  const made = [];
  const createRenewal = ({ mint, holder }) => {
    const r = {
      stopped: false,
      attached: null,
      async start() {
        const g = await mint();
        if (g && g.accessToken) { holder.set(g.accessToken); return { ok: true }; }
        r.stopped = true;
        return { ok: false, code: g.code };
      },
      attach(w) { r.attached = w; },
      setHidden() {},
      stop() { r.stopped = true; holder.clear(); },
      isStopped: () => r.stopped,
    };
    made.push(r);
    return r;
  };
  const s = setup({
    createRenewal,
    answers: [
      { ok: true, grant: GRANT, crewUrl: CREW_URL, name: "Team Crew" },
      { ok: true, grant: { ...GRANT, accessToken: `${TOKEN}-2` }, crewUrl: CREW_URL, name: "Team Crew" },
      { ok: false, code: "CREW_OFFLINE", retryAfter: null },
    ],
  });
  assert.deepEqual(await s.opener.open(ID), { ok: true });
  const w = s.win.opened[0];
  let reloads = 0;
  w.reload = () => { reloads += 1; };

  made[0].stop(); // renewal stopped while the window stays open
  assert.equal(w.opts.getToken(), null);
  assert.deepEqual(await s.opener.open(ID), { ok: true });
  assert.equal(s.requests.length, 2, "a stopped Crew mints again instead of focusing only");
  assert.equal(made.length, 2);
  assert.equal(made[1].attached, made[0].attached, "the new renewal drives the same window");
  assert.equal(w.cbs.visibility.length, 1, "one listener, which drives the current renewal");
  assert.equal(reloads, 1);
  assert.equal(w.focused, 1);
  assert.equal(w.opts.getToken(), `${TOKEN}-2`, "the window reads the same holder");
  assert.equal(s.win.opened.length, 1, "no second window");

  made[1].stop();
  assert.deepEqual(await s.opener.open(ID), { ok: false, error: "CREW_OFFLINE" });
  assert.equal(reloads, 1, "a refused mint leaves the window as it is");
  assert.equal(w.closed, false);
  assertNoSecrets([...s.logs]);
});

test("opening a Crew whose window shows the relay's error page reloads it, and a healthy one is only focused", async () => {
  const s = setup();
  assert.deepEqual(await s.opener.open(ID), { ok: true });
  const w = s.win.opened[0];
  let reloads = 0;
  let error = true;
  w.reload = () => { reloads += 1; };
  w.showsError = () => error;
  assert.deepEqual(await s.opener.open(ID), { ok: true });
  assert.equal(reloads, 1, "a window left on the relay's answer loads the Crew again");
  assert.equal(w.focused, 1);
  assert.equal(s.requests.length, 1, "renewal still runs, so no second mint");
  error = false;
  assert.deepEqual(await s.opener.open(ID), { ok: true });
  assert.equal(reloads, 1, "a window on the Crew is only raised");
  assert.equal(w.focused, 2);
  assert.ok(s.logs.some((l) => l.includes("reloaded")));
});

test("a restart whose window closes mid-mint stops the new renewal, and a second click mints once", async () => {
  const made = [];
  const createRenewal = ({ mint, holder }) => {
    const r = {
      stopped: false,
      attached: null,
      async start() {
        const g = await mint();
        if (g && g.accessToken) { holder.set(g.accessToken); return { ok: true }; }
        r.stopped = true;
        return { ok: false, code: g.code };
      },
      attach(w) { r.attached = w; },
      setHidden() {},
      stop() { r.stopped = true; holder.clear(); },
      isStopped: () => r.stopped,
    };
    made.push(r);
    return r;
  };
  let release;
  const late = new Promise((resolve) => { release = resolve; });
  const s = setup({
    createRenewal,
    answers: [{ ok: true, grant: GRANT, crewUrl: CREW_URL, name: "Team Crew" }, late],
  });
  assert.deepEqual(await s.opener.open(ID), { ok: true });
  const w = s.win.opened[0];
  made[0].stop();

  const first = s.opener.open(ID);
  const second = s.opener.open(ID);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(s.requests.length, 2, "two clicks during a restart mint once");
  w.close(); // closed while the restart's mint is in flight
  release({ ok: true, grant: { ...GRANT, accessToken: `${TOKEN}-2` }, crewUrl: CREW_URL, name: "Team Crew" });
  assert.deepEqual(await first, { ok: false, error: "UNAVAILABLE" });
  assert.deepEqual(await second, { ok: false, error: "UNAVAILABLE" });
  assert.equal(made.length, 2);
  assert.equal(made[1].stopped, true, "the late renewal is stopped");
  assert.equal(made[1].attached, null, "and never attached to the closed window");
  assert.equal(w.opts.getToken(), null);
});

// Real renewals, recorded so a test can read isStopped(). A main-frame 401 makes
// a renewal mint again at once, so no timer has to fire.
function recordedRenewals() {
  const made = [];
  const createRenewal = (opts) => { const r = createRelayCrewRenewal(opts); made.push(r); return r; };
  return { made, createRenewal };
}
const okFor = (token) => ({ ok: true, grant: { ...GRANT, accessToken: token }, crewUrl: CREW_URL, name: "Team Crew" });
const refusal = (code) => ({ ok: false, code, retryAfter: null });
const settle = () => new Promise((resolve) => setImmediate(resolve));
// No window is still registered for these Crews: opening each mints again
// (the last queued answer) instead of focusing a window.
async function assertReopensFresh(s, ids) {
  for (const id of ids) {
    const before = s.requests.length;
    const focused = s.win.opened.map((w) => w.focused);
    await s.opener.open(id);
    assert.equal(s.requests.length, before + 1, `${id} mints fresh`);
    assert.deepEqual(s.win.opened.map((w) => w.focused).slice(0, focused.length), focused, `${id} focuses nothing`);
  }
}

test("a SIGNED_OUT renewal stops every renewal, empties every holder and closes every window", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), okFor(`${TOKEN}-b`), refusal("SIGNED_OUT")] });
  assert.deepEqual(await s.opener.open(ID), { ok: true });
  assert.deepEqual(await s.opener.open(OTHER), { ok: true });
  const [a, b] = s.win.opened;
  assert.equal(b.opts.getToken(), `${TOKEN}-b`);

  a.cbs.status[0](401); // A mints again and the gateway answers SIGNED_OUT
  await settle();
  assert.equal(made.length, 2);
  assert.ok(made.every((r) => r.isStopped()), "every renewal stopped");
  assert.equal(a.opts.getToken(), null);
  assert.equal(b.opts.getToken(), null);
  assert.ok(a.closed && b.closed, "every window closed");
  await assertReopensFresh(s, [ID, OTHER]);
  assert.ok(s.logs.includes(`relay crew ${ID}: open -> closed (SIGNED_OUT)`));
  assert.ok(s.logs.includes(`relay crew ${OTHER}: open -> closed (SIGNED_OUT)`));
  assertNoSecrets([...s.logs]);
  assert.equal(s.logs.some((l) => l.includes("relay-access-token")), false);
});

test("CREW_OFFLINE and RENEW_FAILING close nothing", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({
    createRenewal,
    answers: [okFor(TOKEN), okFor(`${TOKEN}-b`), refusal("CREW_OFFLINE"), refusal("UNREACHABLE")],
  });
  await s.opener.open(ID);
  await s.opener.open(OTHER);
  const [a, b] = s.win.opened;
  a.cbs.status[0](401); // CREW_OFFLINE: A's renewal stops, its window stays
  await settle();
  b.cbs.status[0](401); // UNREACHABLE: B reports RENEW_FAILING and backs off
  await settle();
  assert.equal(made[0].isStopped(), true);
  assert.equal(made[1].isStopped(), false);
  assert.equal(a.closed || b.closed, false, "no window closed");
  assert.equal(b.opts.getToken(), `${TOKEN}-b`, "B keeps its token while it retries");
  assert.equal(s.logs.some((l) => l.includes("closed (")), false);
  assert.deepEqual(await s.opener.open(OTHER), { ok: true }, "B is still registered");
  assert.equal(b.focused, 1, "and is focused, not opened again");
  for (const w of s.win.opened) w.close();
  assert.ok(made.every((r) => r.isStopped()));
});

test("a SIGNED_OUT while a restart mint is in flight leaves no renewal running and no window registered", async () => {
  const { made, createRenewal } = recordedRenewals();
  let release;
  const late = new Promise((resolve) => { release = resolve; });
  const s = setup({
    createRenewal,
    answers: [okFor(TOKEN), okFor(`${TOKEN}-b`), late, refusal("SIGNED_OUT")],
  });
  await s.opener.open(ID);
  await s.opener.open(OTHER);
  const [a, b] = s.win.opened;
  made[0].stop(); // A's renewal stopped; its window stays open
  const restarting = s.opener.open(ID);
  await settle();
  assert.equal(s.requests.length, 3, "the restart mint is in flight");

  b.cbs.status[0](401); // B's renewal sees SIGNED_OUT
  await settle();
  assert.ok(a.closed && b.closed);
  release(okFor(`${TOKEN}-2`)); // the restart's mint lands after the sign-out
  assert.deepEqual(await restarting, { ok: false, error: "UNAVAILABLE" });
  assert.equal(made.length, 3);
  assert.ok(made.every((r) => r.isStopped()), "no renewal running");
  assert.equal(a.opts.getToken(), null);
  assert.equal(s.win.opened.length, 2, "no new window");
  await assertReopensFresh(s, [ID, OTHER]);
});

test("a first mint refused SIGNED_OUT on a new open closes the other open windows", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), refusal("SIGNED_OUT")] });
  await s.opener.open(ID);
  const [a] = s.win.opened;
  assert.deepEqual(await s.opener.open(OTHER), { ok: false, error: "SIGNED_OUT" });
  assert.equal(a.closed, true);
  assert.equal(a.opts.getToken(), null);
  assert.equal(s.win.opened.length, 1, "no window for the refused Crew");
  assert.ok(made.every((r) => r.isStopped()), "no renewal running");
  await assertReopensFresh(s, [ID]);
});

test("a first mint refused SIGNED_OUT on a restart closes every window, the restarting one too", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), okFor(`${TOKEN}-b`), refusal("SIGNED_OUT")] });
  await s.opener.open(ID);
  await s.opener.open(OTHER);
  const [a, b] = s.win.opened;
  made[0].stop(); // A's renewal stopped; its window stays open
  assert.deepEqual(await s.opener.open(ID), { ok: false, error: "SIGNED_OUT" });
  assert.ok(a.closed && b.closed);
  assert.equal(b.opts.getToken(), null);
  assert.equal(made.length, 3);
  assert.ok(made.every((r) => r.isStopped()), "no renewal running");
  await assertReopensFresh(s, [ID, OTHER]);
});

test("a new open whose mint lands after everything closed opens nothing and stops its renewal", async () => {
  const { made, createRenewal } = recordedRenewals();
  let release;
  const late = new Promise((resolve) => { release = resolve; });
  const s = setup({ createRenewal, answers: [okFor(TOKEN), late, refusal("SIGNED_OUT")] });
  await s.opener.open(ID);
  const [a] = s.win.opened;
  const opening = s.opener.open(OTHER);
  await settle();
  a.cbs.status[0](401); // A's renewal sees SIGNED_OUT while OTHER's mint is in flight
  await settle();
  assert.equal(a.closed, true);
  release(okFor(`${TOKEN}-b`)); // OTHER's mint read the sign-in before the sign-out
  assert.deepEqual(await opening, { ok: false, error: "UNAVAILABLE" });
  assert.equal(s.win.opened.length, 1, "no window opened");
  assert.equal(made.length, 2);
  assert.ok(made.every((r) => r.isStopped()), "no renewal running");
  await assertReopensFresh(s, [ID, OTHER]);
});

test("closeAll closes every window, stops every renewal and empties every holder", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), okFor(`${TOKEN}-b`)] });
  await s.opener.open(ID);
  await s.opener.open(OTHER);
  const [a, b] = s.win.opened;
  s.opener.closeAll("SIGNED_OUT");
  assert.ok(a.closed && b.closed, "every window closed");
  assert.ok(made.every((r) => r.isStopped()), "every renewal stopped");
  assert.equal(a.opts.getToken(), null);
  assert.equal(b.opts.getToken(), null);
  assert.ok(s.logs.includes(`relay crew ${ID}: open -> closed (SIGNED_OUT)`));
  assert.ok(s.logs.includes(`relay crew ${OTHER}: open -> closed (SIGNED_OUT)`));
  await assertReopensFresh(s, [ID, OTHER]);
  assertNoSecrets([...s.logs]);
  for (const w of s.win.opened) w.close();
});

test("closeAll with no window open does nothing", () => {
  const s = setup();
  s.opener.closeAll("SIGNED_OUT");
  assert.equal(s.requests.length, 0);
  assert.deepEqual(s.logs, []);
});

test("closeAll while a new open's mint is in flight opens nothing and stops its renewal", async () => {
  const { made, createRenewal } = recordedRenewals();
  let release;
  const late = new Promise((resolve) => { release = resolve; });
  const s = setup({ createRenewal, answers: [late, refusal("SIGNED_OUT")] });
  const opening = s.opener.open(ID);
  await settle();
  assert.equal(s.requests.length, 1, "the first mint is in flight");
  s.opener.closeAll("SIGNED_OUT");
  release(okFor(TOKEN)); // the mint read the sign-in before the sign-out
  assert.deepEqual(await opening, { ok: false, error: "UNAVAILABLE" });
  assert.equal(s.win.opened.length, 0, "no window opened");
  assert.equal(made.length, 1);
  assert.ok(made.every((r) => r.isStopped()), "no renewal running");
});

test("closeAll while a window's renewal mint is in flight never sets the late token", async () => {
  const { made, createRenewal } = recordedRenewals();
  let release;
  const late = new Promise((resolve) => { release = resolve; });
  const s = setup({ createRenewal, answers: [okFor(TOKEN), late, refusal("SIGNED_OUT")] });
  await s.opener.open(ID);
  const [a] = s.win.opened;
  a.cbs.status[0](401); // the renewal mints again
  await settle();
  assert.equal(s.requests.length, 2, "the renewal mint is in flight");
  s.opener.closeAll("SIGNED_OUT");
  assert.equal(a.closed, true);
  release(okFor(`${TOKEN}-late`));
  await settle();
  assert.equal(a.opts.getToken(), null, "the late grant is never set");
  assert.ok(made.every((r) => r.isStopped()), "no renewal running");
});

const MARK_A = "aaaaaaaaaaaaaaaa";
const MARK_B = "bbbbbbbbbbbbbbbb";
const okAs = (token, signInMarker) => ({ ...okFor(token), signInMarker });
const changedLogs = (s) => s.logs.filter((l) => l.includes("closed (SIGN_IN_CHANGED)"));
const noMarkerLogged = (s) => s.logs.every((l) => !l.includes(MARK_A) && !l.includes(MARK_B));

test("a first open sends no marker and each window's renewal sends its own", async () => {
  const { createRenewal } = recordedRenewals();
  const s = setup({
    createRenewal,
    answers: [okAs(TOKEN, MARK_A), okAs(`${TOKEN}-b`, MARK_B), okAs(`${TOKEN}-2`, MARK_A), okAs(`${TOKEN}-b2`, MARK_B)],
  });
  await s.opener.open(ID);
  await s.opener.open(OTHER);
  const [a, b] = s.win.opened;
  a.cbs.status[0](401);
  await settle();
  b.cbs.status[0](401);
  await settle();
  assert.deepEqual(s.markers, [null, null, MARK_A, MARK_B]);
  for (const w of s.win.opened) w.close();
});

test("SIGN_IN_CHANGED on one page's renewal closes every relay Crew opened under that sign-in", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({
    createRenewal,
    answers: [okAs(TOKEN, MARK_A), okAs(`${TOKEN}-b`, MARK_A), refusal("SIGN_IN_CHANGED")],
  });
  await s.opener.open(ID);
  await s.opener.open(OTHER);
  const [a, b] = s.win.opened;
  a.cbs.status[0](401); // A's renewal: the vault now holds another account
  await settle();
  assert.equal(a.closed, true);
  assert.equal(a.opts.getToken(), null);
  assert.equal(made[0].isStopped(), true);
  assert.equal(b.closed, true, "the other page, opened as the same account, closes too");
  assert.equal(b.opts.getToken(), null);
  assert.equal(made[1].isStopped(), true);
  assert.deepEqual(changedLogs(s).sort(), [`relay crew ${ID}: open -> closed (SIGN_IN_CHANGED)`, `relay crew ${OTHER}: open -> closed (SIGN_IN_CHANGED)`].sort());
  assert.ok(noMarkerLogged(s));
  assertNoSecrets([...s.logs]);
  await assertReopensFresh(s, [ID]);
});

test("a restart after a switch sends the window's marker, closes the window and answers SIGN_IN_CHANGED", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okAs(TOKEN, MARK_A), refusal("SIGN_IN_CHANGED"), okAs(`${TOKEN}-b`, MARK_B)] });
  await s.opener.open(ID);
  const [a] = s.win.opened;
  made[0].stop(); // the renewal stopped while the window stays open
  assert.deepEqual(await s.opener.open(ID), { ok: false, error: "SIGN_IN_CHANGED" });
  assert.equal(s.markers[1], MARK_A, "the restart sent the window's marker");
  assert.equal(a.closed, true);
  assert.equal(changedLogs(s).length, 1);
  assert.deepEqual(await s.opener.open(ID), { ok: true }, "the next click opens as the new account");
  assert.equal(s.markers[2], null, "a fresh open sends no marker");
  assert.equal(s.win.opened.length, 2);
  s.win.opened[1].close();
  assert.ok(made.every((r) => r.isStopped()));
});

test("a late answer for a renewal stopped by a hand close changes nothing", async () => {
  const { createRenewal } = recordedRenewals();
  let release;
  const late = new Promise((resolve) => { release = resolve; });
  const s = setup({
    createRenewal,
    answers: [okAs(TOKEN, MARK_A), late, okAs(`${TOKEN}-b`, MARK_B), okAs(`${TOKEN}-b2`, MARK_B)],
  });
  await s.opener.open(ID);
  const [a] = s.win.opened;
  a.cbs.status[0](401); // A's renewal mint goes out and is held
  await settle();
  a.close();
  assert.deepEqual(await s.opener.open(OTHER), { ok: true });
  const b = s.win.opened[1];
  release(okAs(`${TOKEN}-2`, MARK_A));
  await settle();
  assert.equal(b.closed, false);
  assert.equal(a.opts.getToken(), null, "the stale grant is never set");
  b.cbs.status[0](401);
  await settle();
  assert.equal(b.closed, false);
  assert.equal(s.markers[3], MARK_B, "B renews with its own marker");
  assert.equal(changedLogs(s).length, 0);
  b.close();
});

// --- The window's notices: an offline host, lost access, Check again ---

const UNAVAILABLE_TEXT = {
  title: "Team Crew is currently unavailable",
  // Says why and what to do (Bug Bash row 46): the body used to be empty.
  body: "The machine running it is offline, or Kiro Crew is not running there. This window reconnects once it is back.",
  check: "Check again",
  close: "Close",
};
const NO_ACCESS_TEXT = {
  title: "You no longer have access to Team Crew.",
  body: "To get access back, ask your admin.",
  check: "",
  close: "Close",
};

test("a CREW_OFFLINE renewal stop shows the unavailable notice in that window and closes nothing", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), okFor(`${TOKEN}-b`), refusal("CREW_OFFLINE")] });
  await s.opener.open(ID);
  await s.opener.open(OTHER);
  const [a, b] = s.win.opened;
  a.cbs.status[0](401); // A mints again and the gateway answers CREW_OFFLINE
  await settle();
  assert.equal(made[0].isStopped(), true);
  assert.deepEqual(a.notices, [UNAVAILABLE_TEXT]);
  assert.deepEqual(b.notices, [], "only the window whose renewal stopped");
  assert.equal(a.closed || b.closed, false);
  assert.ok(s.logs.includes(`relay crew ${ID}: open -> notice (unavailable)`));
  assertNoSecrets([...s.logs]);
});

test("a CREW_ACCESS_NOT_GRANTED stop shows the lost-access notice with no Check again", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), refusal("CREW_ACCESS_NOT_GRANTED")] });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  w.cbs.status[0](401);
  await settle();
  assert.equal(made[0].isStopped(), true, "retrying stops");
  assert.deepEqual(w.notices, [NO_ACCESS_TEXT]);
  assert.equal(w.closed, false);
  assert.ok(s.logs.includes(`relay crew ${ID}: open -> notice (no_access)`));
  assertNoSecrets([...s.logs]);
});

test("a Crew with no name gets a neutral one in the notice", async () => {
  const { createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [{ ...okFor(TOKEN), name: "" }, refusal("CREW_OFFLINE")] });
  await s.opener.open(ID);
  s.win.opened[0].cbs.status[0](401);
  await settle();
  assert.equal(s.win.opened[0].notices[0].title, "This Crew is currently unavailable");
});

const REFUSED_TEXT = {
  title: "Team Crew refused access to this window.",
  body: "Press Check again to try once more. If it keeps refusing, ask the owner whether you still have access.",
  check: "Check again",
  close: "Close",
};

const REMOTE_OFF_TEXT = {
  title: "Remote access to Team Crew is turned off for this account.",
  body: "To turn it on, ask your admin. Once it is on, press Check again.",
  check: "Check again",
  close: "Close",
};

test("remote access off and a denied access stop each show the notice that names their cause", async () => {
  for (const [code, kind, text] of [
    ["REMOTE_ACCESS_DISABLED", "remote_off", REMOTE_OFF_TEXT],
    ["ACCESS_DENIED", "no_access", NO_ACCESS_TEXT],
  ]) {
    const { made, createRenewal } = recordedRenewals();
    const s = setup({ createRenewal, answers: [okFor(TOKEN), refusal(code)] });
    await s.opener.open(ID);
    const w = s.win.opened[0];
    w.cbs.status[0](401);
    await settle();
    assert.equal(made[0].isStopped(), true, code);
    assert.deepEqual(w.notices, [text], code);
    assert.ok(s.logs.includes(`relay crew ${ID}: open -> notice (${kind})`), code);
    w.close();
  }
});

test("the relay answering the page 403 twice, even with fresh tokens, shows the refused notice", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), okFor(`${TOKEN}-2`)] });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  let reloads = 0;
  w.reload = () => { reloads += 1; };
  w.cbs.status.forEach((cb) => cb(403));
  await settle();
  assert.equal(s.requests.length, 2, "the first 403 mints again");
  assert.equal(reloads, 1, "and reloads on the fresh token");
  assert.deepEqual(w.notices, []);
  w.cbs.status.forEach((cb) => cb(403));
  await settle();
  assert.equal(made[0].isStopped(), true);
  assert.deepEqual(w.notices, [REFUSED_TEXT], "the page says why instead of the bare 403");
  assert.equal(s.requests.length, 2, "the notice is up, so nothing restarts behind it");
  assertNoSecrets([...s.logs]);
});

test("a page that lands on a 403 after its renewal stopped with no notice mints again and reloads", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), refusal("NOT_SET_UP"), okFor(`${TOKEN}-2`)] });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  let reloads = 0;
  w.reload = () => { reloads += 1; };
  w.cbs.status[0](401); // NOT_SET_UP: the renewal stops and no notice comes up
  await settle();
  assert.equal(made[0].isStopped(), true);
  assert.equal(w.opts.getToken(), null);
  w.cbs.status.forEach((cb) => cb(403)); // the page reloaded itself with no token
  await settle();
  await settle();
  assert.equal(s.requests.length, 3, "one fresh mint");
  assert.equal(reloads, 1);
  assert.equal(made[1].isStopped(), false);
  assert.equal(w.opts.getToken(), `${TOKEN}-2`);
  w.close();
});

test("a refused restart of a window on the relay's error page shows a notice instead of the bare page", async () => {
  const { createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), refusal("NOT_SET_UP"), refusal("UNREACHABLE")] });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  w.showsError = () => true;
  w.cbs.status[0](401);
  await settle();
  w.cbs.status.forEach((cb) => cb(403));
  await settle();
  await settle();
  assert.equal(s.requests.length, 3);
  assert.deepEqual(w.notices, [UNAVAILABLE_TEXT]);
  w.close();
});

test("a failing renewal shows no notice", async () => {
  const { createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), refusal("UNREACHABLE")] });
  await s.opener.open(ID);
  s.win.opened[0].cbs.status[0](401);
  await settle();
  assert.deepEqual(s.win.opened[0].notices, []);
  s.win.opened[0].close();
});

test("the window reporting the host unreachable stops renewal and shows the unavailable notice", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({ createRenewal });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  w.cbs.unreachable.forEach((cb) => cb());
  assert.equal(made[0].isStopped(), true);
  assert.equal(w.opts.getToken(), null);
  assert.deepEqual(w.notices, [UNAVAILABLE_TEXT]);
  w.close();
});

test("Check again mints a new token and reloads when the host is back", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), okFor(`${TOKEN}-2`)] });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  let reloads = 0;
  w.reload = () => { reloads += 1; };
  w.cbs.unreachable.forEach((cb) => cb());
  w.cbs.action.forEach((cb) => cb("check"));
  await settle();
  await settle();
  assert.equal(s.requests.length, 2, "one fresh mint");
  assert.equal(reloads, 1, "one reload, which removes the notice");
  assert.equal(made[1].isStopped(), false);
  assert.equal(w.opts.getToken(), `${TOKEN}-2`);
  assert.equal(w.focused, 1, "the person's Check again brings the window forward");
  assert.equal(w.notices.length, 1, "no second notice");
  assert.deepEqual([w.cbs.status.length, w.cbs.closed.length], [2, 2], "a restart adds no listener");
  w.cbs.status.forEach((cb) => cb(401));
  await settle();
  assert.equal(s.requests.length, 3, "the new renewal hears the page's status");
  w.close();
  assert.equal(made[1].isStopped(), true, "and the window closing");
});

test("the menu's Reload with the notice up mints first, so the page never loads with no token; a refusal keeps the notice", async () => {
  const { createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), refusal("CREW_OFFLINE"), okFor(`${TOKEN}-2`)] });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  const reloads = [];
  w.reload = (o) => { reloads.push({ token: w.opts.getToken(), ...o }); };
  w.cbs.unreachable.forEach((cb) => cb());
  assert.equal(w.opts.getToken(), null, "the notice is up and its renewal stopped");
  assert.deepEqual(await s.opener.reload(ID, { ignoreCache: false }), { ok: false, error: "CREW_OFFLINE" });
  assert.deepEqual(reloads, [], "a refused mint loads nothing");
  assert.deepEqual(w.notices, [UNAVAILABLE_TEXT, UNAVAILABLE_TEXT]);
  assert.deepEqual(await s.opener.reload(ID, { ignoreCache: true }), { ok: true });
  assert.deepEqual(reloads, [{ token: `${TOKEN}-2`, ignoreCache: true }], "loaded only with the new token, Force Reload's flag kept");
  assert.deepEqual(await s.opener.reload(ID), { ok: true });
  assert.equal(reloads.length, 2, "a live renewal reloads at once");
  assert.equal(s.requests.length, 3, "and mints nothing");
  w.close();
  assert.deepEqual(await s.opener.reload(ID), { ok: false, error: "UNAVAILABLE" });
});

test("Check again while the host is still gone shows the notice again and only the automatic check is pending", async () => {
  const { createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), refusal("CREW_OFFLINE")] });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  let reloads = 0;
  w.reload = () => { reloads += 1; };
  w.cbs.unreachable.forEach((cb) => cb());
  w.cbs.action.forEach((cb) => cb("check"));
  await settle();
  await settle();
  assert.equal(reloads, 0);
  assert.deepEqual(w.notices, [UNAVAILABLE_TEXT, UNAVAILABLE_TEXT]);
  assert.equal(s.requests.length, 2, "one attempt");
  assert.equal(s.timers.pending.size, 1, "one automatic check waits, not two");

  // A refusal of another kind, such as a local gateway that can't be reached,
  // keeps the notice that is up.
  const s2 = setup({ createRenewal: recordedRenewals().createRenewal, answers: [okFor(TOKEN), refusal("UNAVAILABLE")] });
  await s2.opener.open(ID);
  const w2 = s2.win.opened[0];
  w2.cbs.unreachable.forEach((cb) => cb());
  w2.cbs.action.forEach((cb) => cb("check"));
  await settle();
  await settle();
  assert.deepEqual(w2.notices, [UNAVAILABLE_TEXT, UNAVAILABLE_TEXT]);
});

test("Check again that finds access gone switches to the lost-access notice", async () => {
  const { createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), refusal("CREW_ACCESS_NOT_GRANTED")] });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  w.cbs.unreachable.forEach((cb) => cb());
  w.cbs.action.forEach((cb) => cb("check"));
  await settle();
  await settle();
  assert.deepEqual(w.notices, [UNAVAILABLE_TEXT, NO_ACCESS_TEXT]);
});

test("Close window closes only that window and stops its renewal", async () => {
  const { made, createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), okFor(`${TOKEN}-b`)] });
  await s.opener.open(ID);
  await s.opener.open(OTHER);
  const [a, b] = s.win.opened;
  a.cbs.unreachable.forEach((cb) => cb());
  a.cbs.action.forEach((cb) => cb("close"));
  assert.equal(a.closed, true);
  assert.equal(b.closed, false);
  assert.equal(made[0].isStopped(), true);
  assert.equal(made[1].isStopped(), false);
  b.close();
});

test("clicking the Crew in the local dashboard while its notice is up runs the same one attempt", async () => {
  const { createRenewal } = recordedRenewals();
  const s = setup({ createRenewal, answers: [okFor(TOKEN), refusal("CREW_OFFLINE")] });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  w.cbs.unreachable.forEach((cb) => cb());
  assert.deepEqual(await s.opener.open(ID), { ok: false, error: "CREW_OFFLINE" });
  assert.deepEqual(w.notices, [UNAVAILABLE_TEXT, UNAVAILABLE_TEXT]);
});

test("the unavailable notice checks again by itself, no sooner than the token service allows, and reconnects once the host is back", async () => {
  const { made, createRenewal } = recordedRenewals();
  const throttled = (retryAfter) => ({ ok: false, code: "THROTTLED", retryAfter });
  const s = setup({
    createRenewal,
    answers: [okFor(TOKEN), throttled(60), throttled(3), refusal("CREW_OFFLINE"), okFor(`${TOKEN}-2`)],
  });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  let reloads = 0;
  w.reload = () => { reloads += 1; };
  w.cbs.unreachable.forEach((cb) => cb()); // the host restarts
  for (const wait of [30_000, 60_000, 30_000]) {
    assert.deepEqual(s.timers.waits(), [wait]);
    s.timers.fire();
    await settle();
    await settle();
    assert.equal(reloads, 0, "the host is still restarting");
  }
  assert.deepEqual(s.timers.waits(), [30_000], "the wait repeats");
  s.timers.fire();
  await settle();
  await settle();
  assert.equal(s.requests.length, 5, "one mint per check");
  assert.equal(reloads, 1, "one reload, which removes the notice");
  assert.equal(made[made.length - 1].isStopped(), false);
  assert.equal(w.opts.getToken(), `${TOKEN}-2`);
  assert.equal(w.notices.length, 1, "a refused check leaves the notice, and its keyboard focus, alone");
  assert.deepEqual(s.timers.waits(), [], "nothing checks behind a live page");
  assert.equal(w.focused, 0, "a check that ran by itself never pulls the window forward");

  // The token came but the page still fails: the next check waits as long.
  w.cbs.unreachable.forEach((cb) => cb());
  assert.deepEqual(s.timers.waits(), [30_000]);
  w.close();
});

test("a person's open, Reload or Check again that joins an automatic check in flight brings the window forward with no second mint", async () => {
  for (const [name, act] of [
    ["open", (s) => s.opener.open(ID)],
    ["reload", (s) => s.opener.reload(ID)],
    ["check", (s) => s.win.opened[0].cbs.action.forEach((cb) => cb("check"))],
  ]) {
    let release;
    const late = new Promise((resolve) => { release = resolve; });
    const s = setup({ answers: [okFor(TOKEN), late] });
    await s.opener.open(ID);
    const w = s.win.opened[0];
    w.cbs.unreachable.forEach((cb) => cb());
    s.timers.fire();
    const acted = act(s);
    release(okFor(`${TOKEN}-2`));
    await acted;
    await settle();
    await settle();
    assert.equal(s.requests.length, 2, `${name}: joined, not minted again`);
    assert.equal(w.focused, 1, name);
    w.close();
  }
});

test("opening a Crew again after its window closed mid-check opens a new window instead of joining that check", async () => {
  for (const [name, close] of [
    ["closed by hand", (s) => s.win.opened[0].close()],
    ["closed by closeAll", (s) => s.opener.closeAll("SIGNED_OUT")],
  ]) {
    let releaseOld;
    let releaseNew;
    const old = new Promise((resolve) => { releaseOld = resolve; });
    const fresh = new Promise((resolve) => { releaseNew = resolve; });
    const s = setup({ answers: [okFor(TOKEN), old, fresh] });
    await s.opener.open(ID);
    s.win.opened[0].cbs.unreachable.forEach((cb) => cb());
    s.timers.fire();
    close(s);
    const reopened = s.opener.open(ID);
    releaseOld(okFor(`${TOKEN}-old`));
    await settle();
    await settle();
    const doubleClick = s.opener.open(ID); // the old check settling leaves the new open's guard up
    releaseNew(okFor(`${TOKEN}-2`));
    assert.deepEqual([await reopened, await doubleClick], [{ ok: true }, { ok: true }], name);
    assert.equal(s.requests.length, 3, name);
    assert.equal(s.win.opened.length, 2, name);
    assert.equal(s.win.opened[1].opts.getToken(), `${TOKEN}-2`, name);
  }
});

test("a sign-out answer that lands after an account switch leaves the new account's window open", async () => {
  for (const [name, answers, begin] of [
    ["automatic check", [okFor(TOKEN)], async (s) => {
      await s.opener.open(ID);
      s.win.opened[0].cbs.unreachable.forEach((cb) => cb());
      s.timers.fire();
    }],
    ["new open", [], (s) => { s.opener.open(ID); }],
  ]) {
    let release;
    const late = new Promise((resolve) => { release = resolve; });
    const s = setup({ answers: [...answers, late, okFor(`${TOKEN}-new`)] });
    await begin(s);
    s.opener.closeAll("SIGNED_OUT"); // Switch account
    await s.opener.open(OTHER);
    release(refusal("SIGNED_OUT"));
    await settle();
    await settle();
    const w = s.win.opened[s.win.opened.length - 1];
    assert.equal(w.opts.endpointId, OTHER, name);
    assert.equal(w.closed, false, name);
    assert.equal(w.opts.getToken(), `${TOKEN}-new`, name);
    w.close();
  }
});

test("a sign-out or account change an automatic check finds, its own window closed or not, closes the other Crews, but not the new account's", async () => {
  for (const [code, otherMarker, closed, byHand] of [
    ["SIGNED_OUT", MARK_A, true, true],
    ["SIGN_IN_CHANGED", MARK_A, true, true],
    ["SIGN_IN_CHANGED", MARK_B, false, true],
    ["SIGN_IN_CHANGED", MARK_B, false, false],
  ]) {
    let release;
    const late = new Promise((resolve) => { release = resolve; });
    const s = setup({ answers: [okAs(TOKEN, MARK_A), okAs(`${TOKEN}-b`, otherMarker), late] });
    await s.opener.open(ID);
    await s.opener.open(OTHER);
    const [a, b] = s.win.opened;
    a.cbs.unreachable.forEach((cb) => cb());
    s.timers.fire();
    if (byHand) a.close();
    release(refusal(code));
    await settle();
    await settle();
    assert.equal(a.closed, true, "the old account's own window closes");
    assert.equal(b.closed, closed, `${code} ${otherMarker}`);
    assert.equal(b.opts.getToken(), closed ? null : `${TOKEN}-b`);
    b.close();
  }
});

test("a late sign-out answer to an old account's check, after another check found the switch, leaves the new account's Crew open", async () => {
  const NEW = "n1b2c3d4e5f6g7h8i9j0k1";
  let release;
  const late = new Promise((resolve) => { release = resolve; });
  const s = setup({
    answers: [okAs(TOKEN, MARK_A), okAs(TOKEN, MARK_A), okAs(`${TOKEN}-n`, MARK_B), late, refusal("SIGN_IN_CHANGED")],
  });
  for (const id of [ID, OTHER, NEW]) await s.opener.open(id);
  for (const w of s.win.opened.slice(0, 2)) w.cbs.unreachable.forEach((cb) => cb());
  s.timers.fire();
  s.timers.fire();
  await settle();
  await settle();
  release(refusal("SIGNED_OUT"));
  await settle();
  await settle();
  assert.deepEqual(s.win.opened.map((w) => w.closed), [true, true, false]);
});

test("account changes found while an open is in flight void it only if it began under a refused account, the last one or not", async () => {
  for (const [marker, ok] of [[MARK_A, false], [MARK_B, true]]) {
    let wiped;
    const wipe = new Promise((resolve) => { wiped = resolve; });
    const s = setup({
      partitionCleared: (id) => (id === OTHER ? wipe : null),
      answers: [okAs(TOKEN, MARK_A), okAs(TOKEN, "cccccccccccccccc"), okAs(`${TOKEN}-b`, marker), refusal("SIGN_IN_CHANGED")],
    });
    await s.opener.open(ID);
    await s.opener.open("n1b2c3d4e5f6g7h8i9j0k1");
    s.win.opened.forEach((w) => w.cbs.unreachable.forEach((cb) => cb()));
    const pending = s.opener.open(OTHER);
    await settle();
    s.timers.fire(); // refuses MARK_A
    await settle();
    await settle();
    s.timers.fire(); // then the third account's marker
    await settle();
    await settle();
    wiped();
    assert.equal((await pending).ok, ok, marker);
    assert.deepEqual(s.win.opened.map((w) => w.closed), ok ? [true, true, false] : [true, true]);
  }
});

test("an automatic reconnect of a hidden window starts its new renewal hidden, and showing it reaches that renewal", async () => {
  const seen = [];
  const createRenewal = (opts) => {
    const r = createRelayCrewRenewal(opts);
    const calls = [];
    seen.push(calls);
    return { ...r, setHidden(h) { calls.push(h); r.setHidden(h); } };
  };
  const s = setup({ createRenewal, answers: [okFor(TOKEN), okFor(`${TOKEN}-2`)] });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  w.cbs.visibility.forEach((cb) => cb(true));
  w.cbs.unreachable.forEach((cb) => cb());
  s.timers.fire();
  await settle();
  await settle();
  assert.equal(w.opts.getToken(), `${TOKEN}-2`);
  assert.deepEqual(seen, [[true], [true]]);
  w.cbs.visibility.forEach((cb) => cb(false));
  assert.deepEqual(seen, [[true], [true, false]]);
  w.close();
});

test("an automatic check that fails before any notice comes back still schedules the next one", async () => {
  let made = 0;
  const createRenewal = (opts) => {
    made += 1;
    if (made === 2) throw new Error("transient");
    return createRelayCrewRenewal(opts);
  };
  const s = setup({ createRenewal, answers: [okFor(TOKEN), okFor(`${TOKEN}-2`)] });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  let reloads = 0;
  w.reload = () => { reloads += 1; };
  w.cbs.unreachable.forEach((cb) => cb());
  s.timers.fire(); // this attempt throws, so no notice is shown again
  await settle();
  await settle();
  assert.deepEqual(w.notices, [UNAVAILABLE_TEXT]);
  assert.deepEqual(s.timers.waits(), [30_000], "the chain goes on");
  s.timers.fire();
  await settle();
  await settle();
  assert.equal(reloads, 1);
  assert.equal(w.opts.getToken(), `${TOKEN}-2`);
  assert.deepEqual(s.timers.waits(), []);
  w.close();
});

test("closing the window or a notice that waits for the person drops the automatic check", async () => {
  const s = setup({ createRenewal: recordedRenewals().createRenewal, answers: [okFor(TOKEN), refusal("CREW_ACCESS_NOT_GRANTED")] });
  await s.opener.open(ID);
  const w = s.win.opened[0];
  w.cbs.unreachable.forEach((cb) => cb());
  assert.equal(s.timers.pending.size, 1);
  s.timers.fire();
  await settle();
  await settle();
  assert.deepEqual(w.notices, [UNAVAILABLE_TEXT, NO_ACCESS_TEXT]);
  assert.equal(s.timers.pending.size, 0, "lost access does not check by itself");

  const s2 = setup({ createRenewal: recordedRenewals().createRenewal });
  await s2.opener.open(ID);
  const w2 = s2.win.opened[0];
  w2.cbs.unreachable.forEach((cb) => cb());
  w2.close();
  assert.equal(s2.timers.pending.size, 0);

  const s3 = setup({ createRenewal: recordedRenewals().createRenewal });
  await s3.opener.open(ID);
  s3.win.opened[0].cbs.unreachable.forEach((cb) => cb());
  s3.opener.closeAll("SIGNED_OUT");
  assert.equal(s3.timers.pending.size, 0);
});

test("a pane target opens a pane with main's parent, dashboard and bounds, and never a window", async () => {
  const s = setup();
  const pane = { parent: { id: "main" }, dashboard: { id: "dashboard" }, bounds: { x: 0, y: 48, width: 800, height: 600 } };
  assert.deepEqual(await s.opener.open(ID, pane), { ok: true });
  assert.equal(s.win.opened.length, 0, "no window");
  assert.equal(s.panes.opened.length, 1);
  const { opts } = s.panes.opened[0];
  assert.equal(opts.endpointId, ID);
  assert.equal(opts.crewUrl, CREW_URL);
  assert.equal(opts.relayDomain, "relay.example.test");
  assert.equal(opts.parent, pane.parent);
  assert.equal(opts.dashboard, pane.dashboard);
  assert.deepEqual(opts.bounds, pane.bounds);
  assert.equal(opts.getToken(), TOKEN);
  assertNoSecrets(s.logs);
});

test("with no pane, open still opens a window of its own", async () => {
  const s = setup();
  assert.deepEqual(await s.opener.open(ID), { ok: true });
  assert.equal(s.win.opened.length, 1);
  assert.equal(s.panes.opened.length, 0);
  assert.equal(s.opener.paneFor(ID), null, "a window is not a pane");
});

test("a pane asked for a Crew already in a window focuses the window and answers window: true, opening no pane", async () => {
  const s = setup();
  await s.opener.open(ID);
  const pane = { parent: {}, dashboard: {}, bounds: { x: 0, y: 0, width: 10, height: 10 } };
  assert.deepEqual(await s.opener.open(ID, pane), { ok: true, window: true });
  assert.equal(s.win.opened[0].focused, 1);
  assert.equal(s.panes.opened.length, 0);
  assert.deepEqual(await s.opener.open(ID), { ok: true }, "a window asked for answers as before");
});

const PANE = { parent: {}, dashboard: {}, bounds: { x: 0, y: 0, width: 10, height: 10 } };

test("a pane asked for a window whose renewal stopped restarts the window and answers window: true", async () => {
  const made = [];
  const createRenewal = ({ mint, holder }) => {
    const r = {
      stopped: false,
      async start() { const g = await mint(); holder.set(g.accessToken); return { ok: true }; },
      attach() {},
      setHidden() {},
      stop() { r.stopped = true; holder.clear(); },
      isStopped: () => r.stopped,
    };
    made.push(r);
    return r;
  };
  const s = setup({ createRenewal });
  await s.opener.open(ID);
  made[0].stop();
  assert.deepEqual(await s.opener.open(ID, PANE), { ok: true, window: true });
  assert.equal(made.length, 2, "restarted");
  assert.equal(s.panes.opened.length, 0);
});

test("a pane asked while a window open is in flight joins it and answers window: true", async () => {
  const s = setup();
  const windowOpen = s.opener.open(ID);
  assert.deepEqual(await s.opener.open(ID, PANE), { ok: true, window: true });
  assert.deepEqual(await windowOpen, { ok: true });
  assert.equal(s.panes.opened.length, 0);
});

test("a real pane never answers window: true, new or focused", async () => {
  const s = setup();
  assert.deepEqual(await s.opener.open(ID, PANE), { ok: true });
  assert.deepEqual(await s.opener.open(ID, PANE), { ok: true });
  assert.equal(s.panes.opened.length, 1);
});

test("prewarm opens a pane for a Crew that is not open, and touches a Crew that is open in no way", async () => {
  const made = [];
  const createRenewal = ({ mint, holder }) => {
    const r = {
      stopped: false,
      async start() { const g = await mint(); holder.set(g.accessToken); return { ok: true }; },
      attach() {},
      setHidden() {},
      stop() { r.stopped = true; holder.clear(); },
      isStopped: () => r.stopped,
    };
    made.push(r);
    return r;
  };
  const s = setup({ createRenewal });
  assert.deepEqual(await s.opener.prewarm(`${ID}.evil`, PANE), { ok: false, error: "INVALID_ENDPOINT" });
  assert.deepEqual(await s.opener.prewarm(ID, PANE), { ok: true });
  assert.equal(s.panes.opened.length, 1);
  assert.deepEqual(await s.opener.prewarm(ID, PANE), { ok: false, error: "ALREADY_OPEN" }, "an open pane");
  // A window of its own, with its renewal stopped: a click would raise it and mint again.
  await s.opener.open(OTHER);
  made[1].stop();
  assert.deepEqual(await s.opener.prewarm(OTHER, PANE), { ok: false, error: "ALREADY_OPEN" });
  assert.equal(s.win.opened[0].focused ?? 0, 0, "not raised");
  assert.equal(made.length, 2, "no new mint");
  assert.equal(s.panes.opened.length, 1);
});

test("prewarm leaves an open already in flight alone", async () => {
  const s = setup();
  const clicked = s.opener.open(ID, PANE);
  assert.deepEqual(await s.opener.prewarm(ID, PANE), { ok: false, error: "ALREADY_OPEN" });
  assert.deepEqual(await clicked, { ok: true });
  assert.equal(s.panes.opened.length, 1);
});

test("paneFor answers an open pane and the dashboard it was opened from, and null once it closes", async () => {
  const s = setup();
  const dashboard = { id: "dashboard" };
  assert.equal(s.opener.paneFor(ID), null, "no Crew");
  await s.opener.open(ID, { parent: {}, dashboard, bounds: { x: 0, y: 0, width: 10, height: 10 } });
  const found = s.opener.paneFor(ID);
  assert.equal(found.handle, s.panes.opened[0]);
  assert.equal(found.dashboard, dashboard);
  assert.equal(s.opener.paneFor(OTHER), null, "another Crew");
  s.panes.opened[0].close();
  assert.equal(s.opener.paneFor(ID), null, "closed");
});

test("closeAll closes a pane and stops its renewal", async () => {
  const s = setup();
  await s.opener.open(ID, { parent: {}, dashboard: {}, bounds: { x: 0, y: 0, width: 10, height: 10 } });
  const { opts } = s.panes.opened[0];
  s.opener.closeAll("SIGNED_OUT");
  assert.equal(s.panes.opened[0].isClosed(), true);
  assert.equal(opts.getToken(), null, "the token is cleared");
  assert.equal(s.opener.paneFor(ID), null);
});

test("a pane's chord, theme, header, load and close reach only the dashboard that opened it, and a window sends none", async () => {
  const s = setup();
  const sent = { mine: [], other: [] };
  const dashboard = (into, destroyed = false) => ({
    webContents: { isDestroyed: () => destroyed, send: (channel, msg) => into.push([channel, msg]) },
  });
  await s.opener.open(ID, { parent: {}, dashboard: dashboard(sent.mine), bounds: { x: 0, y: 0, width: 10, height: 10 }, ownHeader: true });
  await s.opener.open(OTHER, { parent: {}, dashboard: dashboard(sent.other, true), bounds: { x: 0, y: 0, width: 10, height: 10 }, ownHeader: "true" });
  const [pane, gone] = s.panes.opened;
  // What the dashboard asked reaches the pane as a boolean: only the literal true asks.
  assert.strictEqual(pane.opts.ownHeader, true);
  assert.strictEqual(gone.opts.ownHeader, false);
  pane.cbs.chord.forEach((cb) => cb(2));
  pane.cbs.theme.forEach((cb) => cb(true));
  pane.cbs.loaded.forEach((cb) => cb());
  // The header flag leaves main as a boolean whatever a listener is handed.
  pane.cbs.header.forEach((cb) => cb(true));
  pane.cbs.header.forEach((cb) => cb("true"));
  pane.cbs.header.forEach((cb) => cb({ header: true, text: "<b>hi</b>" }));
  gone.cbs.chord.forEach((cb) => cb(1));
  s.opener.closeAll("SIGNED_OUT");
  assert.deepEqual(sent.mine, [
    ["relay-crew:pane-event", { endpointId: ID, type: "chord", index: 2 }],
    ["relay-crew:pane-event", { endpointId: ID, type: "theme", dark: true }],
    ["relay-crew:pane-event", { endpointId: ID, type: "loaded" }],
    ["relay-crew:pane-event", { endpointId: ID, type: "header", header: true }],
    ["relay-crew:pane-event", { endpointId: ID, type: "header", header: false }],
    ["relay-crew:pane-event", { endpointId: ID, type: "header", header: false }],
    ["relay-crew:pane-event", { endpointId: ID, type: "closed" }],
  ]);
  assert.deepEqual(sent.other, [], "nothing to a destroyed dashboard");
  await s.opener.open(ID);
  assert.equal(s.win.opened[0].cbs.chord.length, 0, "a window registers no chord listener");
  assert.equal(s.win.opened[0].cbs.theme.length, 0, "nor a theme listener");
  assert.equal(s.win.opened[0].cbs.header.length, 0, "nor a header listener: a window has no local bar above it");
  assertNoSecrets([...sent.mine]);
});

test("a reopen waits for the last page's partition wipe before it builds the page", async () => {
  let wiped;
  const wipe = new Promise((resolve) => { wiped = resolve; });
  const win = fakeWindowModule();
  const opener = createRelayCrewOpener({
    requestToken: async () => okFor(TOKEN),
    openWindow: win.openWindow,
    openPane: win.openWindow,
    createRenewal: createRelayCrewRenewal,
    createTokenHolder,
    partitionCleared: (id) => (id === ID ? wipe : Promise.resolve()),
    log: () => {},
  });
  const opening = opener.open(ID);
  await settle();
  assert.equal(win.opened.length, 0, "no page while the wipe runs");
  wiped();
  assert.deepEqual(await opening, { ok: true });
  assert.equal(win.opened.length, 1);
  win.opened[0].close();
});
