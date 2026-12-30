"use strict";

// The macOS update that is unpacked beside the running app (runtime/update/mac-prepare.js),
// the program that puts it in (mac-switch.py), and what the feed lane does with it.

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const childProcess = require("node:child_process");
const { EventEmitter } = require("node:events");

const { createMacPrepare } = require("../runtime/update/mac-prepare");
const { makeDeps } = require("./auto-update-test-helpers");
const { initAutoUpdate } = require("../auto-update");
const { GATEWAY_STILL_RUNNING } = require("../gateway-stop");
const installRetry = require("../runtime/update/install-retry");
const { comesBack, noteRelaunch, resetForTests: resetRelaunchIntent } = require("../relaunch-intent");
const { VARIABLE: OPENED_BEHIND, WITH_UPDATE, WITHOUT_UPDATE, takeOpenedBehind } = require("../opened-behind");

const quiet = { info() {}, warn() {}, error() {} };
const BACKEND = path.join("Contents", "Resources", "backend-dist", "kirocrew-backend", "bin");
const PROGRAM = path.join("Contents", "MacOS", path.basename(process.execPath));
const SWITCH = path.join(__dirname, "..", "runtime", "update", "mac-switch.py");
// For a test that waits for something: `npm test` sets no limit of its own, so a fault
// would hold the whole job.
const BOUNDED = { timeout: 10_000 };

/** Wait for `condition`, no longer than the test's own limit. */
async function until(t, condition) {
  while (!condition()) {
    t.signal.throwIfAborted();
    await new Promise(setImmediate);
  }
}

/** An app folder that carries its version as the text of its Info.plist. */
function makeApp(at, version) {
  for (const dir of [BACKEND, path.join("Contents", "MacOS")]) fs.mkdirSync(path.join(at, dir), { recursive: true });
  fs.writeFileSync(path.join(at, BACKEND, "python3.12"), "");
  fs.writeFileSync(path.join(at, "Contents", "Info.plist"), version);
}

const versionOf = (app) => fs.readFileSync(path.join(app, "Contents", "Info.plist"), "utf8");

/**
 * An installed 1.0.0, a downloaded zip, and a spawn that does what each system program
 * would. `answers` replaces one by its own function, which may return an exit code.
 */
function setUp(t, { inZip = "1.1.0", answers = {}, requirement = "designated => identifier \"x\" and leaf = H\"1\"\n" } = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kc-mac-prep-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const app = path.join(dir, "Applications", "KiroCrew.app");
  const root = path.join(dir, "Caches", "update.noindex");
  makeApp(app, "1.0.0");
  const file = path.join(dir, "pending", "KiroCrew.zip");
  fs.mkdirSync(path.dirname(file));
  fs.writeFileSync(file, "zip");
  const calls = [];
  const does = {
    codesign: (args) => (args[0] === "-d" ? { out: requirement } : 0),
    plutil: ([, key, , plist]) => ({ out: `${key === "CFBundleExecutable" ? RUN : versionOf(path.dirname(path.dirname(plist)))}\n` }),
    "python3.12": (args) => (args.at(-2) === "stamp" ? { out: "the stamp\n" } : 0),
    ditto: (args) => { makeApp(path.join(args.at(-1), "KiroCrew.app"), inZip); return 0; },
    rm: (args) => { fs.rmSync(args.at(-1), { recursive: true, force: true }); return 0; },
    ...answers,
  };
  const spawn = (exe, args, options) => {
    const quietly = exe === "/usr/sbin/taskpolicy";
    if (quietly) { assert.deepEqual(args.slice(0, 2), ["-c", "utility"]); [, , exe, ...args] = args; }
    const child = new EventEmitter();
    Object.assign(child, { pid: 7, unref() {}, stdout: new EventEmitter(), stderr: new EventEmitter() });
    const name = path.basename(exe);
    const call = { name, exe, args, options, quietly, ended: null };
    child.kill = () => setImmediate(() => { call.ended = "SIGKILL"; child.emit("close", null, "SIGKILL"); });
    calls.push(call);
    if (options.detached) return child;
    const answer = does[name] ? does[name](args) : 0;
    if (answer === "hangs") {
      // A test that fails must not leave a preparation, whose own limit is minutes.
      t.after(() => child.kill());
      return child;
    }
    setImmediate(() => {
      if (answer instanceof Error) { child.emit("error", answer); return; }
      if (answer && answer.out) child.stdout.emit("data", answer.out);
      child.emit("close", typeof answer === "number" ? answer : 0, null);
    });
    return child;
  };
  return {
    dir, app, root, file, calls, spawn,
    // Where an earlier run left this download, or a test puts it.
    earlier: path.join(root, "unpacked-KiroCrew.zip-earlier", "next"),
    /** What lies in the folder of each attempt. */
    left: () => (fs.existsSync(root) ? fs.readdirSync(root) : []).filter((name) => name.startsWith("unpacked"))
      .map((name) => fs.readdirSync(path.join(root, name)).map((entry) => path.join(root, name, entry))),
    names: () => calls.map((c) => (c.name === "codesign" ? `codesign ${c.args[0]}` : c.name)),
    make: (extra = {}) => createMacPrepare({ log: quiet, root, app, spawn, env: {}, ...extra }),
  };
}

const RUN = path.basename(process.execPath);

test("an update is unpacked, checked, and only then run once", async (t) => {
  const h = setUp(t);
  const p = h.make({ env: { PATH: "/usr/bin", KIROCREW_HOME: h.dir, A_KEY: "of the person" } });
  assert.deepEqual(await p.prepare(h.file, "1.1.0"), { ready: true });
  // The program's name before the signature: read after it, the name could be another one.
  assert.deepEqual(h.names(), ["ditto", "codesign -d", "plutil", "codesign --verify", "plutil", "python3.12"]);
  assert.ok(h.calls.every((c) => c.quietly), "all of it behind the person's own work");
  const [ditto, , named, verify, , run] = h.calls;
  const next = path.join(ditto.args.at(-1), "next");
  assert.deepEqual(h.left(), [[next]], "what waits is no app that a link could open");
  assert.equal(named.args[1], "CFBundleExecutable");
  assert.deepEqual(verify.args, [
    "--verify", "--deep", "--strict", "--all-architectures", "-R=identifier \"x\" and leaf = H\"1\"", next,
  ], "Squirrel's check, against the running app's own requirement");
  assert.equal(run.exe, path.join(h.app, BACKEND, "python3.12"));
  assert.deepEqual(run.args.slice(4), ["apart", path.join(path.dirname(next), "KiroCrew.app", PROGRAM), "-e", "1"],
    "in an app folder macOS looks at the whole app, and as a program of its own it has none of this app's rights");
  assert.deepEqual(run.options.env, { ELECTRON_RUN_AS_NODE: "1" },
    "without it this is a second Kiro Crew, and the rest is not for a program that somebody can have changed");
});

/** An update that calls its program `name`. */
const calls = (name) => ({ answers: { plutil: ([, key]) => ({ out: `${key === "CFBundleExecutable" ? name : "1.1.0"}\n` }) } });

test("the program of another channel's update, which has another name, is the one that runs", async (t) => {
  const h = setUp(t, calls("KiroCrew Nightly"));
  assert.deepEqual(await h.make().prepare(h.file, "1.1.0"), { ready: true });
  assert.equal(path.basename(h.calls.at(-1).args.at(-3)), "KiroCrew Nightly");
});

test("a requirement that the signature only implies is read too", async (t) => {
  const h = setUp(t, { requirement: "# designated => cdhash H\"2\"\n" });
  await h.make().prepare(h.file, "1.1.0");
  assert.ok(h.calls.some((c) => c.args.includes("-R=cdhash H\"2\"")));
});

for (const [name, options] of [
  ["whose signature is not the running app's", { answers: { codesign: (args) => (args[0] === "-d" ? { out: "designated => x\n" } : 3) } }],
  ["that is another version than the feed said", { inZip: "1.0.5" }],
  ["for an app without a signature", { requirement: "" }],
  ["whose program has no name", calls("")],
  ["whose program is a folder", calls("..")],
  ["whose program lies somewhere else", calls("../../../KiroCrew")],
  ["that does not fit on the disk", { answers: { ditto: () => 1 } }],
  ["that holds no app", { answers: { ditto: () => 0 } }],
  ["when a system program is missing", { answers: { ditto: () => new Error("ENOENT") } }],
]) {
  test(`an update ${name} is not run, not kept, and left to Squirrel`, async (t) => {
    const h = setUp(t, options);
    const p = h.make();
    assert.deepEqual(await p.prepare(h.file, "1.1.0"), { ready: false });
    assert.ok(!h.names().includes("python3.12"));
    assert.equal(p.install({ relaunch: true }), false);
    assert.deepEqual(h.left(), []);
  });
}

test("an update that lies there from the last run is checked and serves again", async (t) => {
  const h = setUp(t);
  makeApp(h.earlier, "1.1.0");
  const p = h.make();
  assert.deepEqual(await p.prepare(h.file, "1.1.0"), { ready: true });
  assert.ok(!h.names().includes("ditto"));
  assert.ok(h.names().includes("codesign --verify"));
  await p.confirm();
  p.install({ relaunch: true });
  assert.equal(h.calls.at(-1).args[5], h.earlier);
});

test("an update for another processor that lies there from the last run is not taken for this one", async (t) => {
  const h = setUp(t);
  makeApp(path.join(h.root, "unpacked-KiroCrew-x64.zip-earlier", "next"), "1.1.0");
  assert.deepEqual(await h.make().prepare(h.file, "1.1.0"), { ready: true });
  assert.ok(h.names().includes("ditto"));
  assert.equal(h.left().length, 1);
  assert.match(h.left()[0][0], /unpacked-KiroCrew\.zip-/);
});

test("what lies there of an older update makes room for the newer one", async (t) => {
  // Two free bytes until the older one is gone.
  const h = setUp(t, { inZip: "1.2.0" });
  makeApp(h.earlier, "1.1.0");
  t.mock.method(fs.promises, "statfs", async () => ({ bavail: fs.existsSync(h.earlier) ? 2 : 1e9, bsize: 1 }));
  assert.deepEqual(await h.make().prepare(h.file, "1.2.0"), { ready: true });
  assert.deepEqual(h.left().map(([next]) => versionOf(next)), ["1.2.0"]);
});

test("the unpacking that a crashed app left running disturbs nothing, and what it made goes too", async (t) => {
  let orphanFills = true;
  const h = setUp(t, { answers: {
    rm: (args) => {
      // `rm` finds a new file in a folder that it has just emptied.
      if (orphanFills && args.at(-1) === path.dirname(h.earlier)) return 1;
      fs.rmSync(args.at(-1), { recursive: true });
      return 0;
    },
    "python3.12": () => { orphanFills = false; return 0; },
  } });
  makeApp(path.join(path.dirname(h.earlier), "KiroCrew.app"), "1.1.0");
  assert.deepEqual(await h.make().prepare(h.file, "1.1.0"), { ready: true });
  assert.equal(h.left().length, 1);
  assert.notEqual(path.dirname(h.left()[0][0]), path.dirname(h.earlier));
});

test("nothing is unpacked where the app may not be changed, on another disk, or without room", async (t) => {
  const stat = fs.promises.stat;
  for (const [why, prepare] of [
    ["permission", (h) => t.mock.method(fs.promises, "access", async (place) => { if (place === h.app) throw new Error("EACCES"); })],
    ["another disk", (h) => t.mock.method(fs.promises, "stat", async (place) => (place === h.app ? { dev: -1 } : stat(place)))],
    ["free disk space", () => t.mock.method(fs.promises, "statfs", async () => ({ bavail: 2, bsize: 4 }))],
  ]) {
    const said = [];
    const h = setUp(t);
    const mock = prepare(h);
    const p = h.make({ log: { ...quiet, info: (line) => said.push(line) } });
    assert.deepEqual(await p.prepare(h.file, "1.1.0"), { ready: false }, why);
    mock.mock.restore();
    assert.deepEqual(h.calls, [], why);
    assert.ok(said.some((line) => line.includes(why)), `${why}: ${said}`);
  }
});

test("a version that macOS did not let in goes by Squirrel, a newer one is prepared again", async (t) => {
  const h = setUp(t, { inZip: "1.2.0" });
  fs.mkdirSync(h.root, { recursive: true });
  fs.writeFileSync(path.join(h.root, "refused"), "1.1.0");
  const p = h.make();
  assert.deepEqual(await p.prepare(h.file, "1.1.0"), { ready: false });
  assert.deepEqual(h.calls, []);
  await p.sweep();
  assert.deepEqual(await p.prepare(h.file, "1.1.0"), { ready: false }, "a sweep does not forget it");
  assert.deepEqual(await p.prepare(h.file, "1.2.0"), { ready: true });
});

test("unpacking that outlives its limit is ended, and the update offered without it", BOUNDED, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const h = setUp(t, { answers: { ditto: () => "hangs" } });
  const preparing = h.make({ limitMs: 5 }).prepare(h.file, "1.1.0");
  await until(t, () => h.names().includes("ditto"));
  t.mock.timers.tick(5);
  assert.deepEqual(await preparing, { ready: false });
  await until(t, () => h.left().length === 0);
});

test("a preparation that is ended just as its folder is made leaves none", async (t) => {
  const h = setUp(t);
  const p = h.make();
  const { mkdtemp } = fs.promises;
  t.mock.method(fs.promises, "mkdtemp", async (prefix) => { await p.sweep(); return mkdtemp(prefix); });
  assert.deepEqual(await p.prepare(h.file, "1.1.0"), { ready: false });
  assert.deepEqual(h.left(), []);
});

test("a quit while it is unpacked ends the unpacking and leaves the update to Squirrel", BOUNDED, async (t) => {
  const h = setUp(t, { answers: { ditto: () => "hangs" } });
  const p = h.make();
  const preparing = p.prepare(h.file, "1.1.0");
  await until(t, () => h.names().includes("ditto"));
  assert.equal(await p.confirm(), false);
  assert.deepEqual(await preparing, { ready: false });
  assert.equal(p.install({ relaunch: true }), false);
});

test("an app that ends without the update takes the unpacking with it", BOUNDED, async (t) => {
  const h = setUp(t, { answers: { ditto: () => "hangs" } });
  const others = process.listeners("exit");
  const preparing = h.make().prepare(h.file, "1.1.0");
  await until(t, () => h.names().includes("ditto"));
  const own = process.listeners("exit").filter((fn) => !others.includes(fn));
  assert.equal(own.length, 1, "of the programs that have ended nothing stays");
  own[0]();
  assert.deepEqual(await preparing, { ready: false });
  assert.equal(h.calls.find((c) => c.name === "ditto").ended, "SIGKILL");
  assert.deepEqual(process.listeners("exit"), others);
});

test("a sweep ends the unpacking first, and nothing of that turn runs after it", BOUNDED, async (t) => {
  const h = setUp(t, { answers: { ditto: () => "hangs" } });
  const p = h.make();
  const preparing = p.prepare(h.file, "1.1.0");
  await until(t, () => h.names().includes("ditto"));
  await p.sweep();
  assert.deepEqual(await preparing, { ready: false });
  assert.deepEqual(h.names().slice(-2), ["ditto", "rm"]);
  assert.deepEqual(h.left(), []);
});

test("at the quit the update is stamped, then checked once more, at full speed", async (t) => {
  const h = setUp(t);
  const p = h.make();
  await p.prepare(h.file, "1.1.0");
  h.calls.length = 0;
  assert.equal(p.install({ relaunch: true }), false, "nothing goes in before that");
  assert.equal(await p.confirm(), true);
  // With the stamp after the check, a change between the two would go in.
  assert.deepEqual(h.names(), ["python3.12", "plutil", "codesign --verify", "plutil"]);
  assert.deepEqual(h.calls[0].args.slice(-2), ["stamp", h.left()[0][0]]);
  assert.ok(h.calls.every((c) => !c.quietly), "the person waits for this one");
});

test("an update that cannot be stamped does not go in", async (t) => {
  const h = setUp(t, { answers: { "python3.12": (args) => (args.at(-2) === "stamp" ? 1 : 0) } });
  const p = h.make();
  await p.prepare(h.file, "1.1.0");
  assert.equal(await p.confirm(), false);
  assert.equal(p.install({ relaunch: true }), false);
});

test("an update that somebody changed after its check does not go in", async (t) => {
  let intact = true;
  const h = setUp(t, { answers: { codesign: (args) => (args[0] === "-d" ? { out: "designated => x\n" } : intact ? 0 : 3) } });
  const p = h.make();
  assert.deepEqual(await p.prepare(h.file, "1.1.0"), { ready: true });
  intact = false;
  assert.equal(await p.confirm(), false);
  assert.equal(p.install({ relaunch: true }), false);
});

for (const [name, options, before] of [
  ["is still being unpacked", { answers: { ditto: () => "hangs" } }, (h) => h.names().includes("ditto")],
  ["was changed", { answers: { plutil: ([, key, , plist]) => ({ out: key === "CFBundleExecutable" ? RUN : fs.existsSync(path.join(plist, "..", "..", "changed")) ? "9.9.9" : "1.1.0" }) } }, null],
]) {
  test(`an update that ${name} at the quit makes room for Squirrel, which unpacks it again`, BOUNDED, async (t) => {
    const h = setUp(t, options);
    const p = h.make();
    const preparing = p.prepare(h.file, "1.1.0");
    if (before) await until(t, () => before(h));
    else {
      await preparing;
      fs.writeFileSync(path.join(h.left()[0][0], "changed"), "");
    }
    assert.equal(h.left().length, 1);
    assert.equal(await p.confirm(), false);
    await until(t, () => h.left().length === 0);
  });
}

test("a check that ends with the app neither calls the update changed nor deletes it", BOUNDED, async (t) => {
  let hangs = false;
  const said = [];
  const h = setUp(t, { answers: { codesign: (args) => (args[0] === "-d" ? { out: "designated => x\n" } : hangs ? "hangs" : 0) } });
  const p = h.make({ log: { ...quiet, error: (line) => said.push(line) } });
  await p.prepare(h.file, "1.1.0");
  hangs = true;
  h.calls.length = 0;
  const others = process.listeners("exit");
  const looks = t.mock.method(fs.promises, "readdir");
  const checked = p.confirm();
  await until(t, () => h.names().includes("codesign --verify"));
  process.listeners("exit").find((fn) => !others.includes(fn))(); // a log-out ends the app now
  assert.equal(await checked, false);
  assert.deepEqual(said, []);
  await new Promise(setImmediate);
  assert.equal(looks.mock.callCount(), 0, "a deletion looks for the folders first");
});

test("a check at the quit that does not come back is ended, and the quit goes on with Squirrel", BOUNDED, async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let hangs = false;
  const said = [];
  const h = setUp(t, { answers: { codesign: (args) => (args[0] === "-d" ? { out: "designated => x\n" } : hangs ? "hangs" : 0) } });
  const p = h.make({ checkLimitMs: 5, log: { ...quiet, error: (line) => said.push(line) } });
  await p.prepare(h.file, "1.1.0");
  hangs = true;
  h.calls.length = 0;
  const checked = p.confirm();
  await until(t, () => h.names().includes("codesign --verify"));
  t.mock.timers.tick(5);
  assert.equal(await checked, false);
  await until(t, () => h.calls.findLast((c) => c.name === "codesign").ended === "SIGKILL");
  assert.equal(p.install({ relaunch: true }), false);
  assert.equal(said.length, 1, `not called changed as well: ${said}`);
  await until(t, () => h.left().length === 0); // the room for Squirrel
});

/** Make this run the start after a plain quit whose update did not go in. */
function startWithoutUpdate(t) {
  takeOpenedBehind({ osPlatform: "darwin", env: { [OPENED_BEHIND]: WITHOUT_UPDATE } });
  t.after(() => takeOpenedBehind({ osPlatform: "darwin", env: {} }));
}

for (const [relaunch, second, says] of [[true, false, ["1", "1"]], [true, true, ["1", "1"]], [false, false, ["0", "1"]], [false, true, ["0", "0"]]]) {
  test(`the exchange is left to a program that outlives the app, relaunch ${relaunch}, ${second ? "after an update that did not go in" : "after any other start"}`, async (t) => {
    if (second) startWithoutUpdate(t);
    const h = setUp(t);
    const p = h.make();
    await p.prepare(h.file, "1.1.0");
    await p.confirm();
    assert.equal(p.install({ relaunch }), true);
    const { exe, args, options, quietly } = h.calls.at(-1);
    const [[next]] = h.left();
    assert.equal(exe, path.join(h.app, BACKEND, "python3.12"), "the running app's own");
    assert.equal(options.detached, true);
    assert.deepEqual(options.env, {}, "the new version starts with the login session's, not with this app's");
    assert.equal(quietly, false);
    assert.deepEqual(args.slice(0, 3), ["-I", "-S", "-c"]);
    assert.equal(args[3], fs.readFileSync(SWITCH, "utf8"), "not read from a file at that moment");
    assert.deepEqual(args.slice(4), [String(process.pid), next, "the stamp", h.app, ...says, path.join(h.root, "refused"), "1.1.0"]);
    assert.equal(versionOf(h.app), "1.0.0", "nothing moves while the app runs");
  });
}

test("the new start gets the home and the port that this one was given, and nothing else of its environment", async (t) => {
  const h = setUp(t);
  const given = { KIROCREW_PORT: "5999", KIROCREW_NODE: "/x", KIROCREW_OPENED_BEHIND: WITH_UPDATE, PATH: "/usr/bin" };
  const p = h.make({ env: { ...given, KIROCREW_HOME: path.join(h.dir, "a", "..", "other") } });
  await p.prepare(h.file, "1.1.0");
  await p.confirm();
  p.install({ relaunch: true });
  assert.deepEqual(h.calls.at(-1).options.env, { KIROCREW_HOME: path.join(h.dir, "other"), KIROCREW_PORT: "5999" });
});

test("a link in the place of the exchange program's log leads the app to no other file", async (t) => {
  const h = setUp(t);
  const p = h.make();
  await p.prepare(h.file, "1.1.0");
  await p.confirm();
  const theirs = path.join(h.dir, "theirs");
  fs.writeFileSync(theirs, "kept");
  // Windows makes the first kind for an administrator only.
  for (const link of process.platform === "win32" ? [fs.linkSync] : [fs.symlinkSync, fs.linkSync]) {
    fs.rmSync(path.join(h.root, "switch.log"), { force: true });
    link(theirs, path.join(h.root, "switch.log"));
    assert.equal(p.install({ relaunch: true }), true);
    assert.equal(fs.readFileSync(theirs, "utf8"), "kept");
  }
});

test("an exchange program that does not start leaves the update to Squirrel", async (t) => {
  for (const refuses of [() => { throw new Error("EAGAIN"); }, () => Object.assign(new EventEmitter(), { pid: undefined, unref() {} })]) {
    const h = setUp(t);
    let ended = false;
    const p = h.make({ spawn: (...args) => (ended ? refuses() : h.spawn(...args)) });
    await p.prepare(h.file, "1.1.0");
    await p.confirm();
    ended = true;
    assert.equal(p.install({ relaunch: true }), false);
  }
});

test("the Python that the update proof gives its app is the job's own, also without a PATH, and is gone in the run after", { skip: process.platform === "win32" && "a script of macOS" }, (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kc-ota-stub-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const script = fs.readFileSync(path.join(__dirname, "..", "scripts", "stage3-autoupdate-test.sh"), "utf8");
  const from = script.indexOf("if [ -f backend-dist/.ota-test-placeholder ]");
  // A file, as in the job: `bash -c` can read this machine's own ~/.bashrc first, which may
  // put another Python before the job's.
  const makes = path.join(dir, "makes.sh");
  fs.writeFileSync(makes, script.slice(from, script.indexOf("\nfi\n", from) + 4));
  const placeholder = path.join(dir, "backend-dist", ".ota-test-placeholder");
  const stub = path.join(dir, "backend-dist", "kirocrew-backend", "bin", "python3.12");
  fs.mkdirSync(path.dirname(placeholder));
  fs.writeFileSync(placeholder, "");
  fs.mkdirSync(path.join(dir, "bin"));
  fs.writeFileSync(path.join(dir, "bin", "python3"), "#!/bin/sh\necho \"the job's $*\"\n", { mode: 0o755 });
  const run = (file, args, env) => childProcess.spawnSync(file, args, { cwd: dir, env, encoding: "utf8" });
  const make = (prepared) => assert.equal(run("/bin/bash", [makes], { OTA_PREPARED: prepared, PATH: `${path.join(dir, "bin")}:/usr/bin:/bin` }).status, 0);
  make("1");
  // install() starts it with an empty environment.
  assert.equal(run(stub, ["-V"], {}).stdout, "the job's -V\n");
  make("0");
  assert.equal(fs.existsSync(stub), false, "with it the app would not leave the update to Squirrel");
  make("1");
  fs.rmSync(placeholder);
  make("0");
  assert.equal(fs.existsSync(stub), true, "a real backend stays");
});

test("a universal app uses the gateway of this processor", async (t) => {
  const h = setUp(t);
  const own = path.join(h.app, BACKEND.replace("kirocrew-backend", `kirocrew-backend-${process.arch}`));
  fs.mkdirSync(own, { recursive: true });
  fs.writeFileSync(path.join(own, "python3.12"), "");
  const p = h.make();
  await p.prepare(h.file, "1.1.0");
  await p.confirm();
  p.install({ relaunch: true });
  assert.equal(h.calls.at(-1).exe, path.join(own, "python3.12"));
});

test("the exchange program and its caller are in the app", () => {
  const { build } = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "package.json"), "utf8"));
  for (const name of ["mac-prepare.js", "mac-switch.py"]) assert.ok(build.files.includes(`runtime/update/${name}`), name);
});

test("the first run of an update may read Rosetta, so the Intel app starts on Apple silicon, and gets nothing more", { skip: process.platform === "win32" && "a script of macOS" }, () => {
  const read = childProcess.spawnSync("python3", ["-I", "-S", "-c", "import runpy, sys; print(runpy.run_path(sys.argv[1])['FIRST_RUN'])", SWITCH], { encoding: "utf8" });
  assert.equal(read.status, 0, read.stderr);
  const profile = read.stdout.replace(/\s+/g, " ").trim();
  const reads = profile.match(/\(allow file-read\* (.*)\)$/)[1];
  for (const folder of ["/Library/Apple/usr/libexec/oah", "/private/var/db/oah"]) assert.ok(reads.includes(`(subpath "${folder}")`), folder);
  const allowed = [...profile.matchAll(/\(allow ([^\s)]+)/g)].map((match) => match[1]);
  assert.deepEqual(allowed, ["process-exec*", "sysctl-read", "file-read-metadata", "file-read*"]);
  assert.match(profile, /^\(version 1\) \(deny default\)/);
});

// The program itself, with real processes. Only macOS has the rename that exchanges two folders,
// and the app's own Python is a 3.12. In a macOS job of the CI they are never skipped: there
// is no other place that runs them (platform-tests.yml and ota-test.yml).
const mac = process.platform === "darwin";
const python = mac && childProcess.spawnSync("python3", ["-c", "import os; os.PRIO_DARWIN_BG"]).status === 0;
const onMac = { ...BOUNDED, skip: !(mac && (python || process.env.CI)) && "needs macOS and Python 3.12" };

const runStamp = (app, code = fs.readFileSync(SWITCH, "utf8")) => childProcess.spawnSync("python3", ["-I", "-S", "-c", code, "stamp", app], { encoding: "utf8" });
const stampOf = (app) => runStamp(app).stdout.trim();

/**
 * Runs mac-switch.py for an app whose process is `pid`, without the wait before the deletion
 * and with a note in place of `open` (`opened`). `waits` resolves once it watches that process. When
 * it goes on, it says whether the app had done its last act, which is to make the file `gone`.
 * `meanwhile` is Python that runs before the exchange.
 */
function runSwitch(h, pid, { front = "0", again = "1", checked = stampOf(h.earlier), meanwhile = "pass", chosen = {} } = {}) {
  let code = fs.readFileSync(SWITCH, "utf8");
  const kept = "${KIROCREW_HOME:+ home=$KIROCREW_HOME}${KIROCREW_PORT:+ port=$KIROCREW_PORT}${LC_CTYPE:+ locale}";
  const note = `echo "$* behind=$${OPENED_BEHIND}${kept}" >> '${path.join(h.dir, "opened")}'`;
  for (const [from, to] of [
    ["\"/usr/bin/open\"", `"/bin/sh", "-c", ${JSON.stringify(note)}, "open"`],
    ["DELETE_AFTER_S = 30", "DELETE_AFTER_S = 0"],
    ["return bool(queue.control([exits], 1, QUIT_LIMIT_S))", "queue.control([exits], 0); print(flush=True); return bool(queue.control(None, 1, QUIT_LIMIT_S))"],
    ["    everybody = [", `    print(os.path.exists(${JSON.stringify(path.join(h.dir, "gone"))}), flush=True)\n    ${meanwhile}\n    everybody = [`],
  ]) {
    assert.ok(code.includes(from), from);
    code = code.replace(from, to);
  }
  const args = ["-I", "-S", "-c", code, String(pid), h.earlier, checked, h.app, front, again, path.join(h.root, "refused"), "1.1.0"];
  // Without a locale, as in the product, Python sets one for itself.
  const child = childProcess.spawn("python3", args, { stdio: ["ignore", "pipe", "inherit"], env: { PATH: process.env.PATH, ...chosen } });
  let said = "";
  child.stdout.on("data", (data) => { said += data; });
  return {
    said: () => said.trim(),
    waits: new Promise((resolve) => { child.stdout.once("data", resolve); }),
    ended: new Promise((resolve) => { child.once("exit", resolve); }),
  };
}

const opened = (h) => (fs.existsSync(path.join(h.dir, "opened")) ? fs.readFileSync(path.join(h.dir, "opened"), "utf8") : "");

test("the exchange waits for the app to end, then deletes the replaced version", onMac, async (t) => {
  const h = setUp(t);
  makeApp(h.earlier, "1.1.0");
  const app = childProcess.spawn("/bin/sh", ["-c", "read line; : > \"$1\"", "sh", path.join(h.dir, "gone")], { stdio: ["pipe", "ignore", "inherit"] });
  const run = runSwitch(h, app.pid, { front: "1" });
  await Promise.race([run.waits, run.ended]);
  app.stdin.end();
  assert.equal(await run.ended, 0);
  assert.equal(run.said(), "True", "it went on after the app's last act");
  assert.equal(versionOf(h.app), "1.1.0");
  assert.equal(opened(h), `-n ${h.app} behind=\n`, "the app was opened again, once and in front");
  assert.deepEqual(h.left(), [[]]);
  assert.equal(fs.existsSync(path.join(h.root, "refused")), false);
});

test("after a plain quit the app opens again too, behind what the person does by then", onMac, async (t) => {
  const h = setUp(t);
  makeApp(h.earlier, "1.1.0");
  // "0": also when the last quit did not get its update in.
  assert.equal(await runSwitch(h, 999999, { again: "0" }).ended, 0);
  assert.equal(versionOf(h.app), "1.1.0");
  assert.equal(opened(h), `-n -g ${h.app} behind=${WITH_UPDATE}\n`);
});

test("the app opens again with the home and the port of the start before, and nothing that Python has added", onMac, async (t) => {
  const h = setUp(t);
  makeApp(h.earlier, "1.1.0");
  const chosen = { KIROCREW_HOME: "/Users/x/other", KIROCREW_PORT: "5999" };
  assert.equal(await runSwitch(h, 999999, { front: "1", chosen }).ended, 0);
  assert.equal(opened(h), `-n ${h.app} behind= home=/Users/x/other port=5999\n`);
});

for (const [who, meanwhile, opens] of [
  ["this person", "pass", { 1: "", 0: "" }],
  // To the program it runs as somebody else then, and the app below as another person's.
  ["another person of this Mac", "os.getuid = lambda: -1", { 1: "-n behind=", 0: `-n -g behind=${WITHOUT_UPDATE}` }],
]) {
  test(`an app that ${who} has open meanwhile is left alone, and the update kept`, onMac, async (t) => {
    const h = setUp(t);
    makeApp(h.earlier, "1.1.0");
    // The Node of this test is the app's program that runs. Its command names another place, as
    // the one of an app that was started in a terminal can. A copy of it may not find its libraries.
    const programs = path.join(h.app, "Contents", "MacOS");
    fs.rmdirSync(programs);
    fs.symlinkSync(path.dirname(fs.realpathSync(process.execPath)), programs);
    for (const [front, again] of [["1", "1"], ["0", "1"], ["0", "0"]]) {
      fs.rmSync(path.join(h.dir, "opened"), { force: true });
      assert.equal(await runSwitch(h, 999999, { front, again, meanwhile }).ended, 0);
      assert.equal(opened(h).trim().replace(` ${h.app}`, ""), again === "1" ? opens[front] : "", "never a second one of the same person");
    }
    assert.equal(versionOf(h.app), "1.0.0");
    assert.equal(versionOf(h.earlier), "1.1.0");
    assert.equal(fs.existsSync(path.join(h.root, "refused")), false, "the next quit exchanges them");
  });
}

for (const [name, front, again, said] of [
  ["opens the old version in front after a restart", "1", "1", "-n APP behind=\n"],
  ["opens the old version behind after a plain quit", "0", "1", `-n -g APP behind=${WITHOUT_UPDATE}\n`],
  ["opens nothing after a second plain quit", "0", "0", ""],
]) {
  test(`an exchange that is refused ${name}, and says so for the next time`, onMac, async (t) => {
    const h = setUp(t);
    makeApp(h.earlier, "1.1.0");
    const applications = path.dirname(h.app);
    fs.chmodSync(applications, 0o500);
    try {
      assert.equal(await runSwitch(h, 999999, { front, again }).ended, 0);
    } finally {
      fs.chmodSync(applications, 0o700);
    }
    assert.equal(versionOf(h.app), "1.0.0");
    assert.equal(opened(h), said.replace("APP", h.app));
    assert.equal(fs.readFileSync(path.join(h.root, "refused"), "utf8"), "1.1.0");
  });
}

/** Put a shell script in the place of the app's program, and start it: as `usual`, or as the first run of an update. */
function standIn(h, script) {
  const program = path.join(h.app, PROGRAM);
  fs.writeFileSync(program, `#!/bin/sh\n${script}\n`, { mode: 0o755 });
  const code = fs.readFileSync(SWITCH, "utf8");
  return { usual: [program], first: ["python3", "-I", "-S", "-c", code, "apart", program] };
}

test("the new version's first run is a program of its own to macOS, and the one that a kill reaches", onMac, async (t) => {
  const h = setUp(t);
  const asks = "import ctypes, sys; print(ctypes.CDLL(None).responsibility_get_pid_responsible_for_pid(int(sys.argv[1])))";
  /** Whether macOS counts it as a part of itself, not of whoever has started it. */
  const own = async ([file, ...args]) => {
    const child = childProcess.spawn(file, args, { stdio: ["pipe", "pipe", "inherit"] });
    t.after(() => child.kill("SIGKILL"));
    await new Promise((resolve, reject) => { child.stdout.once("data", resolve); child.once("exit", reject); });
    return Number(childProcess.spawnSync("python3", ["-c", asks, String(child.pid)], { encoding: "utf8" }).stdout) === child.pid;
  };
  const { usual, first } = standIn(h, "echo runs; read line");
  assert.equal(await own(usual), false);
  assert.equal(await own(first), true);
});

test("the new version's first run gets its words and environment, and its end is known", onMac, async (t) => {
  const h = setUp(t);
  const [file, ...args] = standIn(h, "echo $WORD $1; exit 3").first;
  const run = childProcess.spawnSync(file, [...args, "too"], { env: { PATH: process.env.PATH, WORD: "kept" }, encoding: "utf8" });
  assert.equal(run.stdout, "kept too\n");
  assert.equal(run.status, 3);
  fs.rmSync(path.join(h.app, PROGRAM));
  assert.notEqual(childProcess.spawnSync(file, args).status, 0);
});

test("whatever lies there at the first run can write nothing, read nothing of the person and start nothing", onMac, async (t) => {
  const h = setUp(t);
  const secret = path.join(h.dir, "secret");
  const made = path.join(h.dir, "made");
  fs.writeFileSync(secret, "s\n");
  for (const [script, usually] of [
    ["echo x > \"$1\" && echo writes; read x < \"$2\" && echo reads; (:) && echo forks", "writes\nreads\nforks\n"],
    ["exec /usr/bin/touch \"$1\"", ""],
  ]) {
    for (const [how, [file, ...args]] of Object.entries(standIn(h, script))) {
      fs.rmSync(made, { force: true });
      const { stdout } = childProcess.spawnSync(file, [...args, made, secret], { encoding: "utf8" });
      assert.equal(stdout, how === "usual" ? usually : "", script);
      assert.equal(fs.existsSync(made), how === "usual", script);
    }
  }
});

test("the stamp of an app is another one after any change, and the same one in another place", onMac, async (t) => {
  const h = setUp(t);
  const plist = path.join(h.app, "Contents", "Info.plist");
  const other = path.join(h.dir, "other");
  fs.symlinkSync("Info.plist", path.join(h.app, "Contents", "link"));
  let before = stampOf(h.app);
  assert.match(before, /^[0-9a-f]{64}$/);
  for (const [change, does] of [
    ["the same number of other bytes, with the old times put back", () => {
      const { atime, mtime } = fs.statSync(plist);
      fs.writeFileSync(plist, "9.0.0");
      fs.utimesSync(plist, atime, mtime);
    }],
    ["a new permission", () => fs.chmodSync(plist, 0o755)],
    ["a new file", () => fs.writeFileSync(path.join(h.app, BACKEND, "sitecustomize.py"), "")],
    ["a file less", () => fs.rmSync(path.join(h.app, BACKEND, "sitecustomize.py"))],
    ["a link to something else", () => {
      fs.rmSync(path.join(h.app, "Contents", "link"));
      fs.symlinkSync("MacOS", path.join(h.app, "Contents", "link"));
    }],
    ["another file under the old name", () => {
      fs.copyFileSync(plist, other);
      fs.renameSync(other, plist);
    }],
    ["something beside Contents", () => fs.mkdirSync(path.join(h.app, "more"))],
  ]) {
    does();
    const after = stampOf(h.app);
    assert.notEqual(after, before, change);
    before = after;
  }
  fs.renameSync(h.app, other);
  assert.equal(stampOf(other), before, "the exchange is a rename");
  fs.cpSync(other, h.app, { recursive: true });
  assert.notEqual(stampOf(h.app), before, "a copy is something else");
});

test("an app that could be changed from elsewhere later has no stamp", onMac, async (t) => {
  const h = setUp(t);
  const none = ({ stdout, stderr }, why) => { assert.equal(stdout, ""); assert.match(stderr, why); };
  assert.notEqual(stampOf(h.app), "");
  const link = path.join(h.dir, "a link");
  fs.symlinkSync(h.app, link);
  none(runStamp(link), /a link is a link/);
  // A mounted disk, without mounting one: what lies in the app is on another disk than the app.
  const code = fs.readFileSync(SWITCH, "utf8").replace("disk = os.lstat(app).st_dev", "disk = -1");
  none(runStamp(h.app, code), /Contents' is in more than one place/);
  fs.linkSync(path.join(h.app, "Contents", "Info.plist"), path.join(h.dir, "a second name"));
  none(runStamp(h.app), /Info\.plist' is in more than one place/);
});

/** The update, which another program changes after its check. Returns the stamp from before. */
function changed(h, change = (file) => fs.writeFileSync(file, "9.9.9")) {
  makeApp(h.earlier, "1.1.0");
  const checked = stampOf(h.earlier);
  change(path.join(h.earlier, "Contents", "Info.plist"));
  return checked;
}

for (const [what, change] of [
  ["changes", undefined],
  ["gives a second name, to change it later,", (file) => fs.linkSync(file, `${file}.later`)],
]) {
  test(`an update that somebody ${what} after its check does not stay: the old version is put back and opened`, onMac, async (t) => {
    const h = setUp(t);
    const { ino } = fs.statSync(h.app);
    assert.equal(await runSwitch(h, 999999, { checked: changed(h, change) }).ended, 0);
    assert.equal(versionOf(h.app), "1.0.0");
    assert.equal(fs.statSync(h.app).ino, ino);
    assert.equal(opened(h), `-n -g ${h.app} behind=${WITHOUT_UPDATE}\n`);
    assert.equal(fs.readFileSync(path.join(h.root, "refused"), "utf8"), "1.1.0");
  });
}

test("a link in the place of the refusal's note leads the program to no other file", onMac, async (t) => {
  const theirs = (h) => path.join(h.dir, "theirs");
  for (const link of [fs.symlinkSync, fs.linkSync]) {
    const h = setUp(t);
    const checked = changed(h);
    fs.writeFileSync(theirs(h), "kept");
    link(theirs(h), path.join(h.root, "refused"));
    assert.equal(await runSwitch(h, 999999, { checked }).ended, 0);
    assert.equal(fs.readFileSync(theirs(h), "utf8"), "kept");
    assert.equal(fs.readFileSync(path.join(h.root, "refused"), "utf8"), "1.1.0");
  }
});

test("an update that is gone with its whole folder, where nothing can be noted either, does not keep the app closed", onMac, async (t) => {
  const h = setUp(t);
  makeApp(h.earlier, "1.1.0");
  const checked = stampOf(h.earlier);
  fs.rmSync(h.root, { recursive: true });
  assert.equal(await runSwitch(h, 999999, { checked }).ended, 0);
  assert.equal(opened(h), `-n -g ${h.app} behind=${WITHOUT_UPDATE}\n`);
});

test("a changed update that macOS does not let out of the app's place again is not opened", onMac, async (t) => {
  const h = setUp(t);
  const once = "globals().update(exchange=lambda new, app, ways=[lambda *_: os.stat(''), exchange]: ways.pop()(new, app))";
  assert.notEqual(await runSwitch(h, 999999, { checked: changed(h), meanwhile: once }).ended, 0);
  assert.equal(opened(h), "");
  assert.equal(versionOf(h.earlier), "1.0.0", "the old version is still there");
});

// ---- the feed lane ------------------------------------------------------------------

const DOWNLOADED = { version: "1.1.0", downloadedFile: "/cache/KiroCrew.zip" };

function memory() {
  const data = {};
  return { get: (key, none) => (key in data ? data[key] : none), set: (key, value) => { data[key] = value; } };
}

/**
 * The feed lane of a Mac app on 1.0.0, with 1.1.0 on the feed. `store` is what the app keeps
 * from one start to the next, `overnight` the switch that fetches an update by itself.
 */
function lane(t, { intact = true, unpacks = true, starts = intact && unpacks, openBehind = null, stopGateway = async () => {}, store = memory(), overnight = false } = {}) {
  t.after(resetRelaunchIntent);
  const calls = [];
  let finish = null;
  const { deps, emit, states } = makeDeps({ osPlatform: "darwin" });
  const quitHooks = new Set();
  const appEvents = new EventEmitter();
  const native = new EventEmitter();
  let sessionEnds = false;
  Object.assign(deps.app, {
    once: (ev, fn) => { if (ev === "before-quit") quitHooks.add(fn); else appEvents.once(ev, fn); },
    removeListener: (ev, fn) => { quitHooks.delete(fn); },
    quit: () => calls.push("quit"),
    relaunch: () => calls.push("relaunch"),
  });
  deps.autoUpdater.checkForUpdates = async () => emit("update-available", { version: "1.1.0" });
  deps.autoUpdater.downloadUpdate = async () => emit("update-downloaded", DOWNLOADED);
  const { quitAndInstall } = deps.autoUpdater;
  deps.autoUpdater.quitAndInstall = (...args) => { calls.push("squirrel"); quitAndInstall(...args); };
  const updater = initAutoUpdate({
    ...deps,
    nativeAutoUpdater: native,
    getAllWindows: () => [],
    stopGateway: async () => { calls.push("stopped"); await stopGateway(); },
    // As ipc-registrar.js does it.
    getAutoDownloadPreference: (version) => overnight || installRetry.waitsForQuit(store, "1.0.0", version),
    waitsForQuit: (version) => installRetry.waitsForQuit(store, "1.0.0", version),
    onInstallStarting: (install) => {
      if (install.to) calls.push([install.waits ? "waits" : "record", install.to]);
      installRetry.noteInstall(store, install);
    },
    showInstallWindow: () => calls.push("window"),
    openBehind: openBehind || (() => { calls.push("behind"); return true; }),
    isOsSessionEnding: () => sessionEnds,
    preparer: {
      prepare: (file, version) => { calls.push(["prepare", file, version]); return new Promise((resolve) => { finish = () => resolve({ ready: unpacks }); }); },
      confirm: async () => { calls.push("confirm"); return intact && unpacks; },
      install: (options) => { calls.push(["switch", options]); return starts; },
      sweep: async () => { calls.push("sweep"); },
      sweepAfterStart: () => {},
    },
  });
  const settle = async () => { for (let i = 0; i < 20; i += 1) await new Promise(setImmediate); };
  /** Electron's before-quit. Resolves whether the quit was held. */
  const quit = async () => {
    const hooks = [...quitHooks];
    quitHooks.clear();
    let held = false;
    for (const fn of hooks) fn({ preventDefault() { held = true; } });
    await settle();
    return held;
  };
  return {
    updater, calls, states, native, settle, quit,
    fail: (error) => emit("error", error),
    /** The person clicks the Dock icon. */
    openAgain: () => appEvents.emit("activate"),
    /** macOS asks every app to quit, because the person logs out, restarts or shuts down. */
    endSession: () => { sessionEnds = true; return quit(); },
    setSessionEnds: (ends) => { sessionEnds = ends; },
    stage: () => emit("update-downloaded", DOWNLOADED),
    finish: async () => { finish(); await settle(); },
  };
}

test("the restart is offered once the update lies ready", async (t) => {
  const h = lane(t);
  h.stage();
  assert.deepEqual(h.calls, [["prepare", "/cache/KiroCrew.zip", "1.1.0"]]);
  assert.equal(h.states.at(-1).state, "downloading");
  assert.equal(h.states.at(-1).stage, "preparing");
  assert.equal(h.updater.pendingVersion(), null, "the overnight restart waits for it too");
  await h.finish();
  assert.equal(h.states.at(-1).state, "downloaded");
  assert.equal(h.updater.pendingVersion(), "1.1.0");
});

test("Restart now checks it, exchanges it and comes back, without Squirrel and its window", async (t) => {
  const h = lane(t);
  h.stage();
  await h.finish();
  h.updater.relaunch();
  await h.quit();
  assert.deepEqual(h.calls.slice(1), ["quit", "confirm", "stopped", ["record", "1.1.0"], ["switch", { relaunch: true }], "quit"]);
  assert.ok(h.states.filter((s) => s.state === "installing").every((s) => s.reopens === true));
});

test("a plain quit puts it in, comes back behind and says that it comes back", async (t) => {
  const h = lane(t);
  h.stage();
  await h.finish();
  await h.quit();
  assert.deepEqual(h.calls.at(-2), ["switch", { relaunch: false }]);
  assert.ok(!h.calls.includes("behind"), "the exchange program opens it");
  assert.equal(comesBack(), true, "opening it once more starts no second one (quit-hold.js)");
  assert.ok(h.states.filter((s) => s.state === "installing").every((s) => s.reopens === true));
});

test("somebody who opens the app again before it has ended gets it back in front", async (t) => {
  const h = lane(t);
  h.stage();
  await h.finish();
  const quitting = h.quit();
  h.openAgain();
  await quitting;
  assert.deepEqual(h.calls.at(-2), ["switch", { relaunch: true }]);
});

test("a plain quit whose update Squirrel refuses brings this version back, behind", async (t) => {
  const h = lane(t, { unpacks: false });
  h.stage();
  await h.finish();
  await h.quit();
  assert.equal(h.calls.at(-1), "squirrel");
  h.fail(new Error("Code signature at URL did not pass validation"));
  assert.deepEqual(h.calls.slice(-2), ["behind", "quit"]);
  assert.ok(!h.calls.includes("relaunch"));
  assert.equal(comesBack(), true);
});

for (const [how, comes] of [["quit", "behind"], ["restart", "relaunch"]]) {
  test(`a ${how} while the update is unpacked ends when Squirrel refuses the update`, async (t) => {
    const h = lane(t, { unpacks: false });
    h.stage(); // and it is not finished
    if (how === "restart") h.updater.relaunch();
    await h.quit();
    assert.equal(h.calls.at(-1), "squirrel");
    h.fail(new Error("Code signature at URL did not pass validation"));
    assert.equal(h.states.at(-1).phase, "install", "not a failed download, which nobody quits for");
    assert.deepEqual(h.calls.slice(-2), [comes, "quit"]);
  });
}

test("a restart whose update Squirrel refuses brings this version back in front", async (t) => {
  const h = lane(t, { unpacks: false });
  h.stage();
  await h.finish();
  h.updater.relaunch();
  await h.quit();
  h.fail(new Error("Code signature at URL did not pass validation"));
  assert.deepEqual(h.calls.slice(-2), ["relaunch", "quit"]);
  assert.ok(!h.calls.includes("behind"));
});

test("a relaunch that is under way stays the only start when the update is refused", async (t) => {
  const h = lane(t, { unpacks: false });
  h.stage();
  await h.finish();
  noteRelaunch(); // the GPU fallback has called app.relaunch() before its quit
  await h.quit();
  h.fail(new Error("refused"));
  assert.equal(h.calls.at(-1), "quit");
  assert.ok(!h.calls.includes("behind") && !h.calls.includes("relaunch"));
});

test("an app that cannot be opened again still quits", async (t) => {
  const h = lane(t, { unpacks: false, openBehind: () => { throw new Error("EAGAIN"); } });
  h.stage();
  await h.finish();
  await h.quit();
  h.fail(new Error("refused"));
  assert.equal(h.calls.at(-1), "quit");
});

test("a log-out, a restart or a shut-down of the Mac is not held, and installs and opens nothing", async (t) => {
  const h = lane(t);
  h.stage();
  await h.finish();
  h.calls.length = 0;
  assert.equal(await h.endSession(), false);
  assert.deepEqual(h.calls, [["waits", "1.1.0"]]);
});

test("an update the person chose is still chosen after a log-out: staged at the next start without a click, in at the quit after", async (t) => {
  const store = memory();
  const first = lane(t, { store });
  await first.updater.check();
  assert.equal(first.states.at(-1).state, "found", "with the switch off it waits for a click");
  await first.updater.download();
  await first.finish();
  assert.equal(first.states.at(-1).armed, undefined);
  await first.endSession();

  assert.equal(installRetry.missed(store, "1.0.0"), false, "no install window, no restart");
  const second = lane(t, { store });
  await second.updater.check();
  await second.settle();
  await second.finish();
  assert.equal(second.states.at(-1).state, "downloaded");
  assert.equal(second.states.at(-1).armed, true, "the card says that it installs at the quit, and asks nothing");
  await second.quit();
  assert.deepEqual(second.calls.slice(-3), [["record", "1.1.0"], ["switch", { relaunch: false }], "quit"]);

  assert.equal(installRetry.missed(store, "1.0.0"), true, "an install that began and did not land is repeated as before");
  assert.equal(installRetry.missed(store, "1.1.0"), false);
  assert.equal(installRetry.waitsForQuit(store, "1.0.0", "1.1.0"), false, "in, and off the record");
});

test("an update that the overnight switch fetched is on record too, but nobody chose it", async (t) => {
  const store = memory();
  const h = lane(t, { store, overnight: true });
  await h.updater.check();
  await h.settle();
  await h.finish();
  await h.endSession();
  assert.equal(installRetry.missed(store, "1.0.0"), false);
  assert.equal(installRetry.waitsForQuit(store, "1.0.0", "1.1.0"), false, "with the switch off by then it stays away");
});

for (const [who, options, chosen] of [["the overnight restart", { unattended: true }, false], ["a person", {}, true]]) {
  test(`an automatic download that ${who} arms and a stuck gateway keeps out is ${chosen ? "" : "not "}the person's choice`, async (t) => {
    const store = memory();
    const stopGateway = async () => { throw Object.assign(new Error("still there"), { code: GATEWAY_STILL_RUNNING }); };
    const h = lane(t, { store, overnight: true, stopGateway });
    await h.updater.check();
    await h.settle();
    await h.finish();
    await h.updater.install(options);
    h.updater.relaunch(options);
    await h.quit();
    assert.deepEqual(h.calls.slice(-3), [["waits", "1.1.0"], "relaunch", "quit"]);
    assert.equal(installRetry.waitsForQuit(store, "1.0.0", "1.1.0"), chosen, "with the overnight switch off by then");
  });
}

test("Restart now after a log-out that was called off restarts the app, and the update waits", async (t) => {
  const h = lane(t);
  h.stage();
  await h.finish();
  h.calls.length = 0;
  // Another app has stopped the log-out. macOS does not say so, and this one still runs.
  h.setSessionEnds(true);
  h.updater.relaunch();
  assert.deepEqual(h.calls, ["relaunch", "quit"]);
  assert.equal(await h.quit(), false);
  assert.deepEqual(h.calls.at(-1), ["waits", "1.1.0"]);
});

test("a log-out during a quit that puts the update in ends that too", async (t) => {
  const h = lane(t);
  h.stage();
  await h.finish();
  h.updater.relaunch();
  h.calls.length = 0;
  const quitting = h.quit(); // now it asks the feed, stops the gateway and checks the update
  assert.equal(await h.endSession(), false);
  assert.equal(await quitting, true);
  assert.ok(!h.calls.some((call) => call[0] === "switch" || ["squirrel", "relaunch", "behind"].includes(call)), `${h.calls}`);
});

test("a gateway that cannot be stopped keeps the update out: this version comes back, except after a log-out", async (t) => {
  for (const [how, logsOut, opens] of [["quit", false, "behind"], ["restart", false, "relaunch"], ["quit", true, null], ["restart", true, null]]) {
    let refuse = null;
    const h = lane(t, { stopGateway: () => new Promise((_, reject) => { refuse = () => reject(Object.assign(new Error("still there"), { code: GATEWAY_STILL_RUNNING })); }) });
    h.stage();
    await h.finish();
    if (how === "restart") h.updater.relaunch();
    await h.quit();
    if (logsOut) assert.equal(await h.endSession(), false);
    h.calls.length = 0;
    refuse();
    await h.settle();
    assert.deepEqual(h.calls, [["waits", "1.1.0"], ...(opens ? [opens] : []), "quit"], `${how}, log-out ${logsOut}`);
    resetRelaunchIntent();
  }
});

test("a log-out while Squirrel stages the update is not held either, and no start repeats that install", async (t) => {
  const store = memory();
  const h = lane(t, { unpacks: false, store });
  h.stage();
  await h.finish();
  await h.quit();
  assert.equal(h.calls.at(-1), "squirrel");
  assert.equal(await h.quit(), true, "a second quit of the person is");
  assert.equal(await h.endSession(), false);
  assert.equal(h.calls.at(-1)[0], "waits");
  assert.equal(installRetry.missed(store, "1.0.0"), false);
  assert.equal(installRetry.waitsForQuit(store, "1.0.0", "1.1.0"), true);
});

for (const [name, options, ready] of [
  ["could not be unpacked", { unpacks: false }, true],
  ["is still being unpacked", { unpacks: false }, false],
  ["was changed since its check", { intact: false }, true],
  ["is ready, but whose exchange program does not start,", { starts: false }, true],
]) {
  test(`an update that ${name} goes in through Squirrel, behind the install window`, async (t) => {
    const h = lane(t, options);
    h.stage();
    if (ready) await h.finish();
    await h.quit();
    assert.deepEqual(h.calls.slice(-4), [["record", "1.1.0"], ["switch", { relaunch: false }], "window", "squirrel"]);
    assert.equal(h.states.at(-1).stage, "preparing");
    assert.equal(h.states.at(-1).reopens, true, "Squirrel always opens the app again");
  });
}

test("a repeated install at the start whose unpacking takes too long goes in through Squirrel, and has not failed", async (t) => {
  const store = memory();
  const h = lane(t, { unpacks: false, store });
  installRetry.noteInstall(store, { from: "1.0.0", to: "1.1.0", file: DOWNLOADED.downloadedFile });
  let now = 0;
  const sleep = async (ms) => {
    // The deadline of a step that answers: only the wait for the unpacking uses up the time.
    if (ms > 1000) await new Promise(() => {});
    await h.settle();
    now += ms;
  };
  assert.equal(await installRetry.retryAtStart({ lane: h.updater, store, to: "1.1.0", log: quiet, now: () => now, sleep }), "relaunching");
  assert.equal(now, installRetry.RETRY_DEADLINE_MS, "the unpacking had its time");
  assert.equal(installRetry.failedTarget(store, "1.0.0", "darwin"), "");
  await h.quit();
  assert.deepEqual(h.calls, [
    ["prepare", DOWNLOADED.downloadedFile, "1.1.0"], "quit", "confirm", "stopped", ["record", "1.1.0"], ["switch", { relaunch: true }], "window", "squirrel",
  ]);
});

test("nothing is prepared, or swept, in an install that another program manages", () => {
  const asked = [];
  const preparer = new Proxy({}, { get: (_, name) => () => asked.push(name) });
  for (const externallyManaged of [{ managedBy: "a package manager" }, { managedBy: "a package manager", updateCommand: ["/usr/bin/true"] }]) {
    initAutoUpdate({ ...makeDeps({ osPlatform: "darwin", externallyManaged }).deps, preparer });
  }
  assert.deepEqual(asked, []);
});

test("the Mac app prepares its updates by itself, a Linux app does not", () => {
  const facade = fs.readFileSync(path.join(__dirname, "..", "auto-update.js"), "utf8");
  assert.match(facade, /osPlatform === "darwin" \? createMacPrepare\(\{ log \}\)/);
});
