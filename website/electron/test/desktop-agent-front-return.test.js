"use strict";

// The app a click on the desktop agent's panel took the front from has it back
// once the panel hides, and only then.

const { test } = require("node:test");
const assert = require("node:assert/strict");

const { SUGGESTED_HOTKEY } = require("../runtime/desktop-agent/hotkey");
const { createFrontReturn, readAppBehind, stillRuns } = require("../runtime/desktop-agent/front-return");
const { BOUNDED, harness } = require("./desktop-agent-test-helpers");

const NOTES = "/System/Applications/Notes.app";
const FINDER = "/System/Library/CoreServices/Finder.app";
const settled = () => new Promise((resolve) => setImmediate(resolve));

/** The panel shown by the shortcut over Notes, with the keys, on a clock of the test's. */
async function overNotes(t, options) {
  const clock = { now: 1_000 };
  t.mock.method(performance, "now", () => clock.now);
  const h = harness(options);
  h.state.behind = NOTES;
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

test("a click that made the app active gives the front back as the panel hides, once and however late", BOUNDED, async (t) => {
  const p = await overNotes(t);
  p.h.appSays("did-become-active");
  p.clock.now += 6;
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
    "a click with the app active already": ({ h, clock, press }) => { h.appSays("did-become-active"); clock.now += 5_000; press(); },
    "another app since": ({ h, press }) => { h.appSays("did-become-active"); press(); h.appSays("did-resign-active"); },
    "another window of this app since": ({ h, press, win }) => { h.appSays("did-become-active"); press(); win.keys(false); },
    "another window since, by the window's word alone": ({ h, press, win }) => { h.appSays("did-become-active"); press(); win.keys(false, [win]); win.focused = true; },
    "a click a moment after the person switched to this app": ({ h, clock, press }) => { h.appSays("did-become-active"); clock.now += 60; press(); },
    "that app quit since": ({ h, press }) => { h.state.behindRuns = false; h.appSays("did-become-active"); press(); },
    "the panel without the keys": ({ h, press, win }) => { h.appSays("did-become-active"); press(); win.focused = false; },
    "Finder, which would open a window": ({ h, press }) => { h.state.behind = FINDER; h.appSays("did-become-active"); press(); },
    "no app named": ({ h, press }) => { h.state.behind = ""; h.appSays("did-become-active"); press(); },
  };
  for (const [name, act] of Object.entries(cases)) {
    const p = await overNotes(t);
    act(p);
    assert.deepEqual(await p.hide(), [], name);
    p.h.agent.dispose();
    t.mock.restoreAll();
  }
});

test("a hide gives nothing back once the person is in another app or asked for the panel again, and a failure is only logged", BOUNDED, async (t) => {
  t.mock.method(performance, "now", () => 1_000);
  const on = new Map();
  const app = { on: (name, fn) => on.set(name, fn), removeListener: (name) => on.delete(name) };
  const opened = [];
  const lines = [];
  let answer;
  const front = createFrontReturn({ app, platform: "darwin", appBehind: async () => ({ bundle: NOTES }), runs: () => new Promise((resolve) => { answer = resolve; }), openPath: async (target) => { opened.push(target); return "no"; }, log: (line) => lines.push(line) });
  const hideAfter = async (meanwhile) => {
    on.get("did-become-active")();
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
  p.h.appSays("did-become-active");
  p.press();
  assert.deepEqual(await p.hide(), [], "the read is on its way");
  p.h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  answer(true);
  await settled();
  assert.equal(p.win.visible, true);
  assert.deepEqual(p.h.opened, []);
  p.h.agent.dispose();
});

test("the app behind is the first that is not this process, by its bundle", BOUNDED, async () => {
  const info = { "ASN:0x0-0xa1:": [7, "/Applications/Kiro Crew.app"], "ASN:0x0-0xb2:": [8, "/Applications/A \"B\".app"], "ASN:0x0-0xc3:": [9, NOTES] };
  const run = (list, over = {}) => (_bin, args, _opts, done) => {
    if (args[0] === "visibleProcessList") return done(null, list);
    const [pid, bundle] = { ...info, ...over }[args.at(-1)];
    return done(null, `"pid"=${pid}\n"LSBundlePath"=${bundle === null ? "[ NULL ]" : JSON.stringify(bundle)}\n`);
  };
  const list = 'ASN:0x0-0xa1-"Kiro_Crew": ASN:0x0-0xb2-"A_"B"": ASN:0x0-0xc3-"Notes":\n';
  const over = Object.fromEntries(Object.entries(info).map(([asn, value]) => [asn.slice(0, -1), value]));
  const b = await readAppBehind({ pid: 7, run: run(list, over) });
  assert.deepEqual(b, { asn: "ASN:0x0-0xb2", pid: 8, bundle: '/Applications/A "B".app' });
  assert.equal(await stillRuns(b, run(list, over)), true);
  assert.equal(await stillRuns(b, run(list, { ...over, "ASN:0x0-0xb2": [12, NOTES] })), false);
  assert.equal(await stillRuns(b, (_bin, _args, _opts, done) => done(new Error("gone"))), false);
  assert.equal((await readAppBehind({ pid: 9, run: run(list, over) })).bundle, "/Applications/Kiro Crew.app", "this app is not in front yet");
  assert.equal(await readAppBehind({ pid: 7, run: run(list, { ...over, "ASN:0x0-0xb2": [8, null] }) }), null, "a program with no bundle");
  assert.equal(await readAppBehind({ pid: 7, run: run("") }), null);
  assert.equal(await readAppBehind({ pid: 7, run: (_bin, _args, _opts, done) => done(new Error("gone")) }), null);
  assert.equal(await readAppBehind({ pid: 7, run: () => { throw new Error("no such program"); } }), null);
});
