"use strict";

// The app a click on the desktop agent's panel took the front from has it back
// once the panel hides, and only then.

const { test } = require("node:test");
const assert = require("node:assert/strict");

const { SUGGESTED_HOTKEY } = require("../runtime/desktop-agent/hotkey");
const { createFrontReturn, readFrontNow, readFront, stillRuns } = require("../runtime/desktop-agent/front-return");
const { BOUNDED, harness } = require("./desktop-agent-test-helpers");

const NOTES = "/System/Applications/Notes.app";
const FINDER = "/System/Library/CoreServices/Finder.app";
const settled = () => new Promise((resolve) => setImmediate(resolve));

/** The panel shown by the shortcut over Notes, with the keys, on a clock of the test's. */
async function overNotes(t, { inMain = false, over = NOTES, ...options } = {}) {
  const clock = { now: 1_000 };
  t.mock.timers.reset();
  t.mock.timers.enable({ apis: ["setTimeout"] });
  t.mock.method(performance, "now", () => clock.now);
  const h = harness(options);
  h.state.behind = over;
  h.state.inFront = inMain;
  await h.invoke("desktop-agent:set-config", h.dashboard(), { enabled: true, hotkey: SUGGESTED_HOTKEY });
  h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  clock.now += 5_000;
  const press = () => win.webContents.emit("before-mouse-event", { preventDefault() {} }, { type: "mouseDown", button: "left", x: 5, y: 5 });
  const hide = async () => {
    await h.send("desktop-agent:hide", win.webContents);
    assert.equal(win.visible, false);
    await settled();
    return h.opened;
  };
  return { h, win, clock, press, hide };
}

test("a click on the panel gives the front back as the panel hides, once and however late", BOUNDED, async (t) => {
  const p = await overNotes(t);
  p.press();
  await settled();
  assert.deepEqual(p.h.opened, [], "not while the panel shows: the keys followed the click");
  p.clock.now += 60_000;
  assert.deepEqual(await p.hide(), [NOTES]);
  p.h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  assert.deepEqual(await p.hide(), [NOTES], "once");
  p.h.agent.dispose();
});

test("nothing is brought forward when no click on the panel took the front, or the person moved on", BOUNDED, async (t) => {
  const cases = {
    "no click": () => {},
    "another app since": ({ h, press }) => { press(); h.appSays("did-resign-active"); },
    "another window of this app since": ({ h, press, win }) => { press(); win.keys(false); },
    "another window since, by the window's word alone": ({ h, press, win }) => { press(); win.keys(false, [win]); win.focused = true; },
    "that app quit since": ({ h, press }) => { h.state.behindRuns = false; press(); },
    "the panel without the keys": ({ h, press, win }) => { press(); win.focused = false; },
    "Finder, which would open a window": ({ press }) => press(),
    "no app named": ({ press }) => press(),
  };
  const over = { "Finder, which would open a window": FINDER, "no app named": "" };
  for (const [name, act] of Object.entries(cases)) {
    const p = await overNotes(t, { over: over[name] });
    act(p);
    assert.deepEqual(await p.hide(), [], name);
    p.h.agent.dispose();
    t.mock.restoreAll();
  }
});

test("the main window stays behind as the panel hides", BOUNDED, async (t) => {
  const p = await overNotes(t);
  p.press();
  const focusable = [];
  const hide = p.win.hide.bind(p.win);
  p.win.hide = () => { focusable.push(p.h.main.focusable); hide(); };
  assert.deepEqual(await p.hide(), [NOTES]);
  assert.deepEqual(focusable, [false], "macOS finds no window to raise as the panel hides");
  t.mock.timers.tick(299);
  assert.equal(p.h.main.focusable, false);
  t.mock.timers.tick(1);
  assert.equal(p.h.main.focusable, true, "and the person can type in it again");
  p.h.agent.dispose();
});

test("the keys that went from the panel to the main window are not taken for another app's", BOUNDED, async (t) => {
  const p = await overNotes(t);
  p.press();
  p.h.state.inFront = true;
  p.win.keys(false);
  await settled();
  p.win.keys(true);
  p.press();
  assert.deepEqual(await p.hide(), []);
  p.h.agent.dispose();
});

test("a hide on the way to the dashboard leaves the front and the keys to it", BOUNDED, async (t) => {
  for (const [payload, expected] of [[true, []], ["yes", [NOTES]]]) {
    const p = await overNotes(t);
    p.press();
    await p.h.send("desktop-agent:hide", p.win.webContents, payload);
    await settled();
    assert.equal(p.win.visible, false);
    assert.deepEqual(p.h.opened, expected);
    assert.equal(p.h.main.focusable, payload === true);
    p.h.agent.dispose();
    t.mock.restoreAll();
  }
});

test("no app comes over a window of this app the person chose while macOS was asked, however late it answers", BOUNDED, async (t) => {
  const p = await overNotes(t);
  let answer;
  p.h.state.behindRuns = new Promise((resolve) => { answer = resolve; });
  p.press();
  await p.hide();
  t.mock.timers.tick(300);
  p.h.main.focus();
  p.h.main.focused = false;
  answer(true);
  await settled();
  assert.deepEqual(p.h.opened, []);
  p.h.agent.dispose();
});

const move = (p) => p.win.webContents.emit("before-mouse-event", { preventDefault() {} }, { type: "mouseMove", x: 5, y: 5 });

/** The panel rests: the person clicked into Notes, or into the main window. */
async function resting(t, { inFront = false } = {}) {
  const p = await overNotes(t);
  p.h.state.inFront = inFront;
  p.win.keys(false);
  await settled();
  // From here on the click has made this app the front one.
  p.h.state.inFront = true;
  return p;
}

test("a click on the resting panel gives the front back once the person had gone on in their app", BOUNDED, async (t) => {
  for (const [inFront, expected] of [[false, [NOTES]], [true, []]]) {
    const p = await resting(t, { inFront });
    p.clock.now += 2_000;
    p.win.keys(true, [p.win.webContents]);
    p.press();
    assert.deepEqual(await p.hide(), expected);
    assert.equal(p.h.main.focusable, inFront);
    p.h.agent.dispose();
    t.mock.restoreAll();
  }
});

test("a click on the resting panel gives nothing back once the person is in a window of this app", BOUNDED, async (t) => {
  const ways = {
    "it said so": (p) => { p.h.main.focus(); p.h.main.focused = false; },
    "the pointer found it there": (p) => { p.h.main.focused = true; move(p); p.h.main.focused = false; },
    "macOS said so as the pointer came": async (p) => { p.clock.now += 600; move(p); await settled(); },
  };
  for (const [name, act] of Object.entries(ways)) {
    const p = await resting(t);
    await act(p);
    p.win.keys(true);
    p.press();
    assert.deepEqual(await p.hide(), [], name);
    p.h.agent.dispose();
    t.mock.restoreAll();
  }
});

test("the person who went from the main window to their app is found there as the pointer comes", BOUNDED, async (t) => {
  const p = await resting(t, { inFront: true });
  p.h.state.inFront = false;
  p.clock.now += 600;
  move(p);
  await settled();
  p.win.keys(true);
  p.press();
  assert.deepEqual(await p.hide(), [NOTES]);
  p.h.agent.dispose();
});

test("a click while macOS is asked gives the front to the app the person had changed to, never to the one before it", BOUNDED, async (t) => {
  const MAIL = "/System/Applications/Mail.app";
  const cases = {
    "asked before the click": { askedAfter: false, expected: [MAIL] },
    "asked as the click had made this app the front one": { askedAfter: true, expected: [MAIL] },
    "with this app in front all the time": { inFront: true, askedAfter: true, expected: [] },
  };
  for (const [name, { inFront, askedAfter, expected }] of Object.entries(cases)) {
    for (const hidesFirst of [false, true]) {
      const p = await resting(t, { inFront });
      let answer;
      p.h.state.answered = new Promise((resolve) => { answer = resolve; });
      p.h.state.behind = MAIL;
      p.h.state.inFront = askedAfter;
      p.clock.now += 600;
      move(p);
      p.win.keys(true);
      p.press();
      if (!hidesFirst) { answer(); await settled(); }
      assert.deepEqual(await p.hide(), hidesFirst ? [] : expected, name);
      if (hidesFirst) assert.equal(p.h.main.focusable, false, "the main window is held back meanwhile");
      answer();
      await settled();
      assert.deepEqual(p.h.opened, expected, name);
      p.h.agent.dispose();
      t.mock.restoreAll();
    }
  }
});

test("a pointer that goes on moving over the resting panel has the front read twice a second", BOUNDED, async (t) => {
  const p = await resting(t);
  const before = p.h.state.looks;
  for (let i = 0; i < 100; i += 1) { p.clock.now += 10; move(p); await settled(); }
  assert.equal(p.h.state.looks - before, 2);
  p.h.agent.dispose();
});

test("a click on the Dock tile while the panel is open ends the return its click had taken", BOUNDED, async (t) => {
  const p = await overNotes(t);
  p.press();
  p.h.appSays("activate");
  p.press();
  assert.deepEqual(await p.hide(), []);
  assert.equal(p.h.main.focusable, true, "and the main window may take the keys");
  p.h.agent.dispose();
});

test("a second hide keeps the main window from the keys for its own whole time", BOUNDED, async (t) => {
  const p = await overNotes(t);
  p.press();
  await p.hide();
  t.mock.timers.tick(200);
  p.h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  p.press();
  await p.hide();
  t.mock.timers.tick(299);
  assert.equal(p.h.main.focusable, false);
  t.mock.timers.tick(1);
  assert.equal(p.h.main.focusable, true);
  p.h.agent.dispose();
});

test("a later click keeps the app the first one took the front from, and brings none forward once it quit", BOUNDED, async (t) => {
  const p = await overNotes(t);
  p.press();
  await settled();
  p.h.state.behind = "/Applications/Other.app";
  p.press();
  assert.deepEqual(await p.hide(), [NOTES]);
  p.h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  await settled();
  p.press();
  p.h.state.behindRuns = false;
  p.press();
  assert.deepEqual(await p.hide(), [NOTES], "nothing more");
  p.h.agent.dispose();
});

test("the panel has its keys before macOS is asked who is in front", BOUNDED, async (t) => {
  const p = await overNotes(t);
  assert.equal(p.h.state.keysAtRead, true);
  p.h.agent.dispose();
});

test("a window this app gives the keys to as the panel hides has them, and no app comes over it", BOUNDED, async (t) => {
  const ways = {
    "the dashboard's shortcut": (h) => { h.main.focus(); assert.equal(h.main.focused, true); },
    "a click on the Dock tile, the dashboard on the screen": (h) => { h.appSays("activate"); assert.equal(h.main.focused, true); },
    "a click on the Dock tile, the dashboard hidden": (h) => { h.main.show(); assert.equal(h.main.focused, true); },
    "a new window": (h) => h.opens(),
  };
  for (const [name, act] of Object.entries(ways)) {
    const p = await overNotes(t);
    let answer;
    p.h.state.behindRuns = new Promise((resolve) => { answer = resolve; });
    p.press();
    await p.hide();
    p.win.focused = false;
    act(p.h);
    answer(true);
    await settled();
    assert.deepEqual(p.h.opened, [], name);
    p.h.agent.dispose();
    t.mock.restoreAll();
  }
});

test("a window asked to take no keys while the panel hides stays so", BOUNDED, async (t) => {
  for (const wishes of [[false], [false, true], [true, false]]) {
    const p = await overNotes(t);
    p.press();
    await p.hide();
    for (const on of wishes) p.h.main.setFocusable(on);
    assert.equal(p.h.main.focusable, false, "the block holds");
    t.mock.timers.tick(300);
    assert.equal(p.h.main.focusable, wishes.at(-1));
    p.h.main.setFocusable(true);
    assert.equal(p.h.main.focusable, true, "and later wishes reach it at once");
    p.h.agent.dispose();
    performance.now.mock.restore();
  }
});

test("a panel opened with this app in front, with a window or with none, brings no other app forward", BOUNDED, async (t) => {
  const p = await overNotes(t, { inMain: true });
  p.press();
  assert.deepEqual(await p.hide(), []);
  assert.equal(p.h.main.focusable, true);
  p.h.agent.dispose();
});

/** The main window as it is once the panel hid and the window server is done. */
async function mainAfterHide(t, { focusable, closes }) {
  const p = await overNotes(t);
  p.h.main.focusable = focusable;
  p.press();
  await p.hide();
  p.h.main.destroyed = closes;
  t.mock.timers.tick(300);
  p.h.agent.dispose();
  return p.h.main;
}

test("a window that closed meanwhile is not touched again", BOUNDED, async (t) => {
  assert.equal((await mainAfterHide(t, { focusable: true, closes: true })).focusable, false);
});

test("a window that takes no keys by itself is left so", BOUNDED, async (t) => {
  assert.equal((await mainAfterHide(t, { focusable: false, closes: false })).focusable, false);
});

test("a hide gives nothing back once the person is in another app or asked for the panel again, and a failure is only logged", BOUNDED, async (t) => {
  t.mock.method(performance, "now", () => 1_000);
  const on = new Map();
  const app = { on: (name, fn) => on.set(name, fn), removeListener: (name) => on.delete(name) };
  const opened = [];
  const lines = [];
  let answer;
  const front = createFrontReturn({ app, platform: "darwin", BaseWindow: { getAllWindows: () => [] }, isPanel: () => false, frontNow: () => ({ bundle: NOTES }), front: async () => null, runs: () => new Promise((resolve) => { answer = resolve; }), openPath: async (target) => { opened.push(target); return "no"; }, log: (line) => lines.push(line) });
  const hideAfter = async (meanwhile) => {
    front.tookKeys();
    front.pressed();
    const hides = front.hiding(true);
    await settled();
    meanwhile();
    answer(true);
    await hides;
  };
  await hideAfter(() => on.get("did-resign-active")());
  await hideAfter(() => front.shown());
  assert.deepEqual(opened, []);
  await hideAfter(() => {});
  assert.deepEqual(opened, [NOTES]);
  assert.equal(lines.length, 1);
  front.dispose();
  assert.equal(on.size, 0);
});

test("asking for the panel again takes back a hide's return", BOUNDED, async (t) => {
  const p = await overNotes(t);
  let answer;
  p.h.state.behindRuns = new Promise((resolve) => { answer = resolve; });
  p.press();
  assert.deepEqual(await p.hide(), [], "the read is on its way");
  p.h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  answer(true);
  await settled();
  assert.equal(p.win.visible, true);
  assert.deepEqual(p.h.opened, []);
  p.h.agent.dispose();
});

test("the app in front is one with a bundle that is not this process, read at once or not", BOUNDED, async () => {
  const mail = '/Applications/A "B".app';
  const told = (pid, bundle) => (_bin, args) => (args[0] === "front" ? "ASN:0x0-0xb2:\n" : `"pid"=${pid}\n"LSBundlePath"=${bundle === null ? "[ NULL ]" : JSON.stringify(bundle)}\n`);
  const later = (run) => (bin, args, opts, done) => done(null, run(bin, args));
  const cases = [[told(8, mail), { asn: "ASN:0x0-0xb2:", pid: 8, bundle: mail }], [told(7, mail), null], [told(8, null), null], [told("", mail), null], [() => "", null]];
  for (const [run, expected] of cases) {
    assert.deepEqual(readFrontNow({ pid: 7, run }), expected);
    assert.deepEqual(await readFront({ pid: 7, run: later(run) }), expected);
  }
  const listed = (list) => (_bin, args, _opts, done) => done(null, args[0] === "visibleProcessList" ? list : told(...(args.at(-1) === "ASN:0x0-0xb2" ? [8, mail] : [7, NOTES]))(_bin, args));
  const list = 'ASN:0x0-0xa1-"Kiro_Crew": ASN:0x0-0xb2-"A_"B"": ASN:0x0-0xc3-"Notes":\n';
  assert.deepEqual(await readFront({ behind: true, pid: 7, run: listed(list) }), { asn: "ASN:0x0-0xb2", pid: 8, bundle: mail });
  assert.equal(await readFront({ behind: true, pid: 7, run: listed('ASN:0x0-0xb2-"A_"B"": ASN:0x0-0xa1-"Kiro_Crew":\n') }), null, "this app is not in front any more");
  assert.equal(await readFront({ behind: true, pid: 7, run: listed("") }), null);
  assert.equal(readFrontNow({ pid: 7, run: () => { throw new Error("timed out"); } }), null);
  assert.equal(await readFront({ pid: 7, run: () => { throw new Error("no such program"); } }), null);
  assert.equal(await readFront({ pid: 7, run: (_bin, _args, _opts, done) => done(new Error("gone")) }), null);
  const one = { asn: "ASN:0x0-0xb2:", pid: 8, bundle: mail };
  assert.equal(await stillRuns(one, later(told(8, mail))), true);
  assert.equal(await stillRuns(one, later(told(12, NOTES))), false);
  assert.equal(await stillRuns(one, (_bin, _args, _opts, done) => done(new Error("gone"))), false);
});

/** What the page asks once nothing in the panel is to be typed in. */
const give = async (p) => {
  await p.h.send("desktop-agent:give-keys", p.win.webContents);
  await settled();
  assert.equal(p.win.visible, true, "the panel stays");
};
const blurs = (p) => p.win.calls.filter(([name]) => name === "blur").length;

test("a panel that stays gives its keys back to where the person was", BOUNDED, async (t) => {
  // A click made this app the front one, so theirs is brought forward, and only once.
  let p = await overNotes(t);
  p.press();
  p.h.state.inFront = true;
  await give(p);
  assert.deepEqual([p.h.opened, blurs(p)], [[NOTES], 0]);
  assert.equal(p.h.main.focusable, true, "the panel did not hide, so no window of this app is raised");
  p.win.keys(false);
  p.h.appSays("did-resign-active");
  p.h.state.inFront = false;
  p.h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  assert.equal(p.win.focused, true);
  await give(p);
  assert.deepEqual([p.h.opened, blurs(p), p.win.focused], [[NOTES], 1, false], "a shortcut since brought the keys with no click");
  p.h.agent.dispose();
  t.mock.restoreAll();

  // The shortcut, and no click: theirs stayed in front, also with the main window open behind it.
  p = await overNotes(t);
  await give(p);
  assert.deepEqual([p.h.opened, blurs(p), p.win.focused, p.h.main.focused], [[], 1, false, false]);
  p.h.agent.dispose();
  t.mock.restoreAll();

  // A click made this app the front one, and Finder is not brought forward: this app stays
  // in front, and would give the keys to its next window.
  p = await overNotes(t, { over: FINDER });
  p.press();
  p.h.state.inFront = true;
  await give(p);
  await give(p);
  assert.deepEqual([p.h.opened, blurs(p), p.win.focused], [[], 0, true]);
  p.h.agent.dispose();
  t.mock.restoreAll();

  // The person was in the main window.
  p = await overNotes(t);
  p.win.keys(false);
  p.h.state.inFront = true;
  p.h.main.focus();
  p.h.main.focused = false;
  p.win.keys(true);
  await give(p);
  assert.deepEqual([p.h.opened, blurs(p), p.h.main.focused], [[], 0, true]);
  p.h.agent.dispose();
});

test("a panel that stays gives nothing back that it does not have, or that the person took again", BOUNDED, async (t) => {
  const cases = {
    "without the keys": ({ h, press, win }) => { press(); win.keys(false); h.state.inFront = false; },
    "hidden": ({ win }) => win.hide(),
  };
  for (const [name, act] of Object.entries(cases)) {
    const p = await overNotes(t);
    act(p);
    await p.h.send("desktop-agent:give-keys", p.win.webContents);
    await settled();
    assert.deepEqual([p.h.opened, blurs(p)], [[], 0], name);
    p.h.agent.dispose();
    t.mock.restoreAll();
  }
  // While macOS is asked whether that app still runs.
  const meanwhile = {
    "a press on the panel": (p) => p.press(),
    "a key in it": (p) => p.win.webContents.emit("before-input-event", {}, { type: "keyDown", key: "Tab" }),
  };
  for (const [name, act] of Object.entries(meanwhile)) {
    const p = await overNotes(t);
    let answer;
    p.h.state.behindRuns = new Promise((resolve) => { answer = resolve; });
    p.press();
    p.h.state.inFront = true;
    await give(p);
    act(p);
    answer(true);
    await settled();
    assert.deepEqual(p.h.opened, [], name);
    await give(p);
    assert.deepEqual(p.h.opened, [NOTES], `${name}: it still goes back once that is over`);
    p.h.agent.dispose();
    t.mock.restoreAll();
  }
});
