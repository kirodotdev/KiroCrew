// The connection windows a relaunch opens again (runtime/window/connection-windows.js):
// which windows come back, on which gateway and page, and which never do.
const { test } = require("node:test");
const assert = require("node:assert");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");

const {
  CONNECTION_WINDOWS_KEY,
  MAX_RESTORED_WINDOWS,
  restorablePath,
  createConnectionWindowRecord,
} = require("../runtime/window/connection-windows");

const DISPLAYS = [{ workArea: { x: 0, y: 0, width: 2560, height: 1440 } }];

function memoryStore(initial = {}) {
  const data = new Map(Object.entries(initial));
  return {
    get: (key) => data.get(key),
    set: (key, value) => data.set(key, structuredClone(value)),
  };
}

// Debounced saves run only when a test says so.
function manualTimers() {
  const due = new Map();
  let next = 1;
  return {
    setTimeoutFn: (fn) => {
      const id = next;
      next += 1;
      due.set(id, fn);
      return id;
    },
    clearTimeoutFn: (id) => due.delete(id),
    flush: () => {
      for (const [id, fn] of [...due]) {
        due.delete(id);
        fn();
      }
    },
  };
}

function fakeWindow(bounds = { x: 100, y: 80, width: 1000, height: 700 }) {
  const win = new EventEmitter();
  win.webContents = new EventEmitter();
  win.bounds = { ...bounds };
  win.isDestroyed = () => false;
  win.isFullScreen = () => false;
  win.isAlwaysOnTop = () => false;
  win.getNormalBounds = () => ({ ...win.bounds });
  return win;
}

// One run of the app over `store`: what it reopens, and whether it is quitting.
function appRun(store) {
  const timers = manualTimers();
  const reopened = [];
  const state = { quitting: false };
  const record = createConnectionWindowRecord({
    store,
    isQuitting: () => state.quitting,
    displays: () => DISPLAYS,
    reopen: (entry) => {
      reopened.push(entry);
    },
    setTimeoutFn: timers.setTimeoutFn,
    clearTimeoutFn: timers.clearTimeoutFn,
  });
  return { record, timers, reopened, state };
}

test("a reopened window's route keeps its page and drops the token and the new-chat intent", () => {
  const gateway = "http://localhost:7777";
  assert.strictEqual(restorablePath(`${gateway}/chat?sid=chat-1`, gateway), "/chat?sid=chat-1");
  assert.strictEqual(restorablePath(`${gateway}/chat?new=1`, gateway), "/chat");
  assert.strictEqual(restorablePath(`${gateway}/chat?new=1&bot=helper&token=abc`, gateway), "/chat?bot=helper");
  assert.strictEqual(restorablePath(`${gateway}/settings?tab=about#top`, gateway), "/settings?tab=about");
  // Not a page of this gateway: the loading page, another port, no URL, too long.
  assert.strictEqual(restorablePath("file:///app/loading.html?primary=1", gateway, "/kept"), "/kept");
  assert.strictEqual(restorablePath("http://localhost:7778/chat", gateway, "/kept"), "/kept");
  assert.strictEqual(restorablePath("not a url", gateway, "/kept"), "/kept");
  assert.strictEqual(restorablePath(`${gateway}/${"a".repeat(3000)}`, gateway, "/kept"), "/kept");
});

test("windows open at a relaunch come back on their own gateways, pages and places", () => {
  const store = memoryStore();
  const first = appRun(store);
  const crewB = fakeWindow({ x: 40, y: 50, width: 1100, height: 800 });
  const crewC = fakeWindow();
  const sameGateway = fakeWindow({ x: 300, y: 200, width: 900, height: 650 });
  const closedBefore = fakeWindow();
  first.record.track(crewB, { backendUrl: "http://localhost:7777", port: 7777, path: "" });
  first.record.track(crewC, { backendUrl: "http://localhost:7778", port: 7778, path: "" });
  first.record.track(sameGateway, { backendUrl: "http://localhost:5476", port: 5476, path: "/chat?new=1" });
  first.record.track(closedBefore, { backendUrl: "http://localhost:7779", port: 7779, path: "" });

  // The dashboard's router moves; a frame inside the page and the local
  // loading page do not change the route.
  crewB.webContents.emit("did-navigate-in-page", {}, "http://localhost:7777/chat?sid=chat-b", true);
  crewB.webContents.emit("did-navigate-in-page", {}, "http://localhost:7777/embed/pane", false);
  sameGateway.webContents.emit("did-navigate-in-page", {}, "http://localhost:5476/chat?sid=chat-new", true);
  crewC.webContents.emit("did-navigate", {}, "file:///app/loading.html?reconnect=1", 200);
  crewC.bounds = { x: 500, y: 400, width: 1200, height: 900 };
  crewC.emit("move");
  first.timers.flush();

  closedBefore.emit("closed"); // the user closed it
  first.state.quitting = true; // Restart now: the quit closes the rest
  for (const win of [crewB, crewC, sameGateway]) win.emit("closed");

  const second = appRun(store);
  second.record.restore();
  assert.deepStrictEqual(second.reopened, [
    {
      backendUrl: "http://localhost:7777",
      port: 7777,
      path: "/chat?sid=chat-b",
      bounds: { width: 1100, height: 800, x: 40, y: 50 },
    },
    {
      backendUrl: "http://localhost:7778",
      port: 7778,
      path: "/",
      bounds: { width: 1200, height: 900, x: 500, y: 400 },
    },
    {
      backendUrl: "http://localhost:5476",
      port: 5476,
      path: "/chat?sid=chat-new",
      bounds: { width: 900, height: 650, x: 300, y: 200 },
    },
  ]);
});

test("a window still on its first page never comes back with the new-chat intent", () => {
  const store = memoryStore();
  const first = appRun(store);
  const win = fakeWindow();
  first.record.track(win, { backendUrl: "http://localhost:5476", port: 5476, path: "/chat?new=1" });
  first.state.quitting = true;
  win.emit("closed");
  const second = appRun(store);
  second.record.restore();
  assert.deepStrictEqual(second.reopened.map((entry) => entry.path), ["/chat"]);
});

test("after a Quit the user chose, the next launch reopens nothing", () => {
  const store = memoryStore();
  const first = appRun(store);
  const win = fakeWindow();
  first.record.track(win, { backendUrl: "http://localhost:7777", port: 7777, path: "" });
  first.state.quitting = true;
  win.emit("closed");
  first.record.forget();

  const second = appRun(store);
  second.record.restore();
  assert.deepStrictEqual(second.reopened, []);
  assert.deepStrictEqual(store.get(CONNECTION_WINDOWS_KEY), []);
});

test("the last run's windows stay saved until reopened, and are reopened once", () => {
  const store = memoryStore({
    [CONNECTION_WINDOWS_KEY]: [{ port: 7777, path: "/chat?sid=a", bounds: null }],
  });
  const run = appRun(store);
  // Opened while the main window still connects: the saved window stays saved.
  run.record.track(fakeWindow(), { backendUrl: "http://localhost:7778", port: 7778, path: "" });
  assert.deepStrictEqual(store.get(CONNECTION_WINDOWS_KEY).map((entry) => entry.port), [7777, 7778]);

  run.record.restore();
  run.record.restore();
  assert.deepStrictEqual(run.reopened.map((entry) => entry.port), [7777]);
  assert.deepStrictEqual(run.reopened[0].bounds, { width: 1280, height: 860 });
});

test("a quit that starts before the reopen opens nothing and keeps the windows saved", () => {
  const store = memoryStore({ [CONNECTION_WINDOWS_KEY]: [{ port: 7777, path: "/chat?sid=a", bounds: null }] });
  const run = appRun(store);
  run.state.quitting = true;
  run.record.restore();
  assert.deepStrictEqual(run.reopened, []);
  assert.deepStrictEqual(store.get(CONNECTION_WINDOWS_KEY).map((entry) => entry.port), [7777]);
});

test("a damaged record reopens only checked windows, and no more than the cap", () => {
  const saved = [
    null,
    "7777",
    { port: 0 },
    { port: 70000 },
    { port: "7777" },
    { port: 7.5 },
    { port: 7777, path: "//elsewhere.example/chat" },
    { port: 7778, path: "javascript:alert(1)" },
    { port: 7779, path: "/chat?new=1&token=old" },
    { port: 7780, bounds: { x: -9000, y: -9000, width: 10, height: 10 } },
    ...Array.from({ length: 40 }, (_, index) => ({ port: 8000 + index })),
  ];
  const run = appRun(memoryStore({ [CONNECTION_WINDOWS_KEY]: saved }));
  run.record.restore();

  // The invalid entries take no place under the cap.
  const ports = run.reopened.map((entry) => entry.port);
  assert.deepStrictEqual(ports, [
    7777, 7778, 7779, 7780,
    ...Array.from({ length: MAX_RESTORED_WINDOWS - 4 }, (_, index) => 8000 + index),
  ]);
  assert.deepStrictEqual(run.reopened.slice(0, 3).map((entry) => entry.path), ["/", "/", "/chat"]);
  for (const entry of run.reopened) {
    assert.strictEqual(entry.backendUrl, `http://localhost:${entry.port}`);
  }
  // Too small and off every display: the default size, placed by the system.
  assert.deepStrictEqual(run.reopened[3].bounds, { width: 1280, height: 860 });
});

test("a store that refuses the write still opens and closes the window", () => {
  const logs = [];
  const record = createConnectionWindowRecord({
    store: {
      get: () => undefined,
      set: () => {
        throw new Error("disk full");
      },
    },
    log: (line) => logs.push(line),
  });
  const win = fakeWindow();
  assert.doesNotThrow(() => record.track(win, { backendUrl: "http://localhost:7777", port: 7777, path: "" }));
  assert.doesNotThrow(() => win.emit("closed"));
  assert.ok(logs.some((line) => line.includes("disk full")));
});

test("one window that cannot be reopened does not stop the others", async () => {
  const logs = [];
  const run = createConnectionWindowRecord({
    store: memoryStore({ [CONNECTION_WINDOWS_KEY]: [{ port: 7777 }, { port: 7778 }, { port: 7779 }] }),
    log: (line) => logs.push(line),
    reopen: ({ port }) => {
      if (port === 7777) throw new Error("no window");
      if (port === 7778) return Promise.reject(new Error("gateway refused"));
      logs.push(`opened :${port}`);
      return Promise.resolve();
    },
  });
  run.restore();
  await new Promise((resolve) => setImmediate(resolve));
  assert.ok(logs.includes("opened :7779"));
  assert.ok(logs.some((line) => line.includes(":7777") && line.includes("no window")));
  assert.ok(logs.some((line) => line.includes(":7778") && line.includes("gateway refused")));
});

test("the shell records every connection window and reopens them after the main window connects", () => {
  const read = (file) => fs.readFileSync(path.join(__dirname, "..", file), "utf8").replace(/\r\n/g, "\n");
  const lifecycle = read("window-lifecycle.js");
  assert.match(
    lifecycle,
    /setupWindowContents\(connWin, connectionBackendUrl\);\n\s*connectionWindows\.track\(connWin, \{ backendUrl: connectionBackendUrl, port: connectionPort, path: initialPath \}\);/,
  );
  assert.match(
    lifecycle,
    /createConnectionWindow\(url, windowPort, route, bounds\), url, \{ initialPath: route \},/,
  );

  const main = read("main.js");
  const connected = main.indexOf("if (cleared && !mainWindow.isDestroyed()) await gateway.connect(mainWindow);");
  const restored = main.indexOf("windows.restoreConnectionWindows();");
  assert.ok(connected > 0 && restored > connected, "restored only after the main window connects");
  assert.match(
    main,
    /app\.on\("will-quit", \(\) => \{[^}]*if \(quitIsUserStop\(\)\) windows\.forgetConnectionWindows\(\);\n\}\);/,
  );
});
