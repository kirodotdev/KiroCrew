"use strict";

// The dashboard page of an everyday launch starts beside the gateway: which launches
// have one, what its requests do until the sign-in, and every way the attempt ends.

const { EventEmitter } = require("node:events");
const { before, test } = require("node:test");
const assert = require("node:assert/strict");

const {
  DRAWN_WAIT_MS,
  EARLY_PAGE_MAX_WAIT_MS,
  FADE_MS,
  KEPT_PAGE_CHECK_MS,
  KEPT_PAGE_LOOKS,
  STORE_KEY,
  createEarlyPage,
} = require("../runtime/gateway/early-page");
const { flush } = require("./gateway-supervisor-test-helpers");

const BACKEND = "http://localhost:5476";
const PAGE_ID = 7;
/** What this app's own gateway answers for the page, and the worker keeps of it. */
const SERVED = { text: "<!doctype html><script src=main-1.js>", policy: "default-src 'self'" };
const CACHES = { lastCacheVersion: "1.2.3+1.2.0" };
/** The note the last launch left: *caches* and *page* as `noteKeptPage` writes them. */
const NOTE = { caches: `1.2.3+1.2.0 ${BACKEND}`, page: "e29a" };

async function settle() {
  for (let i = 0; i < 5; i += 1) await flush();
}

/** One launch with every timer held; `events` is what the window showed and loaded.
 *  `loaded` settles the page's load; without it the kept document commits at once. */
function launch({ note = NOTE, caches = CACHES, version = "1.2.3", loaded, spawned = true } = {}) {
  const events = [];
  const log = [];
  const timers = [];
  const values = new Map(Object.entries({ ...caches, ...(note ? { [STORE_KEY]: note } : {}) }));
  const web = { filter: null, listener: null };
  const world = { kept: SERVED, served: SERVED, own: true };
  const app = new EventEmitter();
  const page = Object.assign(new EventEmitter(), {
    id: PAGE_ID,
    isDestroyed: () => false,
    getURL: () => `${BACKEND}/`,
    loadURL: (url) => {
      events.push(`load ${url}`);
      if (!loaded) page.emit("did-navigate", {}, url);
      return loaded || Promise.resolve();
    },
    executeJavaScript: async () => world.kept,
    focus: () => events.push("focus"),
  });
  const window = Object.assign(new EventEmitter(), {
    destroyed: false,
    isDestroyed: () => window.destroyed,
    isFocused: () => true,
    getContentBounds: () => ({ x: 40, y: 50, width: 1280, height: 860 }),
    webContents: page,
    _mcView: { setVisible: (on) => events.push(on ? "page shown" : "page hidden") },
    contentView: {
      addChildView: (view) => { window.splash = view; },
      removeChildView: (view) => { assert.equal(view, window.splash); window.splash = null; },
    },
  });
  class WebContentsView {
    constructor(options) {
      this.options = options;
      this.webContents = {
        isDestroyed: () => false,
        loadFile: async (file, { query }) => { this.file = file; this.query = query; },
        executeJavaScript: async (script) => { events.push(script.includes("'gone'") ? "splash fades" : script); },
        close: () => events.push("splash closed"),
      };
    }

    setBackgroundColor(color) { this.background = color; }

    setBounds(bounds) { this.bounds = bounds; }
  }
  const ipcMain = new EventEmitter();
  const early = createEarlyPage({
    app,
    WebContentsView,
    ipcMain,
    mainWindow: () => window,
    ownGatewayServes: async () => world.own,
    session: {
      fetch: async (url, init) => {
        assert.deepEqual([url, init], [`${BACKEND}/`, { cache: "no-store" }]);
        return { text: async () => world.served.text };
      },
      webRequest: {
        onBeforeRequest(...args) {
          web.listener = args.at(-1);
          web.filter = args.length > 1 ? args[0] : null;
        },
      },
    },
    store: { get: (key, other) => values.get(key) ?? other, set: (key, value) => values.set(key, value), delete: (key) => values.delete(key) },
    backendUrl: BACKEND,
    version,
    paintLoadingScreen: (win) => { assert.equal(win, window); events.push("ordinary splash"); },
    splashPage: () => ({ file: "/app/loading.html", query: { accent: "#123456" } }),
    log: (line) => { log.push(line); },
    setTimeoutFn: (fn, ms) => { const timer = { fn, ms }; timers.push(timer); return timer; },
    clearTimeoutFn: (timer) => { const at = timers.indexOf(timer); if (at >= 0) timers.splice(at, 1); },
  });
  app.emit("web-contents-created", {}, page);
  return {
    app,
    early,
    events,
    log,
    values,
    window,
    web,
    world,
    page,
    ipcMain,
    start: () => early.start(window, { spawned }),
    /** A document of `url` commits in the main window, and the shell looks at it later. */
    async documentLoads(url = `${BACKEND}/`) {
      page.emit("did-navigate", {}, url);
      await settle();
    },
    note: () => values.get(STORE_KEY),
    fire: (ms) => { const at = timers.findIndex((timer) => timer.ms === ms); assert.ok(at >= 0, `no ${ms} ms timer`); timers.splice(at, 1)[0].fn(); },
    pending: () => timers.map(({ ms }) => ms),
    /** What a request got: undefined while it waits. */
    request(path, { from = PAGE_ID, type = "xhr", scheme = "http" } = {}) {
      const seen = { answer: undefined };
      web.listener({ url: `${scheme}://localhost:5476${path}`, webContentsId: from, resourceType: type }, (answer) => { seen.answer = answer; });
      return seen;
    },
  };
}

/** The digest a launch leaves for `SERVED`, which every early start below begins with. */
async function noteOf(world = {}) {
  const run = launch({ note: null });
  Object.assign(run.world, world);
  await run.documentLoads();
  run.fire(KEPT_PAGE_CHECK_MS);
  await settle();
  return run.note();
}
before(async () => { NOTE.page = (await noteOf()).page; });

for (const [name, options] of [
  ["no launch has left a page yet", { note: null }],
  ["another version left it", { note: { ...NOTE, caches: `1.2.2+1.2.0 ${BACKEND}` }, caches: { lastCacheVersion: "1.2.2+1.2.0" } }],
  ["the caches are another gateway's since", { caches: { lastCacheVersion: "1.2.3+1.1.0" } }],
  ["it belongs to another port", { note: { ...NOTE, caches: "1.2.3+1.2.0 http://localhost:5477" } }],
  ["the version names no one build", { version: "", note: null }],
  ["an older build wrote the note", { note: `1.2.3 ${BACKEND}` }],
  ["this app did not start the gateway", { spawned: false }],
]) {
  test(`the page does not start early when ${name}`, () => {
    const run = launch(options);
    assert.equal(run.start(), false);
    assert.deepEqual(run.events, []);
    assert.equal(run.web.listener, null, "no request is watched");
    assert.equal(run.early.waiting(), false);
    assert.equal(run.note(), undefined, "the next launch needs a note of its own");
  });
}

test("the page loads hidden under a splash of its own", () => {
  const run = launch();
  assert.equal(run.start(), true);
  assert.deepEqual(run.events, ["page hidden", `load ${BACKEND}/`]);
  const { splash } = run.window;
  assert.equal(splash.file, "/app/loading.html");
  assert.deepEqual(splash.query, { accent: "#123456", over: "1", status: "Starting gateway…" });
  assert.deepEqual(splash.options.webPreferences, { contextIsolation: true, nodeIntegration: false, sandbox: true });
  assert.equal(splash.background, "#00000000", "its fade shows the page under it, not a colour");
  assert.deepEqual(splash.bounds, { x: 0, y: 0, width: 1280, height: 860 });
  run.window.getContentBounds = () => ({ x: 0, y: 0, width: 900, height: 600 });
  run.window.emit("resize");
  assert.deepEqual(splash.bounds, { x: 0, y: 0, width: 900, height: 600 });
  assert.equal(run.start(), false, "one attempt for each launch");
});

test("before the sign-in the page gets its files and nothing else", () => {
  const run = launch();
  run.start();
  assert.deepEqual(run.web.filter, { urls: [`${BACKEND}/*`, "ws://localhost:5476/*"] });
  assert.deepEqual(run.request("/", { type: "mainFrame" }).answer, { cancel: true }, "the worker's copy answers the document");
  assert.deepEqual(run.request("/assets/index-abc.js", { type: "script" }).answer, {});
  assert.equal(run.request("/api/chat/short-list").answer, undefined);
  assert.equal(run.request("/ws", { type: "webSocket", scheme: "ws" }).answer, undefined);
  assert.equal(run.request("/api/x?next=/assets/").answer, undefined, "only the path decides");
  assert.deepEqual(run.request("/?token=t", { from: 0 }).answer, {}, "the shell's own sign-in is not the page's");
});

test("the sign-in lets the requests go, the chat's own first, and the splash goes once the page has drawn", { timeout: 10_000 }, async () => {
  const run = launch();
  run.start();
  // The page asks once for the font it draws its text in: refused, it stays without.
  const waiting = [
    run.request("/api/chat/short-list"), run.request("/api/a"), run.request("/api/chat/slots/chat-1?limit=100"),
    run.request("/fonts/a.woff2", { type: "font" }),
  ];
  let settled;
  void run.early.whenSettled().then((served) => { settled = served; });
  await settle();
  assert.deepEqual([settled, ...waiting.map(({ answer }) => answer)], Array(5).fill(undefined));

  const done = run.early.signedIn(SERVED);
  await settle();
  assert.deepEqual(waiting.map(({ answer }) => answer), [{}, undefined, {}, {}]);
  assert.equal(run.web.listener, null, "no request is watched any more");
  assert.deepEqual(run.events.slice(2), ["page shown", "focus"]);
  assert.equal(settled, true);

  run.ipcMain.emit("page-drawn", { sender: {} });
  await settle();
  assert.ok(!run.events.includes("splash fades"), "another window's page does not count");
  assert.equal(waiting[1].answer, undefined);
  run.ipcMain.emit("page-drawn", { sender: run.page });
  assert.equal(await done, true);
  assert.deepEqual(waiting[1].answer, {});
  assert.equal(run.events.at(-1), "splash fades");
  assert.ok(run.window.splash);
  run.fire(FADE_MS);
  assert.equal(run.window.splash, null);
  assert.equal(run.events.at(-1), "splash closed");
  assert.deepEqual(run.pending(), [KEPT_PAGE_CHECK_MS], "only the look at the kept page is left");
  assert.equal(run.ipcMain.listenerCount("page-drawn"), 0);
  assert.equal(run.window.listenerCount("resize"), 0);
});

test("a page that does not say it has drawn keeps the splash for a second at most", { timeout: 10_000 }, async () => {
  const run = launch();
  run.start();
  const request = run.request("/api/a");
  const done = run.early.signedIn(SERVED);
  await settle();
  assert.ok(!run.events.includes("splash fades"));
  run.fire(DRAWN_WAIT_MS);
  assert.equal(await done, true);
  assert.deepEqual(request.answer, {});
  assert.equal(run.events.at(-1), "splash fades");
  assert.equal(run.ipcMain.listenerCount("page-drawn"), 0);
});

/** An attempt that ended: its requests are refused and the main view shows the ordinary splash. */
async function assertGivenUp(run, request) {
  assert.deepEqual(request.answer, { cancel: true });
  assert.equal(run.web.listener, null);
  assert.deepEqual(run.events.slice(2), ["ordinary splash", "page shown", "focus", "splash closed"]);
  assert.equal(run.window.splash, null);
  assert.equal(run.early.waiting(), false);
  assert.equal(run.early.whenSettled(), undefined);
  assert.equal(await run.early.signedIn(SERVED), false, "the launch loads the page itself");
  assert.equal(run.early.abandon("again"), false);
}

test("a gateway that takes long ends the attempt", { timeout: 10_000 }, async () => {
  const run = launch();
  run.start();
  const request = run.request("/api/a");
  run.fire(EARLY_PAGE_MAX_WAIT_MS);
  await assertGivenUp(run, request);
});

test("the launch can end the attempt", { timeout: 10_000 }, async () => {
  const run = launch();
  run.start();
  const request = run.request("/api/a");
  const settled = run.early.whenSettled();
  assert.equal(run.early.abandon("no sign-in token"), true);
  assert.equal(await settled, false, "what waited for the gateway hears that the page is gone");
  await assertGivenUp(run, request);
  assert.deepEqual(run.pending(), [KEPT_PAGE_CHECK_MS]);
});

test("a page that is not kept after all ends the attempt", { timeout: 10_000 }, async () => {
  const run = launch({ loaded: Promise.reject(Object.assign(new Error("blocked"), { code: "ERR_BLOCKED_BY_CLIENT" })) });
  run.start();
  const request = run.request("/api/a");
  await settle();
  await assertGivenUp(run, request);
});

for (const [name, served] of [
  ["another text", { ...SERVED, text: `${SERVED.text}<script src=other.js>` }],
  ["another policy", { ...SERVED, policy: "default-src *" }],
]) {
  test(`a gateway that serves a page with ${name} ends the attempt`, { timeout: 10_000 }, async () => {
    const run = launch();
    run.start();
    const request = run.request("/api/a");
    assert.equal(await run.early.signedIn(served), false);
    await assertGivenUp(run, request);
  });
}

/** Settles the page's load by hand: `fail(code)` or `commit()`. */
function slowPage() {
  let fail;
  const loaded = new Promise((_resolve, reject) => { fail = (code) => reject(Object.assign(new Error(code), { code })); });
  const run = launch({ loaded });
  run.start();
  return { run, fail, commit: () => run.page.emit("did-navigate", {}, `${BACKEND}/`) };
}

test("a kept page that fails after the sign-in is loaded by the launch", { timeout: 10_000 }, async () => {
  const { run, fail } = slowPage();
  const request = run.request("/api/a");
  const done = run.early.signedIn(SERVED);
  await settle();
  assert.equal(request.answer, undefined, "nothing goes out for a document that is not there");
  fail("ERR_FAILED");
  assert.equal(await done, false);
  await assertGivenUp(run, request);
});

test("a kept page slower than the sign-in is shown once it is there", { timeout: 10_000 }, async () => {
  const { run, commit } = slowPage();
  const request = run.request("/api/chat/short-list");
  const done = run.early.signedIn(SERVED);
  await settle();
  assert.deepEqual([request.answer, run.events.includes("page shown")], [undefined, false]);
  commit();
  await settle();
  assert.deepEqual([request.answer, run.events.includes("page shown")], [{}, true]);
  run.ipcMain.emit("page-drawn", { sender: run.page });
  assert.equal(await done, true);
});

test("a page that navigates by itself is still there", { timeout: 10_000 }, async () => {
  const { run, fail } = slowPage();
  fail("ERR_ABORTED");
  await settle();
  assert.equal(run.early.waiting(), true);
  const done = run.early.signedIn(SERVED);
  await settle();
  run.ipcMain.emit("page-drawn", { sender: run.page });
  assert.equal(await done, true);
});

test("a window closed meanwhile ends the attempt and touches no view", { timeout: 10_000 }, async () => {
  const run = launch();
  run.start();
  const request = run.request("/api/a");
  run.window.destroyed = true;
  run.window.emit("closed");
  assert.deepEqual(request.answer, { cancel: true });
  assert.deepEqual(run.events.slice(2), ["splash closed"]);
  assert.equal(await run.early.signedIn(SERVED), false);
});

test("a launch whose gateway serves the kept page leaves a note for one more", { timeout: 10_000 }, async () => {
  const run = launch({ note: null });
  await run.documentLoads();
  assert.equal(run.note(), undefined);
  run.fire(KEPT_PAGE_CHECK_MS);
  await settle();
  assert.deepEqual(run.note(), NOTE);
  assert.deepEqual(run.log, []);
  assert.match(NOTE.page, /^[0-9a-f]{64}$/);
  assert.notEqual((await noteOf({ kept: { ...SERVED, policy: "default-src *" } })).page, NOTE.page);
});

// The worker keeps the document of whoever answered last: a Remote Crew forwarded to this
// port, a gateway of another version, a program that held the port for a moment.
for (const [name, world, caches, line] of [
  ["another gateway answers", { own: false }, CACHES, /not proven to be this app's/],
  ["the worker keeps another document than the gateway serves", { kept: { ...SERVED, text: "<!doctype html>other" } }, CACHES, /another page/],
  ["no worker is in charge", { kept: null }, CACHES, /no worker keeps the page/],
  ["the caches are another version's", {}, { lastCacheVersion: "1.2.2+1.2.0" }, /not this version's/],
]) {
  test(`no page is noted when ${name}, and the log says so`, { timeout: 10_000 }, async () => {
    const run = launch({ note: null, caches });
    Object.assign(run.world, world);
    await run.documentLoads();
    for (let looks = 0; looks < KEPT_PAGE_LOOKS && run.pending().length; looks += 1) {
      assert.deepEqual(run.log, []);
      run.fire(KEPT_PAGE_CHECK_MS);
      await settle();
    }
    assert.deepEqual([run.note(), run.pending()], [undefined, []]);
    assert.equal(run.log.length, 1);
    assert.match(run.log[0], line);
  });
}

test("a worker that takes charge after the first look is seen by the next one", { timeout: 10_000 }, async () => {
  const run = launch({ note: null });
  run.world.kept = null;
  await run.documentLoads();
  run.fire(KEPT_PAGE_CHECK_MS);
  await settle();
  run.world.kept = SERVED;
  run.fire(KEPT_PAGE_CHECK_MS);
  await settle();
  assert.deepEqual([run.note(), run.log], [NOTE, []]);
});

test("a look that a new document overtakes notes nothing", { timeout: 10_000 }, async () => {
  const run = launch({ note: null });
  await run.documentLoads();
  let answer;
  Object.defineProperty(run.world, "own", { get: () => new Promise((resolve) => { answer = resolve; }) });
  run.fire(KEPT_PAGE_CHECK_MS);
  await settle();
  await run.documentLoads();
  answer(true);
  await settle();
  assert.equal(run.note(), undefined, "that document can be another gateway's");
  assert.deepEqual(run.pending(), [KEPT_PAGE_CHECK_MS]);
});

test("any new document of this address takes the note away until it is looked at", { timeout: 10_000 }, async () => {
  const run = launch();
  await run.documentLoads("http://localhost:5477/");
  await run.documentLoads("file:///app/loading.html");
  assert.deepEqual([run.note(), run.pending()], [NOTE, []], "another address changes nothing here");

  const popout = new EventEmitter();
  run.app.emit("web-contents-created", {}, popout);
  popout.emit("did-navigate", {}, `${BACKEND}/popout/chat`);
  assert.equal(run.note(), undefined);
  popout.emit("did-navigate", {}, `${BACKEND}/popout/chat`);
  assert.deepEqual(run.pending(), [KEPT_PAGE_CHECK_MS], "one look for all of them");
  run.world.own = false;
  run.fire(KEPT_PAGE_CHECK_MS);
  await settle();
  assert.equal(run.note(), undefined);
});

test("a window that shows another page notes nothing, and a source checkout does not look", { timeout: 10_000 }, async () => {
  const run = launch({ note: null });
  await run.documentLoads();
  run.page.getURL = () => "file:///app/token-prompt.html";
  run.fire(KEPT_PAGE_CHECK_MS);
  await settle();
  assert.equal(run.note(), undefined);

  const source = launch({ note: null, version: "" });
  await source.documentLoads();
  assert.deepEqual(source.pending(), []);
});

test("a gateway that is gone when the page is looked at leaves no note", { timeout: 10_000 }, async () => {
  const run = launch({ note: null });
  await run.documentLoads();
  Object.defineProperty(run.world, "served", { get() { throw new TypeError("Failed to fetch"); } });
  run.fire(KEPT_PAGE_CHECK_MS);
  await settle();
  assert.equal(run.note(), undefined);
  assert.match(run.log[0], /no answer: Failed to fetch/);
});
