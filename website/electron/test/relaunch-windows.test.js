// A relaunch (the update's Restart now, a managed apply) must bring back the
// connection windows that were open, each on its own gateway port, and a window
// the user closed must stay closed (#46793).
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { EventEmitter } = require("node:events");

const {
  createRelaunchWindows,
  STORE_KEY,
  MAX_WINDOWS,
} = require("../runtime/window/relaunch-windows");

function memoryStore(initial = {}) {
  const data = new Map(Object.entries(initial));
  return {
    data,
    get: (key) => (data.has(key) ? structuredClone(data.get(key)) : undefined),
    set: (key, value) => data.set(key, structuredClone(value)),
    delete: (key) => data.delete(key),
  };
}

function fakeWindow() {
  const win = new EventEmitter();
  let destroyed = false;
  win.isDestroyed = () => destroyed;
  win.close = () => {
    destroyed = true;
    win.emit("closed");
  };
  return win;
}

test("a relaunch brings back every open connection window, in order, once", () => {
  const store = memoryStore();
  const before = createRelaunchWindows({ store });
  // The issue's run: :17892, :17893, and a second window on the main gateway.
  before.track(fakeWindow(), 17892);
  before.track(fakeWindow(), 17893);
  before.track(fakeWindow(), 5476);
  before.rememberOnQuit(true);

  const after = createRelaunchWindows({ store });
  assert.deepEqual(after.takeRemembered(), [17892, 17893, 5476]);
  assert.equal(store.data.has(STORE_KEY), false, "the record is cleared as it is read");
  assert.deepEqual(after.takeRemembered(), []);
});

test("a connection window the user closed does not come back", () => {
  const store = memoryStore();
  const run = createRelaunchWindows({ store });
  const kept = fakeWindow();
  const closed = fakeWindow();
  run.track(kept, 7778);
  run.track(closed, 7779);
  closed.close();
  run.rememberOnQuit(true);
  assert.deepEqual(createRelaunchWindows({ store }).takeRemembered(), [7778]);
});

test("a Quit the user chose forgets the connection windows", () => {
  const store = memoryStore({ [STORE_KEY]: [7778] });
  const run = createRelaunchWindows({ store });
  run.track(fakeWindow(), 7779);
  run.rememberOnQuit(false);
  assert.equal(store.data.has(STORE_KEY), false);
});

test("a relaunching quit with no window open keeps a list not yet restored", () => {
  // An update install closes every window before its second before-quit, and a
  // start-time apply relaunches before this launch reads the list.
  const store = memoryStore({ [STORE_KEY]: [7778, 7779] });
  createRelaunchWindows({ store }).rememberOnQuit(true);
  assert.deepEqual(store.data.get(STORE_KEY), [7778, 7779]);
});

test("a hand-edited record opens only valid ports, at most MAX_WINDOWS", () => {
  const junk = [0, -1, 65536, 7.5, "7778", null, { port: 1 }, 7778];
  const many = Array.from({ length: MAX_WINDOWS + 5 }, (_, i) => 20000 + i);
  assert.deepEqual(
    createRelaunchWindows({ store: memoryStore({ [STORE_KEY]: junk }) }).takeRemembered(),
    [7778],
  );
  assert.equal(
    createRelaunchWindows({ store: memoryStore({ [STORE_KEY]: many }) }).takeRemembered().length,
    MAX_WINDOWS,
  );
  assert.deepEqual(
    createRelaunchWindows({ store: memoryStore({ [STORE_KEY]: "7778" }) }).takeRemembered(),
    [],
  );
});

// The owner is only useful if the lifecycle owners call it.
const read = (file) => fs.readFileSync(path.join(__dirname, "..", file), "utf8").replace(/\r\n/g, "\n");
const MAIN = read("main.js");
const LIFECYCLE = read("window-lifecycle.js");

function beforeQuitBody(source) {
  const start = source.indexOf('app.on("before-quit"');
  assert.notEqual(start, -1);
  return source.slice(start, source.indexOf("\n});\n", start));
}

test("every connection window is tracked, and the app remembers and restores them", () => {
  const create = LIFECYCLE.slice(
    LIFECYCLE.indexOf("function createConnectionWindow("),
    LIFECYCLE.indexOf("async function openNewSessionWindow("),
  );
  assert.match(create, /relaunchWindows\.track\(connWin, connectionPort\)/);
  assert.match(
    beforeQuitBody(MAIN),
    /windows\.connectionWindows\.rememberOnQuit\(isRelaunching\(\)\)/,
  );
  // Restored only once the main gateway is connected, and that connect clears the
  // upgrade cache before its dashboard navigation: the supervisor runs its
  // beforeDashboardLoad, which main.js names, before every load of its gateway.
  const hookAt = MAIN.indexOf("async function prepareDashboardLoad() {\n  const cleared = await clearCacheOnUpgrade(");
  const wiredAt = MAIN.indexOf("beforeDashboardLoad: prepareDashboardLoad,");
  const connectAt = MAIN.indexOf("await gateway.connect(mainWindow, BACKEND_URL, { hidden: askLaunch });");
  const restoreAt = MAIN.indexOf("windows.connectionWindows.restore();");
  assert.ok(hookAt !== -1 && wiredAt > hookAt && connectAt > wiredAt && restoreAt > connectAt);
});
