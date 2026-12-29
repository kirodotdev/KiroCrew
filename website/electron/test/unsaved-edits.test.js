"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { CHANNEL, createUnsavedEdits, createUnsavedQuit, unsavedDetail } = require("../unsaved-edits");
const { LOCAL_ONLY_ITEM_IDS } = require("../windows-menu-model");

/** A webContents with a main frame, and the registry `webContents.fromId` reads. */
function rig() {
  const ipc = new EventEmitter();
  const app = new EventEmitter();
  const all = new Map();
  let nextId = 1;
  function contents() {
    const wc = new EventEmitter();
    wc.id = nextId++;
    wc.destroyed = false;
    wc.isDestroyed = () => wc.destroyed;
    wc.mainFrame = { processId: 10 + wc.id, routingId: 1 };
    wc.url = `http://localhost:5476/popout/${wc.id}`;
    wc.getTitle = () => { throw new Error("the list never reads getTitle()"); };
    wc.getURL = () => wc.url;
    wc.pageTitle = (title, explicitSet = true) => wc.emit("page-title-updated", {}, title, explicitSet);
    wc.destroy = () => { wc.destroyed = true; wc.emit("destroyed"); all.delete(wc.id); };
    all.set(wc.id, wc);
    app.emit("web-contents-created", {}, wc);
    return wc;
  }
  const edits = createUnsavedEdits({ ipcMain: ipc, webContents: { fromId: (id) => all.get(id) || null }, app });
  const send = (wc, value, frame = wc.mainFrame) => ipc.emit(CHANNEL, { sender: wc, senderFrame: frame }, value);
  return { edits, contents, send, ipc, app, all };
}

test("one yes/no per window, set only by that window's main frame", () => {
  const { edits, contents, send } = rig();
  const a = contents();
  const b = contents();
  assert.equal(edits.count(), 0);
  send(a, true);
  send(a, true);
  assert.equal(edits.count(), 1, "two trues from one window are one window");
  send(b, true);
  assert.equal(edits.count(), 2);
  send(a, false);
  assert.equal(edits.count(), 1);
});

test("drops a non-boolean, an iframe, a missing frame and a dead sender", () => {
  const { edits, contents, send, ipc } = rig();
  const a = contents();
  for (const value of ["true", 1, null, undefined, {}, [true]]) send(a, value);
  send(a, true, { processId: a.mainFrame.processId, routingId: 7 });
  send(a, true, null);
  ipc.emit(CHANNEL, { sender: null, senderFrame: a.mainFrame }, true);
  ipc.emit(CHANNEL, {}, true);
  const dead = contents();
  dead.destroyed = true;
  send(dead, true);
  assert.equal(edits.count(), 0);
});

test("a throwing sender getter is dropped, not thrown", () => {
  const { edits, ipc } = rig();
  const event = { get sender() { throw new Error("gone"); }, senderFrame: {} };
  assert.doesNotThrow(() => ipc.emit(CHANNEL, event, true));
  assert.equal(edits.count(), 0);
});

test("clears when another document commits, a gone renderer and destroyed; keeps a move that commits nothing", () => {
  const { edits, contents, send } = rig();
  const a = contents();
  send(a, true);
  a.emit("did-start-navigation", { isMainFrame: true, isSameDocument: false });
  assert.equal(edits.count(), 1, "a started navigation can still be refused or stopped, so it keeps it");
  a.emit("did-navigate-in-page", {}, "http://localhost/x#h", true);
  a.emit("did-frame-navigate", {}, "http://localhost/frame", 200, "OK", false);
  a.emit("did-fail-provisional-load", {}, -324, "ERR_EMPTY_RESPONSE", "http://localhost/frame", false);
  assert.equal(edits.count(), 1, "pushState and a subframe load or error keep it");
  a.emit("did-navigate", {}, "http://localhost/", 200, "OK");
  assert.equal(edits.count(), 0, "a committed reload or new page clears it");

  send(a, true);
  a.emit("did-fail-provisional-load", {}, -3, "ERR_ABORTED", "http://localhost/stopped", true);
  assert.equal(edits.count(), 1, "an aborted main-frame navigation leaves the old document, so it keeps it");
  a.emit("did-fail-provisional-load", {}, -324, "ERR_EMPTY_RESPONSE", "http://localhost/fail", true);
  assert.equal(edits.count(), 0, "a committed main-frame error page clears it");

  send(a, true);
  a.emit("render-process-gone", {}, { reason: "crashed" });
  assert.equal(edits.count(), 0);

  send(a, true);
  a.destroy();
  assert.equal(edits.count(), 0);
});

test("titles lists the title each flagged live page set itself", () => {
  const { edits, contents, send } = rig();
  const a = contents();
  const b = contents();
  contents().pageTitle("not flagged");
  a.pageTitle("notes.md");
  b.pageTitle("todo.md");
  send(a, true);
  send(b, true);
  b.destroyed = true;
  assert.deepEqual(edits.titles(), ["notes.md"]);
});

test("only a title the page set itself is listed; a new document drops it", () => {
  const { edits, contents, send } = rig();
  const a = contents();
  send(a, true);
  assert.deepEqual(edits.titles(), [""], "no page-set title: nothing to list");
  a.pageTitle("notitle.html", false);
  assert.deepEqual(edits.titles(), [""], "a title the browser made (explicitSet false) is not listed");
  a.pageTitle("notes.md");
  assert.deepEqual(edits.titles(), ["notes.md"]);
  a.pageTitle("");
  assert.deepEqual(edits.titles(), [""], "a title set then cleared");
  a.pageTitle("notes.md");
  a.emit("did-navigate-in-page", {}, "http://localhost:5476/popout/1?x", true);
  assert.deepEqual(edits.titles(), ["notes.md"], "pushState keeps the document and its title");
  a.emit("did-navigate", {}, "http://localhost:5476/u/other", 200, "OK");
  send(a, true);
  assert.deepEqual(edits.titles(), [""], "the next document set no title");
});

test("a page-set title holding the window's own host or a token= is not listed", () => {
  const { edits, contents, send } = rig();
  const a = contents();
  send(a, true);
  for (const t of ["http://localhost:5476/u/p", "localhost:5476", "LOCALHOST:5476 notes", "localhost notes", "notes token=made-up", "x?TOKEN=1"]) {
    a.pageTitle(t);
    assert.deepEqual(edits.titles(), [""], `title ${JSON.stringify(t)}`);
  }
  for (const url of ["about:blank", "data:text/html,<p>made-up</p>", "file:///tmp/made-up/notes.html"]) {
    a.url = url;
    a.pageTitle(url.toUpperCase());
    assert.deepEqual(edits.titles(), [""], `its own address ${url}`);
  }
  a.url = "about:blank";
  a.pageTitle("localhost:5476 notes");
  assert.deepEqual(edits.titles(), ["localhost:5476 notes"], "no host to compare on a non-http page");
  a.url = "http://localhost:5476/";
  a.pageTitle("Bots — Kiro Crew");
  assert.deepEqual(edits.titles(), ["Bots — Kiro Crew"]);
});

test("no app handed in: nothing is named, the flag still counts", () => {
  for (const deps of [{ app: null }, {}]) {
    const ipc = new EventEmitter();
    const wc = new EventEmitter();
    Object.assign(wc, { id: 1, isDestroyed: () => false, mainFrame: { processId: 1, routingId: 1 }, getURL: () => "http://localhost:5476/" });
    const edits = createUnsavedEdits({ ipcMain: ipc, webContents: { fromId: () => wc }, ...deps });
    ipc.emit(CHANNEL, { sender: wc, senderFrame: wc.mainFrame }, true);
    wc.emit("page-title-updated", {}, "notes.md", true);
    assert.equal(edits.count(), 1);
    assert.deepEqual(edits.titles(), [""]);
    assert.equal(unsavedDetail(1, edits.titles), "A window has an edit that is not saved yet.");
  }
});

test("one web-contents-created listener; a closed window's title is dropped", () => {
  const { edits, contents, send, app, all } = rig();
  assert.equal(app.listenerCount("web-contents-created"), 1);
  const a = contents();
  a.pageTitle("notes.md");
  send(a, true);
  assert.deepEqual(edits.titles(), ["notes.md"]);
  a.destroy();
  const again = new EventEmitter();
  Object.assign(again, { id: a.id, isDestroyed: () => false, getURL: () => a.url, mainFrame: a.mainFrame });
  all.set(a.id, again);
  send(again, true);
  assert.deepEqual(edits.titles(), [""], "no title left behind for that id");
  assert.equal(app.listenerCount("web-contents-created"), 1);
});

test("the detail names up to three windows, then how many more; anything odd gives the plain sentence", () => {
  assert.equal(unsavedDetail(1, () => ["notes.md"]), '"notes.md" has an edit that is not saved yet.');
  assert.equal(unsavedDetail(3, () => ["a", " b ", "c"]), '"a", "b" and "c" have edits that are not saved yet.');
  assert.equal(unsavedDetail(4, () => ["a", "b", "c", "d"]), '"a", "b", "c" and 1 more have edits that are not saved yet.');
  assert.equal(unsavedDetail(1, () => [""]), "A window has an edit that is not saved yet.");
  assert.equal(unsavedDetail(2, () => ["", "  "]), "2 windows have edits that are not saved yet.");
  assert.equal(unsavedDetail(2, () => ["a", ""]), '"a" and 1 more have edits that are not saved yet.');
  assert.equal(unsavedDetail(5, () => ["", "a", "b", "", "c"]), '"a", "b", "c" and 2 more have edits that are not saved yet.');
  assert.equal(unsavedDetail(2, () => ["a"]), "2 windows have edits that are not saved yet.");
  assert.equal(unsavedDetail(1, () => { throw new Error("gone"); }), "A window has an edit that is not saved yet.");
  assert.equal(unsavedDetail(1, () => null), "A window has an edit that is not saved yet.");
});

test("a throwing title read still opens the dialog with the plain sentence", async () => {
  let detail;
  const quitAsking = createUnsavedQuit({
    dialog: { showMessageBox: (o) => { detail = o.detail; return Promise.resolve({ response: 1 }); } },
    countUnsaved: () => 1,
    unsavedTitles: () => { throw new Error("gone"); },
    isQuitting: () => false,
  });
  quitAsking(() => assert.fail("Stay must not quit"));
  assert.equal(detail, "A window has an edit that is not saved yet.");
});

test("a window destroyed without its event is not counted", () => {
  const { edits, contents, send } = rig();
  const a = contents();
  send(a, true);
  a.destroyed = true;
  assert.equal(edits.count(), 0);
});

/** A quit rig: the dialog's answer is a promise the case settles. */
function quitRig({ count = 1, quitting = false, show } = {}) {
  const calls = [];
  let settle;
  const dialog = {
    showMessageBox: show || ((options) => {
      calls.push(["dialog", options.buttons, options.defaultId, options.cancelId]);
      return new Promise((resolve, reject) => { settle = { resolve, reject }; });
    }),
  };
  const state = { count, quitting };
  const quitAsking = createUnsavedQuit({
    dialog,
    countUnsaved: () => { if (state.count instanceof Error) throw state.count; return state.count; },
    isQuitting: () => state.quitting,
  });
  const quit = () => calls.push(["quit"]);
  return { quitAsking, quit, calls, state, answer: (r) => settle.resolve(r), fail: (e) => settle.reject(e) };
}
const tick = () => new Promise((r) => setImmediate(r));

test("nothing unsaved: quits at once, in the same tick, no dialog", () => {
  const r = quitRig({ count: 0 });
  r.quitAsking(r.quit);
  assert.deepEqual(r.calls, [["quit"]]);
});

test("unsaved: one dialog before the quit; Stay changes nothing", async () => {
  const r = quitRig({ count: 2 });
  r.quitAsking(r.quit);
  assert.deepEqual(r.calls, [["dialog", ["Quit", "Stay"], 1, 1]]);
  r.answer({ response: 1 });
  await tick();
  assert.deepEqual(r.calls.map((c) => c[0]), ["dialog"]);
});

test("unsaved: Quit runs the same quit", async () => {
  const r = quitRig();
  r.quitAsking(r.quit);
  r.answer({ response: 0 });
  await tick();
  assert.deepEqual(r.calls.map((c) => c[0]), ["dialog", "quit"]);
});

test("faults end as the quit: a throwing dialog, a rejecting one, an odd answer, an unreadable count", async () => {
  const throws = quitRig({ show: () => { throw new Error("no display"); } });
  throws.quitAsking(throws.quit);
  assert.deepEqual(throws.calls, [["quit"]]);

  const rejects = quitRig();
  rejects.quitAsking(rejects.quit);
  rejects.fail(new Error("closed"));
  await tick();
  assert.deepEqual(rejects.calls.map((c) => c[0]), ["dialog", "quit"]);

  const odd = quitRig();
  odd.quitAsking(odd.quit);
  odd.answer(undefined);
  await tick();
  assert.deepEqual(odd.calls.map((c) => c[0]), ["dialog", "quit"]);

  const unreadable = quitRig({ count: new Error("boom") });
  unreadable.quitAsking(unreadable.quit);
  assert.deepEqual(unreadable.calls, [["quit"]]);
});

test("a second Quit while asking quits at once; the late answer does nothing more", async () => {
  const r = quitRig();
  r.quitAsking(r.quit);
  r.quitAsking(r.quit);
  assert.deepEqual(r.calls.map((c) => c[0]), ["dialog", "quit"]);
  r.state.quitting = true;
  r.answer({ response: 0 });
  await tick();
  assert.deepEqual(r.calls.map((c) => c[0]), ["dialog", "quit"]);
});

test("already quitting (an update, a signal): no dialog", () => {
  const r = quitRig({ quitting: true });
  r.quitAsking(r.quit);
  assert.deepEqual(r.calls, [["quit"]]);
});

test("after Stay, the next Quit asks again", async () => {
  const r = quitRig();
  r.quitAsking(r.quit);
  r.answer({ response: 1 });
  await tick();
  r.quitAsking(r.quit);
  assert.deepEqual(r.calls.map((c) => c[0]), ["dialog", "dialog"]);
});

test("the custom Quit item stays out of a remote sender's reach", () => {
  assert.ok(LOCAL_ONLY_ITEM_IDS.has("quit"));
});
