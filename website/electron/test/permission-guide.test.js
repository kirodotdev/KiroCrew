"use strict";

// The permission guide (runtime/permission-guide/): the small window that holds
// this app's tile under System Settings' window after an Allow. Where it sits,
// when it closes, how its window is made, and the three channels its page uses.
// Electron, the clock and the timers are fakes: nothing here opens a window,
// reads a grant or touches System Settings.

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const { BACKEND_URL, BOUNDED, fakeBrowserWindowClass, fakeWebContents, loadPreload } = require("./desktop-agent-test-helpers");
const {
  init,
  bundlePathOf,
  bundleNameOf,
  GRANT_CHANGED_CHANNEL,
  HANDOFF_STAGE_CHANNEL,
  HANDOFF_TAKE_UP_MS,
  TILE_ICON_PX,
} = require("../runtime/permission-guide/index");
const { createGuideWindow, FRAME_PATH, GUIDE_PATH, GUIDE_TITLE } = require("../runtime/permission-guide/guide-window");
const { guideBounds, fallbackBounds, validFrame, GUIDE_SIZE, GUIDE_GAP, FALLBACK_MARGIN } = require(
  "../runtime/permission-guide/placement",
);
const {
  startGuideSession,
  FRAME_POLL_MS,
  GRANT_POLL_MS,
  FALLBACK_MS,
  SETTINGS_GONE_MS,
  MAX_LIFE_MS,
} = require("../runtime/permission-guide/session");
const {
  DRAG_CHANNEL,
  TILE_CHANNEL,
  CLOSE_CHANNEL,
  HANDOFF_CHANNEL,
  HANDOFF_TAKE_CHANNEL,
  HANDOFF_ANSWER_CHANNEL,
  MAX_HANDOFF_PROMPTS,
  MAX_HANDOFF_PROMPT_CHARS,
  handoffPrompts,
} = require("../runtime/permission-guide/ipc");

const ROOT = path.join(__dirname, "..");
const MAIN_SOURCE = fs.readFileSync(path.join(ROOT, "main.js"), "utf8");
const PACKAGE = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));

const EXE = "/Applications/Kiro Crew.app/Contents/MacOS/Kiro Crew";
const BUNDLE = "/Applications/Kiro Crew.app";
const WORK_AREA = Object.freeze({ x: 0, y: 25, width: 1440, height: 875 });
const SETTINGS = Object.freeze({ x: 200, y: 100, width: 720, height: 560 });
const MISSING = Object.freeze({ accessibility: "missing", screen_recording: "missing" });
/** The sizes Electron 44's `app.getFileIcon` has on macOS; `large` aborts the process there. */
const MACOS_FILE_ICON_SIZES = new Set(["small", "normal"]);

/** Every promise callback queued so far has run. */
const flush = () => new Promise((resolve) => setImmediate(resolve));

/**
 * Timers on a clock the test moves: `advance(ms)` fires every timer due in
 * that span in time order (ties in the order they were set), letting the
 * promises each one starts settle before the next.
 */
function fakeClock() {
  let t = 0;
  let seq = 0;
  const jobs = new Map();
  const set = (fn, ms, every) => {
    seq += 1;
    jobs.set(seq, { at: t + ms, every, fn });
    return seq;
  };
  const timers = {
    setInterval: (fn, ms) => set(fn, ms, ms),
    clearInterval: (id) => jobs.delete(id),
    setTimeout: (fn, ms) => set(fn, ms, 0),
    clearTimeout: (id) => jobs.delete(id),
  };
  async function advance(ms) {
    const until = t + ms;
    for (;;) {
      let next = null;
      for (const [id, job] of jobs) {
        if (job.at > until) continue;
        if (!next || job.at < next.job.at || (job.at === next.job.at && id < next.id)) next = { id, job };
      }
      if (!next) break;
      t = next.job.at;
      if (next.job.every) next.job.at += next.job.every;
      else jobs.delete(next.id);
      next.job.fn();
      await flush();
    }
    t = until;
    await flush();
  }
  return { timers, now: () => t, advance, pending: () => jobs.size };
}

function fakeIpcMain() {
  const listeners = new Map();
  const handlers = new Map();
  return {
    listeners,
    handlers,
    on: (channel, fn) => listeners.set(channel, fn),
    handle: (channel, fn) => handlers.set(channel, fn),
    removeAllListeners: (channel) => listeners.delete(channel),
    removeHandler: (channel) => handlers.delete(channel),
  };
}

/** A window class whose contents answer the gateway's frame read with `frameFor()`. */
function guideWindowClass(gateway) {
  const { FakeBrowserWindow, made } = fakeBrowserWindowClass();
  class GuideWindow extends FakeBrowserWindow {
    constructor(options) {
      super(options);
      const wc = this.webContents;
      wc.drags = [];
      wc.startDrag = (item) => wc.drags.push(item);
      wc.session.fetch = async (url, init) => {
        wc.fetches.push(url);
        if (new URL(url).pathname === FRAME_PATH) return gateway.answer(url, init);
        return { arrayBuffer: async () => new ArrayBuffer(0) };
      };
    }
  }
  return { GuideWindow, made };
}

/** The gateway's frame route: `frame` is the next answer's frame (or a function of the read count). */
function fakeFrameRoute() {
  const route = {
    frame: null,
    ok: true,
    reads: [],
    answer(url, init) {
      route.reads.push({ url, init });
      if (route.fails) throw new TypeError("fetch failed");
      const frame = typeof route.frame === "function" ? route.frame(route.reads.length) : route.frame;
      const json = async () => {
        if (route.badJson) throw new SyntaxError("Unexpected token");
        return route.body !== undefined ? route.body : { frame };
      };
      return { ok: route.ok, status: route.ok ? 200 : 503, json };
    },
  };
  return route;
}

/** An image double; `source` names where it came from, and survives a resize. */
function fakeImage(source, { empty = false } = {}) {
  return {
    source,
    isEmpty: () => empty,
    toDataURL: () => `data:image/png;base64,${source}`,
    resize: (size) => fakeImage(`${source}@${size.width}`, { empty }),
  };
}

/** What one icon source does: answers an image, an empty one, or fails. */
function iconAnswer(how, source) {
  if (how === "throws") throw new Error(`${source} unreadable`);
  return fakeImage(source, { empty: how === "empty" });
}

function harness({
  platform = "darwin",
  exe = EXE,
  state = () => MISSING,
  local = true,
  thumbnail = "ok",
  fileIcon = "ok",
  shipped = "ok",
} = {}) {
  const clock = fakeClock();
  const route = fakeFrameRoute();
  const { GuideWindow, made } = guideWindowClass(route);
  const ipcMain = fakeIpcMain();
  const lines = [];
  const admitted = [];
  const released = [];
  const iconReads = [];
  const screenCalls = [];
  const display = { workArea: WORK_AREA };
  // The main window's dashboard, which the guide's hand-off reaches; `h.main` may be replaced.
  const mainWindow = { contents: fakeWebContents(), shown: 0 };
  const app = {
    getPath(name) {
      if (name !== "exe") throw new Error(`unexpected path ${name}`);
      if (exe instanceof Error) throw exe;
      return exe;
    },
    async getFileIcon(file, options) {
      iconReads.push(["getFileIcon", file, options]);
      // Electron 44 on macOS: Chromium's icon loader stops the whole process on any other size.
      if (platform === "darwin" && !MACOS_FILE_ICON_SIZES.has(options && options.size)) {
        throw new Error(`getFileIcon ${JSON.stringify(options)} aborts the process on macOS`);
      }
      return iconAnswer(fileIcon, "fileicon");
    },
  };
  const nativeImage = {
    async createThumbnailFromPath(file, size) {
      iconReads.push(["thumbnail", file, size]);
      return iconAnswer(thumbnail, "thumbnail");
    },
    createFromPath(file) {
      iconReads.push(["shipped", file]);
      return iconAnswer(shipped, "shipped");
    },
  };
  const screen = {
    getCursorScreenPoint: () => ({ x: 700, y: 400 }),
    getDisplayNearestPoint(point) {
      screenCalls.push(["nearest", point]);
      return { workArea: display.workArea };
    },
    getDisplayMatching(rect) {
      screenCalls.push(["matching", rect]);
      return { workArea: display.workArea };
    },
  };
  const guide = init({
    electron: { ipcMain, BrowserWindow: GuideWindow, screen, nativeImage },
    app,
    platform,
    backendUrl: BACKEND_URL,
    preloadPath: "/bundle/preload.js",
    mintLocalToken: async () => "tok-1",
    admitLocalSurface: (wc, win) => {
      admitted.push([wc, win]);
      return () => released.push(win);
    },
    isLocalSurface: () => local,
    readState: () => state(),
    mainContents: () => mainWindow.contents,
    showMainWindow: () => {
      mainWindow.shown += 1;
    },
    log: (line) => lines.push(line),
    timers: clock.timers,
    now: clock.now,
    shippedIconPath: "/bundle/icon.png",
  });
  const current = () => made.at(-1);
  const fromGuide = (win = current()) => ({ sender: win.webContents, senderFrame: win.webContents.mainFrame });
  const fromMain = (contents = mainWindow.contents) => ({ sender: contents, senderFrame: contents.mainFrame });
  return {
    guide,
    clock,
    route,
    made,
    ipcMain,
    lines,
    admitted,
    released,
    iconReads,
    screenCalls,
    display,
    current,
    fromGuide,
    drag: (event, ...args) => ipcMain.listeners.get(DRAG_CHANNEL)(event, ...args),
    tile: (event) => ipcMain.handlers.get(TILE_CHANNEL)(event),
    closeFrom: (event) => ipcMain.listeners.get(CLOSE_CHANNEL)(event),
    handoff: (event, value) => ipcMain.handlers.get(HANDOFF_CHANNEL)(event, value),
    take: (event, id) => ipcMain.handlers.get(HANDOFF_TAKE_CHANNEL)(event, id),
    answer: (event, id, staged) => ipcMain.listeners.get(HANDOFF_ANSWER_CHANNEL)(event, id, staged),
    fromMain,
    /** The request the newest hand-off sent the main window. */
    request: () => mainWindow.contents.sent.filter(([channel]) => channel === HANDOFF_STAGE_CHANNEL).at(-1)?.[1],
    mainWindow,
  };
}

/** `promise`'s value once it settled, or `pending` while it has not. */
async function stateOf(promise) {
  const pending = Symbol("pending");
  let value = pending;
  promise.then((v) => {
    value = v;
  });
  await flush();
  return value === pending ? "pending" : value;
}

// ── placement ──

test("the guide sits a gap below System Settings, centered under its app list", () => {
  const bounds = guideBounds(SETTINGS, WORK_AREA);
  assert.deepEqual(bounds, {
    x: Math.round(SETTINGS.x + (SETTINGS.width * 2) / 3 - GUIDE_SIZE.width / 2),
    y: SETTINGS.y + SETTINGS.height + GUIDE_GAP,
    width: GUIDE_SIZE.width,
    height: GUIDE_SIZE.height,
  });
});

test("with no room below the window the guide sits inside its bottom margin", () => {
  const tall = { x: 200, y: 25, width: 720, height: 860 };
  const bounds = guideBounds(tall, WORK_AREA);
  assert.equal(bounds.y, tall.y + tall.height - GUIDE_GAP - GUIDE_SIZE.height);
  assert.ok(bounds.y + bounds.height <= WORK_AREA.y + WORK_AREA.height);
});

test("the guide stays on the work area when the window hangs off its edge", () => {
  const right = guideBounds({ x: 1300, y: 100, width: 720, height: 400 }, WORK_AREA);
  assert.equal(right.x, WORK_AREA.x + WORK_AREA.width - GUIDE_SIZE.width);
  const left = guideBounds({ x: -900, y: 100, width: 720, height: 400 }, WORK_AREA);
  assert.equal(left.x, WORK_AREA.x);
});

test("with no frame the guide sits at the bottom center of the work area", () => {
  assert.deepEqual(fallbackBounds(WORK_AREA), {
    x: WORK_AREA.x + (WORK_AREA.width - GUIDE_SIZE.width) / 2,
    y: WORK_AREA.y + WORK_AREA.height - FALLBACK_MARGIN - GUIDE_SIZE.height,
    width: GUIDE_SIZE.width,
    height: GUIDE_SIZE.height,
  });
});

test("only a finite frame with a positive size counts as a frame", () => {
  assert.deepEqual(validFrame({ x: -10, y: 0, width: 5, height: 6, extra: 1 }), { x: -10, y: 0, width: 5, height: 6 });
  for (const value of [
    null,
    undefined,
    "frame",
    {},
    { x: 0, y: 0, width: 0, height: 10 },
    { x: 0, y: 0, width: 10, height: -1 },
    { x: Number.NaN, y: 0, width: 10, height: 10 },
    { x: 0, y: Infinity, width: 10, height: 10 },
    { x: "0", y: 0, width: 10, height: 10 },
  ]) {
    assert.equal(validFrame(value), null, JSON.stringify(value));
  }
});

// ── the session's rules ──

/**
 * One session on the fake clock. `frames(now, reads)` answers each frame read:
 * a frame, null (no window), undefined (no answer), or a promise of one.
 * `states(now)` answers each reading of the grants.
 */
function sessionHarness({ grant = "accessibility", frames = () => null, states = () => MISSING } = {}) {
  const clock = fakeClock();
  const placed = [];
  const fallbacks = [];
  const ends = [];
  const changes = [];
  let reads = 0;
  const run = startGuideSession({
    grant,
    readFrame: async () => {
      reads += 1;
      return frames(clock.now(), reads);
    },
    readState: () => states(clock.now()),
    onState: (state) => changes.push([clock.now(), state]),
    onFrame: (frame) => placed.push([clock.now(), frame]),
    onFallback: () => fallbacks.push(clock.now()),
    onEnd: (reason) => ends.push([clock.now(), reason]),
    timers: clock.timers,
    now: clock.now,
  });
  return { clock, run, placed, fallbacks, ends, changes, reads: () => reads };
}

/** A frame read that answers `value` once `ms` pass on `clock`. */
const answerAfter = (clock, ms, value) => new Promise((resolve) => clock.timers.setTimeout(() => resolve(value), ms));

test("the first frame read goes out at once and places the guide", async () => {
  const h = sessionHarness({ frames: () => SETTINGS });
  await flush();
  assert.equal(h.reads(), 1);
  assert.deepEqual(h.placed, [[0, SETTINGS]]);
  await h.clock.advance(FRAME_POLL_MS);
  assert.equal(h.reads(), 2);
});

test("with no frame for three seconds the guide shows at its fallback, and moves once a frame arrives", async () => {
  let window = null;
  const h = sessionHarness({ frames: () => window });
  await h.clock.advance(FALLBACK_MS - 1);
  assert.deepEqual(h.fallbacks, []);
  await h.clock.advance(1);
  assert.deepEqual(h.fallbacks, [FALLBACK_MS]);
  assert.deepEqual(h.ends, [], "no frame before any frame never closes the guide");
  window = SETTINGS;
  await h.clock.advance(FRAME_POLL_MS);
  assert.equal(h.placed.length, 1);
  assert.deepEqual(h.placed[0][1], SETTINGS);
  await h.clock.advance(FALLBACK_MS);
  assert.deepEqual(h.fallbacks, [FALLBACK_MS], "the fallback shows once");
});

test("a frame inside the first three seconds means no fallback", async () => {
  const h = sessionHarness({ frames: (now) => (now >= 1000 ? SETTINGS : null) });
  await h.clock.advance(FALLBACK_MS * 2);
  assert.deepEqual(h.fallbacks, []);
  assert.ok(h.placed.length > 0);
});

test("the guide closes once the grant reads granted", async () => {
  const h = sessionHarness({
    frames: () => SETTINGS,
    states: (now) => ({ accessibility: now >= 2000 ? "granted" : "missing", screen_recording: "missing" }),
  });
  await h.clock.advance(1999);
  assert.deepEqual(h.ends, []);
  await h.clock.advance(GRANT_POLL_MS);
  assert.deepEqual(h.ends, [[2000, "granted"]]);
  assert.equal(h.clock.pending(), 0, "every timer stops");
});

test("a Screen Recording guide closes once that grant reads restart, and not for the other grant", async () => {
  const h = sessionHarness({
    grant: "screen_recording",
    frames: () => SETTINGS,
    states: (now) => ({ accessibility: "granted", screen_recording: now >= 1500 ? "restart" : "missing" }),
  });
  await h.clock.advance(1499);
  assert.deepEqual(h.ends, [], "Accessibility on does not close a Screen Recording guide");
  await h.clock.advance(1);
  assert.deepEqual(h.ends, [[1500, "granted"]]);
});

test("each change in the readings goes to onState once, from the readings at the start", async () => {
  let state = MISSING;
  const h = sessionHarness({ frames: () => SETTINGS, states: () => state });
  await h.clock.advance(GRANT_POLL_MS * 3);
  assert.deepEqual(h.changes, [], "readings that never change send nothing");
  state = { accessibility: "missing", screen_recording: "granted" };
  await h.clock.advance(GRANT_POLL_MS * 3);
  assert.deepEqual(h.changes, [[GRANT_POLL_MS * 4, state]]);
  state = { accessibility: "granted", screen_recording: "granted" };
  await h.clock.advance(GRANT_POLL_MS);
  assert.deepEqual(h.changes.at(-1), [GRANT_POLL_MS * 7, state], "the change that closes the guide is sent first");
  assert.deepEqual(h.ends, [[GRANT_POLL_MS * 7, "granted"]]);
  assert.equal(h.changes.length, 2);
});

test("readings that cannot be read change nothing and close nothing", async () => {
  let broken = false;
  const h = sessionHarness({
    frames: () => SETTINGS,
    states: () => {
      if (broken) throw new Error("no reading");
      return MISSING;
    },
  });
  broken = true;
  await h.clock.advance(GRANT_POLL_MS * 4);
  assert.deepEqual([h.changes, h.ends], [[], []]);
});

test("the guide closes a second after the gateway first answers no window, and not before", async () => {
  const goneAt = 2000;
  const h = sessionHarness({ frames: (now) => (now < goneAt ? SETTINGS : null) });
  await h.clock.advance(goneAt);
  assert.deepEqual(h.ends, []);
  await h.clock.advance(SETTINGS_GONE_MS - 1);
  assert.deepEqual(h.ends, [], "less than a second of no window keeps it open");
  await h.clock.advance(1);
  assert.deepEqual(h.ends, [[goneAt + SETTINGS_GONE_MS, "settings_gone"]]);
  assert.equal(h.clock.pending(), 0);
});

test("a frame between two answers of no window starts the second again", async () => {
  // No window from 1000 ms, a frame again at 1500 ms, then no window from 1750 ms.
  const h = sessionHarness({ frames: (now) => (now < 1000 || (now >= 1500 && now < 1750) ? SETTINGS : null) });
  await h.clock.advance(1000 + SETTINGS_GONE_MS);
  assert.deepEqual(h.ends, [], "the frame at 1500 ms reset the count");
  await h.clock.advance(1750 + SETTINGS_GONE_MS - 1 - h.clock.now());
  assert.deepEqual(h.ends, []);
  await h.clock.advance(1);
  assert.deepEqual(h.ends, [[1750 + SETTINGS_GONE_MS, "settings_gone"]]);
});

test("a frame read that hangs for a second after a frame leaves the guide where it is", async () => {
  const h = sessionHarness({
    frames: (now, reads) => (reads === 2 ? answerAfter(h.clock, 1000, undefined) : SETTINGS),
  });
  await flush();
  assert.equal(h.placed.length, 1);
  await h.clock.advance(FRAME_POLL_MS + 1000);
  assert.deepEqual(h.ends, [], "a read with no answer is not System Settings gone");
  const placed = h.placed.length;
  await h.clock.advance(FRAME_POLL_MS);
  assert.equal(h.placed.length, placed + 1, "the next frame places it again");
  await h.clock.advance(5000);
  assert.deepEqual(h.ends, []);
});

test("only the gateway's answers of no window count toward the second, never a read with no answer", async () => {
  // A frame at once; no answer for three seconds; then no window.
  const h = sessionHarness({
    frames: (now) => {
      if (now === 0) return SETTINGS;
      return now < 3000 ? undefined : null;
    },
  });
  await h.clock.advance(3000);
  assert.deepEqual(h.ends, [], "the first answer of no window, long after the frame, does not close it");
  await h.clock.advance(SETTINGS_GONE_MS - 1);
  assert.deepEqual(h.ends, []);
  await h.clock.advance(1);
  assert.deepEqual(h.ends, [[3000 + SETTINGS_GONE_MS, "settings_gone"]]);
});

test("a frame that comes back inside the second keeps the guide open", async () => {
  const h = sessionHarness({ frames: (now) => (now >= 1000 && now < 1500 ? null : SETTINGS) });
  await h.clock.advance(5000);
  assert.deepEqual(h.ends, []);
});

test("the guide closes ten minutes after it opened", async () => {
  const h = sessionHarness({ frames: () => SETTINGS });
  await h.clock.advance(MAX_LIFE_MS - 1);
  assert.deepEqual(h.ends, []);
  await h.clock.advance(1);
  assert.deepEqual(h.ends, [[MAX_LIFE_MS, "expired"]]);
});

test("a session ends once, and reads nothing after", async () => {
  const h = sessionHarness({ frames: () => SETTINGS });
  await flush();
  h.run.end("closed");
  h.run.end("replaced");
  assert.deepEqual(h.ends, [[0, "closed"]]);
  assert.equal(h.run.ended(), true);
  const reads = h.reads();
  await h.clock.advance(MAX_LIFE_MS);
  assert.equal(h.reads(), reads);
  assert.equal(h.clock.pending(), 0);
});

test("a frame read still out holds off the next one", async () => {
  const clock = fakeClock();
  const pending = [];
  startGuideSession({
    grant: "screen_recording",
    readFrame: () => new Promise((resolve) => pending.push(resolve)),
    readState: () => MISSING,
    onFrame: () => {},
    onFallback: () => {},
    onEnd: () => {},
    timers: clock.timers,
    now: clock.now,
  });
  await clock.advance(FRAME_POLL_MS * 4);
  assert.equal(pending.length, 1);
  pending[0](null);
  await flush();
  await clock.advance(FRAME_POLL_MS);
  assert.equal(pending.length, 2);
});

test("a frame read that throws or rejects is a read with no answer", async () => {
  for (const fail of [() => { throw new Error("boom"); }, () => Promise.reject(new Error("boom"))]) {
    const clock = fakeClock();
    const ends = [];
    const fallbacks = [];
    startGuideSession({
      grant: "accessibility",
      readFrame: fail,
      readState: () => MISSING,
      onFrame: () => assert.fail("no frame was read"),
      onFallback: () => fallbacks.push(clock.now()),
      onEnd: (reason) => ends.push(reason),
      timers: clock.timers,
      now: clock.now,
    });
    await clock.advance(FALLBACK_MS);
    assert.deepEqual([fallbacks, ends], [[FALLBACK_MS], []]);
  }
  // After a frame, failures for longer than a second still close nothing.
  let reads = 0;
  const clock = fakeClock();
  const ends = [];
  startGuideSession({
    grant: "accessibility",
    readFrame: () => {
      reads += 1;
      if (reads === 1) return SETTINGS;
      return reads % 2 ? Promise.reject(new Error("boom")) : (() => { throw new Error("boom"); })();
    },
    readState: () => MISSING,
    onFrame: () => {},
    onFallback: () => {},
    onEnd: (reason) => ends.push(reason),
    timers: clock.timers,
    now: clock.now,
  });
  await clock.advance(SETTINGS_GONE_MS * 5);
  assert.deepEqual(ends, []);
});

// ── the window ──

test("the guide never takes the keyboard, and its first click still reaches the page", () => {
  const h = harness();
  h.guide.show("screen_recording");
  const { focusable, acceptFirstMouse } = h.current().options;
  assert.deepEqual([focusable, acceptFirstMouse], [false, true]);
});

test("the guide is a floating panel shown without activating the app", async () => {
  const h = harness();
  h.route.frame = SETTINGS;
  assert.equal(h.guide.show("accessibility"), true);
  await flush();
  const win = h.current();
  const o = win.options;
  assert.equal(o.type, "panel");
  assert.equal(o.title, GUIDE_TITLE);
  assert.deepEqual(
    [o.show, o.frame, o.alwaysOnTop, o.resizable, o.minimizable, o.maximizable, o.fullscreenable, o.skipTaskbar],
    [false, false, true, false, false, false, false, true],
  );
  assert.deepEqual([o.width, o.height], [GUIDE_SIZE.width, GUIDE_SIZE.height]);
  assert.deepEqual(o.webPreferences, {
    preload: "/bundle/preload.js",
    contextIsolation: true,
    nodeIntegration: false,
    backgroundThrottling: false,
  });
  assert.deepEqual(win.calls[0], ["setAlwaysOnTop", true, "floating"]);
  const shows = win.calls.filter(([name]) => name === "showInactive" || name === "show" || name === "focus");
  assert.deepEqual(shows, [["showInactive"]]);
  assert.deepEqual(win.getBounds(), guideBounds(SETTINGS, WORK_AREA));
  assert.deepEqual(h.screenCalls[0], ["matching", SETTINGS]);
});

test("the guide holds its page at the zoom the page has, and follows it", async () => {
  const h = harness();
  h.route.frame = SETTINGS;
  h.guide.show("accessibility");
  h.current().webContents.zoom = 1.5;
  await flush();
  assert.deepEqual(h.current().getBounds(), guideBounds(SETTINGS, WORK_AREA, { width: 450, height: 222 }));
});

test("the guide at its fallback takes the page's new size on the display it is on, and stays put otherwise", async () => {
  const h = harness();
  h.guide.show("accessibility");
  await h.clock.advance(FALLBACK_MS);
  assert.deepEqual(h.current().getBounds(), fallbackBounds(WORK_AREA));
  const asked = () => h.screenCalls.filter(([how]) => how === "nearest").length;
  const before = asked();
  // The display took another resolution meanwhile.
  h.display.workArea = { x: 0, y: 25, width: 2560, height: 1390 };
  const at = h.current().getBounds();
  h.current().webContents.zoom = 1.5;
  await h.clock.advance(FRAME_POLL_MS);
  assert.deepEqual(h.current().getBounds(), fallbackBounds(h.display.workArea, { width: 450, height: 222 }));
  assert.deepEqual(h.screenCalls.at(-1), ["matching", at]);
  const moves = h.current().calls.length;
  await h.clock.advance(FRAME_POLL_MS * 4);
  assert.equal(h.current().calls.length, moves);
  assert.equal(asked(), before, "not the display the pointer is on now");
});

test("the guide's title stays its own whatever the page sets", () => {
  const h = harness();
  h.guide.show("accessibility");
  let prevented = false;
  h.current().emit("page-title-updated", { preventDefault: () => { prevented = true; } });
  assert.equal(prevented, true);
});

test("the guide loads its own route, signed in, and its top frame stays on the dashboard", async () => {
  const h = harness();
  h.guide.show("screen_recording");
  const win = h.current();
  const loaded = await win.webContents.loaded;
  assert.equal(loaded, `${BACKEND_URL}${GUIDE_PATH}?grant=screen_recording`);
  assert.ok(win.webContents.fetches.some((url) => url.includes("token=tok-1") && url.includes(GUIDE_PATH)));
  assert.equal(win.webContents.windowOpenHandler().action, "deny");
  const navigate = (url) => {
    let prevented = false;
    win.webContents.emit("will-navigate", { preventDefault: () => { prevented = true; } }, url);
    return prevented;
  };
  assert.equal(navigate(`${BACKEND_URL}/desktop-agent/guide?grant=accessibility`), false);
  assert.equal(navigate("https://example.com/"), true);
  assert.equal(navigate("file:///etc/hosts"), true);
  const redirect = (url, isMainFrame) => {
    let prevented = false;
    win.webContents.emit("will-redirect", { url, isMainFrame, preventDefault: () => { prevented = true; } }, url);
    return prevented;
  };
  assert.equal(redirect(`${BACKEND_URL}/desktop-agent/guide?grant=accessibility`, true), false);
  assert.equal(redirect("https://example.com/", true), true);
  assert.equal(redirect("https://example.com/", undefined), true);
  // A framed page's own server redirect is the frame's, as in the dashboard window.
  assert.equal(redirect("https://example.com/", false), false);
});

test("the guide's page sees a local gateway only when the window facade says so", () => {
  for (const local of [true, false]) {
    const h = harness({ local });
    h.guide.show("accessibility");
    assert.equal(h.current().webContents.askSync("dashboard:is-remote-gateway"), !local);
    assert.equal(h.current().webContents.askSync("dashboard:linux-frameless"), false, "the preload's sync ask is answered, so it never blocks");
  }
});

test("the guide's contents are admitted as a local surface and released when it closes", () => {
  const h = harness();
  h.guide.show("accessibility");
  const win = h.current();
  assert.deepEqual(h.admitted, [[win.webContents, win]]);
  h.guide.close();
  assert.deepEqual(h.released, [win]);
  assert.equal(win.isDestroyed(), true);
});

test("one guide shows at a time: a second Allow replaces the first", async () => {
  const h = harness();
  h.route.frame = SETTINGS;
  h.guide.show("accessibility");
  const first = h.current();
  h.guide.show("screen_recording");
  const second = h.current();
  assert.notEqual(first, second);
  assert.equal(first.isDestroyed(), true);
  assert.equal(second.isDestroyed(), false);
  assert.ok(h.lines.includes("permission guide: closed (replaced)"));
  await h.clock.advance(FRAME_POLL_MS * 4);
  assert.equal(second.isDestroyed(), false, "the first window going away does not close the second");
  assert.equal(h.guide.isGuideContents(first.webContents), false);
  assert.equal(h.guide.isGuideContents(second.webContents), true);
  assert.equal(h.made.length, 2);
});

test("the window closes when its session ends", async () => {
  let state = MISSING;
  const h = harness({ state: () => state });
  h.route.frame = SETTINGS;
  h.guide.show("accessibility");
  const win = h.current();
  await h.clock.advance(GRANT_POLL_MS);
  assert.equal(win.isDestroyed(), false);
  state = { ...MISSING, accessibility: "granted" };
  await h.clock.advance(GRANT_POLL_MS);
  assert.equal(win.isDestroyed(), true);
  assert.ok(h.lines.includes("permission guide: closed (granted)"));
  assert.equal(h.clock.pending(), 0);
});

// ── the readings, to the document that asked ──

test("while the guide shows, each change in the readings goes to the document that asked", async () => {
  let state = MISSING;
  const h = harness({ state: () => state });
  const asker = fakeWebContents();
  h.route.frame = SETTINGS;
  h.guide.show("accessibility", asker);
  await h.clock.advance(GRANT_POLL_MS * 2);
  assert.deepEqual(asker.sent, [], "unchanged readings send nothing");
  state = { accessibility: "missing", screen_recording: "granted" };
  await h.clock.advance(GRANT_POLL_MS);
  assert.deepEqual(asker.sent, [[GRANT_CHANGED_CHANNEL, state]]);
  state = { accessibility: "granted", screen_recording: "granted" };
  await h.clock.advance(GRANT_POLL_MS);
  assert.deepEqual(asker.sent.at(-1), [GRANT_CHANGED_CHANNEL, state], "the change that closes the guide is sent");
  assert.equal(h.current().isDestroyed(), true);
  state = MISSING;
  await h.clock.advance(GRANT_POLL_MS * 4);
  assert.equal(asker.sent.length, 2, "nothing is sent once the guide closed");
  assert.equal(GRANT_CHANGED_CHANNEL, "computer-use:grant-changed");
});

test("a change goes nowhere once the asker is gone or shows another origin", async () => {
  for (const setup of [
    (asker) => { asker.destroyed = true; },
    (asker) => { asker.url = "https://example.com/"; },
    (asker) => { asker.send = () => { throw new Error("gone"); }; },
  ]) {
    let state = MISSING;
    const h = harness({ state: () => state });
    const asker = fakeWebContents();
    setup(asker);
    h.guide.show("accessibility", asker);
    state = { ...MISSING, screen_recording: "granted" };
    await h.clock.advance(GRANT_POLL_MS);
    assert.deepEqual(asker.sent, []);
    assert.equal(h.current().isDestroyed(), false, "the guide carries on");
  }
  let state = MISSING;
  const h = harness({ state: () => state });
  h.guide.show("accessibility");
  state = { ...MISSING, screen_recording: "granted" };
  await h.clock.advance(GRANT_POLL_MS);
  assert.equal(h.current().isDestroyed(), false, "a guide with no asker carries on");
});

test("a guide window that goes away on its own ends its session", async () => {
  const h = harness();
  h.guide.show("accessibility");
  const win = h.current();
  win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  assert.equal(win.isDestroyed(), true);
  assert.ok(h.lines.includes("permission guide: closed (closed)"));
  assert.equal(h.clock.pending(), 0);
});

test("the guide reads System Settings' frame through its own session, with a timeout", async () => {
  const h = harness();
  h.guide.show("accessibility");
  await flush();
  assert.equal(h.route.reads.length, 1);
  const read = h.route.reads[0];
  assert.equal(read.url, `${BACKEND_URL}${FRAME_PATH}`);
  assert.ok(read.init.signal instanceof AbortSignal);
});

test("a frame answer that is not ok, not a frame, or a failure places nothing", async () => {
  for (const setup of [
    (route) => { route.ok = false; route.frame = SETTINGS; },
    (route) => { route.frame = { x: 0, y: 0, width: 0, height: 0 }; },
    (route) => { route.frame = "System Settings"; },
    (route) => { route.fails = true; },
  ]) {
    const h = harness();
    setup(h.route);
    h.guide.show("accessibility");
    await h.clock.advance(FALLBACK_MS - 1);
    assert.deepEqual(h.current().calls.filter(([name]) => name === "setBounds"), []);
    await h.clock.advance(1);
    assert.deepEqual(h.current().getBounds(), fallbackBounds(WORK_AREA));
    assert.equal(h.screenCalls.at(-1)[0], "nearest");
  }
});

test("a frame read tells the gateway's answer of no window from a read with no answer", async () => {
  const route = fakeFrameRoute();
  const { GuideWindow } = guideWindowClass(route);
  const win = createGuideWindow({
    BrowserWindow: GuideWindow,
    platform: "darwin",
    backendUrl: BACKEND_URL,
    preloadPath: "/p.js",
    mintLocalToken: async () => "",
    isLocalSurface: () => true,
    admitLocalSurface: () => () => {},
  });
  assert.equal(await win.readFrame(), undefined, "with no window open there is no answer");
  win.open("accessibility");
  const cases = [
    ["no window", (r) => { r.frame = null; }, null],
    ["a frame", (r) => { r.frame = SETTINGS; }, { ...SETTINGS }],
    ["a refusal", (r) => { r.ok = false; r.frame = null; }, undefined],
    ["a frame that is not one", (r) => { r.frame = { x: 0, y: 0, width: 0, height: 0 }; }, undefined],
    ["a word", (r) => { r.frame = "System Settings"; }, undefined],
    ["a failed request", (r) => { r.fails = true; }, undefined],
    ["a body with no frame", (r) => { r.body = {}; }, undefined],
    ["a body that is not an object", (r) => { r.body = null; }, undefined],
    ["a body that does not parse", (r) => { r.badJson = true; }, undefined],
  ];
  for (const [label, setup, expected] of cases) {
    Object.assign(route, { frame: null, ok: true, fails: false, body: undefined, badJson: false });
    setup(route);
    assert.deepEqual(await win.readFrame(), expected, label);
  }
});

test("after a frame, refused reads leave the guide; the gateway's no window for a second closes it", async () => {
  const h = harness();
  h.route.frame = SETTINGS;
  h.guide.show("accessibility");
  await flush();
  h.route.ok = false;
  await h.clock.advance(SETTINGS_GONE_MS * 4);
  assert.equal(h.current().isDestroyed(), false, "an unanswered read is not System Settings gone");
  Object.assign(h.route, { ok: true, frame: null });
  await h.clock.advance(FRAME_POLL_MS);
  await h.clock.advance(SETTINGS_GONE_MS - 1);
  assert.equal(h.current().isDestroyed(), false, "less than a second since the first answer of no window");
  await h.clock.advance(1);
  assert.equal(h.current().isDestroyed(), true);
  assert.ok(h.lines.includes("permission guide: closed (settings_gone)"));
});

test("the guide shows only on macOS, for the two grants, and for an app inside a bundle", () => {
  assert.equal(harness({ platform: "linux" }).guide.show("accessibility"), false);
  assert.equal(harness({ platform: "win32" }).guide.show("screen_recording"), false);
  for (const grant of ["microphone", "Accessibility", "", undefined, ["accessibility"]]) {
    assert.equal(harness().guide.show(grant), false, JSON.stringify(grant));
  }
  for (const exe of ["/usr/local/bin/kiro-crew", "relative/Kiro Crew.app/Contents/MacOS/x", new Error("no exe")]) {
    const h = harness({ exe });
    assert.equal(h.guide.show("accessibility"), false, String(exe));
    assert.equal(h.made.length, 0);
  }
  const disposed = harness();
  disposed.guide.dispose();
  assert.equal(disposed.guide.show("accessibility"), false);
  assert.equal(disposed.made.length, 0);
});

test("off macOS the window carries no panel type", () => {
  const { FakeBrowserWindow, made } = fakeBrowserWindowClass();
  const win = createGuideWindow({
    BrowserWindow: FakeBrowserWindow,
    platform: "linux",
    backendUrl: BACKEND_URL,
    preloadPath: "/p.js",
    mintLocalToken: async () => "",
    isLocalSurface: () => true,
    admitLocalSurface: () => () => {},
  });
  win.open("accessibility");
  assert.equal("type" in made[0].options, false);
});

// ── the bundle ──

test("the tile is the .app that holds this process", () => {
  assert.equal(bundlePathOf(EXE), BUNDLE);
  assert.equal(
    bundlePathOf("/Applications/Kiro Crew.app/Contents/Frameworks/Kiro Crew Helper.app/Contents/MacOS/Kiro Crew Helper"),
    "/Applications/Kiro Crew.app/Contents/Frameworks/Kiro Crew Helper.app",
  );
  for (const value of ["/usr/bin/node", "/.app/x", "Kiro Crew.app/Contents/MacOS/x", "", null, 7]) {
    assert.equal(bundlePathOf(value), "", JSON.stringify(value));
  }
  assert.equal(bundleNameOf(BUNDLE), "Kiro Crew");
});

// ── the channels ──

test("the tile is the bundle's name and a Quick Look thumbnail at twice its drawn size, read once", async () => {
  const h = harness();
  h.guide.show("accessibility");
  assert.deepEqual(await h.tile(h.fromGuide()), { name: "Kiro Crew", icon: "data:image/png;base64,thumbnail" });
  assert.equal(TILE_ICON_PX, 72);
  assert.deepEqual(h.iconReads, [["thumbnail", BUNDLE, { width: TILE_ICON_PX, height: TILE_ICON_PX }]]);
  await h.tile(h.fromGuide());
  assert.equal(h.iconReads.length, 1, "the icon is read once");
});

test("with no thumbnail the tile is the bundle's normal file icon, a size macOS has", async () => {
  for (const thumbnail of ["empty", "throws"]) {
    const h = harness({ thumbnail });
    h.guide.show("accessibility");
    assert.deepEqual(await h.tile(h.fromGuide()), { name: "Kiro Crew", icon: "data:image/png;base64,fileicon" }, thumbnail);
    assert.deepEqual(h.iconReads.slice(1), [["getFileIcon", BUNDLE, { size: "normal" }]], thumbnail);
    assert.ok(!h.lines.some((line) => line.includes("aborts the process")), thumbnail);
  }
});

test("with neither the tile is the icon this app ships, and with none at all only the name", async () => {
  for (const fileIcon of ["empty", "throws"]) {
    const h = harness({ thumbnail: "empty", fileIcon });
    h.guide.show("accessibility");
    assert.deepEqual(await h.tile(h.fromGuide()), { name: "Kiro Crew", icon: "data:image/png;base64,shipped@64" }, fileIcon);
    assert.deepEqual(h.iconReads.at(-1), ["shipped", "/bundle/icon.png"]);
  }
  const none = harness({ thumbnail: "throws", fileIcon: "throws", shipped: "empty" });
  none.guide.show("accessibility");
  assert.deepEqual(await none.tile(none.fromGuide()), { name: "Kiro Crew", icon: "" });
});

test("the shipped icon is the one the package builds in", () => {
  assert.ok(fs.existsSync(path.join(ROOT, "icon.png")));
  assert.ok(PACKAGE.build.files.includes("icon.png"));
  assert.ok(PACKAGE.build.files.includes("runtime/permission-guide/index.js"));
});

test("the drag is this app's bundle with its icon, whatever the page sends", async () => {
  const h = harness();
  h.guide.show("accessibility");
  await h.tile(h.fromGuide());
  h.drag(h.fromGuide(), "/etc/passwd");
  h.drag(h.fromGuide(), { file: "/tmp/other.app" });
  const drags = h.current().webContents.drags;
  assert.equal(drags.length, 2);
  for (const item of drags) {
    assert.deepEqual(Object.keys(item).sort(), ["file", "icon"]);
    assert.equal(item.file, BUNDLE);
    assert.equal(item.icon.source, "thumbnail");
    assert.equal(item.icon.isEmpty(), false);
  }
});

test("a drag before the tile is read carries the shipped icon", () => {
  const h = harness();
  h.guide.show("accessibility");
  h.drag(h.fromGuide());
  const drags = h.current().webContents.drags;
  assert.equal(drags.length, 1);
  assert.equal(drags[0].file, BUNDLE);
  assert.equal(drags[0].icon.source, "shipped@64");
});

test("with no icon at all the drag says so and starts nothing", () => {
  const h = harness({ shipped: "empty" });
  h.guide.show("accessibility");
  h.drag(h.fromGuide());
  assert.deepEqual(h.current().webContents.drags, []);
  assert.ok(h.lines.includes("permission guide: drag has no icon"));
});

test("the channels answer nothing to a sender that is not the guide's top document", BOUNDED, async () => {
  const h = harness();
  h.guide.show("accessibility");
  await h.tile(h.fromGuide());
  const win = h.current();
  const dashboard = fakeWebContents();
  dashboard.drags = [];
  dashboard.startDrag = (item) => dashboard.drags.push(item);
  const strangers = [
    { sender: dashboard, senderFrame: dashboard.mainFrame },
    { sender: win.webContents, senderFrame: { url: "https://example.com/" } },
    { sender: win.webContents, senderFrame: null },
    { sender: null, senderFrame: null },
    {},
  ];
  for (const event of strangers) {
    h.drag(event);
    assert.equal(await h.tile(event), null);
    h.closeFrom(event);
    assert.equal(await h.handoff(event, ["Could not reach Kiro Crew"]), false);
  }
  assert.deepEqual([dashboard.drags, win.webContents.drags], [[], []]);
  assert.deepEqual(h.mainWindow.contents.sent, [], "no stranger's prompt reaches the main window");
  assert.equal(h.mainWindow.shown, 0);
  assert.equal(win.isDestroyed(), false);
  assert.ok(h.lines.includes(`permission guide: ${HANDOFF_CHANNEL} refused for a sender that is not the guide`));
  assert.ok(h.lines.some((line) => line === `permission guide: ${DRAG_CHANNEL} refused for a sender that is not the guide`));
});

test("a closed guide's contents are no longer the guide", async () => {
  const h = harness();
  h.guide.show("accessibility");
  const win = h.current();
  const event = h.fromGuide(win);
  await h.tile(event);
  h.guide.close();
  assert.equal(await h.tile(event), null);
  h.drag(event);
  assert.deepEqual(win.webContents.drags, []);
});

test("the close button closes the guide", () => {
  const h = harness();
  h.guide.show("accessibility");
  const win = h.current();
  h.closeFrom(h.fromGuide());
  assert.equal(win.isDestroyed(), true);
  assert.ok(h.lines.includes("permission guide: closed (closed)"));
  assert.equal(h.clock.pending(), 0);
});

// ── the guide's "Ask the agent" ──

test("the guide's hand-off goes to the main window's chat, raises that window, and closes the guide once it staged them", BOUNDED, async () => {
  const h = harness();
  h.guide.show("accessibility");
  const win = h.current();
  const prompts = ["Could not reach Kiro Crew", "a second notice"];
  const answered = h.handoff(h.fromGuide(), prompts);
  assert.equal(await stateOf(answered), "pending", "nothing closes before the main window answers");
  assert.deepEqual(h.mainWindow.contents.sent, [[HANDOFF_STAGE_CHANNEL, { id: h.request().id, prompts }]]);
  assert.equal(typeof h.request().id, "string");
  assert.notEqual(h.request().prompts, prompts, "main sends its own copy of the list");
  assert.equal(h.mainWindow.shown, 1, "raised at once, so a question its page asks shows");
  assert.equal(win.isDestroyed(), false);
  assert.equal(await h.take(h.fromMain(), h.request().id), true, "taken up once");
  assert.equal(await h.take(h.fromMain(), h.request().id), false, "and only once");
  h.answer(h.fromMain(), h.request().id, true);
  assert.equal(await stateOf(answered), true);
  assert.equal(win.isDestroyed(), true);
  assert.ok(h.lines.includes("permission guide: closed (handed_off)"));
  assert.equal(h.clock.pending(), 0, "the take-up's wait is cleared with the guide's polls");
  for (const name of ["did-navigate", "render-process-gone", "destroyed"]) {
    assert.equal(h.mainWindow.contents.listenerCount(name), 0, `${name} no longer watched`);
  }
  assert.equal(HANDOFF_STAGE_CHANNEL, "permission-guide:stage-handoff");
  assert.equal(HANDOFF_TAKE_CHANNEL, "permission-guide:handoff-take");
  assert.equal(HANDOFF_ANSWER_CHANNEL, "permission-guide:handoff-answer");
});

test("once the main window took a hand-off up it has no deadline: a yes long after closes the guide", BOUNDED, async () => {
  const h = harness();
  h.guide.show("accessibility");
  const win = h.current();
  const answered = h.handoff(h.fromGuide(), ["Could not reach Kiro Crew"]);
  await flush();
  assert.equal(await h.take(h.fromMain(), h.request().id), true);
  // The page there asks the person whether to discard their work, for minutes.
  await h.clock.advance(5 * 60 * 1000);
  assert.equal(await stateOf(answered), "pending", "main reports nothing while that window holds it");
  assert.ok(!h.lines.some((line) => line.startsWith("permission guide: hand-off not staged")));
  h.answer(h.fromMain(), h.request().id, true);
  assert.equal(await stateOf(answered), true);
  assert.equal(win.isDestroyed(), true);
});

test("a newer hand-off while the main window holds one answers no at once and sends nothing", BOUNDED, async () => {
  const h = harness();
  h.guide.show("accessibility");
  const win = h.current();
  const first = h.handoff(h.fromGuide(), ["one"]);
  await flush();
  const held = h.request().id;
  assert.equal(await h.take(h.fromMain(), held), true);
  const second = h.handoff(h.fromGuide(), ["two"]);
  assert.equal(await stateOf(second), false, "the guide stays, and the person can click again");
  assert.ok(h.lines.includes("permission guide: hand-off not delivered: the main window still holds an earlier one"));
  assert.equal(h.mainWindow.contents.sent.length, 1, "nothing reaches the page that holds the first");
  assert.equal(h.mainWindow.shown, 1);
  assert.equal(await stateOf(first), "pending", "the held one is not replaced");
  h.answer(h.fromMain(), held, true);
  assert.equal(await stateOf(first), true);
  assert.equal(win.isDestroyed(), true);
});

for (const gone of ["did-navigate", "render-process-gone", "destroyed"]) {
  test(`a main window that leaves the page that took a hand-off up (${gone}) answers it no, and the next one goes`, BOUNDED, async () => {
    const h = harness();
    h.guide.show("accessibility");
    const win = h.current();
    const answered = h.handoff(h.fromGuide(), ["Could not reach Kiro Crew"]);
    await flush();
    const main = h.mainWindow.contents;
    assert.equal(await h.take(h.fromMain(), h.request().id), true);
    assert.equal(main.listenerCount(gone), 1);
    main.emit(gone);
    assert.equal(await stateOf(answered), false);
    assert.ok(h.lines.includes("permission guide: hand-off not staged: the main window left the page that took it up"));
    for (const name of ["did-navigate", "render-process-gone", "destroyed"]) assert.equal(main.listenerCount(name), 0, name);
    assert.equal(win.isDestroyed(), false);
    const again = h.handoff(h.fromGuide(), ["Could not reach Kiro Crew"]);
    await flush();
    assert.equal(main.sent.length, 2, "the next click reaches the main window");
    assert.equal(await h.take(h.fromMain(), h.request().id), true);
    h.answer(h.fromMain(), h.request().id, true);
    assert.equal(await stateOf(again), true);
  });
}

test("a main window that did not stage the hand-off, its leave refused, keeps the guide with its notice", BOUNDED, async () => {
  const h = harness();
  h.guide.show("accessibility");
  const win = h.current();
  const answered = h.handoff(h.fromGuide(), ["Could not reach Kiro Crew"]);
  await flush();
  h.answer(h.fromMain(), h.request().id, false);
  assert.equal(await stateOf(answered), false);
  assert.equal(win.isDestroyed(), false);
  assert.ok(h.lines.includes("permission guide: hand-off not staged: the main window did not stage it"));
  // A later click hands off again, with a request of its own.
  const first = h.request().id;
  const again = h.handoff(h.fromGuide(), ["Could not reach Kiro Crew"]);
  await flush();
  assert.notEqual(h.request().id, first);
  h.answer(h.fromMain(), h.request().id, true);
  assert.equal(await stateOf(again), true);
  assert.equal(win.isDestroyed(), true);
});

test("only `true` from the main window counts as staged", BOUNDED, async () => {
  for (const word of [undefined, null, "true", 1, {}]) {
    const h = harness();
    h.guide.show("accessibility");
    const answered = h.handoff(h.fromGuide(), ["Could not reach Kiro Crew"]);
    await flush();
    h.answer(h.fromMain(), h.request().id, word);
    assert.equal(await stateOf(answered), false, JSON.stringify(word));
    assert.equal(h.current().isDestroyed(), false, JSON.stringify(word));
  }
});

test("with no take-up in time the guide stays, and a take-up or answer after that moves nothing", BOUNDED, async () => {
  const h = harness();
  h.guide.show("accessibility");
  const win = h.current();
  const answered = h.handoff(h.fromGuide(), ["Could not reach Kiro Crew"]);
  await h.clock.advance(HANDOFF_TAKE_UP_MS - 1);
  assert.equal(await stateOf(answered), "pending");
  await h.clock.advance(1);
  assert.equal(await stateOf(answered), false);
  assert.ok(h.lines.includes("permission guide: hand-off not staged: the main window did not take it up"));
  assert.equal(await h.take(h.fromMain(), h.request().id), false, "too late: that window asks its page nothing");
  assert.ok(h.lines.includes("permission guide: hand-off take-up for no hand-off waiting for one"));
  h.answer(h.fromMain(), h.request().id, true);
  assert.equal(win.isDestroyed(), false);
  assert.ok(h.lines.includes("permission guide: hand-off answer for no waiting hand-off"));
});

test("only the main window's own top document on the dashboard answers a hand-off", BOUNDED, async () => {
  const h = harness();
  h.guide.show("accessibility");
  const win = h.current();
  const answered = h.handoff(h.fromGuide(), ["Could not reach Kiro Crew"]);
  await flush();
  const { id } = h.request();
  const other = fakeWebContents();
  const main = h.mainWindow.contents;
  const strangers = [
    h.fromGuide(),
    { sender: other, senderFrame: other.mainFrame },
    { sender: main, senderFrame: { url: `${BACKEND_URL}/chat` } },
    { sender: main, senderFrame: null },
    { sender: null, senderFrame: null },
    {},
  ];
  for (const event of strangers) {
    assert.equal(await h.take(event, id), false);
    h.answer(event, id, true);
  }
  main.url = "https://example.com/";
  assert.equal(await h.take(h.fromMain(), id), false);
  h.answer(h.fromMain(), id, true);
  main.url = `${BACKEND_URL}/chat`;
  for (const other of ["handoff-0", 1]) {
    assert.equal(await h.take(h.fromMain(), other), false);
    h.answer(h.fromMain(), other, true);
  }
  assert.equal(await stateOf(answered), "pending", "no stranger, other page or other id takes it up or settles it");
  assert.equal(win.isDestroyed(), false);
  assert.ok(h.lines.includes(`permission guide: ${HANDOFF_TAKE_CHANNEL} refused for a sender that is not the main window`));
  assert.ok(h.lines.includes(`permission guide: ${HANDOFF_ANSWER_CHANNEL} refused for a sender that is not the main window`));
  assert.equal(await h.take(h.fromMain(), id), true, "its own window still may");
  h.answer(h.fromMain(), id, true);
  assert.equal(await stateOf(answered), true);
  assert.equal(win.isDestroyed(), true);
});

test("a newer hand-off replaces one not yet taken up: the older is answered no, the newer sent", BOUNDED, async () => {
  const h = harness();
  h.guide.show("accessibility");
  const win = h.current();
  const first = h.handoff(h.fromGuide(), ["one"]);
  await flush();
  const older = h.request().id;
  const second = h.handoff(h.fromGuide(), ["two"]);
  assert.equal(await stateOf(first), false);
  assert.ok(h.lines.includes("permission guide: hand-off not staged: a newer hand-off replaced it"));
  assert.equal(h.mainWindow.contents.sent.length, 2);
  assert.notEqual(h.request().id, older);
  assert.deepEqual(h.request().prompts, ["two"]);
  assert.equal(h.mainWindow.shown, 2, "raised again, so the page asks its question again");
  // The older request can no longer be taken up, and its answer, a yes
  // included, moves nothing.
  assert.equal(await h.take(h.fromMain(), older), false);
  h.answer(h.fromMain(), older, true);
  assert.equal(win.isDestroyed(), false);
  assert.equal(await stateOf(second), "pending");
  assert.equal(await h.take(h.fromMain(), h.request().id), true);
  h.answer(h.fromMain(), h.request().id, true);
  assert.equal(await stateOf(second), true);
  assert.equal(win.isDestroyed(), true);
});

test("dispose answers a waiting hand-off no, a held one too", BOUNDED, async () => {
  for (const held of [false, true]) {
    const h = harness();
    h.guide.show("accessibility");
    const answered = h.handoff(h.fromGuide(), ["Could not reach Kiro Crew"]);
    await flush();
    if (held) assert.equal(await h.take(h.fromMain(), h.request().id), true);
    h.guide.dispose();
    assert.equal(await stateOf(answered), false, `held: ${held}`);
    assert.equal(h.clock.pending(), 0);
    assert.equal(h.mainWindow.contents.listenerCount("did-navigate"), 0);
  }
});

test("a hand-off that is not a list of prompts moves nothing", BOUNDED, async () => {
  const h = harness();
  h.guide.show("accessibility");
  const win = h.current();
  const values = [
    undefined,
    null,
    "Could not reach Kiro Crew",
    [],
    [""],
    [1],
    ["ok", { prompt: "x" }],
    { 0: "x", length: 1 },
    Array.from({ length: MAX_HANDOFF_PROMPTS + 1 }, () => "x"),
    ["x".repeat(MAX_HANDOFF_PROMPT_CHARS + 1)],
  ];
  for (const value of values) assert.equal(await h.handoff(h.fromGuide(), value), false, JSON.stringify(value)?.slice(0, 40));
  assert.deepEqual(h.mainWindow.contents.sent, []);
  assert.equal(h.mainWindow.shown, 0);
  assert.equal(win.isDestroyed(), false, "the guide stays, its notice on screen");
  assert.ok(h.lines.includes("permission guide: hand-off refused: not a list of prompts"));
});

test("a hand-off carries up to its limits, each prompt as it was", () => {
  const most = Array.from({ length: MAX_HANDOFF_PROMPTS }, (_, i) => `prompt ${i}`);
  assert.deepEqual(handoffPrompts(most), most);
  const longest = ["x".repeat(MAX_HANDOFF_PROMPT_CHARS)];
  assert.deepEqual(handoffPrompts(longest), longest);
  assert.equal(handoffPrompts(["a", ""]), null);
});

test("with no main window on the dashboard the hand-off moves nothing and the guide stays", BOUNDED, async () => {
  const away = fakeWebContents({ url: "https://example.com/" });
  const gone = fakeWebContents();
  gone.destroyed = true;
  const torn = fakeWebContents();
  torn.getURL = () => {
    throw new Error("torn down");
  };
  const failing = fakeWebContents();
  failing.send = () => {
    throw new Error("gone");
  };
  for (const main of [null, away, gone, torn, failing]) {
    const h = harness();
    h.mainWindow.contents = main;
    h.guide.show("accessibility");
    const win = h.current();
    assert.equal(await h.handoff(h.fromGuide(), ["Could not reach Kiro Crew"]), false);
    assert.equal(h.mainWindow.shown, 0);
    assert.equal(win.isDestroyed(), false);
  }
  for (const main of [away, gone, torn]) assert.deepEqual(main.sent, []);
});

test("the guide's bridge hands prompts to main, and the main window's side takes each up, hears it, answers once it answered, and unsubscribes", BOUNDED, async () => {
  // What main answers this document's take-up, per request id.
  const grants = new Map();
  const { exposed, calls, emit, listening } = loadPreload({
    invoke: (channel, id) => (channel === HANDOFF_TAKE_CHANNEL ? grants.get(id) : `answer:${channel}`),
  });
  const api = exposed.permissionGuideAPI;
  assert.deepEqual(Object.keys(api).sort(), ["close", "drag", "handoff", "onHandoff", "tile"]);
  assert.equal(await api.handoff(["Could not reach Kiro Crew"]), `answer:${HANDOFF_CHANNEL}`);
  assert.deepEqual(calls, [["invoke", HANDOFF_CHANNEL, ["Could not reach Kiro Crew"]]]);
  calls.length = 0;
  const answers = () => calls.filter(([, channel]) => channel === HANDOFF_ANSWER_CHANNEL);
  const takes = () => calls.filter(([, channel]) => channel === HANDOFF_TAKE_CHANNEL).map(([, , id]) => id);
  // No listener yet: this document answers no, and takes nothing up.
  emit(HANDOFF_STAGE_CHANNEL, { id: "handoff-1", prompts: ["early"] });
  await flush();
  assert.deepEqual(answers(), [["send", HANDOFF_ANSWER_CHANNEL, "handoff-1", false]]);
  assert.deepEqual(takes(), []);
  const heard = [];
  let staged = true;
  const off = api.onHandoff((...args) => {
    heard.push(args);
    return staged;
  });
  grants.set("handoff-2", true);
  emit(HANDOFF_STAGE_CHANNEL, { id: "handoff-2", prompts: ["Could not reach Kiro Crew"] });
  await flush();
  assert.deepEqual(takes(), ["handoff-2"], "taken up before the listener hears it");
  assert.deepEqual(heard, [[["Could not reach Kiro Crew"]]], "the prompts only, not the IPC event or the id");
  // Main did not grant these: the listener hears nothing, and nothing answers.
  grants.set("handoff-late", false);
  grants.set("handoff-word", "true");
  grants.set("handoff-rejected", Promise.reject(new Error("main refused")));
  grants.get("handoff-rejected").catch(() => {});
  for (const id of ["handoff-late", "handoff-word", "handoff-rejected"]) emit(HANDOFF_STAGE_CHANNEL, { id, prompts: ["not granted"] });
  await flush();
  assert.equal(heard.length, 1, "a request main did not grant reaches no listener");
  staged = "yes";
  grants.set("handoff-3", true);
  emit(HANDOFF_STAGE_CHANNEL, { id: "handoff-3", prompts: ["again"] });
  await flush();
  // An answer that comes later: nothing goes to main until it does.
  let settleLater;
  staged = new Promise((resolve) => {
    settleLater = resolve;
  });
  grants.set("handoff-4", true);
  emit(HANDOFF_STAGE_CHANNEL, { id: "handoff-4", prompts: ["later"] });
  await flush();
  assert.equal(answers().length, 3, "no answer before the listener's");
  settleLater(true);
  await flush();
  staged = Promise.reject(new Error("the shell rejected"));
  staged.catch(() => {});
  grants.set("handoff-5", true);
  emit(HANDOFF_STAGE_CHANNEL, { id: "handoff-5", prompts: ["rejected"] });
  await flush();
  const throwing = api.onHandoff(() => {
    throw new Error("the shell threw");
  });
  staged = false;
  grants.set("handoff-6", true);
  emit(HANDOFF_STAGE_CHANNEL, { id: "handoff-6", prompts: ["thrown"] });
  await flush();
  throwing();
  off();
  emit(HANDOFF_STAGE_CHANNEL, { id: "handoff-7", prompts: ["after"] });
  emit(HANDOFF_STAGE_CHANNEL, "not a request");
  await flush();
  assert.equal(heard.length, 5);
  assert.deepEqual(answers().slice(1), [
    ["send", HANDOFF_ANSWER_CHANNEL, "handoff-2", true],
    ["send", HANDOFF_ANSWER_CHANNEL, "handoff-3", false],
    ["send", HANDOFF_ANSWER_CHANNEL, "handoff-4", true],
    ["send", HANDOFF_ANSWER_CHANNEL, "handoff-5", false],
    ["send", HANDOFF_ANSWER_CHANNEL, "handoff-6", false],
    ["send", HANDOFF_ANSWER_CHANNEL, "handoff-7", false],
    ["send", HANDOFF_ANSWER_CHANNEL, undefined, false],
  ]);
  assert.deepEqual(takes(), ["handoff-2", "handoff-late", "handoff-word", "handoff-rejected", "handoff-3", "handoff-4", "handoff-5", "handoff-6"]);
  assert.equal(listening(HANDOFF_STAGE_CHANNEL), 1, "the one answering listener stays");
  for (const options of [{ remote: true }, { platform: "linux" }, { platform: "win32" }]) {
    assert.equal(loadPreload(options).exposed.permissionGuideAPI, undefined, JSON.stringify(options));
  }
});

test("dispose closes the guide and removes its channels", () => {
  const h = harness();
  h.guide.show("accessibility");
  const win = h.current();
  h.guide.dispose();
  assert.equal(win.isDestroyed(), true);
  assert.deepEqual([...h.ipcMain.listeners.keys(), ...h.ipcMain.handlers.keys()], []);
});

test("main composes the guide once, macOS-gated inside, and disposes it at quit", () => {
  assert.match(MAIN_SOURCE, /const \{ init: initPermissionGuide \} = require\("\.\/runtime\/permission-guide\/index"\);/);
  const composed = MAIN_SOURCE.indexOf("permissionGuide = initPermissionGuide({");
  const call = MAIN_SOURCE.slice(composed, MAIN_SOURCE.indexOf("});", composed));
  assert.match(call, /admitLocalSurface: ipcRegistrar\.admitLocalSurface,/);
  assert.match(call, /isLocalSurface: \(win\) => windows\.security\.isGatewayLocalForWindow\(win\),/);
  assert.match(call, /mainContents: \(\) => mainDashboardContents\(\),/);
  assert.match(call, /showMainWindow: \(\) => windows\?\.showMainWindow\(\{ focus: true \}\),/);
  assert.match(MAIN_SOURCE, /permissionGuide\?\.dispose\(\);/);
});
