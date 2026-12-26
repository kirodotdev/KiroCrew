"use strict";

// display-journal.js: one log line per power and display event on macOS, naming
// the displays and the main window's state, and nothing else done.

const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const path = require("node:path");

const { watchDisplayJournal } = require("../display-journal");
const { readFileSync: readSource } = require("./source-with-owners");

const BUILT_IN = {
  id: 1,
  bounds: { x: 0, y: 0, width: 1512, height: 982 },
  workArea: { x: 0, y: 38, width: 1512, height: 944 },
  scaleFactor: 2,
};
const LEFT_EXTERNAL = {
  id: 2,
  bounds: { x: -1920, y: 0, width: 1920, height: 1080 },
  workArea: { x: -1920, y: 25, width: 1920, height: 1055 },
  scaleFactor: 1,
};

function fakeScreen(displays) {
  const screen = new EventEmitter();
  screen.displays = displays;
  screen.getAllDisplays = () => screen.displays;
  return screen;
}

// Only the four reads the journal may make: any other call (a move, a hide, a
// redraw) is a TypeError and fails the test.
function fakeWindow({ fullScreen = true, visible = true, bounds, destroyed = false }) {
  return {
    isDestroyed: () => destroyed,
    isFullScreen: () => fullScreen,
    isVisible: () => visible,
    getBounds: () => bounds,
  };
}

function armed({ platform = "darwin", displays, win }) {
  const powerMonitor = new EventEmitter();
  const screen = fakeScreen(displays);
  const logs = [];
  const stop = watchDisplayJournal({
    platform,
    powerMonitor,
    screen,
    getMainWindow: () => win,
    log: (line) => logs.push(line),
  });
  return { powerMonitor, screen, logs, stop };
}

test("logs the display set and the main window at suspend, then a frame on no display at resume", () => {
  const bounds = { x: -1280, y: 30, width: 1280, height: 860 };
  const { powerMonitor, screen, logs } = armed({
    displays: [BUILT_IN, LEFT_EXTERNAL],
    win: fakeWindow({ bounds }),
  });
  powerMonitor.emit("suspend");
  screen.displays = [BUILT_IN];
  powerMonitor.emit("resume");
  assert.deepEqual(logs, [
    "display: suspend displays=" +
      JSON.stringify([
        { id: 1, bounds: BUILT_IN.bounds, scale: 2 },
        { id: 2, bounds: LEFT_EXTERNAL.bounds, scale: 1 },
      ]) +
      ` window={"fullScreen":true,"visible":true,"bounds":${JSON.stringify(bounds)},"display":2}`,
    `display: resume displays=${JSON.stringify([{ id: 1, bounds: BUILT_IN.bounds, scale: 2 }])}` +
      ` window={"fullScreen":true,"visible":true,"bounds":${JSON.stringify(bounds)},"display":null}`,
  ]);
});

test("logs every lock and display event, naming the display and its changed metrics", () => {
  const { powerMonitor, screen, logs } = armed({
    displays: [BUILT_IN],
    win: fakeWindow({ fullScreen: false, visible: false, bounds: { x: 100, y: 100, width: 1280, height: 860 } }),
  });
  powerMonitor.emit("lock-screen");
  powerMonitor.emit("unlock-screen");
  screen.emit("display-added", {}, LEFT_EXTERNAL);
  screen.emit("display-removed", {}, LEFT_EXTERNAL);
  screen.emit("display-metrics-changed", {}, BUILT_IN, ["bounds", "workArea"]);
  assert.deepEqual(
    logs.map((line) => line.split(" displays=")[0]),
    [
      "display: lock-screen",
      "display: unlock-screen",
      "display: display-added id=2",
      "display: display-removed id=2",
      "display: display-metrics-changed id=1 changed=bounds,workArea",
    ],
  );
  assert.match(logs[0], / window=\{"fullScreen":false,"visible":false,.*"display":1\}$/);
});

test("names no window before the main window exists or after it is destroyed", () => {
  let win = null;
  const powerMonitor = new EventEmitter();
  const logs = [];
  watchDisplayJournal({
    platform: "darwin",
    powerMonitor,
    screen: fakeScreen([BUILT_IN]),
    getMainWindow: () => win,
    log: (line) => logs.push(line),
  });
  powerMonitor.emit("resume");
  win = fakeWindow({ bounds: BUILT_IN.bounds, destroyed: true });
  powerMonitor.emit("resume");
  assert.equal(logs.length, 2);
  for (const line of logs) assert.match(line, / window=null$/);
});

test("binds nothing and logs nothing off macOS", () => {
  for (const platform of ["win32", "linux"]) {
    const { powerMonitor, screen, logs } = armed({
      platform,
      displays: [BUILT_IN],
      win: fakeWindow({ bounds: BUILT_IN.bounds }),
    });
    assert.deepEqual(powerMonitor.eventNames(), []);
    assert.deepEqual(screen.eventNames(), []);
    powerMonitor.emit("resume");
    assert.deepEqual(logs, []);
  }
});

test("stops logging once unbound", () => {
  const { powerMonitor, screen, logs, stop } = armed({
    displays: [BUILT_IN],
    win: fakeWindow({ bounds: BUILT_IN.bounds }),
  });
  stop();
  assert.deepEqual(powerMonitor.eventNames(), []);
  assert.deepEqual(screen.eventNames(), []);
  powerMonitor.emit("resume");
  screen.emit("display-removed", {}, LEFT_EXTERNAL);
  assert.deepEqual(logs, []);
});

test("main.js arms the journal once the app is ready, on the real power monitor and screen", () => {
  const main = readSource(path.join(__dirname, "..", "main.js"), "utf8");
  const ready = main.indexOf("app.whenReady().then(");
  assert.notEqual(ready, -1);
  const call = main.indexOf("watchDisplayJournal({", ready);
  const readyEnd = main.indexOf("\n});", ready);
  assert.ok(call !== -1 && call < readyEnd, "the journal is armed inside app.whenReady()");
  const args = main.slice(call, main.indexOf("});", call));
  for (const arg of [
    /platform: process\.platform,/,
    /powerMonitor: electron\.powerMonitor,/,
    /screen: electron\.screen,/,
    /getMainWindow: \(\) => windows\.getMainWindow\(\),/,
    /log: glog,/,
  ]) {
    assert.match(args, arg);
  }
});
