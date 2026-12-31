"use strict";

// Windows shutdown, restart and sign-out end the app without a quit: Electron
// emits `session-end` on the window and never `before-quit`, so the gateway got
// no graceful stop there. session-end-stop.js starts the quit's own stop at
// session end, once, and main.js wires it to every main window and to its
// before-quit stop.

const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert/strict");

const { createSessionEndStop } = require("../session-end-stop");

/** A main window stand-in: Electron's BaseWindow is an EventEmitter. */
function fakeWindow({ destroyed = false } = {}) {
  const win = new EventEmitter();
  win.isDestroyed = () => destroyed;
  return win;
}

function rig({ platform = "win32" } = {}) {
  const stops = [];
  const notes = [];
  const lines = [];
  const sessionEndStop = createSessionEndStop({
    platform,
    stop: (options) => stops.push(options),
    onSessionEnd: () => notes.push("session-end"),
    log: (line) => lines.push(line),
  });
  return { sessionEndStop, stops, notes, lines };
}

test("session-end on win32 starts the gateway's stop once, as no user stop and no restart", () => {
  const { sessionEndStop, stops, notes, lines } = rig();
  const win = fakeWindow();
  sessionEndStop.watch(win);
  assert.equal(win.listenerCount("session-end"), 1);

  win.emit("session-end");
  assert.deepEqual(stops, [{ userStop: false, restart: false }]);
  assert.deepEqual(notes, ["session-end"], "the caller notes that the OS ends the session");
  assert.equal(lines.length, 1);
  assert.match(lines[0], /^session end: /, "the launch log names the session end as the cause");
});

test("a quit after a session end does not stop the gateway a second time", () => {
  const { sessionEndStop, stops } = rig();
  const win = fakeWindow();
  sessionEndStop.watch(win);
  win.emit("session-end");
  assert.equal(sessionEndStop.claimQuitStop(), false, "before-quit skips its stop");
  assert.equal(stops.length, 1);
});

test("a session end after a quit's stop does not stop the gateway again, but is still noted", () => {
  const { sessionEndStop, stops, notes } = rig();
  const win = fakeWindow();
  sessionEndStop.watch(win);
  assert.equal(sessionEndStop.claimQuitStop(), true, "a tray quit stops the gateway as today");
  win.emit("session-end");
  assert.deepEqual(stops, [], "the quit owns the stop: the session end adds none");
  assert.deepEqual(notes, ["session-end"]);
});

test("repeated quits with no session end each still stop, as before", () => {
  const { sessionEndStop } = rig();
  assert.equal(sessionEndStop.claimQuitStop(), true);
  assert.equal(sessionEndStop.claimQuitStop(), true);
});

test("a rebuilt main window is watched too, and the stop still runs once across both", () => {
  const { sessionEndStop, stops } = rig();
  const first = fakeWindow();
  const second = fakeWindow();
  sessionEndStop.watch(first);
  sessionEndStop.watch(second);
  second.emit("session-end");
  first.emit("session-end");
  assert.equal(stops.length, 1);
});

test("watching the same window twice arms one listener, and a destroyed window none", () => {
  const { sessionEndStop } = rig();
  const win = fakeWindow();
  sessionEndStop.watch(win);
  sessionEndStop.watch(win);
  assert.equal(win.listenerCount("session-end"), 1);
  const gone = fakeWindow({ destroyed: true });
  sessionEndStop.watch(gone);
  assert.equal(gone.listenerCount("session-end"), 0);
  sessionEndStop.watch(null);
});

for (const platform of ["darwin", "linux"]) {
  test(`no session-end listener is armed on ${platform}`, () => {
    const { sessionEndStop, stops } = rig({ platform });
    const win = fakeWindow();
    sessionEndStop.watch(win);
    assert.equal(win.listenerCount("session-end"), 0);
    win.emit("session-end");
    assert.deepEqual(stops, []);
    assert.equal(sessionEndStop.claimQuitStop(), true, "the quit stops the gateway as before");
  });
}

test("a throwing session-end note does not keep the stop from running", () => {
  const stops = [];
  const sessionEndStop = createSessionEndStop({
    platform: "win32",
    stop: (options) => stops.push(options),
    onSessionEnd: () => { throw new Error("note broke"); },
  });
  const win = fakeWindow();
  sessionEndStop.watch(win);
  win.emit("session-end");
  assert.equal(stops.length, 1);
});

test("createSessionEndStop needs a stop", () => {
  assert.throws(() => createSessionEndStop({ platform: "win32" }), /stop is required/);
});

test("main.js watches every main window and gates its before-quit stop on the session end", () => {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8");
  assert.match(main, /createSessionEndStop\(\{\s*stop: \(options\) => gateway\.stopOnQuit\(options\),/);
  assert.match(main, /onSessionEnd: \(\) => \{\s*osSessionEnding = true;\s*isQuitting = true;\s*\},/);
  assert.match(main, /onMainWindowCreated: \(win\) => sessionEndStop\.watch\(win\),/);
  const quit = main.indexOf('app.on("before-quit", () => {');
  assert.notEqual(quit, -1);
  const gate = main.indexOf("if (sessionEndStop.claimQuitStop()) {", quit);
  const stop = main.indexOf("gateway.stopOnQuit({", quit);
  assert.ok(gate > quit && stop > gate, "the quit's stop runs only when the session end did not stop first");
});
