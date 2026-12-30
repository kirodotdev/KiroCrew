"use strict";

// The Windows update that is unpacked beside the running app
// (runtime/update/win-prepare.js), and what the feed lane does with it.

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { EventEmitter } = require("node:events");

const { createWinPrepare } = require("../runtime/update/win-prepare");
const { initAutoUpdate, classifyError } = require("../auto-update");

const quiet = { info() {}, warn() {}, error() {} };
// What a plain quit asks of the installer (opened-behind.js).
const BEHIND = ["--force-run", "--open-behind"];
const PYTHON = path.join("resources", "backend-dist", "kirocrew-backend", "python.exe");

/** A root folder, an installer file, and a spawn that records its calls and ends each child with `code`. */
function setUp(t, { mark = true, code = 0, pid = 7, fails = null, forAll = false } = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kc-prep-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const root = path.join(dir, "install");
  fs.mkdirSync(path.join(root, ...(forAll ? ["resources"] : [])), { recursive: true });
  if (forAll) fs.writeFileSync(path.join(root, "resources", "INSTALLED-FOR-ALL-USERS"), "");
  const file = path.join(dir, "pending", "Setup.exe"); // as in the updater's folder
  fs.mkdirSync(path.dirname(file));
  fs.writeFileSync(file, Buffer.concat([Buffer.alloc(4096), Buffer.from(mark ? "KiroPrepare" : "OtherKey", "utf16le"), Buffer.alloc(64)]));
  const calls = [];
  let sayDeleted;
  const deleted = new Promise((resolve) => { sayDeleted = resolve; });
  const spawn = (exe, args, options) => {
    const child = new EventEmitter();
    child.pid = pid;
    child.unref = () => {};
    calls.push({ exe: path.basename(exe), args, options });
    // What rd does, so that a test can look at the folder afterwards.
    const target = /rd \/s \/q "\\\\\?\\(.*)"/.exec(args.at(-1) || "");
    if (target) { fs.rmSync(target[1], { recursive: true, force: true }); sayDeleted(); }
    if (code !== null || target) setImmediate(() => (fails ? child.emit("error", fails) : child.emit("exit", target ? 0 : code)));
    return child;
  };
  const add = (name) => {
    fs.mkdirSync(path.join(root, name, path.dirname(PYTHON)), { recursive: true });
    fs.writeFileSync(path.join(root, name, PYTHON), "x");
  };
  return { dir, root, file, calls, deleted, add, make: (extra = {}) => createWinPrepare({ log: quiet, root, spawn, ...extra }) };
}

test("a prepared update is started with --prepare, then as an update", async (t) => {
  const h = setUp(t);
  const p = h.make();
  assert.deepEqual(await p.prepare(h.file), { ready: true });
  assert.deepEqual(h.calls[0].args, ["--prepare", "/NCRC", `/D=${h.root}`]);
  assert.equal(h.calls[0].options.windowsVerbatimArguments, true, "NSIS reads /D= unquoted");
  assert.equal(h.calls[0].options.argv0, `"${h.file}"`, "a user folder can hold a space");
  assert.equal(p.install({ relaunch: true }), true);
  assert.deepEqual(h.calls[1].args, ["--updated", "/S", "/NCRC", "/currentuser", "--force-run"]);
});

test("the app and the installer agree on the mark, the options and the exit codes", () => {
  const app = fs.readFileSync(path.join(__dirname, "..", "runtime", "update", "win-prepare.js"), "utf8");
  const switchScript = fs.readFileSync(path.join(__dirname, "..", "build", "installer-switch.nsh"), "utf8");
  for (const [inApp, inInstaller] of [
    ['const MARK = Buffer.from("KiroPrepare", "utf16le");', 'VIAddVersionKey /LANG=1033 "KiroPrepare" "1"'],
    ["const NO_SPACE_EXIT_CODE = 5;", 'StrCpy $0 5'],
    ["const ALL_USERS_EXIT_CODE = 4;", 'InstallLocation\n    ${If} $0 == $INSTDIR\n      SetErrorLevel 4\n    ${EndIf}\n'],
    ['"--prepare"', '${StdUtils.TestParameter} $0 "prepare"'],
    ['path.join("resources", "INSTALLED-FOR-ALL-USERS")', '!define KIRO_ALL_USERS_MARKER "resources\\INSTALLED-FOR-ALL-USERS"\n'],
  ]) {
    assert.ok(app.includes(inApp), inApp);
    assert.ok(switchScript.includes(inInstaller), inInstaller);
  }
});

test("after a plain quit the app comes back too, behind what the person does by then", async (t) => {
  const h = setUp(t);
  const p = h.make();
  await p.prepare(h.file);
  p.install({ relaunch: false });
  assert.deepEqual(h.calls[1].args, ["--updated", "/S", "/NCRC", "/currentuser", ...BEHIND]);
});

test("an installer without the mark is never started: it would open its wizard", async (t) => {
  const h = setUp(t, { mark: false });
  const p = h.make();
  assert.deepEqual(await p.prepare(h.file), { ready: false });
  assert.equal(p.install({ relaunch: true }), false);
  assert.deepEqual(h.calls, []);
});

for (const relaunch of [false, true]) {
  test(`an update for all users says so to the installer, relaunch ${relaunch}`, async (t) => {
    // Else the installer updates the person's own install when that is there too, and this
    // app stays on its version for good.
    const h = setUp(t, { code: 4 });
    const p = h.make();
    assert.deepEqual(await p.prepare(h.file), { ready: false });
    assert.equal(p.install({ relaunch }), true);
    assert.deepEqual(h.calls[1].args, ["--updated", "/S", "/NCRC", "/allusers", ...(relaunch ? ["--force-run"] : BEHIND)]);
  });
}

for (const [name, options, extra] of [
  ["outlives its limit", { code: null }, { limitMs: 1 }],
  ["cannot be started", { fails: new Error("EACCES") }],
  ["gave up its wait for another one", { code: 2 }],
  ["finds no install in this folder", { code: 3 }],
  ["takes it for one person's", { code: 0 }],
  ["was ended", { code: 1 }],
]) {
  test(`an install with the installer's marker is updated for all users when the preparation ${name}`, async (t) => {
    // The caller names no install, and the installer then takes the person's own one.
    const h = setUp(t, { ...options, forAll: true });
    const p = h.make(extra);
    assert.deepEqual(await p.prepare(h.file), { ready: false });
    assert.equal(p.install({ relaunch: false }), true);
    assert.deepEqual(h.calls[1].args, ["--updated", "/S", "/NCRC", "/allusers", ...BEHIND]);
  });
}

test("it says so also when the download cannot be kept for the next one", async (t) => {
  const h = setUp(t, { code: 4 });
  const p = h.make();
  t.mock.method(fs.promises, "link", async () => { throw Object.assign(new Error("busy"), { code: "EBUSY" }); });
  assert.deepEqual(await p.prepare(h.file), { ready: false });
  assert.equal(p.install({ relaunch: false }), true);
  assert.ok(h.calls[1].args.includes("/allusers"));
});

for (const forAll of [false, true]) {
  test(`a quit before the preparation has answered names ${forAll ? "the install the marker lies in" : "no install: the installer finds it"}`, async (t) => {
    const h = setUp(t, { forAll });
    const children = [];
    let sayStarted;
    let started = new Promise((resolve) => { sayStarted = resolve; });
    const p = h.make({
      spawn: (exe, args) => {
        const child = Object.assign(new EventEmitter(), { pid: 7, args, unref() {} });
        children.push(child);
        sayStarted();
        return child;
      },
    });
    // An earlier update's answer does not count.
    const first = p.prepare(h.file);
    await started;
    children[0].emit("exit", 4);
    await first;
    started = new Promise((resolve) => { sayStarted = resolve; });
    const second = p.prepare(h.file);
    await started;
    p.install({ relaunch: false });
    children[1].emit("exit", 4);
    await second;
    assert.deepEqual(children[2].args, ["--updated", "/S", "/NCRC", ...(forAll ? ["/allusers"] : []), ...BEHIND]);
  });
}

test("an all-users install keeps the download for the next one, which its installer may not", async (t) => {
  const h = setUp(t, { code: 4 });
  const kept = path.join(h.dir, "installer.exe");
  fs.writeFileSync(kept, "the installer of an earlier version");
  assert.deepEqual(await h.make().prepare(h.file), { ready: false });
  assert.deepEqual(fs.readFileSync(kept), fs.readFileSync(h.file));
  // The updater empties this folder before the next download.
  fs.rmSync(path.dirname(h.file), { recursive: true });
  assert.ok(fs.existsSync(kept));
});

for (const code of [0, 2, 3]) {
  test(`one person's install leaves that to the installer: exit ${code}`, async (t) => {
    const h = setUp(t, { code });
    await h.make().prepare(h.file);
    assert.deepEqual(fs.readdirSync(h.dir).sort(), ["install", "pending"]);
  });
}

for (const [name, code] of [["a folder that is no install of its own", 3], ["a failed unpack", 2]]) {
  test(`${name} is left to the installer, which finds the install by itself`, async (t) => {
    // electron-updater would start the same file, and cannot say that nobody waits for the app.
    const h = setUp(t, { code });
    const p = h.make();
    assert.deepEqual(await p.prepare(h.file), { ready: false });
    assert.equal(p.install({ relaunch: false }), true);
    assert.deepEqual(h.calls[1].args, ["--updated", "/S", "/NCRC", ...BEHIND]);
  });
}

for (const [name, options] of [
  ["an installer that does not start", { fails: new Error("EACCES") }],
  ["an installer from before --prepare, in an install for all users too", { mark: false, forAll: true }],
]) {
  test(`${name} leaves the ordinary installer to the caller`, async (t) => {
    const h = setUp(t, options);
    const p = h.make();
    assert.deepEqual(await p.prepare(h.file), { ready: false });
    assert.equal(p.install({ relaunch: false }), false);
  });
}

for (const forAll of [false, true]) {
  test(`too little disk space is an error with a code About has a text for, for all users ${forAll}`, async (t) => {
    const h = setUp(t, { code: 5, forAll });
    const p = h.make();
    const { ready, error } = await p.prepare(h.file);
    assert.equal(ready, false);
    assert.equal(classifyError(error).code, "disk-space");
    assert.equal(p.install({ relaunch: false }), false);
  });
}

test("a preparation that outlives its limit is left running and still used at the quit", async (t) => {
  const h = setUp(t, { code: null });
  const p = h.make({ limitMs: 1 });
  assert.deepEqual(await p.prepare(h.file), { ready: false });
  assert.equal(p.install({ relaunch: false }), true, "the installer waits for the rest");
});

test("a preparation leaves the installer's folders to the installer, which may use one again", async (t) => {
  const h = setUp(t);
  h.add(".0");
  await h.make().prepare(h.file);
  assert.ok(fs.existsSync(path.join(h.root, ".0", PYTHON)));
  assert.deepEqual(h.calls.map((c) => c.args[0]), ["--prepare"]);
});

for (const [name, start] of [
  ["Windows refuses at once", () => { throw Object.assign(new Error("spawn UNKNOWN"), { code: "UNKNOWN" }); }],
  ["there is no process", () => Object.assign(new EventEmitter(), { pid: undefined, unref() {} })],
]) {
  test(`a prepared installer that does not start is an error: ${name}`, async (t) => {
    const h = setUp(t);
    let calls = 0;
    const p = h.make({ spawn: (...args) => (calls++ === 0 ? spawnOk(args) : start()) });
    await p.prepare(h.file);
    assert.throws(() => p.install({ relaunch: true }), /spawn UNKNOWN|did not start/);
  });
}

/** One child that ends well. */
function spawnOk() {
  const child = Object.assign(new EventEmitter(), { pid: 7, unref() {} });
  setImmediate(() => child.emit("exit", 0));
  return child;
}

test("a second preparation forgets the installer of the first one, whatever becomes of it", async (t) => {
  const h = setUp(t);
  const p = h.make();
  await p.prepare(h.file);
  fs.writeFileSync(h.file, "an installer from before --prepare");
  assert.deepEqual(await p.prepare(h.file), { ready: false });
  assert.equal(p.install({ relaunch: false }), false);
});

test("sweep deletes the installer's own folders and nothing else", async (t) => {
  const h = setUp(t);
  for (const name of [".0", ".7", ".3x", ".git", ".10", "resources"]) h.add(name);
  await h.make().sweep();
  assert.deepEqual(fs.readdirSync(h.root).sort(), [".10", ".git", "resources"]);
});

test("a folder that cannot be renamed is still being filled, so it stays", async (t) => {
  const h = setUp(t);
  h.add(".0");
  t.mock.method(fs.promises, "rename", async () => { throw Object.assign(new Error("busy"), { code: "EPERM" }); });
  await h.make().sweep();
  assert.deepEqual(h.calls, []);
  assert.ok(fs.existsSync(path.join(h.root, ".0", PYTHON)));
});

test("a version a program still runs from stays whole, and goes with a later sweep", async (t) => {
  const h = setUp(t);
  h.add(".1");
  // Windows refuses to delete the file of a program that runs.
  const rm = t.mock.method(fs.promises, "rm", async () => { throw Object.assign(new Error("in use"), { code: "EPERM" }); });
  await h.make().sweep();
  assert.deepEqual(h.calls, []);
  assert.ok(fs.existsSync(path.join(h.root, ".1x", PYTHON)));
  rm.mock.restore();
  await h.make().sweep();
  assert.deepEqual(fs.readdirSync(h.root), []);
});

test("a folder that was claimed earlier goes, and so does the one that came after it", async (t) => {
  const h = setUp(t);
  h.add(".1x"); // a program ran from it at the last sweep
  h.add(".1");
  await h.make().sweep();
  assert.deepEqual(fs.readdirSync(h.root), []);
});

test("the app's own program is deleted before the rest: while it runs, all of its version stays", async (t) => {
  const h = setUp(t);
  h.add(".1");
  const app = path.join(".1x", path.basename(process.execPath));
  fs.writeFileSync(path.join(h.root, ".1", path.basename(process.execPath)), "x");
  const rm = fs.promises.rm;
  const asked = [];
  t.mock.method(fs.promises, "rm", async (file, options) => {
    asked.push(path.relative(h.root, file));
    if (asked.length === 1) throw Object.assign(new Error("in use"), { code: "EPERM" });
    return rm(file, options);
  });
  await h.make().sweep();
  assert.deepEqual(asked, [app]);
  assert.ok(fs.existsSync(path.join(h.root, ".1x", PYTHON)));
});

test("of a folder link only the link goes", async (t) => {
  const h = setUp(t);
  const other = path.join(h.dir, "other");
  fs.mkdirSync(path.join(other, path.dirname(PYTHON)), { recursive: true });
  for (const file of [PYTHON, path.basename(process.execPath), "data.txt"]) fs.writeFileSync(path.join(other, file), "theirs");
  fs.symlinkSync(other, path.join(h.root, ".5"), "junction");
  await h.make().sweep();
  assert.deepEqual(fs.readdirSync(h.root), []);
  for (const file of [PYTHON, path.basename(process.execPath), "data.txt"]) assert.ok(fs.existsSync(path.join(other, file)), file);
});

for (const at of ["resources", path.join("resources", "backend-dist"), path.dirname(PYTHON)]) {
  test(`nothing goes from behind a folder link further down either: ${at}`, async (t) => {
    const h = setUp(t);
    const other = path.join(h.dir, "other");
    const theirs = path.join(other, path.relative(at, PYTHON));
    fs.mkdirSync(path.dirname(theirs), { recursive: true });
    fs.writeFileSync(theirs, "theirs");
    fs.mkdirSync(path.join(h.root, ".5", path.dirname(at)), { recursive: true });
    fs.symlinkSync(other, path.join(h.root, ".5", at), "junction");
    await h.make().sweep();
    assert.deepEqual(fs.readdirSync(h.root), []);
    assert.ok(fs.existsSync(theirs));
  });
}

test("by default it works in the app's own folder, whatever the working folder is", async (t) => {
  const h = setUp(t);
  const seen = [];
  const p = createWinPrepare({ log: quiet, spawn: (exe, args) => { seen.push(args.at(-1)); return spawnOk(); } });
  await p.prepare(h.file);
  assert.deepEqual(seen, [`/D=${path.dirname(process.execPath)}`]);
});

test("what the last update replaced goes five minutes after the start, unless an update waits", async (t) => {
  for (const waits of [false, true]) {
    const h = setUp(t);
    h.add(".1");
    t.mock.timers.enable({ apis: ["setTimeout"] });
    h.make().sweepAfterStart(() => waits);
    t.mock.timers.tick(299_000);
    assert.ok(fs.existsSync(path.join(h.root, ".1")), "not during the start");
    t.mock.timers.tick(1_000);
    if (waits) await new Promise(setImmediate); else await h.deleted;
    assert.deepEqual(fs.readdirSync(h.root), waits ? [".1"] : []);
    t.mock.timers.reset();
  }
});

// ---------------------------------------------------------------------------
// The feed lane.
// ---------------------------------------------------------------------------

/** A win32 lane whose unpacking ends when the test says so. */
function lane({ install = true, governed = () => false, refuses = null, onStop = () => {} } = {}) {
  const payloads = [];
  const handlers = {};
  const calls = [];
  const native = new EventEmitter();
  let quitHook = null;
  const finish = [];
  let updateWaits = null;
  const updater = initAutoUpdate({
    app: {
      isPackaged: true,
      getVersion: () => "1.0.0",
      once: (ev, fn) => { if (ev === "before-quit") quitHook = fn; },
      removeListener: (ev, fn) => { if (quitHook === fn) quitHook = null; },
      quit: () => calls.push("quit"),
      relaunch: () => calls.push("relaunch"),
      exit: () => {},
    },
    autoUpdater: {
      setFeedURL: () => {},
      checkForUpdates: async () => { calls.push("check"); },
      isUpdaterActive: () => false,
      downloadUpdate: async () => {},
      quitAndInstall: (...args) => calls.push(["electron-updater", ...args]),
      on: (ev, fn) => { handlers[ev] = fn; },
    },
    getFlavor: () => "stable",
    stopGateway: async () => { calls.push("stopGateway"); onStop(); },
    osPlatform: "win32",
    externallyManaged: null,
    resourcesPath: "C:\\KiroCrew\\resources",
    probeBundleWritable: () => true,
    feedBase: "https://cdn.example.dev/feed",
    nativeAutoUpdater: native,
    onUpdateState: (p) => payloads.push(p),
    isPolicyGoverned: governed,
    log: quiet,
    preparer: {
      prepare: (file) => { calls.push(["prepare", file]); return new Promise((resolve) => { finish.push(resolve); }); },
      install: (options) => { calls.push(["switch", options]); if (refuses) throw refuses; return install; },
      sweep: async () => { calls.push("sweep"); },
      sweepAfterStart: (waits) => { updateWaits = waits; },
    },
  });
  const settle = async () => { for (let i = 0; i < 12; i += 1) await new Promise(setImmediate); };
  return {
    updater, payloads, calls, native, settle,
    emit: (ev, p) => handlers[ev](p),
    stage: (version = "1.1.0", file = "C:\\cache\\Setup.exe") => handlers["update-downloaded"]({ version, downloadedFile: file }),
    updateWaits: () => updateWaits(),
    finish: async (outcome, which = finish.length - 1) => { finish[which](outcome); await settle(); },
    quit: async () => { const fn = quitHook; quitHook = null; if (fn) fn({ preventDefault() {} }); await settle(); },
    armed: () => quitHook !== null,
    last: () => payloads.at(-1),
  };
}

test("the restart is offered once the update is unpacked, and without an installer window", async () => {
  const h = lane();
  h.stage();
  assert.equal(h.last().state, "downloading");
  assert.equal(h.last().percent, undefined, "a full bar would say that it is done");
  assert.equal(h.last().stage, "preparing", "the download itself is over");
  await h.updater.check();
  assert.ok(!h.calls.includes("check"), "no check runs over the unpacking");
  await h.updater.download();
  assert.deepEqual(h.payloads.slice(-2).map((p) => [p.state, p.stage, p.version]), Array(2).fill(["downloading", "preparing", "1.1.0"]), "asked about it meanwhile");
  assert.equal(h.updater.pendingVersion(), null, "the overnight restart waits for it too");
  await h.finish({ ready: true });
  assert.equal(h.updater.pendingVersion(), "1.1.0");
  assert.equal(h.last().state, "downloaded");
  assert.equal(h.last().installHandoff, "automatic-relaunch");
});

test("an update that could not be prepared is offered all the same, with the installer's window", async () => {
  const h = lane({ install: false });
  h.stage();
  await h.finish({ ready: false });
  assert.equal(h.last().state, "downloaded");
  assert.equal(h.last().installHandoff, "windows-installer");
  await h.quit();
  assert.deepEqual(h.calls.at(-1), ["electron-updater", false, false]);
});

for (const when of ["after", "while"]) {
  test(`a quit ${when} it is unpacked hands the update to the installer that swaps`, async () => {
    const h = lane();
    const seen = [];
    h.native.on("before-quit-for-update", () => seen.push("handed over"));
    h.stage();
    if (when === "after") await h.finish({ ready: true });
    await h.quit();
    assert.ok(h.calls.indexOf("stopGateway") < h.calls.findIndex((c) => c[0] === "switch"), "the gateway stops first");
    assert.deepEqual(h.calls.find((c) => c[0] === "switch"), ["switch", { relaunch: false }]);
    assert.deepEqual(seen, ["handed over"]);
    assert.equal(h.calls.at(-1), "quit");
    assert.ok(!h.calls.some((c) => c[0] === "electron-updater"));
    assert.equal(h.updater.flags().downloading, false, "a failure from here on is the install's");
  });
}

test("too little disk space is said while the app runs, and nothing installs on the quit", async () => {
  const h = lane();
  h.stage();
  await h.finish({ ready: false, error: Object.assign(new Error("full"), { code: "ENOSPC" }) });
  assert.equal(h.last().state, "error");
  assert.equal(h.last().phase, "download");
  assert.equal(h.last().code, "disk-space");
  assert.equal(h.updater.isReady(), false);
  assert.equal(h.armed(), false);
});

test("an update that is dropped is swept, also when it is still being unpacked", async () => {
  let policy = false;
  const h = lane({ governed: () => policy });
  h.stage();
  policy = true;
  await h.updater.check();
  assert.equal(h.last().state, "not-available");
  assert.equal(h.calls.filter((c) => c === "sweep").length, 1);
  await h.finish({ ready: true });
  assert.equal(h.last().state, "not-available", "the finished unpacking offers nothing");
  assert.equal(h.calls.filter((c) => c === "sweep").length, 2, "now nothing holds the folder any more");
  assert.equal(h.armed(), false);
});

test("a withdrawn update is swept", async () => {
  const h = lane();
  h.stage();
  await h.finish({ ready: true });
  h.emit("update-not-available");
  assert.equal(h.updater.isReady(), false);
  assert.ok(h.calls.includes("sweep"));
});

test("the clean-up after the start is asked for, and told while an update waits", async () => {
  const h = lane();
  assert.equal(h.updateWaits(), false, "the replaced version may go");
  h.stage();
  assert.equal(h.updateWaits(), true, "it is being unpacked");
  await h.finish({ ready: true });
  assert.equal(h.updateWaits(), true);
  h.emit("update-not-available");
  assert.equal(h.updateWaits(), false);
});

test("an update that a newer one replaces is swept, and only the newer one is offered", async () => {
  const h = lane();
  h.stage();
  await h.finish({ ready: true });
  h.emit("update-available", { version: "1.2.0" });
  assert.equal(h.updater.isReady(), false);
  assert.equal(h.calls.filter((c) => c === "sweep").length, 1);
  h.stage("1.2.0", "C:\\cache\\Setup-2.exe");
  assert.deepEqual(h.calls.at(-1), ["prepare", "C:\\cache\\Setup-2.exe"]);
  await h.finish({ ready: true });
  assert.equal(h.updater.pendingVersion(), "1.2.0");
  assert.equal(h.last().version, "1.2.0");
});

test("an unpacking that ends after a newer download began offers nothing and sweeps", async () => {
  const h = lane();
  h.stage();
  const first = h.finish;
  h.emit("update-not-available"); // withdrawn while it is unpacked
  h.stage("1.2.0", "C:\\cache\\Setup-2.exe");
  const sweeps = h.calls.filter((c) => c === "sweep").length;
  await first({ ready: true }, 0);
  assert.notEqual(h.last().state, "downloaded");
  assert.equal(h.updater.pendingVersion(), null, "the newer one still unpacks");
  assert.equal(h.calls.filter((c) => c === "sweep").length, sweeps + 1);
});

test("an unpacking that ends once the quit began offers nothing any more", async () => {
  const h = lane();
  h.stage();
  await h.quit();
  assert.equal(h.last().state, "installing");
  await h.finish({ ready: true });
  assert.equal(h.last().state, "installing");
});

for (const restart of [false, true]) {
  test(`a ${restart ? "restart comes back on this version" : "quit goes on and comes back too"} when Windows does not start the installer`, async () => {
    // Its gateway has stopped and its quit is held: without this the app would stay open, dead.
    const h = lane({ refuses: new Error("spawn UNKNOWN") });
    h.stage();
    await h.finish({ ready: true });
    await h.updater.install();
    if (restart) h.updater.relaunch();
    await h.quit();
    assert.equal(h.last().state, "error");
    assert.equal(h.last().phase, "install");
    assert.deepEqual(h.calls.slice(h.calls.findIndex((c) => c[0] === "switch") + 1), ["relaunch", "quit"]);
  });
}

test("a quit goes on when something throws before the installer's turn", async () => {
  let quitting = false;
  const h = lane({
    onStop: () => { quitting = true; },
    governed: () => { if (quitting) throw new Error("no policy answer"); return false; },
  });
  h.stage();
  await h.finish({ ready: true });
  await h.quit();
  assert.ok(!h.calls.some((c) => c[0] === "switch"));
  assert.equal(h.last().state, "error");
  assert.equal(h.calls.at(-1), "quit");
});
