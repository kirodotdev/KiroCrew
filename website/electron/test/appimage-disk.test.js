// An AppImage update is on the disk before the app offers the restart
// (runtime/update/appimage-disk.js), so that a power cut after the restart never leaves a
// piece of the new file in the place of the app.

const { test } = require("node:test");
const assert = require("node:assert");
const childProcess = require("node:child_process");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { initAutoUpdate } = require("../auto-update");
const { downloadToDisk, movedToDisk } = require("../runtime/update/appimage-disk");
const { makeDeps } = require("./auto-update-test-helpers");

/** A log that keeps its lines, by level. */
function keepLog() {
  const lines = { info: [], warn: [], error: [] };
  const log = Object.fromEntries(Object.keys(lines).map((k) => [k, (...args) => lines[k].push(args)]));
  return { lines, log };
}

function tempFile(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "appimage-disk-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "KiroCrew-x86_64.AppImage");
  fs.writeFileSync(file, "new version");
  return { dir, file };
}

/** Real handles that note what is synced and closed; `fail` makes the sync of a target throw. */
function watchSyncs(t, fail = {}) {
  const seen = [];
  const open = fs.promises.open;
  t.mock.method(fs.promises, "open", async (target, ...rest) => {
    const handle = await open(target, ...rest);
    const close = handle.close.bind(handle);
    handle.sync = async () => {
      seen.push(`sync ${path.basename(target)}`);
      if (fail[target]) throw fail[target];
    };
    handle.close = async () => { seen.push(`close ${path.basename(target)}`); await close(); };
    return handle;
  });
  return seen;
}

function appImageLane(appImageDisk, linuxInstall) {
  const made = makeDeps({ osPlatform: "linux" });
  made.deps.linuxInstall = linuxInstall || { kind: "appimage", format: "", appImagePath: "/home/p/Applications/KiroCrew.AppImage" };
  made.deps.probeAppImageWritable = () => true;
  made.deps.verifyLinuxUpdate = async () => ({ ok: true });
  made.deps.appImageDisk = appImageDisk;
  return { ...made, updater: initAutoUpdate(made.deps) };
}

/** Let the lane's queued promises run out. */
async function settle() {
  for (let i = 0; i < 8; i += 1) await new Promise((resolve) => setImmediate(resolve));
}

test("the restart is offered only once the new AppImage is on the disk", async () => {
  let written;
  const asked = [];
  const { updater, emit, stateNames } = appImageLane({
    downloadToDisk: (file) => { asked.push(file); return new Promise((resolve) => { written = resolve; }); },
    movedToDisk: () => {},
  });
  emit("update-downloaded", { version: "1.1.0", downloadedFile: "/cache/KiroCrew-x86_64.AppImage" });
  await settle();
  assert.deepStrictEqual(asked, ["/cache/KiroCrew-x86_64.AppImage"]);
  assert.strictEqual(updater.isReady(), false, "offered while the file was still being written");
  assert.ok(!stateNames().includes("downloaded"));
  written();
  await settle();
  assert.strictEqual(updater.isReady(), true);
  assert.ok(stateNames().includes("downloaded"));
});

test("a refused AppImage is not written, and a deb or rpm is the package manager's", async () => {
  const asked = [];
  const disk = { downloadToDisk: async (file) => { asked.push(file); }, movedToDisk: () => { asked.push("moved"); } };
  const refused = makeDeps({ osPlatform: "linux" });
  refused.deps.linuxInstall = { kind: "appimage", format: "", appImagePath: "/home/p/KiroCrew.AppImage" };
  refused.deps.probeAppImageWritable = () => true;
  refused.deps.verifyLinuxUpdate = async () => ({ ok: false, reason: "not ours" });
  refused.deps.appImageDisk = disk;
  initAutoUpdate(refused.deps);
  refused.emit("update-downloaded", { version: "1.1.0", downloadedFile: "/cache/x.AppImage" });
  for (const format of ["deb", "rpm"]) {
    const { updater, emit } = appImageLane(disk, { kind: "package", format, appImagePath: "" });
    emit("update-downloaded", { version: "1.1.0", downloadedFile: `/cache/x.${format}` });
    await settle();
    assert.strictEqual(updater.isReady(), true);
  }
  assert.deepStrictEqual(asked, []);
});

test("the restart hands the moved file over after electron-updater has moved it", async () => {
  const order = [];
  const { deps, updater, emit, appOnce } = appImageLane({
    downloadToDisk: async () => {},
    movedToDisk: (file, appImagePath) => order.push(["moved", file, appImagePath]),
  });
  deps.autoUpdater.quitAndInstall = () => order.push(["install"]);
  deps.app.quit = () => {
    const quit = appOnce.filter((o) => o.ev === "before-quit").pop();
    quit.fn({ preventDefault: () => {} });
  };
  emit("update-downloaded", { version: "1.1.0", downloadedFile: "/cache/KiroCrew-x86_64.AppImage" });
  await settle();
  await updater.relaunch();
  await settle();
  assert.deepStrictEqual(order, [
    ["install"],
    ["moved", "/cache/KiroCrew-x86_64.AppImage", "/home/p/Applications/KiroCrew.AppImage"],
  ]);
});

test("the file and then its folder are synced, and both are closed", { skip: process.platform === "win32" }, async (t) => {
  const { dir, file } = tempFile(t);
  const { lines, log } = keepLog();
  const seen = watchSyncs(t);
  await downloadToDisk(file, log);
  const [f, d] = [path.basename(file), path.basename(dir)];
  assert.deepStrictEqual(seen, [`sync ${f}`, `close ${f}`, `sync ${d}`, `close ${d}`]);
  assert.strictEqual(lines.info.length, 1);
  assert.deepStrictEqual(lines.warn, []);
});

test("a disk that refuses costs one line in the log and not the update", async (t) => {
  const { file } = tempFile(t);
  const { lines, log } = keepLog();
  const refusal = Object.assign(new Error("EIO: i/o error, fsync"), { code: "EIO" });
  const seen = watchSyncs(t, { [file]: refusal });
  await downloadToDisk(file, log);
  assert.ok(seen.includes(`close ${path.basename(file)}`), "the file stayed open");
  await downloadToDisk(path.join(path.dirname(file), "gone.AppImage"), log);
  assert.strictEqual(lines.warn.length, 2);
  assert.strictEqual(lines.warn[0][1], refusal);
  assert.strictEqual(lines.warn[1][1].code, "ENOENT");
  assert.deepStrictEqual(lines.info, []);
});

test("a move to another file system is written by a process that outlives the app", (t) => {
  const { lines, log } = keepLog();
  const spawned = [];
  t.mock.method(childProcess, "spawn", (...args) => {
    const child = Object.assign(new EventEmitter(), { unref: () => spawned.push("unref") });
    spawned.push(args);
    process.nextTick(() => child.emit("error", new Error("no sync here")));
    return child;
  });
  const devs = { "/cache": 1, "/home/p": 1, "/data": 2 };
  t.mock.method(fs, "statSync", (folder) => ({ dev: devs[folder] }));
  movedToDisk("/cache/new.AppImage", "/home/p/KiroCrew.AppImage", log);
  assert.deepStrictEqual(spawned, [], "a rename needs no second write");
  movedToDisk("/cache/new.AppImage", "/data/KiroCrew.AppImage", log);
  assert.deepStrictEqual(spawned, [["sync", ["-f", "/data"], { detached: true, stdio: "ignore" }], "unref"]);
  fs.statSync.mock.mockImplementation(() => { throw new Error("no such folder"); });
  movedToDisk("/cache/new.AppImage", "/data/KiroCrew.AppImage", log);
  return new Promise((resolve) => process.nextTick(() => {
    assert.strictEqual(lines.warn.length, 2);
    resolve();
  }));
});
