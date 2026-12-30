"use strict";

// The desktop agent's panel (runtime/desktop-agent/panel-window.js) and what a
// shortcut press or a tray item does with it: a non-activating, content
// protected, transparent panel with its orb at the top center of the display
// under the pointer (panel-placement.test.js), the size its page reports
// (desktop-agent-island.test.js), signed
// in to the dashboard's /desktop-agent route, shown without activating the app
// and made the key window so the person's typing reaches it, with the app kept
// in the macOS Dock. Also what the
// shell does when the panel's document goes away during a run: it stops the run
// at the gateway itself (runtime/desktop-agent/run-stop.js) and keeps Stop in
// the tray until that answers. Every stop that starts in the shell (the tray's
// Stop, the shortcut during a run, a lost panel, quit) is one stop request, sent
// by the shell; the panel only hears it.

const { test } = require("node:test");
const assert = require("node:assert/strict");

const { BACKEND_URL, BOUNDED, fakeBrowserWindowClass, harness } = require("./desktop-agent-test-helpers");
const {
  createPanelWindow, panelBounds, PANEL_ORB_SIZE, PANEL_PATH, PANEL_TITLE,
} = require("../runtime/desktop-agent/panel-window");
const { SUGGESTED_HOTKEY } = require("../runtime/desktop-agent/hotkey");
const { EXTERNAL_URLS } = require("../external-scheme");
const { PANE_URLS } = require("../computer-use-grant");
const {
  createRunStopper, runNotGoing, REQUEST_TIMEOUT_MS, STATE_PATH, STOP_PATH,
} = require("../runtime/desktop-agent/run-stop");

const SET = "desktop-agent:set-config";

async function turnedOn(options) {
  const h = harness(options);
  const result = await h.invoke(SET, h.dashboard(), { enabled: true, hotkey: SUGGESTED_HOTKEY });
  assert.deepEqual(result, { ok: true, error: "" });
  // The handler as registered, kept so a test can press it after a release.
  const press = h.globalShortcut.registered.get(SUGGESTED_HOTKEY);
  return { h, press };
}

/** What the panel's document heard, that it shows left out (its own test below). */
const sentChannels = (wc) => wc.sent.map(([channel]) => channel).filter((channel) => channel !== "desktop-agent:panel-shown");

/** The panel's state report, as the preload makes it: an invoke the shell answers true once it applied it. */
async function report(h, wc, state) {
  const took = await h.invoke("desktop-agent:state", wc, state);
  assert.equal(took, true, "the open panel's report is taken");
  return took;
}

test("the panel is a hidden, frameless, non-activating macOS panel on top of every Space", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  assert.equal(h.made.length, 0, "no panel exists before the first press");
  press();
  assert.equal(h.made.length, 1);
  const win = h.panel();
  assert.equal(win.options.type, "panel");
  assert.equal(win.options.acceptFirstMouse, true, "one click acts while another app has the keys");
  assert.equal(win.options.show, false);
  assert.equal(win.options.frame, false);
  assert.equal(win.options.alwaysOnTop, true);
  assert.equal(win.options.title, PANEL_TITLE);
  assert.equal(PANEL_TITLE, "Kiro Crew");
  assert.equal(win.options.skipTaskbar, true);
  // An island, not a box: the page draws the rounded surface, the window
  // around it is clear, and macOS draws the window's shadow from that shape.
  assert.equal(win.options.transparent, true);
  assert.equal(win.options.backgroundColor, "#00000000");
  assert.equal(win.options.hasShadow, true);
  assert.equal(win.options.roundedCorners, false, "the shadow follows the page's round shapes, not a rounded square");
  assert.equal("vibrancy" in win.options, false, "a token surface: a material would not follow the theme");
  // The orb, until the page reports what it shows.
  assert.equal(win.options.width, PANEL_ORB_SIZE);
  assert.equal(win.options.height, PANEL_ORB_SIZE);
  assert.equal(win.options.resizable, false);
  assert.deepEqual(win.options.webPreferences, {
    preload: "/virtual/electron/preload.js",
    contextIsolation: true,
    nodeIntegration: false,
    backgroundThrottling: false,
  });
  const calls = win.calls.map(([name]) => name);
  assert.deepEqual(win.calls.find(([name]) => name === "setContentProtection"), ["setContentProtection", true]);
  assert.deepEqual(win.calls.find(([name]) => name === "setAlwaysOnTop"), ["setAlwaysOnTop", true, "floating"]);
  assert.deepEqual(
    win.calls.find(([name]) => name === "setVisibleOnAllWorkspaces"),
    ["setVisibleOnAllWorkspaces", true, { visibleOnFullScreen: true, skipTransformProcessType: true }],
  );
  assert.ok(calls.includes("showInactive"));
  assert.ok(!calls.includes("show"), "never the activating show");
  assert.ok(calls.indexOf("setContentProtection") < calls.indexOf("showInactive"), "protected before it is ever shown");
  // Key after it is shown, so the field, Enter, Escape and Command+D hear the
  // person instead of the app in front.
  assert.equal(calls.at(-1), "focus");
  assert.ok(calls.indexOf("showInactive") < calls.indexOf("focus"), "shown inactive, then made key");
});

test("a press on the visible, idle panel makes it key again without showing it again", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  const win = h.panel();
  const count = (name) => win.calls.filter(([call]) => call === name).length;
  assert.equal(count("focus"), 1);
  // The person clicked back into the app in front; the panel stays on top.
  press();
  assert.equal(count("showInactive"), 1);
  assert.equal(count("focus"), 2, "typing after the press reaches the panel again");
});

test("while only sub-agents work the first press opens the field with the keys, and the next one stops, whatever the panel did", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  await report(h, win.webContents, { live: true, askFirst: true });
  const focusBefore = win.calls.filter(([call]) => call === "focus").length;
  press();
  assert.equal(win.calls.filter(([call]) => call === "focus").length, focusBefore + 1);
  assert.equal(sentChannels(win.webContents).at(-1), "desktop-agent:open-field");
  assert.deepEqual(h.gateway.seen(), [], "nothing is stopped");
  // The page says the same again: it did not open, or its report was on its way.
  await report(h, win.webContents, { live: true, askFirst: true });
  press();
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), [`POST ${STOP_PATH}`]);
  // Opened, then folded again: a press opens it once more.
  await report(h, win.webContents, { live: true });
  await report(h, win.webContents, { live: true, askFirst: true });
  press();
  assert.equal(sentChannels(win.webContents).at(-1), "desktop-agent:open-field");
  // Behind a locked screen nothing opens: a press stops at once.
  await report(h, win.webContents, { live: true });
  await report(h, win.webContents, { live: true, askFirst: true });
  h.powerMonitor.emit("lock-screen");
  press();
  await h.agent.whenStopSettled();
  assert.equal(h.gateway.seen().length, 2);
});

test("a routine's sub-agents at work: the first press opens the field with the keys, the next one stops", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  // The routine started by itself, and its own turn is over.
  await h.invoke("desktop-agent:state", win.webContents, { live: true, listening: false, tray: "rest", show: true });
  await h.invoke("desktop-agent:state", win.webContents, { live: true, listening: false, tray: "rest", askFirst: true });
  press();
  assert.equal(sentChannels(win.webContents).at(-1), "desktop-agent:open-field");
  assert.deepEqual(h.gateway.seen(), []);
  press();
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), [`POST ${STOP_PATH}`]);
});

test("a press during a run is the shell's one stop: the panel shows if hidden, keeps off the keys, and hears it", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  await report(h, win.webContents, { live: true });
  h.gateway.hold();
  const focusBefore = win.calls.filter(([call]) => call === "focus").length;
  press();
  const stop = await h.gateway.next();
  assertSignedIn(stop, "POST", STOP_PATH);
  // Presses while that stop is out join it.
  press();
  await h.send("desktop-agent:hide", win.webContents);
  press();
  assert.equal(win.visible, true, "a hidden panel still shows for the stop");
  assert.equal(win.calls.filter(([call]) => call === "focus").length, focusBefore);
  stop.respond({ body: { run: { state: "stopped", reason: "person", target_app: "Notes" } } });
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), [`POST ${STOP_PATH}`], "one press, one stop request");
  assert.deepEqual(sentChannels(win.webContents), [
    "desktop-agent:shortcut", "desktop-agent:shell-stop", "desktop-agent:shell-stop",
    "desktop-agent:panel-hidden", "desktop-agent:shell-stop",
  ], "the panel hears the shell's stop and its hide, and is never asked to stop the run itself");
  // A press once that stop answered is a second, deliberate one.
  press();
  (await h.gateway.next()).respond({ body: { run: { state: "stopped", reason: "person", target_app: "Notes" } } });
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), [`POST ${STOP_PATH}`, `POST ${STOP_PATH}`]);
});

test("show without focus leaves the key window where it is", () => {
  const { FakeBrowserWindow, made } = fakeBrowserWindowClass();
  const panel = createPanelWindow({
    BrowserWindow: FakeBrowserWindow,
    screen: {
      getCursorScreenPoint: () => ({ x: 0, y: 0 }),
      getDisplayNearestPoint: () => ({ workArea: { x: 0, y: 0, width: 1440, height: 900 } }),
    },
    platform: "darwin",
    backendUrl: BACKEND_URL,
    preloadPath: "/p.js",
    mintLocalToken: async () => "",
    isLocalSurface: () => true,
    admitLocalSurface: () => () => {},
  });
  panel.show();
  panel.show({ focus: "yes" });
  assert.deepEqual(made[0].calls.map(([name]) => name).filter((name) => name === "showInactive" || name === "focus"), ["showInactive"]);
  panel.show({ focus: true });
  assert.equal(made[0].calls.at(-1)[0], "focus");
  panel.dispose();
});

test("the panel's orb sits at the top center of the display under the pointer", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  const win = h.panel();
  // The harness's pointer is on a display 1920 wide from x 1440, its menu bar
  // 25 tall. The first size is the orb, centered on it, just under the menu bar.
  const expected = { x: 1440 + 1920 / 2 - PANEL_ORB_SIZE / 2, y: 25 + 8, width: PANEL_ORB_SIZE, height: PANEL_ORB_SIZE };
  assert.deepEqual(win.bounds, expected);
  assert.deepEqual({ x: win.options.x, y: win.options.y, width: win.options.width, height: win.options.height }, expected);
  assert.deepEqual(panelBounds({ x: 0, y: 0, width: 400, height: 300 }, { x: 182, y: 33 }), { x: 182, y: 33, width: PANEL_ORB_SIZE, height: PANEL_ORB_SIZE });
  assert.deepEqual(panelBounds({ x: -1920, y: 25, width: 1920, height: 1055 }, { x: -978, y: 33 }), {
    x: -978, y: 33, width: PANEL_ORB_SIZE, height: PANEL_ORB_SIZE,
  });
});

test("the panel signs in, then loads the dashboard's desktop agent route without the token", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  const wc = h.panel().webContents;
  assert.equal(await wc.loaded, `${BACKEND_URL}${PANEL_PATH}`);
  assert.deepEqual(wc.fetches, [`${BACKEND_URL}${PANEL_PATH}?token=minted-token`]);
  assert.deepEqual(wc.loads, [`${BACKEND_URL}${PANEL_PATH}`]);
  assert.equal(h.panel()._mcBackendUrl, BACKEND_URL);
});

test("a shortcut press shows the hidden panel, then tells its document once it has loaded", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  press();
  const win = h.panel();
  assert.equal(h.made.length, 1, "the panel is reused");
  assert.deepEqual(win.webContents.sent, [], "nothing is sent before the document can hear it");
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  assert.deepEqual(sentChannels(win.webContents), ["desktop-agent:shortcut"], "presses before the load arrive once");
  press();
  assert.deepEqual(sentChannels(win.webContents), ["desktop-agent:shortcut", "desktop-agent:shortcut"]);
  const shows = win.calls.filter(([name]) => name === "showInactive").length;
  assert.equal(shows, 1, "a visible panel is not shown again");
  const moves = win.calls.filter(([name]) => name === "setBounds").length;
  assert.equal(moves, 1, "placed only when it was hidden");
});

test("a press while the agent is off or not offered shows nothing", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  h.state.ownership = "none";
  await h.agent.refresh();
  assert.equal(h.globalShortcut.registered.size, 0);
  press();
  assert.equal(h.made.length, 0);
});

test("the page cannot change the panel's title", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  let prevented = false;
  h.panel().emit("page-title-updated", { preventDefault: () => { prevented = true; } }, "Other");
  assert.equal(prevented, true);
});

test("the panel stays on the dashboard's origin and opens web links and the two Privacy panes outside it", BOUNDED, async () => {
  const opened = [];
  const { FakeBrowserWindow, made } = fakeBrowserWindowClass();
  const panel = createPanelWindow({
    BrowserWindow: FakeBrowserWindow,
    screen: { getCursorScreenPoint: () => ({ x: 0, y: 0 }), getDisplayNearestPoint: () => ({ workArea: { x: 0, y: 0, width: 1440, height: 900 } }) },
    platform: "darwin",
    backendUrl: BACKEND_URL,
    preloadPath: "/p.js",
    mintLocalToken: async () => "",
    isLocalSurface: () => true,
    admitLocalSurface: () => () => {},
    openExternal: (url) => opened.push(url),
  });
  panel.show();
  const wc = made[0].webContents;
  // `will-redirect` gets Electron's details object, carrying the url and the frame.
  const navigate = (name, url, isMainFrame = true) => {
    let prevented = false;
    wc.emit(name, { url, isMainFrame, preventDefault: () => { prevented = true; } }, url);
    return prevented;
  };
  for (const name of ["will-navigate", "will-redirect"]) {
    assert.equal(navigate(name, `${BACKEND_URL}/chat`), false, name);
    assert.equal(navigate(name, "https://example.com/"), true, name);
    assert.equal(navigate(name, "http://localhost:9999/"), true, name);
    assert.equal(navigate(name, "file:///etc/hosts"), true, name);
    assert.equal(navigate(name, "not a url"), true, name);
  }
  // A framed page's own server redirect is the frame's, as in the dashboard window.
  assert.equal(navigate("will-redirect", "https://example.com/", false), false);
  assert.equal(navigate("will-attach-webview", `${BACKEND_URL}/chat`), true);
  const offPane = "x-apple.systempreferences:com.apple.preference.sharing?Services_RemoteLogin";
  for (const url of [
    "https://example.com/a",
    "http://example.com/b",
    ...EXTERNAL_URLS,
    "file:///etc/hosts",
    "javascript:alert(1)",
    offPane,
    `${EXTERNAL_URLS[0]}&x`,
    "vscode://file/etc/hosts",
    "",
  ]) {
    assert.deepEqual(wc.windowOpenHandler({ url }), { action: "deny" }, url);
  }
  // The two Privacy panes the Permissions card opens, byte for byte, and no other custom scheme.
  assert.deepEqual(opened, ["https://example.com/a", "http://example.com/b", ...EXTERNAL_URLS]);
  assert.deepEqual(EXTERNAL_URLS, [PANE_URLS.accessibility, PANE_URLS.screen_recording]);
  // No token: the bare load, no sign-in request.
  assert.equal(await wc.loaded, `${BACKEND_URL}${PANEL_PATH}`);
  assert.deepEqual(wc.fetches, []);
});

test("the panel answers the preload's remote check from the window's own locality", BOUNDED, async () => {
  let local = true;
  const { FakeBrowserWindow, made } = fakeBrowserWindowClass();
  const panel = createPanelWindow({
    BrowserWindow: FakeBrowserWindow,
    screen: { getCursorScreenPoint: () => ({ x: 0, y: 0 }), getDisplayNearestPoint: () => ({ workArea: { x: 0, y: 0, width: 1440, height: 900 } }) },
    platform: "darwin",
    backendUrl: BACKEND_URL,
    preloadPath: "/p.js",
    mintLocalToken: async () => "",
    isLocalSurface: (win) => {
      if (local === "throw") throw new Error("facade gone");
      return local && win === made[0];
    },
    admitLocalSurface: () => () => {},
  });
  panel.show();
  const wc = made[0].webContents;
  assert.equal(wc.askSync("dashboard:is-remote-gateway"), false);
  assert.equal(wc.askSync("dashboard:linux-frameless"), false, "the preload's sync ask is answered, so it never blocks");
  local = false;
  assert.equal(wc.askSync("dashboard:is-remote-gateway"), true);
  local = "throw";
  assert.equal(wc.askSync("dashboard:is-remote-gateway"), true, "a failed check reads as remote");
  local = true;
  panel.dispose();
  assert.equal(wc.askSync("dashboard:is-remote-gateway"), true, "a closed panel is never local");
});

test("off macOS the panel is an ordinary window", () => {
  const { FakeBrowserWindow, made } = fakeBrowserWindowClass();
  const panel = createPanelWindow({
    BrowserWindow: FakeBrowserWindow,
    screen: { getCursorScreenPoint: () => ({ x: 0, y: 0 }), getDisplayNearestPoint: () => ({ workArea: { x: 0, y: 0, width: 1440, height: 900 } }) },
    platform: "linux",
    backendUrl: BACKEND_URL,
    preloadPath: "/p.js",
    mintLocalToken: async () => "",
    isLocalSurface: () => true,
    admitLocalSurface: () => () => {},
  });
  panel.show();
  assert.equal("type" in made[0].options, false);
  assert.equal("acceptFirstMouse" in made[0].options, false);
});

// --- the Dock ---------------------------------------------------------------
//
// On macOS, `setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true })`
// without `skipTransformProcessType` turns the app into an accessory: its tile
// leaves the Dock until the app is opened again, and an app that was active
// gives that up, so a panel summoned from the main window loses the keys. The
// tile is how a person brings the main window back.

test("on macOS making, showing, hiding and remaking the panel never changes the activation policy or the Dock", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  const win = h.panel();
  await h.send("desktop-agent:hide", win.webContents);
  press();
  press();
  assert.equal(win.visible, true);
  // A renderer that died is replaced by a new window, which makes the same call.
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  press();
  assert.equal(h.made.length, 2);
  for (const made of h.made) {
    assert.deepEqual(
      made.calls.filter(([name]) => name === "setVisibleOnAllWorkspaces"),
      [["setVisibleOnAllWorkspaces", true, { visibleOnFullScreen: true, skipTransformProcessType: true }]],
    );
  }
  assert.deepEqual(h.dock, [], "nothing to put back: the process type never changed");
});

test("the panel is admitted to the local gate while it is open, and only then", BOUNDED, async () => {
  const admits = [];
  const { FakeBrowserWindow, made } = fakeBrowserWindowClass();
  const panel = createPanelWindow({
    BrowserWindow: FakeBrowserWindow,
    screen: { getCursorScreenPoint: () => ({ x: 0, y: 0 }), getDisplayNearestPoint: () => ({ workArea: { x: 0, y: 0, width: 1440, height: 900 } }) },
    platform: "darwin",
    backendUrl: BACKEND_URL,
    preloadPath: "/p.js",
    mintLocalToken: async () => "",
    isLocalSurface: () => true,
    admitLocalSurface: (wc, win) => {
      const entry = { wc, win, admitted: true };
      admits.push(entry);
      return () => { entry.admitted = false; };
    },
  });
  panel.show();
  assert.equal(admits.length, 1);
  assert.equal(admits[0].wc, made[0].webContents);
  assert.equal(admits[0].win, made[0]);
  assert.equal(panel.isPanelContents(made[0].webContents), true);
  assert.equal(panel.isPanelContents({}), false);
  assert.equal(panel.isPanelContents(null), false);
  made[0].destroy();
  assert.equal(admits[0].admitted, false, "a closed panel leaves the gate");
  assert.equal(panel.isPanelContents(made[0].webContents), false);
});

const labels = (h) => h.agent.trayItems().map((item) => item.label);
const LIVE = ["Ask Kiro Crew", "Stop"];
const IDLE = ["Ask Kiro Crew"];
/** Nothing live, and the panel on screen: the item hides it. */
const SHOWN = ["Hide Ask Kiro Crew"];

/** A panel whose document has loaded and reported a live run, with the gateway held. */
async function liveRun(options) {
  const { h, press } = await turnedOn(options);
  press();
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  await report(h, win.webContents, { live: true, listening: false });
  assert.deepEqual(labels(h), LIVE);
  h.gateway.hold();
  return { h, press, win };
}

/** One request the shell sent: a signed-in call to the gateway's own origin. */
function assertSignedIn(call, method, path) {
  assert.equal(call.method, method);
  assert.equal(call.url.origin, new URL(BACKEND_URL).origin, "never another origin");
  assert.equal(call.url.pathname, path);
  assert.equal(call.url.searchParams.get("token"), "minted-token");
  assert.ok(call.signal, "every request has a timeout");
}

test("a renderer that dies during a run stops it, and keeps Stop in the tray until the stop answers", BOUNDED, async () => {
  const { h, press, win } = await liveRun();
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  assert.equal(win.destroyed, true);
  const stop = await h.gateway.next();
  assertSignedIn(stop, "POST", STOP_PATH);
  assert.deepEqual(labels(h), LIVE, "the run may still be going: Stop stays");
  stop.respond({ body: { run: { state: "stopped", reason: "person", target_app: "Notes" } } });
  await h.agent.whenStopSettled();
  assert.deepEqual(labels(h), IDLE);
  assert.deepEqual(h.gateway.seen(), [`POST ${STOP_PATH}`], "a stop that answered needs no read");
  press();
  assert.equal(h.made.length, 2, "a dead renderer is replaced on the next show");
  assert.notEqual(h.panel(), win);
});

test("a stop that fails while the state says running keeps Stop, and the tray's Stop tries again", BOUNDED, async () => {
  const { h, win } = await liveRun();
  win.webContents.emit("render-process-gone", {}, { reason: "oom" });
  (await h.gateway.next()).respond({ ok: false, status: 500 });
  const read = await h.gateway.next();
  assertSignedIn(read, "GET", STATE_PATH);
  read.respond({ body: { run: { state: "running", reason: "", target_app: "Notes" } } });
  await h.agent.whenStopSettled();
  assert.deepEqual(labels(h), LIVE, "nothing says the run ended");
  assert.ok(h.lines.some((line) => line.includes("Stop stays in the tray")));
  const items = h.agent.trayItems();
  const settled = items[1].click();
  const again = await h.gateway.next();
  assertSignedIn(again, "POST", STOP_PATH);
  again.respond({ body: { run: { state: "stopped", reason: "person", target_app: "Notes" } } });
  await settled;
  assert.deepEqual(labels(h), IDLE);
});

test("a stop that fails while the state says the run is not going clears Stop", BOUNDED, async () => {
  for (const state of ["idle", "stopped"]) {
    const { h, win } = await liveRun();
    win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
    (await h.gateway.next()).fail();
    (await h.gateway.next()).respond({ body: { run: { state, reason: "", target_app: "" } } });
    await h.agent.whenStopSettled();
    assert.deepEqual(labels(h), IDLE, state);
  }
});

test("a paused run, an unknown state, a failed read or no sign-in token keeps Stop", BOUNDED, async () => {
  for (const answer of [
    { body: { run: { state: "paused", reason: "takeover", target_app: "Notes" } } },
    { body: { run: { state: "later", reason: "", target_app: "" } } },
    { body: { run: null } },
    { body: null },
    { ok: false, status: 404 },
  ]) {
    const { h, win } = await liveRun();
    win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
    (await h.gateway.next()).respond(answer);
    (await h.gateway.next()).respond(answer);
    await h.agent.whenStopSettled();
    assert.deepEqual(labels(h), LIVE, JSON.stringify(answer));
  }
  const { h, win } = await liveRun();
  h.state.token = "";
  const before = h.mints();
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), [], "nothing is sent unsigned");
  assert.equal(h.mints() - before, 2, "one mint for the stop, one for the read");
  assert.deepEqual(labels(h), LIVE);
});

test("closing the panel or navigating its main frame during a run stops it; an in-page navigation does not", BOUNDED, async () => {
  const closed = await liveRun();
  closed.win.destroy();
  (await closed.h.gateway.next()).respond({ body: { run: { state: "stopped" } } });
  await closed.h.agent.whenStopSettled();
  assert.deepEqual(labels(closed.h), IDLE);

  const { h, win } = await liveRun();
  const wc = win.webContents;
  wc.emit("did-start-navigation", {}, `${BACKEND_URL}${PANEL_PATH}#x`, true, true);
  wc.emit("did-start-navigation", {}, `${BACKEND_URL}/frame`, false, false);
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), [], "the document is still there");
  assert.deepEqual(labels(h), LIVE);
  wc.emit("did-start-navigation", {}, `${BACKEND_URL}${PANEL_PATH}`, false, true);
  const stop = await h.gateway.next();
  assertSignedIn(stop, "POST", STOP_PATH);
  stop.respond({ body: { run: { state: "stopped" } } });
  await h.agent.whenStopSettled();
  assert.deepEqual(labels(h), SHOWN, "the window stayed on screen");
});

test("the gateway hears whether a stop is the person's or the shell's own for a lost panel", BOUNDED, async (t) => {
  let now = 1_800_000_000_000;
  t.mock.method(Date, "now", () => now);
  const stopped = { body: { run: { state: "stopped" } } };
  const lost = (call) => call.url.searchParams.get("lost");
  const at = (call) => Number(call.url.searchParams.get("pressed"));
  const fresh = (call) => call.url.searchParams.get("fresh");
  const pressed = await liveRun();
  const before = now;
  pressed.press();
  now += 700;
  const own = await pressed.h.gateway.next();
  // A press is the person's, and says when it was: a request typed while the app signs in is not of it.
  assert.deepEqual([lost(own), fresh(own)], [null, "1"]);
  assert.equal(at(own), before);
  own.respond(stopped);
  await pressed.h.agent.whenStopSettled();

  const { h, press, win } = await liveRun();
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  const first = await h.gateway.next();
  assertSignedIn(first, "POST", STOP_PATH);
  assert.equal(lost(first), "1");
  // Two presses while that one is out are one stop of the person's, sent after it.
  press();
  now += 200;
  press();
  const last = now;
  now += 5_000;
  assert.equal(h.gateway.seen().length, 1);
  first.respond(stopped);
  const second = await h.gateway.next();
  assertSignedIn(second, "POST", STOP_PATH);
  assert.equal(lost(second), null);
  // It waited, so it says when it was pressed: the gateway takes it for no second press.
  assert.equal(at(second), last);
  assert.equal(fresh(second), null);
  second.respond(stopped);
  await h.agent.whenStopSettled();
  assert.equal(h.gateway.seen().length, 2);
});

test("a request made behind a press whose answer was lost is stopped too once its panel is gone", BOUNDED, async (t) => {
  let now = 1_800_000_000_000;
  t.mock.method(Date, "now", () => now);
  const { h, press, win } = await liveRun();
  h.state.token = "";
  press();
  await h.agent.whenStopSettled();
  h.state.token = "minted-token";
  const gone = (now += 9_000);
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  const of = (call) => ["pressed", "lost", "fresh"].map((name) => call.url.searchParams.get(name));
  const again = await h.gateway.next();
  // The press alone leaves what was asked for since.
  assert.deepEqual(of(again), [String(gone - 9_000), null, null]);
  again.respond({ body: { run: { state: "running" }, waiting: 1 } });
  let next = await h.gateway.next();
  while (next.method === "GET") {
    next.respond({ body: { run: { state: "running" }, waiting: 1 } });
    next = await h.gateway.next();
  }
  assertSignedIn(next, "POST", STOP_PATH);
  assert.deepEqual(of(next), [String(gone), "1", null]);
  next.respond({ body: { run: { state: "stopped" } } });
  await h.agent.whenStopSettled();
  assert.deepEqual(labels(h), IDLE);
});

test("a panel that goes away with nothing live sends nothing", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  const win = h.panel();
  h.gateway.hold();
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), []);
  assert.deepEqual(labels(h), IDLE);
});

/**
 * A shown, loaded panel whose next call waits at the gate's port probe, as a
 * slow probe holds it. Resolves once a call is held there; `release()` lets it
 * and every later call through.
 */
async function heldAtGate() {
  const { h, press } = await turnedOn();
  press();
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  let held;
  const holding = new Promise((resolve) => { held = resolve; });
  let open = () => {};
  h.state.probe = () => new Promise((resolve) => {
    open = resolve;
    held();
  });
  const release = () => {
    h.state.probe = null;
    open();
  };
  return { h, press, win, holding, release };
}

test("a live report is answered once the shell holds the run: a crash right after stops it, and Stop stays until that settles", BOUNDED, async () => {
  const { h, win, holding, release } = await heldAtGate();
  let answered = false;
  const took = h.invoke("desktop-agent:state", win.webContents, { live: true, listening: false }).then((value) => {
    answered = true;
    return value;
  });
  await holding;
  assert.equal(answered, false, "no answer while the gate still probes, so the panel asks for nothing yet");
  assert.deepEqual(labels(h), SHOWN);
  release();
  assert.equal(await took, true);
  assert.deepEqual(labels(h), LIVE, "live from the answer on");
  // The panel asks and sends now; its renderer dies right after.
  h.gateway.hold();
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  const stop = await h.gateway.next();
  assertSignedIn(stop, "POST", STOP_PATH);
  assert.deepEqual(labels(h), LIVE, "Stop stays until the stop settles");
  // The tray's Stop while that stop is out is the person's own, and goes out once it settled.
  const pressed = h.agent.trayItems()[1].click();
  const stopped = { body: { run: { state: "stopped", reason: "person", target_app: "Notes" } } };
  stop.respond(stopped);
  (await h.gateway.next()).respond(stopped);
  await pressed;
  assert.deepEqual(h.gateway.seen(), [`POST ${STOP_PATH}`, `POST ${STOP_PATH}`]);
  assert.deepEqual(labels(h), IDLE);
});

test("a live report the shell refuses answers false, so the panel asks for nothing, and nothing is stopped", BOUNDED, async () => {
  const { h, win, holding, release } = await heldAtGate();
  const wc = win.webContents;
  const took = h.invoke("desktop-agent:state", wc, { live: true, listening: false });
  await holding;
  // The renderer dies while its report waits on the gate.
  h.gateway.hold();
  wc.emit("render-process-gone", {}, { reason: "crashed" });
  release();
  assert.equal(await took, false, "a report whose panel went away is not taken");
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), [], "no run was asked for, so there is none to stop");
  assert.deepEqual(labels(h), IDLE);
});

test("a newer panel's report is not overwritten by the lost panel's stop", BOUNDED, async () => {
  const { h, press, win } = await liveRun();
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  const stop = await h.gateway.next();
  press();
  const next = h.panel();
  assert.notEqual(next, win);
  await report(h, next.webContents, { live: true, listening: false });
  stop.respond({ body: { run: { state: "stopped" } } });
  await h.agent.whenStopSettled();
  assert.deepEqual(labels(h), LIVE, "the open panel owns the run's state now");
  await report(h, next.webContents, { live: false, listening: false });
  assert.deepEqual(labels(h), SHOWN);
});

test("a newer panel lost while the first stop is in flight gets a stop of its own", BOUNDED, async () => {
  const { h, press, win } = await liveRun();
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  const first = await h.gateway.next();
  press();
  const next = h.panel();
  await report(h, next.webContents, { live: true, listening: false });
  next.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  first.respond({ body: { run: { state: "stopped" } } });
  const second = await h.gateway.next();
  assertSignedIn(second, "POST", STOP_PATH);
  assert.deepEqual(labels(h), LIVE, "the first answer predates the newer panel's run");
  second.respond({ body: { run: { state: "stopped" } } });
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), [`POST ${STOP_PATH}`, `POST ${STOP_PATH}`]);
  assert.deepEqual(labels(h), IDLE);
});

test("a Stop that got no answer says when it was pressed once the panel is gone too", BOUNDED, async () => {
  const { h, press, win } = await liveRun();
  press();
  (await h.gateway.next()).respond({ ok: false });
  (await h.gateway.next()).respond({ body: { run: { state: "running" } } });
  await h.agent.whenStopSettled();
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  const again = await h.gateway.next();
  assertSignedIn(again, "POST", STOP_PATH);
  assert.ok(Number(again.url.searchParams.get("pressed")) > 0, "it is no second press");
  again.respond({ body: { run: { state: "stopped" } } });
  await h.agent.whenStopSettled();
});

test("one press is one stop: that of a newer panel, lost while it is out, is the shell's own", BOUNDED, async () => {
  const { h, press, win } = await liveRun();
  press();
  const pressed = await h.gateway.next();
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  press();
  const next = h.panel();
  await report(h, next.webContents, { live: true, listening: false });
  next.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  pressed.respond({ body: { run: { state: "stopped" } } });
  const own = await h.gateway.next();
  assertSignedIn(own, "POST", STOP_PATH);
  assert.equal(own.url.searchParams.get("lost"), "1");
  own.respond({ body: { run: { state: "stopped" } } });
  await h.agent.whenStopSettled();
  assert.deepEqual(labels(h), IDLE);
});

test("the lost panel's own late report is ignored, and one stop is in flight at a time", BOUNDED, async () => {
  const { h, win } = await liveRun();
  const wc = win.webContents;
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  assert.equal(await h.invoke("desktop-agent:state", wc, { live: false, listening: false }), false);
  assert.deepEqual(labels(h), LIVE, "a destroyed document no longer reports");
  h.agent.trayItems()[1].click();
  const stop = await h.gateway.next();
  stop.respond({ body: { run: { state: "stopped" } } });
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), [`POST ${STOP_PATH}`], "the tray's Stop joined the stop in flight");
  assert.deepEqual(labels(h), IDLE);
});

test("a stop that could not reach the gateway tries again once this app serves it", BOUNDED, async () => {
  const { h, win } = await liveRun();
  h.state.token = "";
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  await h.agent.whenStopSettled();
  assert.deepEqual(labels(h), LIVE);
  h.state.ownership = "none";
  await h.agent.refresh();
  assert.deepEqual(labels(h), [], "a gateway this app does not run cannot be stopped from here");
  h.state.token = "minted-token";
  h.state.ownership = "spawned";
  await h.agent.refresh();
  assert.deepEqual(labels(h), LIVE);
  (await h.gateway.next()).respond({ body: { run: { state: "stopped" } } });
  await h.agent.whenStopSettled();
  assert.deepEqual(labels(h), IDLE);
});

for (const pressed of [true, false]) {
  test(`the stop tried again is ${pressed ? "the person's once they pressed" : "the shell's own without a press"}`, BOUNDED, async () => {
    const { h, win } = await liveRun();
    h.state.token = "";
    win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
    await h.agent.whenStopSettled();
    if (pressed) await h.agent.trayItems()[1].click();
    assert.deepEqual(labels(h), LIVE, "neither stop reached the gateway");
    h.state.token = "minted-token";
    await h.agent.refresh();
    (await h.gateway.next()).respond({ body: { run: { state: "running" } } });
    const retried = await h.gateway.next();
    assertSignedIn(retried, "POST", STOP_PATH);
    assert.equal(retried.url.searchParams.get("lost"), pressed ? null : "1");
    retried.respond({ body: { run: { state: "stopped" } } });
    await h.agent.whenStopSettled();
    assert.deepEqual(labels(h), IDLE);
  });
}

for (const gone of ["before the press", "after the failed try"]) {
  test(`a Stop the person pressed ends what is drawn though its run ended by itself: panel gone ${gone}`, BOUNDED, async (t) => {
    const clock = { now: 5_000 };
    t.mock.method(Date, "now", () => clock.now);
    const { h, press, win } = await liveRun();
    const over = { body: { run: { state: "idle" }, timed_stop: true } };
    const crash = () => win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
    h.state.token = "";
    if (gone === "before the press") {
      crash();
      await h.agent.whenStopSettled();
      await h.agent.trayItems()[1].click();
    } else {
      press();
      await h.agent.whenStopSettled();
      crash();
      await h.agent.whenStopSettled();
    }
    clock.now = 9_000;
    assert.equal(h.gateway.seen().length, 0, "no stop reached the gateway");
    h.state.token = "minted-token";
    await h.agent.refresh();
    // The run is over, so the retry stops nothing.
    (await h.gateway.next()).respond(over);
    await h.agent.whenStopSettled();
    assert.deepEqual(labels(h), IDLE);
    (await h.gateway.next()).respond(over);
    const first = await h.gateway.next();
    const asked = first.url.searchParams;
    assert.equal(first.url.pathname, STOP_PATH);
    assert.equal(asked.get("drawn"), "1");
    assert.equal(asked.get("pressed"), "5000", "when it was pressed");
    first.respond({ ok: false });
    // Not taken: asked again at the next read, for the same moment.
    await new Promise(setImmediate);
    await h.agent.refresh();
    (await h.gateway.next()).respond(over);
    const again = await h.gateway.next();
    assert.equal(again.url.searchParams.get("pressed"), "5000");
    again.respond(over);
    await new Promise(setImmediate);
    const sent = h.gateway.calls.length;
    await h.agent.refresh();
    assert.equal(h.gateway.calls.length, sent, "taken once, and not sent again");
  });
}

test("a new press says its own moment, not that of one that failed before", BOUNDED, async (t) => {
  const clock = { now: 5_000 };
  t.mock.method(Date, "now", () => clock.now);
  const { h, press } = await liveRun();
  const wc = h.panel().webContents;
  h.state.token = "";
  press();
  await h.agent.whenStopSettled();
  // The next run, before the first press was sent again.
  await report(h, wc, { live: false, listening: false });
  await report(h, wc, { live: true, listening: false });
  h.state.token = "minted-token";
  clock.now = 9_000;
  press();
  const stop = await h.gateway.next();
  assertSignedIn(stop, "POST", STOP_PATH);
  assert.equal(stop.url.searchParams.get("fresh"), "1", "the first try is the press itself");
  // Pressed again meanwhile: the answer is that of the press before.
  clock.now = 9_500;
  press();
  stop.respond({ body: { run: { state: "stopped" }, timed_stop: true } });
  await h.agent.whenStopSettled();
  await report(h, wc, { live: false, listening: false });
  await h.agent.refresh();
  (await h.gateway.next()).respond({ body: { run: { state: "stopped" }, timed_stop: true } });
  assert.equal((await h.gateway.next()).url.searchParams.get("pressed"), "9500");
});

test("a gateway that knows no late Stop gets none for what is drawn", BOUNDED, async () => {
  const { h, press } = await liveRun();
  h.state.token = "";
  press();
  await h.agent.whenStopSettled();
  await report(h, h.panel().webContents, { live: false, listening: false });
  h.state.token = "minted-token";
  await h.agent.refresh();
  (await h.gateway.next()).respond({ body: { run: { state: "idle" } } });
  await new Promise(setImmediate);
  await h.agent.refresh();
  assert.deepEqual(h.gateway.seen(), [`GET ${STATE_PATH}`]);
});

test("a Stop that did not reach the gateway goes out again while its panel and its run go on", BOUNDED, async () => {
  const { h, press } = await liveRun();
  h.state.token = "";
  press();
  await h.agent.whenStopSettled();
  h.state.token = "minted-token";
  await h.agent.refresh();
  (await h.gateway.next()).respond({ body: { run: { state: "running" }, timed_stop: true } });
  const again = await h.gateway.next();
  assertSignedIn(again, "POST", STOP_PATH);
  assert.equal(again.url.searchParams.get("lost"), null);
  assert.ok(Number(again.url.searchParams.get("pressed")) > 0);
  again.respond({ body: { run: { state: "stopped" }, timed_stop: true } });
  await h.agent.whenStopSettled();
  await h.agent.refresh();
  assert.equal(h.gateway.seen().length, 2, "answered, so it is not sent once more");
});

test("turning the agent off during a lost panel's run keeps Stop in the tray", BOUNDED, async () => {
  const { h, win } = await liveRun();
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  const stop = await h.gateway.next();
  assert.deepEqual(await h.invoke(SET, h.dashboard(), { enabled: false }), { ok: true, error: "" });
  assert.deepEqual(labels(h), ["Stop"]);
  stop.respond({ body: { run: { state: "stopped" } } });
  await h.agent.whenStopSettled();
  assert.deepEqual(labels(h), []);
});

test("quit during a run stops it at the gateway without waiting; quit while idle sends nothing", BOUNDED, async () => {
  const { h, win } = await liveRun();
  const result = h.agent.dispose();
  assert.equal(result, undefined, "dispose returns at once: quit never waits");
  assert.equal(win.destroyed, true);
  const stop = await h.gateway.next();
  assertSignedIn(stop, "POST", STOP_PATH);
  assert.equal(stop.url.searchParams.get("lost"), "1", "nobody pressed Stop");
  stop.respond({ body: { run: { state: "stopped" } } });
  await h.agent.whenStopSettled();
  assert.deepEqual(h.gateway.seen(), [`POST ${STOP_PATH}`], "one stop, not one more from the closing panel");
  assert.deepEqual(h.agent.trayItems(), []);

  const idle = await turnedOn();
  idle.press();
  idle.h.agent.dispose();
  await idle.h.agent.whenStopSettled();
  assert.deepEqual(idle.h.gateway.seen(), []);
});

test("quit while the shell's stop is out sends no second stop", BOUNDED, async () => {
  for (const begin of ["tray", "shortcut", "lost panel"]) {
    const { h, press, win } = await liveRun();
    const done = begin === "tray" ? h.agent.trayItems()[1].click() : Promise.resolve();
    if (begin === "shortcut") press();
    if (begin === "lost panel") win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
    const stop = await h.gateway.next();
    h.agent.dispose();
    stop.respond({ body: { run: { state: "stopped", reason: "person", target_app: "Notes" } } });
    await done;
    await h.agent.whenStopSettled();
    assert.deepEqual(h.gateway.seen(), [`POST ${STOP_PATH}`], begin);
  }
});

// --- the stop request itself (run-stop.js) --------------------------------------

test("the stopper signs each request with its own token, names only the gateway's origin, and times out", BOUNDED, async () => {
  const sent = [];
  let minted = 0;
  const stopper = createRunStopper({
    backendUrl: "http://localhost:5476/chat?x=1",
    mintLocalToken: async () => `t${++minted}`,
    fetchFn: async (url, init) => {
      sent.push({ url: new URL(url), init });
      return { ok: false, status: 503, json: async () => ({}) };
    },
  });
  assert.equal(await stopper.stop(), false);
  assert.deepEqual(sent.map(({ url, init }) => `${init.method} ${url.origin}${url.pathname} ${url.search}`), [
    `POST http://localhost:5476${STOP_PATH} ?token=t1`,
    `GET http://localhost:5476${STATE_PATH} ?token=t2`,
  ]);
  for (const { init } of sent) assert.ok(init.signal instanceof AbortSignal);
  assert.ok(REQUEST_TIMEOUT_MS > 0 && REQUEST_TIMEOUT_MS <= 10_000);
});

test("the stopper never rejects and never logs the token", BOUNDED, async () => {
  const lines = [];
  const throwing = createRunStopper({
    backendUrl: BACKEND_URL,
    mintLocalToken: async () => { throw new Error("no secret"); },
    fetchFn: async () => { throw new Error("unreachable"); },
    log: (line) => lines.push(line),
  });
  assert.equal(await throwing.stop(), false);
  const failing = createRunStopper({
    backendUrl: BACKEND_URL,
    mintLocalToken: async () => "secret-token",
    fetchFn: async () => { throw Object.assign(new Error(`GET ${BACKEND_URL}?token=secret-token`), { name: "TypeError" }); },
    log: (line) => lines.push(line),
  });
  assert.equal(await failing.stop(), false);
  const unreadable = createRunStopper({
    backendUrl: BACKEND_URL,
    mintLocalToken: async () => "secret-token",
    fetchFn: async () => ({ ok: true, status: 200, json: async () => { throw new SyntaxError("bad json"); } }),
    log: (line) => lines.push(line),
  });
  assert.equal(await unreadable.stop(), false);
  assert.ok(lines.length > 0);
  assert.equal(lines.some((line) => line.includes("secret-token")), false);
});

test("only an idle or stopped run counts as not going", () => {
  assert.equal(runNotGoing({ run: { state: "idle" } }), true);
  assert.equal(runNotGoing({ run: { state: "stopped" } }), true);
  // Its sub-agents are still being ended, and no request is taken meanwhile.
  assert.equal(runNotGoing({ run: { state: "stopped", helpers: true } }), false);
  for (const body of [
    { run: { state: "running" } }, { run: { state: "paused" } }, { run: { state: "" } }, { run: { state: "IDLE" } },
    { run: "stopped" }, { run: null }, {}, null, undefined, "stopped", { state: "stopped" },
  ]) {
    assert.equal(runNotGoing(body), false, JSON.stringify(body));
  }
});

test("a 403 load signs the panel in again", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  const wc = h.panel().webContents;
  await wc.loaded;
  let reloaded;
  const again = new Promise((resolve) => { reloaded = resolve; });
  const loadURL = wc.loadURL;
  wc.loadURL = (target) => {
    loadURL(target);
    reloaded(target);
  };
  wc.emit("did-navigate", {}, `${BACKEND_URL}${PANEL_PATH}`, 403);
  assert.equal(await again, `${BACKEND_URL}${PANEL_PATH}`);
  assert.equal(wc.fetches.length, 2);
  assert.equal(wc.loads.length, 2);
});

test("the tray's Ask shows the panel and its Stop reaches the panel and the gateway during a run", BOUNDED, async () => {
  const { h } = await turnedOn();
  const [ask] = h.agent.trayItems();
  assert.equal(ask.label, "Ask Kiro Crew");
  assert.equal(ask.accelerator, SUGGESTED_HOTKEY);
  assert.equal(ask.registerAccelerator, false, "the tray never registers the chord a second time");
  ask.click();
  const win = h.panel();
  const wc = win.webContents;
  const focused = () => win.calls.filter(([name]) => name === "focus").length;
  assert.equal(focused(), 1, "Ask makes the panel key, so the request can be typed");
  await wc.loaded;
  wc.emit("did-finish-load");
  assert.deepEqual(sentChannels(wc), ["desktop-agent:shortcut"]);
  await report(h, wc, { live: true });
  const items = h.agent.trayItems();
  assert.deepEqual(items.map((item) => item.label), ["Ask Kiro Crew", "Stop"]);
  items[0].click();
  assert.deepEqual(sentChannels(wc), ["desktop-agent:shortcut"], "Ask during a run only shows the panel");
  assert.equal(focused(), 1, "and leaves the keys where they are");
  await items[1].click();
  assert.deepEqual(sentChannels(wc), ["desktop-agent:shortcut", "desktop-agent:shell-stop"]);
  // The shell sends the one stop request, so a hung or reloading panel cannot
  // swallow the Stop; the panel only hears it, and reports the run's end.
  assert.deepEqual(h.gateway.seen(), [`POST ${STOP_PATH}`]);
  assert.deepEqual(h.agent.trayItems().map((item) => item.label), LIVE, "the open panel says when the run ended");
  await report(h, wc, { live: false });
  assert.deepEqual(labels(h), SHOWN);
  await items[1].click();
  assert.deepEqual(h.gateway.seen(), [`POST ${STOP_PATH}`], "a Stop with nothing live sends nothing");
});

test("the panel's hide hides it, and quit closes it", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  const win = h.panel();
  assert.equal(win.visible, true);
  await h.send("desktop-agent:hide", win.webContents);
  assert.equal(win.visible, false);
  press();
  assert.equal(win.visible, true);
  h.agent.dispose();
  assert.equal(win.destroyed, true);
  press();
  assert.equal(h.made.length, 1, "nothing opens after quit");
});

test("turning the agent off hides an idle panel; a live one stays until its run ends", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  const win = h.panel();
  const dashboard = h.dashboard();
  assert.deepEqual(await h.invoke(SET, dashboard, { enabled: false }), { ok: true, error: "" });
  assert.equal(win.visible, false, "an idle panel goes with the agent");
  assert.deepEqual(await h.invoke(SET, dashboard, { enabled: true }), { ok: true, error: "" });
  press();
  assert.equal(win.visible, true);
  await report(h, win.webContents, { live: true });
  assert.deepEqual(await h.invoke(SET, dashboard, { enabled: false }), { ok: true, error: "" });
  assert.equal(win.visible, true, "a live run keeps its Stop on screen");
  await report(h, win.webContents, { live: false });
  assert.equal(win.visible, false, "and the panel goes when the run ends");
});

test("losing the gateway hides an idle panel", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  const win = h.panel();
  assert.equal(win.visible, true);
  h.state.ownership = "none";
  await h.agent.refresh();
  assert.equal(win.visible, false);
});

// --- the panel never listens while its window is hidden ------------------------

const HIDDEN = "desktop-agent:panel-hidden";
const hiddenNotices = (wc) => sentChannels(wc).filter((channel) => channel === HIDDEN).length;

/** A shown, loaded panel whose document reports it is listening. */
async function listeningPanel() {
  const { h, press } = await turnedOn();
  press();
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  await report(h, win.webContents, { live: false, listening: true });
  assert.equal(hiddenNotices(win.webContents), 0, "a shown panel that listens is told nothing");
  return { h, win };
}

test("every way the panel window hides tells its document once, so its listening ends", BOUNDED, async () => {
  const hides = {
    // Settings' Clear shortcut turns the agent off.
    "turning the agent off": (h) => h.invoke(SET, h.dashboard(), { enabled: false }),
    "losing the gateway": (h) => {
      h.state.ownership = "none";
      return h.agent.refresh();
    },
    "a run that ends with the agent off": async (h, win) => {
      await report(h, win.webContents, { live: true, listening: true });
      await h.invoke(SET, h.dashboard(), { enabled: false });
      assert.equal(hiddenNotices(win.webContents), 0, "a live run keeps the panel");
      await report(h, win.webContents, { live: false, listening: true });
    },
    "the panel's own hide": (h, win) => h.send("desktop-agent:hide", win.webContents),
    "macOS": (_h, win) => win.emit("hide"),
  };
  for (const [name, hide] of Object.entries(hides)) {
    const { h, win } = await listeningPanel();
    await hide(h, win);
    assert.equal(hiddenNotices(win.webContents), 1, name);
    // A hidden window hides no further.
    await h.agent.refresh();
    assert.equal(hiddenNotices(win.webContents), 1, `${name}, then a refresh`);
  }
});

test("a screen lock tells the panel's document as a hide does, and nothing once the agent is disposed", BOUNDED, async () => {
  const { h, win } = await listeningPanel();
  h.powerMonitor.emit("lock-screen");
  assert.equal(hiddenNotices(win.webContents), 1, "the lock ends the listening behind it");
  assert.equal(win.visible, true, "the lock hides nothing itself");
  h.agent.dispose();
  assert.equal(h.powerMonitor.listenerCount("lock-screen"), 0, "dispose stops the watch");
});

test("a document that reports listening behind a hidden window is told so; the notice is never kept for later", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  // A press still waiting for the document to load when its window hid.
  press();
  const win = h.panel();
  const wc = win.webContents;
  await h.invoke(SET, h.dashboard(), { enabled: false });
  assert.equal(win.visible, false);
  assert.equal(hiddenNotices(wc), 1, "told as the window hid, before the document loaded");
  await wc.loaded;
  wc.emit("did-finish-load");
  assert.deepEqual(sentChannels(wc), [HIDDEN], "the hide dropped the press, and the load tells no hide again");
  await report(h, wc, { live: false, listening: true });
  assert.equal(hiddenNotices(wc), 2, "listening behind the hidden window, it is told again");
  await report(h, wc, { live: false, listening: false });
  assert.equal(hiddenNotices(wc), 2, "a document that does not listen is told nothing");
});

test("a screen lock drops a press still waiting for the document, and a press behind it starts nothing", BOUNDED, async () => {
  const { h, press } = await turnedOn();
  press();
  const win = h.panel();
  const wc = win.webContents;
  h.powerMonitor.emit("lock-screen");
  await wc.loaded;
  wc.emit("did-finish-load");
  const presses = () => sentChannels(wc).filter((channel) => channel === "desktop-agent:shortcut").length;
  assert.deepEqual(sentChannels(wc), [HIDDEN], "the press waiting for the load is dropped");
  press();
  h.agent.trayItems()[0].click();
  assert.equal(presses(), 0, "a press or the tray's Ask behind the lock sends nothing");
  h.powerMonitor.emit("unlock-screen");
  press();
  assert.equal(presses(), 1, "after the unlock a press is a press again");
});

test("a document that reports listening behind a locked screen is told so, until the screen unlocks", BOUNDED, async () => {
  const { h, win } = await listeningPanel();
  h.powerMonitor.emit("lock-screen");
  assert.equal(hiddenNotices(win.webContents), 1);
  await report(h, win.webContents, { live: false, listening: true });
  assert.equal(hiddenNotices(win.webContents), 2, "listening behind the lock, it is told again");
  h.powerMonitor.emit("unlock-screen");
  await report(h, win.webContents, { live: false, listening: true });
  assert.equal(hiddenNotices(win.webContents), 2, "a shown panel listening after the unlock is told nothing");
  h.agent.dispose();
  assert.equal(h.powerMonitor.listenerCount("unlock-screen"), 0, "dispose stops the watch");
});

test("a press behind a locked screen during a run still stops it", BOUNDED, async () => {
  const { h, win } = await listeningPanel();
  await report(h, win.webContents, { live: true, listening: false });
  h.powerMonitor.emit("lock-screen");
  h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  assert.equal(sentChannels(win.webContents).includes("desktop-agent:shell-stop"), true);
});

test("a replaced window's hide tells the new panel nothing", BOUNDED, async () => {
  const { h, win: old } = await listeningPanel();
  old.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  const fresh = h.panel();
  assert.notEqual(fresh, old);
  old.emit("hide");
  assert.equal(hiddenNotices(fresh.webContents), 0);
  assert.equal(hiddenNotices(old.webContents), 0);
});
