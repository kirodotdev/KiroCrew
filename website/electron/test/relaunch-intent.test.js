// A relaunch is a restart, so the desktop must not tell the gateway it was a user
// stop: only a real Quit ends the YOLO and chat trust the gateway keeps.
const { test } = require("node:test");
const assert = require("node:assert");
const { once } = require("node:events");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");

const intent = require("../relaunch-intent");
const { initAutoUpdate } = require("../auto-update");
const { makeDeps } = require("./auto-update-test-helpers");

test("every app.relaunch() call notes a relaunch, and a plain quit notes none", () => {
  intent.resetForTests();
  const calls = [];
  const app = { relaunch: (...args) => calls.push(args) };
  intent.watchRelaunch(app);
  intent.watchRelaunch(app); // idempotent: wrapped once
  assert.strictEqual(intent.isRelaunching(), false);
  app.relaunch({ execPath: "/x" });
  assert.strictEqual(intent.isRelaunching(), true);
  assert.deepStrictEqual(calls, [[{ execPath: "/x" }]]);
  intent.resetForTests();
});

test("an app that comes back after a plain quit is no relaunch to the gateway", () => {
  intent.resetForTests();
  assert.strictEqual(intent.comesBack(), false);
  intent.noteReturn();
  assert.deepStrictEqual([intent.comesBack(), intent.isRelaunching()], [true, false]);
  intent.resetForTests();
  intent.noteRelaunch();
  assert.strictEqual(intent.comesBack(), true);
  intent.resetForTests();
});

test("Restart now on an armed update notes a relaunch although it only quits", async () => {
  intent.resetForTests();
  const { deps, emit } = makeDeps();
  deps.app.once = () => {};
  deps.app.removeListener = () => {};
  deps.app.quit = () => {};
  deps.app.relaunch = () => {};
  deps.stopGateway = async () => {};
  deps.getAutoDownloadPreference = () => false;
  deps.isPolicyGoverned = () => false;
  const u = initAutoUpdate(deps);
  emit("update-downloaded", { version: "9.9.9" });
  await u.install();
  assert.strictEqual(intent.isRelaunching(), false);
  u.relaunch();
  assert.strictEqual(intent.isRelaunching(), true);
  intent.resetForTests();
});

test("the Quit handler sends userStop only when the quit is not a relaunch, and restart on one", () => {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8");
  assert.match(main, /relaunchAsChild\(app\);[^;]*watchRelaunch\(app\);/);
  assert.match(
    main,
    /gateway\.stopOnQuit\(\{\s*userStop: !quittingForUpdate && !osSessionEnding && !isRelaunching\(\),\s*restart: restartKind\(\),\s*\}\)\);/,
  );
});

test("only the overnight update's relaunch tells the gateway's stop it is the overnight one", () => {
  // The gateway keeps the session yeses across that relaunch alone; a Quit, a plain
  // relaunch and a manual Restart now tell it as before.
  intent.resetForTests();
  assert.strictEqual(intent.restartKind(), false);
  intent.noteRelaunch();
  assert.strictEqual(intent.restartKind(), true);
  intent.resetForTests();
  intent.noteOvernightRelaunch();
  assert.strictEqual(intent.isRelaunching(), true);
  assert.strictEqual(intent.restartKind(), "overnight");
  intent.resetForTests();
});

test("a Linux package starts its next copy as a plain child process, never through Electron", () => {
  const spawned = [];
  const written = [];
  const app = { relaunch: () => assert.fail("Electron's relaunch sets no_new_privs") };
  intent.relaunchAsChild(app, {
    spawn: (...call) => { spawned.push(call); return { once() {}, unref() {}, stdin: { on() {}, write: (text) => written.push(text) } }; },
  });
  app.relaunch();
  app.relaunch({ execPath: "/opt/new/app", args: ["--disable-gpu"] });
  assert.deepStrictEqual(
    written.map((text) => text.split("\0")),
    [[process.execPath, ...process.argv.slice(1), ""], ["/opt/new/app", "--disable-gpu", ""]],
  );
  assert.ok(spawned.every(([, , options]) => options.detached), "it outlives this process");
});

test("the next copy starts once this process has ended, with its arguments and none of its open files", { skip: process.platform !== "linux", timeout: 60_000 }, async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kc-relaunch-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const log = path.join(dir, "log");
  const server = net.createServer().listen(path.join(dir, "s"));
  t.after(() => server.close());
  await once(server, "listening");
  // The next copy sends what the first one had written by then, its own argument, and
  // whether it holds the log, which the first one passes on open as Chromium does its files.
  const next = `
    const fs = require("node:fs");
    const [, socket, log, arg] = process.argv;
    const target = (fd) => { try { return fs.readlinkSync("/proc/self/fd/" + fd); } catch { return ""; } };
    const held = fs.readdirSync("/proc/self/fd").some((fd) => target(fd) === fs.realpathSync(log));
    require("node:net").connect(socket).end(fs.readFileSync(log, "utf8") + arg + (held ? " held" : ""));`;
  const first = `
    const [, intentFile, socket, log, next] = process.argv;
    const fs = require("node:fs");
    const app = {};
    fs.writeFileSync(log, "running ");
    const { spawn, spawnSync } = require("node:child_process");
    const open = Array(9).fill(fs.openSync(log, "r")); // up to number 11: two digits
    require(intentFile).relaunchAsChild(app, {
      spawn: (file, args, options) => spawn(file, args, { ...options, stdio: [...options.stdio, ...open] }),
    });
    app.relaunch({ args: ["-e", next, socket, log, "it's $HOME\\n"] });
    // As long as a start of the next copy takes.
    spawnSync(process.execPath, ["-e", ""]);
    fs.writeFileSync(log, "ended ");
    process.exit(0);`;
  const connected = once(server, "connection");
  const running = spawn(process.execPath, ["-e", first, require.resolve("../relaunch-intent"), path.join(dir, "s"), log, next], { stdio: "inherit" });
  assert.deepStrictEqual(await once(running, "exit"), [0, null]);
  const [connection] = await connected;
  let got = "";
  for await (const chunk of connection) got += chunk;
  assert.strictEqual(got, "ended it's $HOME\n");
});

test("electron-updater starts the app after a package install through app.relaunch", () => {
  const { ElectronAppAdapter } = require("electron-updater/out/ElectronAppAdapter");
  let relaunches = 0;
  new ElectronAppAdapter({ relaunch: () => { relaunches += 1; } }).relaunch();
  assert.strictEqual(relaunches, 1);
});

test("a process with no_new_privs cannot become root", () => {
  const read = (text) => intent.cannotBecomeRoot({ readStatus: () => text });
  assert.strictEqual(read("Name:\tapp\nNoNewPrivs:\t1\nSeccomp:\t0\n"), true);
  assert.strictEqual(read("Name:\tapp\nNoNewPrivs:\t0\nSeccomp:\t0\n"), false);
  assert.strictEqual(intent.cannotBecomeRoot({ readStatus: () => { throw new Error("no /proc"); } }), false);
});

for (const [format, barred, says] of [
  ["deb", true, "reopen-first"], ["rpm", true, "reopen-first"], ["deb", false, "armed"], ["", true, "armed"],
]) {
  test(`Install on ${format || "an AppImage"} ${barred ? "that cannot become root" : "that can become root"}: ${says}`, async () => {
    const { deps, emit, states, appOnce } = makeDeps({ osPlatform: "linux" });
    deps.linuxInstall = format
      ? { kind: "package", format, appImagePath: "" }
      : { kind: "appimage", format: "", appImagePath: "/home/u/K.AppImage" };
    deps.verifyLinuxUpdate = async () => ({ ok: true });
    deps.probeAppImageWritable = () => true;
    deps.rootBarred = () => barred;
    const u = initAutoUpdate(deps);
    emit("update-downloaded", { version: "9.9.9" });
    await new Promise((resolve) => setImmediate(resolve));
    await u.install();
    const last = states.at(-1);
    assert.strictEqual(last.version, "9.9.9");
    assert.deepStrictEqual(
      [last.state, last.phase, last.code, last.armed],
      says === "armed" ? ["downloaded", undefined, undefined, true] : ["error", "install", "reopen-first", undefined],
    );
    // The quit that About asks for must not run the refused install.
    let held = false;
    appOnce.findLast(({ ev }) => ev === "before-quit").fn({ preventDefault: () => { held = true; } });
    assert.strictEqual(held, says === "armed");
  });
}
