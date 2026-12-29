const { test } = require("node:test");
const assert = require("node:assert");
const { capturePySpyDump, resolvePySpy } = require("../pyspy-dump");

test("writes dump file and returns ok on success", async () => {
  const writes = [];
  const res = await capturePySpyDump({
    pid: 4242,
    dumpDir: "/tmp/dumps",
    bin: "py-spy",
    run: (bin, args, timeoutMs, cb) => {
      assert.strictEqual(bin, "py-spy");
      assert.deepStrictEqual(args, ["dump", "--pid", "4242", "--nonblocking"]);
      cb(null, "Thread 0x1 (idle)\n  frozen_frame (foo.py:42)\n", "");
    },
    writeFileSync: (p, data) => writes.push([p, data]),
    now: () => new Date("2026-06-25T01:02:03.456Z"),
  });
  assert.strictEqual(res.ok, true);
  assert.strictEqual(writes.length, 1);
  assert.match(writes[0][0], /py-spy-dump-4242-2026-06-25T01-02-03-456Z\.txt$/);
  assert.match(writes[0][1], /frozen_frame/);
});

test("the default runner starts py-spy with no console window on Windows", async (t) => {
  // pyspy-dump.js binds child_process.execFile when it loads, so load a fresh copy under the mock.
  const calls = [];
  t.mock.method(require("node:child_process"), "execFile", (file, args, options, cb) => {
    calls.push(options);
    cb(null, "Thread 0x1 (idle)\n", "");
  });
  const modPath = require.resolve("../pyspy-dump");
  delete require.cache[modPath];
  t.after(() => { delete require.cache[modPath]; });
  const res = await require("../pyspy-dump").capturePySpyDump({
    pid: 4242,
    dumpDir: "/tmp/dumps",
    bin: "py-spy",
    writeFileSync: () => {},
  });
  assert.strictEqual(res.ok, true);
  assert.strictEqual(calls.length, 1);
  assert.strictEqual(calls[0].windowsHide, true);
});

test("returns ok:false with install hint when py-spy is missing (ENOENT)", async () => {
  const err = new Error("spawn py-spy ENOENT");
  err.code = "ENOENT";
  let logged = "";
  const res = await capturePySpyDump({
    pid: 5,
    dumpDir: "/tmp/dumps",
    bin: "py-spy",
    platform: "darwin",
    run: (b, a, t, cb) => cb(err),
    writeFileSync: () => {
      throw new Error("should not write on failure");
    },
    log: (m) => {
      logged += m;
    },
  });
  assert.strictEqual(res.ok, false);
  assert.match(res.reason, /not installed/);
  assert.match(logged, /brew install py-spy/);
});

test("the missing-py-spy hint names pip, not brew, off macOS", async () => {
  const err = new Error("spawn py-spy ENOENT");
  err.code = "ENOENT";
  for (const platform of ["win32", "linux"]) {
    const res = await capturePySpyDump({
      pid: 5,
      dumpDir: "/tmp/dumps",
      bin: "py-spy",
      platform,
      run: (b, a, t, cb) => cb(err),
      writeFileSync: () => {
        throw new Error("should not write on failure");
      },
    });
    assert.strictEqual(res.reason, "py-spy not installed (pip install py-spy)", platform);
  }
});

test("surfaces py-spy permission failure (macOS sudo case)", async () => {
  const err = new Error("exited code 1");
  err.code = 1;
  const res = await capturePySpyDump({
    pid: 9,
    dumpDir: "/tmp",
    bin: "py-spy",
    run: (b, a, t, cb) => cb(err, "", "Permission denied (os error 1). Try running again with sudo."),
    writeFileSync: () => {},
  });
  assert.strictEqual(res.ok, false);
  assert.match(res.reason, /Permission denied/);
});

test("returns ok:false and never invokes py-spy when pid is missing", async () => {
  let ran = false;
  const res = await capturePySpyDump({
    pid: 0,
    dumpDir: "/tmp",
    run: () => {
      ran = true;
    },
    writeFileSync: () => {
      throw new Error("should not write");
    },
  });
  assert.strictEqual(res.ok, false);
  assert.strictEqual(res.reason, "no pid");
  assert.strictEqual(ran, false);
});

test("JS-side backstop resolves when py-spy never calls back (hung ptrace)", async () => {
  // Model a py-spy stuck in an uninterruptible ptrace wait: run() never invokes
  // its callback. Without the backstop the promise would hang forever, blocking
  // the recovery SIGKILL. We inject a fake timer so the test is instant.
  let scheduled = null;
  // Do NOT await yet — run() never calls back, so the promise only settles once
  // we fire the captured backstop timer below.
  const p = capturePySpyDump({
    pid: 4242,
    dumpDir: "/tmp",
    bin: "py-spy",
    timeoutMs: 5000,
    run: () => { /* never calls cb — simulates a hung py-spy */ },
    writeFileSync: () => { throw new Error("should not write on timeout"); },
    setTimeoutFn: (fn, ms) => { scheduled = { fn, ms }; return { unref() {} }; },
    clearTimeoutFn: () => {},
  });
  // Captured the backstop with the documented grace beyond timeoutMs.
  assert.strictEqual(scheduled.ms, 5250);
  // Fire it as the event loop would at the deadline.
  scheduled.fn();
  const res = await p;
  assert.strictEqual(res.ok, false);
  assert.strictEqual(res.reason, "timeout");
});

test("backstop is cleared when py-spy answers normally (no late timeout)", async () => {
  let cleared = false;
  const res = await capturePySpyDump({
    pid: 4242,
    dumpDir: "/tmp",
    bin: "py-spy",
    run: (b, a, t, cb) => cb(null, "Thread 0x1\n  frame (x.py:1)\n", ""),
    writeFileSync: () => {},
    now: () => new Date("2026-06-25T00:00:00.000Z"),
    setTimeoutFn: () => ({ unref() {} }),
    clearTimeoutFn: () => { cleared = true; },
  });
  assert.strictEqual(res.ok, true);
  assert.strictEqual(cleared, true);
});

// --- py-spy lookup trust (#59499) ---------------------------------------------
// A fake POSIX filesystem: path -> { uid, mode, file?, link? }. Folders on the
// way to "/" must be listed too; anything unlisted does not exist.
const ROOT_DIRS = {
  "/": { uid: 0, mode: 0o40755 },
  "/usr": { uid: 0, mode: 0o40755 },
  "/usr/bin": { uid: 0, mode: 0o40755 },
  "/usr/local": { uid: 0, mode: 0o40755 },
  "/usr/local/bin": { uid: 0, mode: 0o40755 },
  "/home": { uid: 0, mode: 0o40755 },
  "/home/u": { uid: 1000, mode: 0o40750 },
  "/home/u/.cargo": { uid: 1000, mode: 0o40755 },
  "/home/u/.cargo/bin": { uid: 1000, mode: 0o40755 },
  "/home/u/.local": { uid: 1000, mode: 0o40755 },
  "/home/u/.local/bin": { uid: 1000, mode: 0o40755 },
};

function fakeFs(extra) {
  const tree = { ...ROOT_DIRS, ...extra };
  const statted = [];
  const entry = (p) => {
    const e = tree[p];
    if (!e) throw Object.assign(new Error(`ENOENT ${p}`), { code: "ENOENT" });
    return e;
  };
  const lstatSync = (p) => {
    statted.push(p);
    const e = entry(p);
    return {
      uid: e.uid,
      mode: e.mode,
      isSymbolicLink: () => Boolean(e.link),
      isDirectory: () => !e.link && (e.mode & 0o170000) === 0o040000,
      isFile: () => Boolean(e.file),
    };
  };
  const readlinkSync = (p) => entry(p).link;
  return {
    statted,
    opts: (more = {}) => ({ platform: "linux", homedir: () => "/home/u", lstatSync, readlinkSync, ...more }),
  };
}

const ROOT_BIN = { uid: 0, mode: 0o100755, file: true };
const USER_BIN = { uid: 1000, mode: 0o100755, file: true };

test("a cargo install / pip --user py-spy is skipped and named in one log line", async () => {
  const fs_ = fakeFs({ "/home/u/.cargo/bin/py-spy": USER_BIN, "/home/u/.local/bin/py-spy": USER_BIN });
  assert.deepStrictEqual(resolvePySpy(fs_.opts()), {
    bin: null,
    skipped: ["/home/u/.cargo/bin/py-spy", "/home/u/.local/bin/py-spy"],
  });
  const logs = [];
  let ran = false;
  const res = await capturePySpyDump({
    pid: 7,
    dumpDir: "/tmp",
    platform: "linux",
    resolveBin: ({ platform }) => resolvePySpy(fs_.opts({ platform })),
    run: () => {
      ran = true;
    },
    log: (m) => logs.push(m),
  });
  assert.strictEqual(ran, false);
  assert.strictEqual(res.ok, false);
  assert.strictEqual(logs.length, 1);
  assert.match(logs[0], /\/home\/u\/\.cargo\/bin\/py-spy, \/home\/u\/\.local\/bin\/py-spy not run/);
  assert.match(logs[0], /root-owned system folder/);
});

test("a root-owned py-spy in a system folder still dumps", async () => {
  const fs_ = fakeFs({ "/usr/local/bin/py-spy": ROOT_BIN, "/home/u/.cargo/bin/py-spy": USER_BIN });
  let ranBin = null;
  const res = await capturePySpyDump({
    pid: 8,
    dumpDir: "/tmp/dumps",
    platform: "linux",
    resolveBin: ({ platform }) => resolvePySpy(fs_.opts({ platform })),
    run: (b, a, t, cb) => {
      ranBin = b;
      cb(null, "Thread 0x1\n", "");
    },
    writeFileSync: () => {},
  });
  assert.strictEqual(res.ok, true);
  assert.strictEqual(ranBin, "/usr/local/bin/py-spy");
});

test("a system-folder symlink into a user folder is not trusted", () => {
  for (const target of [USER_BIN, ROOT_BIN]) {
    // ROOT_BIN: a root-owned file still sits in a folder the user can swap
    const fs_ = fakeFs({ "/usr/local/bin/py-spy": { link: "/home/u/.local/bin/py-spy" }, "/home/u/.local/bin/py-spy": target });
    assert.strictEqual(resolvePySpy(fs_.opts()).bin, null);
  }
});

test("a root-made system link through a user-folder link is not trusted", () => {
  // root linked /usr/local/bin/py-spy into a home folder; the agent then points
  // the home entry at a root-owned program. realpath would hide the middle hop.
  const fs_ = fakeFs({
    "/bin": { uid: 0, mode: 0o40755 },
    "/bin/sh": ROOT_BIN,
    "/usr/local/bin/py-spy": { link: "/home/u/.local/bin/py-spy" },
    "/home/u/.local/bin/py-spy": { link: "/bin/sh" },
  });
  assert.strictEqual(resolvePySpy(fs_.opts()).bin, null);
});

test("a relative root-made link inside system folders is followed", () => {
  const fs_ = fakeFs({
    "/usr/local/libexec": { uid: 0, mode: 0o40755 },
    "/usr/local/libexec/py-spy": ROOT_BIN,
    "/usr/local/bin/py-spy": { link: "../libexec/./py-spy" },
  });
  assert.deepStrictEqual(resolvePySpy(fs_.opts()), { bin: "/usr/local/libexec/py-spy", skipped: [] });
});

test("a symlink loop is not trusted", () => {
  const fs_ = fakeFs({ "/usr/local/bin/py-spy": { link: "/usr/local/bin/py-spy" } });
  assert.deepStrictEqual(resolvePySpy(fs_.opts()), { bin: null, skipped: ["/usr/local/bin/py-spy"] });
});

test("a user-folder link to a root-owned binary is not trusted", () => {
  // e.g. ~/.local/bin/py-spy -> /usr/bin/env would run `env dump ...` from PATH
  const fs_ = fakeFs({ "/usr/bin/env": ROOT_BIN, "/home/u/.local/bin/py-spy": { link: "/usr/bin/env" } });
  assert.deepStrictEqual(resolvePySpy(fs_.opts()), { bin: null, skipped: ["/home/u/.local/bin/py-spy"] });
});

test("a root-owned system link is run by its checked real path", () => {
  const fs_ = fakeFs({
    "/usr/local/Cellar": { uid: 0, mode: 0o40755 },
    "/usr/local/Cellar/py-spy": ROOT_BIN,
    "/usr/local/bin/py-spy": { link: "/usr/local/Cellar/py-spy" },
  });
  assert.deepStrictEqual(resolvePySpy(fs_.opts()), { bin: "/usr/local/Cellar/py-spy", skipped: [] });
});

test("a root-owned file without execute bits is skipped, and a later one is used", () => {
  const fs_ = fakeFs({ "/usr/local/bin/py-spy": { uid: 0, mode: 0o100644, file: true }, "/usr/bin/py-spy": ROOT_BIN });
  assert.deepStrictEqual(resolvePySpy(fs_.opts()), { bin: "/usr/bin/py-spy", skipped: ["/usr/local/bin/py-spy"] });
});

test("a group- or other-writable folder or file on the way is not trusted", () => {
  for (const extra of [
    { "/usr/local/bin": { uid: 0, mode: 0o42775 }, "/usr/local/bin/py-spy": ROOT_BIN },
    { "/usr/local": { uid: 0, mode: 0o40777 }, "/usr/local/bin/py-spy": ROOT_BIN },
    { "/": { uid: 1000, mode: 0o40755 }, "/usr/local/bin/py-spy": ROOT_BIN },
    { "/usr/local/bin/py-spy": { uid: 0, mode: 0o100775, file: true } },
    { "/usr/local/bin/py-spy": { uid: 501, mode: 0o100755, file: true } },
  ]) {
    assert.deepStrictEqual(resolvePySpy(fakeFs(extra).opts()), { bin: null, skipped: ["/usr/local/bin/py-spy"] });
  }
});

test("PATH is not searched on POSIX", () => {
  const fs_ = fakeFs({
    "/opt": { uid: 0, mode: 0o40755 },
    "/opt/tools": { uid: 0, mode: 0o40755 },
    "/opt/tools/bin": { uid: 0, mode: 0o40755 },
    "/opt/tools/bin/py-spy": ROOT_BIN,
  });
  const prev = process.env.PATH;
  process.env.PATH = "/opt/tools/bin";
  try {
    assert.deepStrictEqual(resolvePySpy(fs_.opts()), { bin: null, skipped: [] });
  } finally {
    process.env.PATH = prev;
  }
  assert.deepStrictEqual(fs_.statted.filter((p) => p.startsWith("/opt/tools")), []);
});

test("no py-spy anywhere gives a system-wide install hint", async () => {
  const fs_ = fakeFs({});
  const res = await capturePySpyDump({
    pid: 9,
    dumpDir: "/tmp",
    platform: "darwin",
    resolveBin: ({ platform }) => resolvePySpy(fs_.opts({ platform })),
    run: () => assert.fail("must not run"),
  });
  assert.strictEqual(
    res.reason,
    "no runnable py-spy in /opt/homebrew/bin, /usr/local/bin or /usr/bin; have an administrator install py-spy into /usr/local/bin or /usr/bin",
  );
});

test("on Windows the lookup is PATH only: no folder is probed", async () => {
  const fs_ = fakeFs({ "/usr/local/bin/py-spy": ROOT_BIN });
  assert.deepStrictEqual(resolvePySpy(fs_.opts({ platform: "win32" })), { bin: "py-spy", skipped: [] });
  assert.deepStrictEqual(fs_.statted, []);
  let ranBin = null;
  const res = await capturePySpyDump({
    pid: 10,
    dumpDir: "/tmp",
    platform: "win32",
    run: (b, a, t, cb) => {
      ranBin = b;
      cb(null, "Thread 0x1\n", "");
    },
    writeFileSync: () => {},
  });
  assert.strictEqual(res.ok, true);
  assert.strictEqual(ranBin, "py-spy");
});

test("real filesystem: a py-spy the current user owns is skipped", { skip: process.platform === "win32" || process.getuid() === 0 }, () => {
  const realFs = require("node:fs");
  const nodePath = require("node:path");
  const home = realFs.mkdtempSync(nodePath.join(require("node:os").tmpdir(), "pyspy-trust-"));
  try {
    const bin = nodePath.join(home, ".local", "bin", "py-spy");
    realFs.mkdirSync(nodePath.dirname(bin), { recursive: true });
    realFs.writeFileSync(bin, "#!/bin/sh\n", { mode: 0o755 });
    // Report the fixed system copies as absent so a host that has one still probes the home.
    const fixed = new Set(["/opt/homebrew/bin/py-spy", "/usr/local/bin/py-spy", "/usr/bin/py-spy"]);
    const lstatSync = (p) => {
      if (fixed.has(p)) throw Object.assign(new Error(`ENOENT ${p}`), { code: "ENOENT" });
      return realFs.lstatSync(p);
    };
    const found = resolvePySpy({ platform: process.platform, homedir: () => home, lstatSync });
    assert.deepStrictEqual(found, { bin: null, skipped: [bin] });
  } finally {
    realFs.rmSync(home, { recursive: true, force: true });
  }
});
