"use strict";

// How the person takes the desktop agent's panel off the screen from the menu
// bar, and that it stays off: the tray's item hides a panel on screen with
// nothing live and asks otherwise, the menu is built again as the panel shows
// and hides, and nothing but a summons shows a hidden panel again.

const { test } = require("node:test");
const assert = require("node:assert/strict");

const { SUGGESTED_HOTKEY } = require("../runtime/desktop-agent/hotkey");
const { PANEL_PATH, DISPLAY_EVENTS } = require("../runtime/desktop-agent/panel-window");
const { BACKEND_URL, BOUNDED, harness } = require("./desktop-agent-test-helpers");

const SET = "desktop-agent:set-config";
const HIDE_ITEM = "Hide Ask Kiro Crew";
const labels = (h) => h.agent.trayItems().map((item) => item.label);
const channels = (wc) => wc.sent.map(([channel]) => channel);
const report = async (h, wc, state) => assert.equal(await h.invoke("desktop-agent:state", wc, { listening: false, tray: "rest", ...state }), true);

/** The agent turned on, its panel shown by a press, loaded and reporting. */
async function onScreen() {
  const h = harness();
  assert.deepEqual(await h.invoke(SET, h.dashboard(), { enabled: true, hotkey: SUGGESTED_HOTKEY }), { ok: true, error: "" });
  const press = () => h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  press();
  const win = h.panel();
  const wc = win.webContents;
  await wc.loaded;
  wc.emit("did-finish-load");
  await report(h, wc, { live: false });
  assert.equal(win.visible, true);
  return { h, press, win, wc };
}

test("the tray's item hides the panel on screen, ends its listening, and asks again once it is hidden", BOUNDED, async () => {
  const { h, win, wc } = await onScreen();
  await report(h, wc, { live: false, listening: true });
  assert.deepEqual(labels(h), [HIDE_ITEM]);
  await h.agent.trayItems()[0].click();
  assert.equal(win.visible, false);
  assert.equal(channels(wc).filter((channel) => channel === "desktop-agent:panel-hidden").length, 1, "the document ends its listening");
  assert.deepEqual(labels(h), ["Ask Kiro Crew"]);
  const presses = channels(wc).filter((channel) => channel === "desktop-agent:shortcut").length;
  h.agent.trayItems()[0].click();
  assert.equal(win.visible, true, "Ask shows it again");
  assert.equal(channels(wc).filter((channel) => channel === "desktop-agent:shortcut").length, presses + 1);
});

test("the menu is built again as the panel shows and hides, whatever did it, and not at a display change", BOUNDED, async () => {
  const { h, press, win, wc } = await onScreen();
  const built = (act) => {
    const before = h.trayRebuilds();
    act();
    return h.trayRebuilds() - before;
  };
  assert.equal(built(() => h.screen.emit("display-metrics-changed")), 0, "still on screen: an open menu stays as it is");
  await h.send("desktop-agent:hide", wc);
  assert.equal(win.visible, false);
  assert.deepEqual(labels(h), ["Ask Kiro Crew"]);
  assert.equal(built(press), 1);
  assert.equal(built(() => win.hide()), 1);
  assert.equal(built(press), 1);
  assert.equal(built(() => wc.emit("render-process-gone", {}, { reason: "crashed" })), 1, "a lost window is off the screen too");
  assert.deepEqual(labels(h), ["Ask Kiro Crew"]);
  press();
  assert.equal(built(() => h.agent.dispose()), 0, "nothing is built at quit");
});

test("a live run keeps its panel: the item asks, and a Hide from a menu opened before it hides nothing", BOUNDED, async () => {
  const { h, win, wc } = await onScreen();
  const [stale] = h.agent.trayItems();
  assert.equal(stale.label, HIDE_ITEM);
  await report(h, wc, { live: true });
  assert.deepEqual(labels(h), ["Ask Kiro Crew", "Stop"]);
  await stale.click();
  assert.equal(win.visible, true);
  await report(h, wc, { live: false });
  assert.deepEqual(labels(h), [HIDE_ITEM]);
});

for (const [what, keep, hides] of [
  ["the shortcut", (h) => { h.menuBar.tray = null; }, true],
  ["the menu bar item", (h) => h.invoke(SET, h.dashboard(), { enabled: true, hotkey: "" }), true],
  ["neither", async (h) => { h.menuBar.tray = null; await h.invoke(SET, h.dashboard(), { enabled: true, hotkey: "" }); }, false],
]) {
  test(`the panel's own button hides a live run while ${what} can stop it: ${hides}`, BOUNDED, async () => {
    const { h, win, wc } = await onScreen();
    await report(h, wc, { live: true });
    await keep(h);
    assert.equal(win.visible, true);
    await h.send("desktop-agent:hide", wc);
    assert.equal(win.visible, !hides);
    await report(h, wc, { live: false });
    await h.send("desktop-agent:hide", wc);
    assert.equal(win.visible, false, "with nothing live it always hides");
  });
}

test("a run hidden by its panel's button comes back up, without the keys, once nothing else can stop it", BOUNDED, async () => {
  const { h, win, wc } = await onScreen();
  await report(h, wc, { live: true });
  await h.send("desktop-agent:hide", wc);
  await h.invoke(SET, h.dashboard(), { enabled: true, hotkey: "" });
  assert.equal(win.visible, false, "the menu bar still has its Stop");
  const focused = win.calls.filter(([call]) => call === "focus").length;
  h.menuBar.tray = null;
  await h.agent.refresh();
  assert.equal(win.visible, true);
  assert.equal(win.calls.filter(([call]) => call === "focus").length, focused, "the app in front keeps the keys");
});

for (const [what, change, error, back] of [
  ["a shortcut the preview's end refuses, with the old one let go", async (h, set) => { h.state.preview = async () => false; return set("Alt+K"); }, "unavailable", true],
  ["a shortcut another program holds, with the old one gone too", async (h, set) => {
    h.globalShortcut.taken.add("Alt+K").add(SUGGESTED_HOTKEY);
    return set("Alt+K");
  }, "unavailable", true],
  ["a shortcut another program holds, with the old one put back", async (h, set) => { h.globalShortcut.taken.add("Alt+K"); return set("Alt+K"); }, "unavailable", false],
  ["a malformed request", (h, set) => set(7), "invalid", false],
  ["no shortcut", (h, set) => set(""), "", true],
  ["another shortcut", (h, set) => set("Alt+K"), "", false],
]) {
  test(`with no menu bar icon, a hidden run comes back up after ${what}: ${back}`, BOUNDED, async () => {
    const { h, win, wc } = await onScreen();
    await report(h, wc, { live: true });
    h.menuBar.tray = null;
    await h.send("desktop-agent:hide", wc);
    assert.equal(win.visible, false);
    const answer = await change(h, (hotkey) => h.invoke(SET, h.dashboard(), { enabled: true, hotkey }));
    assert.deepEqual(answer, { ok: error === "", error });
    assert.equal(win.visible, back);
    assert.equal((await h.invoke("desktop-agent:get-config", wc)).stopsOutside, !back);
  });
}

test("a read that finds nothing new still brings up a hidden run nothing else can stop", BOUNDED, async () => {
  const { h, win, wc } = await onScreen();
  await report(h, wc, { live: true });
  await h.invoke(SET, h.dashboard(), { enabled: true, hotkey: "" });
  await h.send("desktop-agent:hide", wc);
  assert.equal(win.visible, false, "the menu bar has its Stop");
  h.menuBar.tray = null;
  await h.invoke("desktop-agent:get-config", h.dashboard());
  assert.equal(win.visible, true);
});

test("a run hidden while the screen was locked comes back up at the unlock, once nothing else can stop it", BOUNDED, async () => {
  const { h, win, wc } = await onScreen();
  h.menuBar.tray = null;
  await report(h, wc, { live: true });
  await h.send("desktop-agent:hide", wc);
  h.powerMonitor.emit("lock-screen");
  await h.invoke(SET, h.dashboard(), { enabled: true, hotkey: "" });
  assert.equal(win.visible, false, "not behind the lock");
  h.powerMonitor.emit("unlock-screen");
  assert.equal(win.visible, true);
});

test("a Hide behind a live report still at the gate keeps the panel: the run that starts has its Stop", BOUNDED, async () => {
  const { h, win, wc } = await onScreen();
  // A new document pays the gate again, so its first report waits there.
  wc.emit("did-start-navigation", {}, `${BACKEND_URL}${PANEL_PATH}`, false, true);
  wc.emit("did-navigate", {}, `${BACKEND_URL}${PANEL_PATH}`, 200);
  wc.emit("did-finish-load");
  let admit;
  h.state.probe = () => new Promise((resolve) => { admit = resolve; });
  const took = h.invoke("desktop-agent:state", wc, { live: true, listening: false, tray: "rest" });
  while (!admit) await new Promise((resolve) => { setImmediate(resolve); });
  const [item] = h.agent.trayItems();
  assert.equal(item.label, HIDE_ITEM, "the shell has not heard of the run yet");
  const hidden = item.click();
  admit();
  assert.equal(await took, true);
  await hidden;
  assert.equal(win.visible, true);
  assert.deepEqual(labels(h), ["Ask Kiro Crew", "Stop"]);
});

test("a run that starts by itself brings a hidden panel up, without the keys: its Stop is seen", BOUNDED, async () => {
  const { h, win, wc } = await onScreen();
  await h.agent.trayItems()[0].click();
  assert.equal(win.visible, false);
  const focused = win.calls.filter(([call]) => call === "focus").length;
  assert.equal(await h.invoke("desktop-agent:state", wc, { live: true, listening: false, tray: "rest", show: true }), true);
  assert.equal(win.visible, true);
  assert.equal(win.calls.filter(([call]) => call === "focus").length, focused, "the app in front keeps the keys");
  h.agent.dispose();
});

test("a run that starts by itself is refused where the panel does not come on the screen, and leaves no Stop behind", BOUNDED, async () => {
  const cases = {
    "its window does not show": (_h, win) => { win.showInactive = () => {}; },
    "the screen is locked": (h) => { h.powerMonitor.emit("lock-screen"); },
    "the agent is off": (h) => h.invoke(SET, h.dashboard(), { enabled: false }),
  };
  for (const [name, set] of Object.entries(cases)) {
    const { h, win, wc } = await onScreen();
    await h.agent.trayItems()[0].click();
    await set(h, win);
    const took = await h.invoke("desktop-agent:state", wc, { live: true, listening: false, tray: "rest", show: true });
    assert.equal(took, false, name);
    assert.equal(win.visible, false, name);
    assert.equal(labels(h).includes("Stop"), false, name);
    h.agent.dispose();
  }
});

test("a panel the person hid stays hidden until a summons", BOUNDED, async () => {
  const again = {
    "a wake and an unlock": (h) => {
      for (const event of ["suspend", "lock-screen", "resume", "unlock-screen"]) h.powerMonitor.emit(event);
    },
    "a display added, removed or changed": (h) => {
      for (const event of DISPLAY_EVENTS) h.screen.emit(event);
    },
    "its document reloading, and reporting and sizing itself again": async (h, wc) => {
      wc.emit("did-start-navigation", {}, `${BACKEND_URL}${PANEL_PATH}`, false, true);
      wc.emit("did-navigate", {}, `${BACKEND_URL}${PANEL_PATH}`, 200);
      wc.emit("did-finish-load");
      await report(h, wc, { live: false });
      assert.equal(await h.invoke("desktop-agent:panel-size", wc, { width: 70, height: 36 }), true);
    },
    "a sign-in again": async (_h, wc) => { wc.emit("did-navigate", {}, `${BACKEND_URL}${PANEL_PATH}`, 403); },
    "the gateway restarting": async (h) => {
      h.state.ownership = "none";
      await h.agent.refresh();
      h.state.ownership = "spawned";
      await h.agent.refresh();
    },
    "the preview off and on": async (h) => {
      h.state.preview = async () => false;
      await h.agent.refresh();
      h.state.preview = async () => true;
      await h.agent.refresh();
    },
    "the agent off and on": async (h) => {
      await h.invoke(SET, h.dashboard(), { enabled: false });
      await h.invoke(SET, h.dashboard(), { enabled: true });
    },
    "the Ask app quitting": (h) => { h.agent.askAppQuit(); },
    "a run that starts and ends in its chat": async (h, wc) => {
      await report(h, wc, { live: true });
      await report(h, wc, { live: false, tray: "done" });
    },
  };
  for (const [name, act] of Object.entries(again)) {
    const { h, press, win, wc } = await onScreen();
    await h.agent.trayItems()[0].click();
    assert.equal(win.visible, false, name);
    await act(h, wc);
    assert.equal(h.made.length, 1, `${name}: no second window`);
    assert.equal(win.visible, false, name);
    assert.deepEqual(labels(h), ["Ask Kiro Crew"], name);
    press();
    assert.equal(win.visible, true, `${name}: the shortcut shows it`);
    h.agent.dispose();
  }
});

test("hidden while an ask still reads the app in front, the panel does not come back with the answer", BOUNDED, async () => {
  const { h, win } = await onScreen();
  assert.equal(h.agent.ask({ front: "ASN:0x0-0x1a2b3c:" }), true);
  await h.agent.trayItems()[0].click();
  await h.agent.whenAskSettled();
  assert.equal(win.visible, false);
});

test("the panel hears which ways back work now: the shortcut the app holds, not the stored one, and whether the icon is shown", BOUNDED, async () => {
  const { h, wc } = await onScreen();
  const ways = async () => {
    const { hotkey, registered, menuBarIcon } = await h.invoke("desktop-agent:get-config", wc);
    return { hotkey, registered, menuBarIcon };
  };
  assert.deepEqual(await ways(), { hotkey: SUGGESTED_HOTKEY, registered: SUGGESTED_HOTKEY, menuBarIcon: true });
  // The person turns the menu bar icon off.
  h.menuBar.tray = null;
  assert.deepEqual(await ways(), { hotkey: SUGGESTED_HOTKEY, registered: SUGGESTED_HOTKEY, menuBarIcon: false });
  h.agent.dispose();

  // Another program holds the stored shortcut as the app starts.
  const other = harness({ storeValues: { "desktopAgent.enabled": true, "desktopAgent.hotkey": SUGGESTED_HOTKEY }, taken: [SUGGESTED_HOTKEY] });
  await other.agent.refresh();
  const { hotkey, registered } = await other.invoke("desktop-agent:get-config", other.dashboard());
  assert.deepEqual({ hotkey, registered }, { hotkey: SUGGESTED_HOTKEY, registered: "" });
});

test("a page's read of the settings leaves the tray's menu as it is while nothing changed", BOUNDED, async () => {
  const { h, wc } = await onScreen();
  const before = h.trayRebuilds();
  await h.invoke("desktop-agent:get-config", wc);
  h.screen.emit("display-metrics-changed");
  await h.invoke("desktop-agent:get-config", h.dashboard());
  assert.equal(h.trayRebuilds(), before);
  h.state.preview = async () => false;
  await h.invoke("desktop-agent:get-config", wc);
  assert.ok(h.trayRebuilds() > before, "a change the read finds is shown");
  h.agent.dispose();
});

/** The panel on screen without the keys, on a clock of the test's. */
async function withoutKeys(t) {
  const clock = { now: 1_000 };
  t.mock.method(performance, "now", () => clock.now);
  t.mock.method(Date, "now", () => 7_000);
  const { h, press, win, wc } = await onScreen();
  win.keys(false);
  clock.now += 10_000;
  /** Whether a mouse event reaches the page. */
  const passes = (type = "mouseDown", at = {}) => {
    let kept = true;
    wc.emit("before-mouse-event", { preventDefault: () => { kept = false; } }, { type, button: "left", x: 52, y: 18, ...at });
    return kept;
  };
  /** Where the page was told the activating click was, each with the time it was at. */
  const told = () => wc.sent.filter(([channel]) => channel === "desktop-agent:first-click").map(([, { when, ...at }]) => {
    assert.equal(when, 7_000);
    return at;
  });
  return { h, press, win, wc, clock, passes, told };
}

test("the page gets no activating press, and every press after it, however soon", BOUNDED, async (t) => {
  const orders = {
    "the keys first": ({ win, passes }) => { win.keys(true); return passes(); },
    "the press first": ({ win, passes }) => { const reached = passes(); win.keys(true); return reached; },
    "keys nobody told of": ({ passes }) => passes(),
    "keys told of late": ({ win, clock, passes }) => { const reached = passes(); clock.now += 5_000; win.keys(true); return reached; },
    "only the contents telling": ({ win, wc, passes }) => { win.keys(true, [wc]); return passes(); },
    "only the window telling": ({ win, passes }) => { win.keys(true, [win]); return passes(); },
  };
  for (const [order, activate] of Object.entries(orders)) {
    const p = await withoutKeys(t);
    for (const round of [1, 2]) {
      assert.equal(activate(p), false, `${order}, ${round}: the activating press`);
      p.clock.now += 50;
      assert.equal(p.passes(), true, `${order}, ${round}: a quick second click, as on Stop`);
      p.clock.now += 50;
      assert.equal(p.passes(), true, `${order}, ${round}: and a third`);
      p.win.keys(false);
      p.clock.now += 50;
    }
    assert.equal(p.passes("mouseMove"), true, "a hover goes on");
    p.h.agent.dispose();
    t.mock.restoreAll();
  }
});

test("the keys that went are heard from the contents or the window alone, so the next activating press is stopped", BOUNDED, async (t) => {
  for (const which of ["contents", "window"]) {
    const p = await withoutKeys(t);
    const from = which === "contents" ? p.wc : p.win;
    p.win.keys(true);
    p.clock.now += 5_000;
    assert.equal(p.passes(), true, which);
    // Another window of the app takes the keys, and one of the two says nothing.
    p.win.keys(false, [from]);
    p.clock.now += 5_000;
    assert.equal(p.passes(), false, `${which}: back by a click on Send, with no word of the keys`);
    p.clock.now += 5_000;
    assert.equal(p.passes(), true, `${which}: never two in a row`);
    p.h.agent.dispose();
    t.mock.restoreAll();
  }
});

test("with no word of the keys at all the panel still answers: one press is stopped, never a second", BOUNDED, async (t) => {
  const p = await withoutKeys(t);
  const got = [];
  for (let n = 0; n < 5; n += 1) {
    got.push(p.passes());
    p.clock.now += 300;
  }
  assert.deepEqual(got, [false, true, true, true, true]);
  p.h.agent.dispose();
});

test("the page gets every press after the app gave the panel the keys", BOUNDED, async (t) => {
  const p = await withoutKeys(t);
  p.press();
  p.clock.now += 50;
  assert.equal(p.passes(), true, "right after the shortcut");
  p.win.keys(false);
  p.clock.now += 1_000;
  p.h.agent.ask({ front: "ASN:0x0-0x1a2b3c:" });
  await p.h.agent.whenAskSettled();
  p.clock.now += 50;
  assert.equal(p.passes(), true, "right after the Ask link");
  // A shortcut on a panel that has the keys excuses no later click.
  p.press();
  p.win.keys(false);
  p.win.keys(true);
  assert.equal(p.passes(), false, "this click brought them");
  p.win.keys(false);
  p.win.keys(true);
  p.clock.now += 200;
  assert.equal(p.passes(), true, "keys that came with no click owe none for long");
  assert.deepEqual(p.told(), [{ down: true, x: 52, y: 18 }], "the one press a click brought the keys with");
  p.h.agent.dispose();
});

test("the page is told where the activating press went down, and its release, in its own pixels, and of no other", BOUNDED, async (t) => {
  const p = await withoutKeys(t);
  p.wc.zoom = 2;
  p.win.keys(true);
  p.passes();
  assert.deepEqual(p.told(), [{ down: true, x: 26, y: 9 }], "at once, as input on the panel");
  assert.equal(p.passes("mouseUp", { x: 90 }), true);
  assert.deepEqual(p.told().at(-1), { down: false, x: 45, y: 9 });
  // The next click is the page's own.
  p.passes();
  p.passes("mouseUp");
  assert.equal(p.told().length, 2);
  // Another button's press is input too, and no click.
  p.win.keys(false);
  p.clock.now += 1_000;
  p.win.keys(true);
  p.passes("mouseDown", { button: "right" });
  p.passes("mouseUp", { button: "right" });
  assert.deepEqual(p.told().slice(2), [{ down: true, x: 26, y: 9 }]);
  p.h.agent.dispose();
});

test("the activating press goes on to the page that asks for it, with its release, once", BOUNDED, async (t) => {
  const again = (p) => p.h.invoke("desktop-agent:press-again", p.wc);
  const p = await withoutKeys(t);
  p.win.keys(true);
  assert.equal(p.passes(), false);
  p.clock.now += 799;
  assert.equal(await again(p), true);
  assert.deepEqual(p.wc.input, ["mouseDown 52,18"]);
  assert.equal(p.passes("mouseUp", { x: 53 }), true, "the release is the page's own");
  assert.equal(p.told().length, 1, "so the page is not told of it");
  assert.equal(await again(p), false);
  assert.equal(p.wc.input.length, 1, "once");
  p.win.keys(false);
  // A tap: its release is there before the page asks.
  p.clock.now += 5_000;
  p.win.keys(true);
  p.passes();
  p.passes("mouseUp", { x: 53 });
  await again(p);
  assert.deepEqual(p.wc.input.slice(1), ["mouseDown 52,18", "mouseUp 53,18"]);
  p.win.keys(false);
  p.clock.now += 5_000;
  p.win.keys(true);
  p.passes("mouseDown", { clickCount: 2 });
  p.passes("mouseUp", { clickCount: 2 });
  await again(p);
  assert.deepEqual(p.wc.input.slice(3), ["mouseDown 52,18 click 2", "mouseUp 52,18 click 2"], "the rest of a double-click stays that: a card takes it for none of its own");
  p.h.agent.dispose();
});

test("the activating press does not wait behind a call of the panel's that asks the gateway", BOUNDED, async (t) => {
  const p = await withoutKeys(t);
  p.win.keys(true);
  p.passes();
  p.h.gateway.hold();
  const opens = p.h.invoke("desktop-agent:open-in-app", p.wc, { route: "/chat", id: "ap-1" });
  const asked = await p.h.gateway.next();
  assert.equal(await p.h.invoke("desktop-agent:press-again", p.wc), true);
  assert.deepEqual(p.wc.input, ["mouseDown 52,18"]);
  asked.respond({ body: { open: false } });
  assert.equal(await opens, false);
  p.h.agent.dispose();
});

test("no press goes on late, without the keys, for another page, or that activated nothing", BOUNDED, async (t) => {
  const cases = {
    "after most of a second": ({ clock }) => { clock.now += 800; },
    "the person clicked again": (p) => { p.clock.now += 50; assert.equal(p.passes(), true, "this one is the page's own"); },
    "the person pressed a key here": ({ wc }) => wc.emit("before-input-event", {}, { type: "keyDown" }),
    "the keys went again": ({ win }) => win.keys(false),
    "the panel hid": ({ win }) => win.hide(),
    "another page asks": () => "another",
  };
  for (const [name, act] of Object.entries(cases)) {
    const p = await withoutKeys(t);
    p.win.keys(true);
    p.passes();
    const from = act(p) === "another" ? p.h.dashboard() : p.wc;
    assert.equal(await p.h.invoke("desktop-agent:press-again", from), false, name);
    assert.deepEqual(p.wc.input, [], name);
    p.h.agent.dispose();
    t.mock.restoreAll();
  }
  const p = await withoutKeys(t);
  p.win.keys(true);
  p.passes("mouseDown", { button: "right" });
  await p.h.invoke("desktop-agent:press-again", p.wc);
  p.clock.now += 1_000;
  p.passes();
  await p.h.invoke("desktop-agent:press-again", p.wc);
  assert.deepEqual(p.wc.input, [], "the page had that one");
  p.h.agent.dispose();
});

test("the panel's page hears where the pointer is, in its own pixels, while the panel shows", BOUNDED, async () => {
  const { h, win, wc } = await onScreen();
  const at = (from = wc) => h.invoke("desktop-agent:pointer-at", from);
  const { x, y } = win.getBounds();
  h.screen.pointer = { x: x + 30, y: y + 12 };
  assert.deepEqual(await at(), { x: 30, y: 12 });
  wc.zoom = 1.5;
  assert.deepEqual(await at(), { x: 20, y: 8 });
  h.screen.pointer = { x: x - 15, y: y - 3 };
  assert.deepEqual(await at(), { x: -10, y: -2 }, "outside the window too");
  assert.equal(await at(h.dashboard()), null, "no other page hears it");
  win.hide();
  assert.equal(await at(), null);
  h.agent.dispose();
});

test("an edited config file that turns the agent off is found by a read, with no shortcut held", BOUNDED, async () => {
  const { h, win, wc } = await onScreen();
  await h.invoke(SET, h.dashboard(), { hotkey: "" });
  h.agent.ask({});
  assert.equal(win.visible, true);
  h.store.data["desktopAgent.enabled"] = false;
  await h.invoke("desktop-agent:get-config", wc);
  assert.equal(win.visible, false);
  assert.deepEqual(labels(h), []);
  h.agent.dispose();
});
