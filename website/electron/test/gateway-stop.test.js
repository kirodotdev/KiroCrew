const { readFileSync: readSource } = require("./source-with-owners");
const { test } = require("node:test");
const assert = require("node:assert");
const http = require("http");
const os = require("os");
const fs = require("fs");
const path = require("path");
const { spawn } = require("child_process");
const {
  postShutdown,
  stopGatewayGracefully,
  forceStopPort,
  classifyPortOwner,
  isKirocrewCommand,
  markUserStop,
} = require("../gateway-stop");
const { listenerSecretPath } = require("../local-token");

// The gateway supervisor's source: the runtime/gateway/ owners that define code
// these pins read, then the facade, as one text because the pins hold over all of
// it.
const SUPERVISOR_FILES = [
  "runtime/gateway/home-lock.js",
  "runtime/gateway/successor-handoff.js",
  "runtime/gateway/failure-dialog.js",
  "runtime/gateway/holder-decision.js",
  "runtime/gateway/shutdown.js",
  "runtime/gateway/reconnect.js",
  "gateway-supervisor.js",
];

// Helper: temp KIROCREW_HOME containing a .local_secret file.
function tmpHomeWithSecret(secret) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gw-stop-"));
  if (secret !== null) fs.writeFileSync(path.join(dir, ".local_secret"), secret);
  return dir;
}

// Helper: publish a listener entry the way a gateway does for `address`:`port`.
function writeListenerSecret(home, port, address, secret) {
  const file = listenerSecretPath(home, String(port), address, path);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, secret);
}

// Helper: a long-lived child. ignoreSigterm=true => only SIGKILL can stop it.
// Prints "ready" once its signal handler is registered so tests don't send
// signals during the child's startup window (before the handler exists).
function spawnDummy({ ignoreSigterm = false } = {}) {
  const code = ignoreSigterm
    ? "process.on('SIGTERM',()=>{}); console.log('ready'); setInterval(()=>{}, 1e9);"
    : "console.log('ready'); setInterval(()=>{}, 1e9);"; // default: SIGTERM terminates
  return spawn(process.execPath, ["-e", code]);
}

// Resolve once the child has printed "ready" (handler registered, loop running).
function waitReady(proc) {
  return new Promise((resolve) => {
    let buf = "";
    const onData = (d) => {
      buf += d.toString();
      if (buf.includes("ready")) { proc.stdout.off("data", onData); resolve(); }
    };
    proc.stdout.on("data", onData);
  });
}

// Helper: local server implementing the /api/shutdown contract.
// onShutdown(req) lets a test simulate the gateway exiting itself on 200.
function startServer({ secret, status = 200, onShutdown }) {
  const seen = [];
  const server = http.createServer((req, res) => {
    if (req.method === "POST" && req.url === "/api/shutdown") {
      seen.push(req.headers["x-local-secret"]);
      const ok = req.headers["x-local-secret"] === secret;
      if (!ok) { res.writeHead(403); return res.end('{"error":"invalid secret"}'); }
      res.writeHead(status); res.end(status === 200 ? '{"ok":true}' : "{}");
      if (status === 200 && onShutdown) onShutdown(req);
      return;
    }
    res.writeHead(404); res.end();
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      resolve({ server, port: server.address().port, seen });
    });
  });
}

test("postShutdown sends the listener entry for the dialed address", async () => {
  const home = tmpHomeWithSecret("home-wide");
  const { server, port, seen } = await startServer({ secret: "listener", status: 200 });
  writeListenerSecret(home, port, "127.0.0.1", "listener");
  try {
    const ok = await postShutdown({ backendUrl: `http://127.0.0.1:${port}`, kirocrewHome: home });
    assert.strictEqual(ok, true);
    assert.deepStrictEqual(seen, ["listener"], "the home-wide secret must not be sent");
  } finally { server.close(); fs.rmSync(home, { recursive: true, force: true }); }
});

test("postShutdown says user_stop only for a stop the user chose", async () => {
  // A Quit the user chose ends the gateway's kept YOLO and chat trust; the stop
  // before an update must keep them, so it sends no body at all.
  const home = tmpHomeWithSecret("home-wide");
  const bodies = [];
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (d) => { body += d; });
    req.on("end", () => { bodies.push(body); res.writeHead(200); res.end('{"ok":true}'); });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = server.address().port;
  writeListenerSecret(home, port, "127.0.0.1", "listener");
  try {
    const backendUrl = `http://127.0.0.1:${port}`;
    assert.strictEqual(await postShutdown({ backendUrl, kirocrewHome: home, userStop: true }), true);
    assert.strictEqual(await postShutdown({ backendUrl, kirocrewHome: home }), true);
    // A stop before the app's own relaunch says so, so the chats it cuts resume.
    assert.strictEqual(await postShutdown({ backendUrl, kirocrewHome: home, restart: true }), true);
    assert.deepStrictEqual(bodies, ['{"user_stop":true}', "", '{"restart":true}']);
  } finally { server.close(); fs.rmSync(home, { recursive: true, force: true }); }
});

test("a Quit leaves the user-stop mark even when the gateway is only signalled", async () => {
  // The signal fallback is not read as a user stop by the gateway, so the Quit's
  // own mark is what ends the kept grants; the stop before an update leaves none.
  for (const userStop of [true, false]) {
    const home = fs.mkdtempSync(path.join(os.tmpdir(), "kc-userstop-"));
    const proc = spawnDummy();
    await waitReady(proc);
    try {
      await stopGatewayGracefully(proc, {
        backendUrl: "http://127.0.0.1:1",
        kirocrewHome: home,
        timeoutMs: 5000,
        userStop,
        postShutdownFn: async () => false,
      });
      const mark = path.join(home, "kept-grants", "user-stop");
      assert.strictEqual(fs.existsSync(mark), userStop);
      if (userStop) {
        assert.strictEqual(JSON.parse(fs.readFileSync(mark, "utf8")).via, "desktop");
        if (process.platform !== "win32") {
          assert.strictEqual(fs.statSync(mark).mode & 0o777, 0o600);
        }
      }
    } finally {
      if (proc.exitCode === null) proc.kill("SIGKILL");
      fs.rmSync(home, { recursive: true, force: true });
    }
  }
});

test("the user-stop mark is synced, file then directory, so a power loss keeps it", () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "kc-userstop-sync-"));
  const steps = [];
  const fsSpy = {
    ...fs,
    fsyncSync: (fd) => {
      steps.push(fs.fstatSync(fd).isDirectory() ? "sync dir" : "sync file");
      return fs.fsyncSync(fd);
    },
    renameSync: (from, to) => {
      steps.push("rename");
      return fs.renameSync(from, to);
    },
  };
  try {
    assert.strictEqual(markUserStop({ kirocrewHome: home, fsMod: fsSpy }), true);
    assert.strictEqual(fs.existsSync(path.join(home, "kept-grants", "user-stop")), true);
    // Windows refuses to sync a directory, so there the file sync is the guarantee.
    const expected = ["sync file", "rename", "sync dir"];
    assert.deepStrictEqual(steps.slice(0, 2), expected.slice(0, 2));
    if (process.platform !== "win32") assert.deepStrictEqual(steps, expected);
  } finally {
    fs.rmSync(home, { recursive: true, force: true });
  }
});

test("a Quit after the gateway child already exited still leaves the user-stop mark", async () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "kc-userstop-gone-"));
  try {
    const gone = { exitCode: 137, once: () => {} };
    await stopGatewayGracefully(gone, { kirocrewHome: home, userStop: true });
    assert.strictEqual(fs.existsSync(path.join(home, "kept-grants", "user-stop")), true);
    const other = fs.mkdtempSync(path.join(os.tmpdir(), "kc-userstop-gone-"));
    await stopGatewayGracefully(gone, { kirocrewHome: other, userStop: false });
    assert.strictEqual(fs.existsSync(path.join(other, "kept-grants", "user-stop")), false);
    fs.rmSync(other, { recursive: true, force: true });
  } finally {
    fs.rmSync(home, { recursive: true, force: true });
  }
});

test("stopGatewayGracefully passes userStop through to postShutdown", async () => {
  for (const userStop of [true, false]) {
    const proc = spawnDummy();
    await waitReady(proc);
    const calls = [];
    try {
      await stopGatewayGracefully(proc, {
        backendUrl: "http://127.0.0.1:1",
        kirocrewHome: "/unused",
        timeoutMs: 5000,
        userStop,
        postShutdownFn: async (opts) => { calls.push(opts); return false; },
      });
      assert.strictEqual(calls[0].userStop, userStop);
    } finally { if (proc.exitCode === null) proc.kill("SIGKILL"); }
  }
});

test("postShutdown never sends .local_secret when no listener entry is published", async () => {
  // An older gateway publishes no entry. Nothing the app can observe proves the
  // port reaches only its own child (an unprivileged lsof hides another user's
  // sockets), so the home-wide secret stays home and the caller uses signals.
  const home = tmpHomeWithSecret("home-wide");
  const { server, port, seen } = await startServer({ secret: "home-wide", status: 200 });
  try {
    for (const backendUrl of [`http://127.0.0.1:${port}`, `http://localhost:${port}`]) {
      const ok = await postShutdown({ backendUrl, kirocrewHome: home });
      assert.strictEqual(ok, false, backendUrl);
    }
    assert.deepStrictEqual(seen, [], "no request may carry a secret");
  } finally { server.close(); fs.rmSync(home, { recursive: true, force: true }); }
});

test("postShutdown does not reach for .local_secret when listener entries are refused", async () => {
  const home = tmpHomeWithSecret("home-wide");
  const { server, port, seen } = await startServer({ secret: "home-wide", status: 200 });
  writeListenerSecret(home, port, "127.0.0.1", "stale");
  try {
    const ok = await postShutdown({ backendUrl: `http://127.0.0.1:${port}`, kirocrewHome: home });
    assert.strictEqual(ok, false);
    assert.deepStrictEqual(seen, ["stale"]);
  } finally { server.close(); fs.rmSync(home, { recursive: true, force: true }); }
});

test("postShutdown sends nothing to localhost when the entries cover one family only", async (t) => {
  // v4 is published but not v6 (another process holds [::1]:<port>), so
  // `localhost` may reach that other process. The host has IPv6, whatever runs this.
  t.mock.method(os, "networkInterfaces", () => ({
    lo: [{ address: "127.0.0.1", family: "IPv4" }, { address: "::1", family: "IPv6" }],
  }));
  const home = tmpHomeWithSecret("home-wide");
  const { server, port, seen } = await startServer({ secret: "home-wide", status: 200 });
  writeListenerSecret(home, port, "127.0.0.1", "v4-only");
  try {
    const ok = await postShutdown({ backendUrl: `http://localhost:${port}`, kirocrewHome: home });
    assert.strictEqual(ok, false);
    assert.deepStrictEqual(seen, []);
  } finally { server.close(); fs.rmSync(home, { recursive: true, force: true }); }
});

test("postShutdown refuses a target that is not an http loopback origin", async () => {
  const home = tmpHomeWithSecret("home-wide");
  const requests = [];
  const httpMod = { request: (opts) => { requests.push(opts); throw new Error("must not dial"); } };
  try {
    for (const backendUrl of ["http://192.0.2.1:5476", "https://127.0.0.1:5476", "not a url", ""]) {
      const ok = await postShutdown({ backendUrl, kirocrewHome: home, httpMod });
      assert.strictEqual(ok, false, backendUrl);
    }
    assert.deepStrictEqual(requests, []);
  } finally { fs.rmSync(home, { recursive: true, force: true }); }
});

test("postShutdown returns false when no secret is published at all", async () => {
  const home = tmpHomeWithSecret(null);
  const ok = await postShutdown({ backendUrl: "http://127.0.0.1:1", kirocrewHome: home });
  assert.strictEqual(ok, false);
  fs.rmSync(home, { recursive: true, force: true });
});

test("postShutdown tries each listener entry -- a stale exact entry does not block the live wildcard", async () => {
  // A crashed generation leaves its entry behind, so a stale first candidate must
  // not stop postShutdown from POSTing the live one beside it.
  const home = tmpHomeWithSecret(null);
  const { server, port, seen } = await startServer({ secret: "live-secret", status: 200 });
  writeListenerSecret(home, port, "127.0.0.1", "stale-secret");
  writeListenerSecret(home, port, "0.0.0.0", "live-secret");
  try {
    const ok = await postShutdown({ backendUrl: `http://127.0.0.1:${port}`, kirocrewHome: home });
    assert.strictEqual(ok, true);
    assert.deepStrictEqual(seen, ["stale-secret", "live-secret"]);
  } finally { server.close(); fs.rmSync(home, { recursive: true, force: true }); }
});

test("stopGatewayGracefully hands postShutdown no caller-supplied secret", async () => {
  const proc = spawnDummy();
  await waitReady(proc);
  const calls = [];
  try {
    await stopGatewayGracefully(proc, {
      backendUrl: "http://127.0.0.1:1",
      kirocrewHome: "/unused",
      timeoutMs: 5000,
      postShutdownFn: async (opts) => { calls.push(opts); return false; },
    });
    assert.strictEqual(calls.length, 1);
    assert.strictEqual("secrets" in calls[0], false, "no caller-supplied secret list");
  } finally { if (proc.exitCode === null) proc.kill("SIGKILL"); }
});

test("stopGatewayGracefully: a gateway with no listener entry is stopped by signal, never sent .local_secret", async () => {
  // The GPT 6.1 case on #20026: a listener the lsof probe cannot see answers the
  // port. The home-wide secret must not reach it; SIGTERM stops our child.
  const home = tmpHomeWithSecret("home-wide");
  const proc = spawnDummy();
  await waitReady(proc);
  const { server, port, seen } = await startServer({ secret: "home-wide", status: 200 });
  try {
    await stopGatewayGracefully(proc, {
      backendUrl: `http://127.0.0.1:${port}`, kirocrewHome: home, timeoutMs: 10000,
    });
    assert.notStrictEqual(proc.exitCode === null && proc.signalCode === null, true, "process should be gone");
    assert.deepStrictEqual(seen, [], "the home-wide secret must not be sent");
  } finally { server.close(); fs.rmSync(home, { recursive: true, force: true }); }
});

test("stopGatewayGracefully: happy path through the child's own listener entry", async () => {
  const home = tmpHomeWithSecret("home-wide");
  const proc = spawnDummy({ ignoreSigterm: true }); // proves SIGTERM was NOT used
  await waitReady(proc);
  const { server, port, seen } = await startServer({
    secret: "listener", status: 200, onShutdown: () => proc.kill("SIGKILL"),
  });
  writeListenerSecret(home, port, "127.0.0.1", "listener");
  try {
    await stopGatewayGracefully(proc, {
      backendUrl: `http://127.0.0.1:${port}`, kirocrewHome: home, timeoutMs: 10000,
    });
    assert.notStrictEqual(proc.exitCode === null && proc.signalCode === null, true, "process should be gone");
    assert.deepStrictEqual(seen, ["listener"]);
  } finally { server.close(); fs.rmSync(home, { recursive: true, force: true }); }
});

test("stopGatewayGracefully: SIGTERM fallback when endpoint fails", async () => {
  const home = tmpHomeWithSecret("s3cr3t");
  const proc = spawnDummy({ ignoreSigterm: false }); // exits on SIGTERM
  await waitReady(proc);
  const { server, port } = await startServer({ secret: "s3cr3t", status: 500 }); // endpoint fails
  try {
    await stopGatewayGracefully(proc, {
      backendUrl: `http://127.0.0.1:${port}`, kirocrewHome: home, timeoutMs: 10000,
    });
    assert.strictEqual(proc.signalCode, "SIGTERM");
  } finally { server.close(); fs.rmSync(home, { recursive: true, force: true }); }
});

// The SIGKILL escalation exists for a child that IGNORES SIGTERM, which is a
// POSIX-only state: on Windows there are no real signals, and
// ChildProcess.kill("SIGTERM") maps onto TerminateProcess -- an unconditional
// kill the target cannot install a handler for (verified: the child's SIGTERM
// handler never runs and it dies with signalCode "SIGTERM"). So the premise
// "SIGTERM was ignored" is unreachable there, and the escalation cannot be
// exercised rather than merely being unnecessary.
//
// Split per platform instead of relaxed to `signalCode != null`, which would
// pass on POSIX even if the SIGKILL fallback regressed into a plain SIGTERM --
// the exact bug this test exists to catch. Each platform asserts the strongest
// true statement about its own semantics.
test("stopGatewayGracefully: SIGKILL fallback when SIGTERM ignored", { skip: process.platform === "win32" ? "no real signals on Windows: kill(SIGTERM) is TerminateProcess, which cannot be ignored" : false }, async () => {
  const home = tmpHomeWithSecret("s3cr3t");
  const proc = spawnDummy({ ignoreSigterm: true }); // ignores SIGTERM
  await waitReady(proc);
  const { server, port } = await startServer({ secret: "s3cr3t", status: 500 });
  try {
    await stopGatewayGracefully(proc, {
      backendUrl: `http://127.0.0.1:${port}`, kirocrewHome: home, timeoutMs: 800,
    });
    assert.strictEqual(proc.signalCode, "SIGKILL");
  } finally { server.close(); fs.rmSync(home, { recursive: true, force: true }); }
});

test("stopGatewayGracefully: a SIGTERM-ignoring child still dies on Windows", { skip: process.platform === "win32" ? false : "covered by the SIGKILL-escalation test on POSIX" }, async () => {
  // The guarantee callers actually depend on -- stopGatewayGracefully resolves
  // only once the process is GONE, so the auto-update bundle swap never races a
  // live gateway child. Windows reaches that end state through the first kill
  // rather than through the escalation, so assert the end state, not the route.
  const home = tmpHomeWithSecret("s3cr3t");
  const proc = spawnDummy({ ignoreSigterm: true });
  await waitReady(proc);
  const { server, port } = await startServer({ secret: "s3cr3t", status: 500 });
  try {
    await stopGatewayGracefully(proc, {
      backendUrl: `http://127.0.0.1:${port}`, kirocrewHome: home, timeoutMs: 800,
    });
    assert.notStrictEqual(
      proc.exitCode === null && proc.signalCode === null,
      true,
      "process should be gone once stopGatewayGracefully resolves",
    );
  } finally { server.close(); fs.rmSync(home, { recursive: true, force: true }); }
});

test("stopGatewayGracefully: the Windows fallback reaps the TREE, not just the gateway pid", async () => {
  // THE ORPHAN BUG. The happy path is fine on every platform: POST
  // /api/shutdown sets shutdown_event, and the gateway's own shutdown reaps its
  // kiro-cli / MCP / app-server children before exiting. This test is about the
  // FALLBACK -- an unreadable .local_secret, a 403, a timeout, or a wedged loop
  // -- where the endpoint never takes and the shell resorts to killing.
  //
  // On POSIX, kill(SIGTERM) still lets the gateway run its handler and clean up.
  // On Windows there is no such thing: Node maps both SIGTERM and SIGKILL onto
  // TerminateProcess, so no handler runs, nothing is flushed, and every
  // descendant is orphaned and reparented -- still holding the data home's locks
  // and the same .local_secret. Worse, the port frees, so the caller's
  // verification reports success while the orphans race the replacement gateway.
  //
  // So on Windows the kill must be TREE-scoped. Injected rather than spawning a
  // real tree: the point is WHICH call the fallback makes, and a test cannot
  // portably assert on grandchildren it did not create.
  const treeKills = [];
  const logs = [];
  // Collect EVERY 'exit' listener: stopGatewayGracefully registers more than one
  // (the resolver plus the timer-clearing cleanup), so a mock that keeps only the
  // last one never resolves and the test hangs instead of failing.
  const proc = {
    pid: 4242,
    exitCode: null,
    signalCode: null,
    _onExit: [],
    kill() { /* single-pid kill: must NOT be the Windows fallback */ },
    once(event, fn) { if (event === "exit") this._onExit.push(fn); },
    _finish() { this.exitCode = 1; for (const fn of this._onExit) fn(); },
  };
  await stopGatewayGracefully(proc, {
    backendUrl: "http://127.0.0.1:1",
    kirocrewHome: "/nope",
    timeoutMs: 50,
    // The endpoint fails -- this is the fallback path, by construction.
    postShutdownFn: async () => false,
    platform: "win32",
    killTreeFn: async (pid) => { treeKills.push(pid); proc._finish(); },
    log: (line) => logs.push(line),
  });
  assert.deepStrictEqual(
    treeKills,
    [4242],
    "on Windows a failed /api/shutdown must escalate to a TREE kill; a single-pid " +
      "kill frees the port but orphans every kiro-cli and MCP child"
  );
  assert.deepStrictEqual(logs, [], "a tree kill that succeeds logs nothing");
});

test("stopGatewayGracefully: a REJECTED tree kill still falls back to killing the pid", async () => {
  // A tree kill can legitimately refuse: windowsTaskkill fails closed when the
  // identity probe cannot run or reports a recycled pid. Swallowing that leaves
  // NO kill attempted at all -- strictly worse than the single-pid kill it
  // replaced -- and the hard timer then resolves anyway, so the auto-update
  // caller proceeds to swap the app's files while the gateway is still running.
  // Losing the tree is bad; losing the parent too is data loss.
  const signals = [];
  const proc = {
    pid: 4242,
    exitCode: null,
    signalCode: null,
    _onExit: [],
    kill(sig) { signals.push(sig); this.exitCode = 1; for (const fn of this._onExit) fn(); },
    once(event, fn) { if (event === "exit") this._onExit.push(fn); },
  };
  await stopGatewayGracefully(proc, {
    backendUrl: "http://127.0.0.1:1",
    kirocrewHome: "/nope",
    timeoutMs: 50,
    postShutdownFn: async () => false,
    platform: "win32",
    killTreeFn: async () => { throw new Error("process identity changed"); },
  });
  assert.deepStrictEqual(
    signals,
    ["SIGTERM"],
    "a refused tree kill must degrade to the single-pid kill, not to no kill at all"
  );
});

test("stopGatewayGracefully: a rejected tree kill logs its code, not its message, before the single-pid kill", async () => {
  // Without the line, a kiro-cli or MCP child the single-pid kill left running
  // cannot be matched to the stop that left it. The message is never logged: an
  // exec error's carries taskkill's path and output.
  const rejections = [
    [Object.assign(new Error("Command failed: C:\\Windows\\System32\\taskkill.exe /T /F /PID 4242\nERROR: Access is denied."), { code: 1, signal: null }), "1"],
    [Object.assign(new Error("spawn C:\\Windows\\System32\\taskkill.exe ENOENT"), { code: "ENOENT" }), "ENOENT"],
    [Object.assign(new Error("Command failed: C:\\Windows\\System32\\taskkill.exe"), { code: null, signal: "SIGTERM", killed: true }), "SIGTERM"],
    [new Error("Refusing taskkill for pid 4242: process identity changed"), "refused"],
  ];
  for (const [rejection, code] of rejections) {
    const events = [];
    const proc = {
      pid: 4242,
      exitCode: null,
      signalCode: null,
      _onExit: [],
      kill(sig) { events.push(`kill ${sig}`); this.exitCode = 1; for (const fn of this._onExit) fn(); },
      once(event, fn) { if (event === "exit") this._onExit.push(fn); },
    };
    await stopGatewayGracefully(proc, {
      backendUrl: "http://127.0.0.1:1",
      kirocrewHome: "/nope",
      timeoutMs: 50,
      postShutdownFn: async () => false,
      platform: "win32",
      killTreeFn: async () => { throw rejection; },
      log: (line) => events.push(line),
    });
    assert.deepStrictEqual(events, [
      `gateway tree kill failed for pid=4242: ${code}; falling back to a single-pid kill`,
      "kill SIGTERM",
    ]);
  }
});

test("stopGatewayGracefully: does not resolve while the tree kill is still reaping", async () => {
  // The parent dies FIRST -- taskkill /T terminates it and then walks the rest of
  // the tree -- so the process 'exit' event fires while descendants are still being
  // reaped. Resolving on that event alone hands control back to the auto-update
  // caller mid-sweep, which then swaps the app's files with kiro-cli / MCP children
  // still live and holding the data home's locks: exactly the state the tree kill
  // was added to prevent, reintroduced by resolving too early.
  let releaseTree;
  const treeDone = new Promise((r) => { releaseTree = r; });
  let resolvedBeforeTreeSettled = false;
  let treeSettled = false;
  const proc = {
    pid: 4242,
    exitCode: null,
    signalCode: null,
    _onExit: [],
    kill() {},
    once(event, fn) { if (event === "exit") this._onExit.push(fn); },
  };
  const stopping = stopGatewayGracefully(proc, {
    backendUrl: "http://127.0.0.1:1",
    kirocrewHome: "/nope",
    timeoutMs: 5000,
    postShutdownFn: async () => false,
    platform: "win32",
    killTreeFn: async () => {
      // The parent goes down immediately; the rest of the tree lags.
      proc.exitCode = 1;
      for (const fn of proc._onExit) fn();
      await treeDone;
      treeSettled = true;
    },
  }).then(() => { resolvedBeforeTreeSettled = !treeSettled; });

  // Give the parent-exit path every chance to resolve early.
  await new Promise((r) => setTimeout(r, 150));
  releaseTree();
  await stopping;
  assert.strictEqual(
    resolvedBeforeTreeSettled,
    false,
    "resolved on the parent's exit while the tree kill was still reaping descendants"
  );
});

test("stopGatewayGracefully: a HUNG tree kill still resolves, and never pre-empts itself", async () => {
  // A tree kill is AWAITED, not raced against a timer. Pre-empting it would kill
  // the parent alone and orphan exactly the descendants it exists to reap -- the
  // bug, dressed up as a mitigation. So the contract is: the caller sizes the tree
  // kill's own timeouts to fit this deadline (pinned by the
  // gateway-supervisor.js source test below),
  // and this function must not resolve a moment later than it otherwise would.
  //
  // Asserted with a kill that NEVER settles, the pathological case: the hard timer
  // must still resolve, and no single-pid kill may have fired behind the tree
  // kill's back.
  const signals = [];
  const proc = {
    pid: 4242,
    exitCode: null,
    signalCode: null,
    _onExit: [],
    kill(sig) { signals.push(sig); this.exitCode = 1; for (const fn of this._onExit) fn(); },
    once(event, fn) { if (event === "exit") this._onExit.push(fn); },
  };
  const started = Date.now();
  await stopGatewayGracefully(proc, {
    backendUrl: "http://127.0.0.1:1",
    kirocrewHome: "/nope",
    timeoutMs: 60,
    postShutdownFn: async () => false,
    platform: "win32",
    killTreeFn: () => new Promise(() => {}),
  });
  assert.deepStrictEqual(
    signals,
    [],
    "the tree kill must not be pre-empted by a single-pid kill; that would orphan " +
      "the descendants it exists to reap"
  );
  // Bounded by the hard safety net (timeoutMs + 3000), not by the hung kill.
  assert.ok(
    Date.now() - started < 60 + 3000 + 2000,
    "a hung tree kill must not delay the caller past the hard deadline"
  );
});

test("wedge recovery kills the gateway TREE, not just the wedged pid", () => {
  // The wedge path deliberately SKIPS /api/shutdown -- that endpoint runs on the
  // very loop that is frozen -- so it is the one trigger where Windows always
  // reached a bare single-pid kill. And the port sweep that follows cannot cover
  // for it: the bare kill frees the LISTEN port, so forceStopGatewayPort then
  // finds no owner and the /T taskkill inside it is never reached. The detached
  // kiro-cli / MCP children survive holding the data home's locks and race the
  // gateway that is about to be respawned.
  //
  // Source-asserted at the supervisor ownership boundary. The requirement is
  // that the wedge kill go through a tree-scoped path on win32, not that it use
  // any particular helper name.
  const supervisor = SUPERVISOR_FILES
    .map((file) => readSource(path.join(__dirname, "..", file), "utf8"))
    .join("\n");
  const marker = "liveness: backend unresponsive — force-killing wedged gateway";
  const at = supervisor.indexOf(marker);
  assert.notStrictEqual(
    at,
    -1,
    "expected the wedge-recovery force-kill path in gateway-supervisor.js",
  );
  // The kill happens within the next few dozen lines of that log line.
  const region = supervisor.slice(at, at + 2000);
  assert.match(
    region,
    /killGatewayProcessTree|windowsTaskkill|IS_WIN/,
    "wedge recovery must tree-kill on Windows; a bare pid kill frees the port, so " +
      "the port sweep that follows finds no owner and never reaps the descendants"
  );
  // ...and the helper it goes through must NOT borrow the shutdown path's
  // shortened timeouts. Those exist only because stopGatewayGracefully has a hard
  // deadline to fit inside. Wedge recovery has none, so inheriting them would time
  // the identity probe out early on a slow box, fall back to the parent-only kill,
  // and respawn beside the very orphans this path exists to reap.
  const helper = supervisor.indexOf("async function killGatewayProcessTree");
  assert.notStrictEqual(
    helper,
    -1,
    "expected the shared tree-kill helper in gateway-supervisor.js",
  );
  assert.doesNotMatch(
    supervisor.slice(helper, helper + 1200),
    /killGatewayTreeOnWindowsBounded/,
    "the wedge-recovery tree kill must not reuse the shutdown-BOUNDED helper: it " +
      "has no deadline to fit, so the shortened probe timeouts only make an early " +
      "fallback to the parent-only kill more likely"
  );
});

test("the gateway supervisor bounds the shutdown tree kill to the hard deadline", () => {
  // windowsTaskkill's DEFAULTS are sized for the interactive port sweep: identity
  // revalidation via PowerShell (8s) then WMIC (5s), then taskkill itself (10s) --
  // 23s worst case, which is longer than stopGatewayGracefully's whole deadline of
  // timeoutMs + 3000. On the shutdown path that ordering is what matters: the hard
  // timer resolves on schedule regardless, so an unbounded kill would still be in
  // flight when the auto-update caller starts swapping the app's files.
  //
  // Rather than pre-empting the kill (which would defeat its purpose by killing
  // the parent alone and orphaning the tree it exists to reap), the call site
  // passes TIGHTER timeouts so the whole tree kill provably completes first.
  const supervisor = SUPERVISOR_FILES
    .map((file) => readSource(path.join(__dirname, "..", file), "utf8"))
    .join("\n");
  const start = supervisor.indexOf("function killGatewayTreeOnWindowsBounded");
  assert.notStrictEqual(
    start,
    -1,
    "gateway-supervisor.js must define the bounded Windows tree kill",
  );
  // Brace-match to the end of the function rather than regex-scanning to the first
  // "})," -- the call nests one options object inside another, so a lazy pattern
  // stops early and silently misses the outer timeout.
  let depth = 0;
  let end = start;
  for (; end < supervisor.length; end += 1) {
    if (supervisor[end] === "{") depth += 1;
    else if (supervisor[end] === "}") { depth -= 1; if (depth === 0) break; }
  }
  const call = supervisor.slice(start, end + 1);
  const budget = ["powershellTimeoutMs", "wmicTimeoutMs", "timeoutMs"]
    .map((k) => Number((new RegExp(`${k}:\\s*(\\d+)`).exec(call) || [])[1]));
  assert.ok(
    budget.every((n) => Number.isFinite(n) && n > 0),
    "the shutdown tree kill must pin all three of windowsTaskkill's timeouts " +
      "(powershell, wmic, taskkill); an unpinned one inherits a default too long " +
      "for the shutdown deadline"
  );
  const worstCase = budget.reduce((a, b) => a + b, 0);
  assert.ok(
    worstCase < 15000 + 3000,
    `the tree kill's worst case (${worstCase}ms) must fit inside the hard deadline, `
      + "or the caller is told the gateway is gone while the kill is still running"
  );
});

test("stopGatewayGracefully: POSIX keeps signalling the child, not a tree kill", async () => {
  // The Windows branch must not change POSIX behaviour: there, SIGTERM genuinely
  // reaches the gateway's handler, which is strictly better than a tree kill
  // because it still flushes sessions/memory/cron before exiting.
  const signals = [];
  const treeKills = [];
  const proc = {
    pid: 4242,
    exitCode: null,
    signalCode: null,
    _onExit: [],
    kill(sig) { signals.push(sig); this.exitCode = 1; for (const fn of this._onExit) fn(); },
    once(event, fn) { if (event === "exit") this._onExit.push(fn); },
  };
  await stopGatewayGracefully(proc, {
    backendUrl: "http://127.0.0.1:1",
    kirocrewHome: "/nope",
    timeoutMs: 50,
    postShutdownFn: async () => false,
    platform: "linux",
    killTreeFn: async (pid) => { treeKills.push(pid); },
  });
  assert.deepStrictEqual(signals, ["SIGTERM"]);
  assert.deepStrictEqual(treeKills, [], "POSIX must keep the graceful SIGTERM path");
});

test("stopGatewayGracefully: no-op on already-dead process", async () => {
  const proc = spawnDummy({ ignoreSigterm: false });
  await new Promise((r) => { proc.once("exit", r); proc.kill("SIGKILL"); });
  // Should resolve immediately without throwing.
  await stopGatewayGracefully(proc, { backendUrl: "http://127.0.0.1:1", kirocrewHome: "/nope", timeoutMs: 500 });
  assert.ok(true);
});

// ── forceStopPort ──
// Injectable deps so we exercise the verify-the-kill-worked logic without a
// real OS process. `listenSeq` is a queue of lsof results returned on each
// successive call, letting a test model "killed then gone" vs "never gone".
function fakeDeps({ listenSeq, command = "python -m kiro_crew gateway", onKill = () => {} }) {
  let i = 0;
  const killed = [];
  return {
    killed,
    getListenPids: async () => listenSeq[Math.min(i++, listenSeq.length - 1)],
    getCommand: async () => command,
    kill: (pid, sig) => { killed.push([pid, sig]); onKill(pid, sig); },
    sleep: async () => {}, // instant — no real waiting in tests
    verifyTimeoutMs: 1000,
    pollIntervalMs: 250,
  };
}

test("forceStopPort: no owner on the port reports freed, kills nothing", async () => {
  const deps = fakeDeps({ listenSeq: [[]] });
  const r = await forceStopPort(7788, deps);
  assert.deepStrictEqual(r, {
    killed: 0, freed: true, survivors: [], foreignHolder: false, serviceHolder: false,
  });
  assert.strictEqual(deps.killed.length, 0);
});

test("forceStopPort: killable owner frees the port (freed=true)", async () => {
  // First lsof: pid 4242 holds it. After the kill, the verify poll sees it gone.
  const deps = fakeDeps({ listenSeq: [[4242], []] });
  const r = await forceStopPort(7788, deps);
  assert.strictEqual(r.killed, 1);
  assert.strictEqual(r.freed, true);
  assert.deepStrictEqual(r.survivors, []);
  assert.deepStrictEqual(deps.killed, [[4242, "SIGKILL"]]);
});

test("forceStopPort: UNKILLABLE owner still holds port -> freed=false, survivors listed", async () => {
  // The regression case: SIGKILL is accepted but the process is in
  // uninterruptible sleep, so every subsequent lsof still shows it. We must
  // report freed=false so the caller does NOT respawn into a doomed bind.
  const deps = fakeDeps({ listenSeq: [[4242]] }); // always [4242]
  const r = await forceStopPort(7788, deps);
  assert.strictEqual(r.killed, 1);
  assert.strictEqual(r.freed, false);
  assert.deepStrictEqual(r.survivors, [4242]);
});

test("forceStopPort: never signals a non-KiroCrew owner", async () => {
  const deps = fakeDeps({ listenSeq: [[999], [999]], command: "nginx: worker process" });
  const r = await forceStopPort(7788, deps);
  assert.strictEqual(r.killed, 0);
  assert.strictEqual(deps.killed.length, 0);
  // We won't kill a foreign process, but it STILL holds the port: freed must be
  // false (a respawn would fail to bind) and foreignHolder true so the caller
  // routes to a restart/port-conflict path instead of a doomed respawn.
  assert.strictEqual(r.freed, false);
  assert.strictEqual(r.foreignHolder, true);
  assert.deepStrictEqual(r.survivors, []);
});

test("forceStopPort: foreign owner that vanishes during verify reports freed", async () => {
  // A non-KiroCrew owner we skip, but the port frees on its own before we finish
  // (the other app exited). freed must reflect the real port state, not our kills.
  const deps = fakeDeps({ listenSeq: [[999], []], command: "nginx: worker process" });
  const r = await forceStopPort(7788, deps);
  assert.strictEqual(r.killed, 0);
  assert.strictEqual(r.freed, true);
  assert.strictEqual(r.foreignHolder, false);
});

test("forceStopPort: freed reflects real port state even after killing our target", async () => {
  // We kill our target, but a DIFFERENT (foreign) pid is now listening — the
  // port is not actually free, so don't claim freed just because our target died.
  let i = 0;
  const seq = [[4242], [777]]; // ours dies, foreign 777 appears
  const deps = {
    getListenPids: async () => seq[Math.min(i++, seq.length - 1)],
    getCommand: async () => "python -m kiro_crew gateway",
    kill: () => {},
    sleep: async () => {},
    verifyTimeoutMs: 1000,
    pollIntervalMs: 250,
  };
  const r = await forceStopPort(7788, deps);
  assert.strictEqual(r.killed, 1);
  assert.deepStrictEqual(r.survivors, []); // OUR pid is gone
  assert.strictEqual(r.freed, false); // but the port is still held by 777
});

test("forceStopPort: awaits an asynchronous Windows kill before verifying", async () => {
  let killFinished = false;
  let probes = 0;
  const r = await forceStopPort(7788, {
    getListenPids: async () => {
      probes += 1;
      if (probes === 1) return [4242];
      assert.strictEqual(killFinished, true, "verification raced taskkill completion");
      return [];
    },
    getCommand: async () => "C:\\bundle\\kirocrew.exe gateway",
    kill: async () => { killFinished = true; },
    sleep: async () => {},
    isKirocrew: (command) => command.includes("kirocrew.exe"),
  });
  assert.strictEqual(r.killed, 1);
  assert.strictEqual(r.freed, true);
});

test("forceStopPort: a failed initial Windows probe is not a free port", async () => {
  const probeError = new Error("netstat timed out");
  const r = await forceStopPort(7788, {
    getListenPids: async () => { throw probeError; },
    getCommand: async () => "",
    kill: async () => {},
    sleep: async () => {},
    failClosedOnProbeError: true,
  });
  assert.deepStrictEqual(r, {
    killed: 0, freed: false, survivors: [], foreignHolder: false,
    serviceHolder: false, probeFailed: true,
  });
});

test("forceStopPort: a failed Windows verification never claims recovery", async () => {
  let probes = 0;
  const r = await forceStopPort(7788, {
    getListenPids: async () => {
      if (probes++ === 0) return [4242];
      throw new Error("netstat verify timed out");
    },
    getCommand: async () => "C:\\bundle\\kirocrew.exe gateway",
    kill: async () => {},
    sleep: async () => {},
    isKirocrew: (command) => command.includes("kirocrew.exe"),
    failClosedOnProbeError: true,
  });
  assert.deepStrictEqual(r, {
    killed: 1, freed: false, survivors: [], foreignHolder: false,
    serviceHolder: false, probeFailed: true,
  });
});

// A probe that cannot run names no owner, the same unproven answer as an empty
// list, so a caller that passes a bind check lets that bind decide.
test("forceStopPort: a failed probe on a bindable port is free, with no kill", async () => {
  const checks = [];
  let kills = 0;
  const r = await forceStopPort(7788, {
    getListenPids: async () => { throw new Error("netstat timed out"); },
    getCommand: async () => "",
    kill: async () => { kills += 1; },
    sleep: async () => {},
    failClosedOnProbeError: true,
    confirmFree: async (port) => { checks.push(port); return true; },
  });
  assert.deepStrictEqual(checks, [7788]);
  assert.strictEqual(kills, 0);
  assert.deepStrictEqual(r, {
    killed: 0, freed: true, survivors: [], foreignHolder: false, serviceHolder: false,
  });
});

test("forceStopPort: a failed probe on a port that stays refused still fails closed", async () => {
  const sleeps = [];
  const r = await forceStopPort(7788, {
    getListenPids: async () => { throw new Error("netstat timed out"); },
    getCommand: async () => "",
    kill: async () => {},
    sleep: async (ms) => { sleeps.push(ms); },
    failClosedOnProbeError: true,
    confirmFree: async () => false,
    confirmFreeWaitMs: 3000,
  });
  assert.strictEqual(sleeps.reduce((a, b) => a + b, 0), 3000, "the refusal is waited out first");
  assert.deepStrictEqual(r, {
    killed: 0, freed: false, survivors: [], foreignHolder: false,
    serviceHolder: false, probeFailed: true,
  });
});

test("forceStopPort: a failed verification after a kill lets a bindable port read as free", async () => {
  let probes = 0;
  const r = await forceStopPort(7788, {
    getListenPids: async () => {
      if (probes++ === 0) return [4242];
      throw new Error("netstat verify timed out");
    },
    getCommand: async () => "C:\\bundle\\kirocrew.exe gateway",
    kill: async () => {},
    sleep: async () => {},
    isKirocrew: (command) => command.includes("kirocrew.exe"),
    failClosedOnProbeError: true,
    confirmFree: async () => true,
  });
  assert.deepStrictEqual(r, {
    killed: 1, freed: true, survivors: [], foreignHolder: false, serviceHolder: false,
  });
});

// ── classifyPortOwner ───────────────────────────────────────────────────────
// Ground truth for "is the thing on our port local, or a tunnel?". Every
// outcome except a positively identified local KiroCrew process must be
// treated as "not ours" by callers.

test("classifyPortOwner: local KiroCrew gateway is ours", async () => {
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => "python -m kiro_crew gateway --port 5476",
  });
  assert.strictEqual(owner, "kirocrew");
});

// A gateway the OS service manager owns (launchd LaunchAgent / systemd unit) is
// reparented to init. Evicting it cannot free the port — KeepAlive/Restart=
// respawns it in milliseconds, so a "successful" force-stop only makes our own
// retry race the respawn. These four tests pin the reuse-not-evict direction.
test("classifyPortOwner: a service-managed gateway (ppid 1) is 'service'", async () => {
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => "python -m kiro_crew gateway --port 5476",
    getPpid: async () => "1",
  });
  assert.strictEqual(owner, "service");
});

test("classifyPortOwner: an app-spawned gateway (real ppid) stays 'kirocrew'", async () => {
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => "python -m kiro_crew gateway --port 5476",
    getPpid: async () => "  3310\n",
  });
  assert.strictEqual(owner, "kirocrew");
});

test("classifyPortOwner: an unreadable ppid fails closed to 'service'", async () => {
  // Mistaking a service for a wedge kills a gateway the OS instantly respawns;
  // mistaking a wedge for a service only costs an eviction we can explain.
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => "python -m kiro_crew gateway --port 5476",
    getPpid: async () => { throw new Error("ps failed"); },
  });
  assert.strictEqual(owner, "service");
});

test("classifyPortOwner: without a ppid probe the old classification stands", async () => {
  // Windows has no /bin/ps; omitting the probe must not silently reclassify
  // every local gateway as a service.
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => "python -m kiro_crew gateway --port 5476",
  });
  assert.strictEqual(owner, "kirocrew");
});

test("forceStopPort: never SIGKILLs a service-managed gateway", async () => {
  const killed = [];
  const res = await forceStopPort(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => "python -m kiro_crew gateway --port 5476",
    getPpid: async () => "1",
    kill: (pid, sig) => killed.push([pid, sig]),
    sleep: async () => {},
  });
  assert.deepStrictEqual(killed, [], "a service-managed gateway must not be signalled");
  assert.strictEqual(res.killed, 0);
  assert.strictEqual(res.serviceHolder, true);
  assert.strictEqual(res.freed, false, "the port is still held, so a respawn would fail to bind");
});

// On macOS launchd's job list tells a LaunchAgent gateway from an orphan whose
// app or shell exited: both have PPID 1, only the agent is a job. The orphan has
// no KeepAlive, so it is a plain local gateway; anything short of a definite
// "no job" answer keeps the service verdict.
const PID_1_GATEWAY = {
  getListenPids: async () => [4242],
  getCommand: async () => "python -m kiro_crew gateway --port 5476",
  getPpid: async () => "1",
};

test("classifyPortOwner: a PID-1 gateway launchd runs no job for is an orphan, 'kirocrew'", async () => {
  const asked = [];
  const owner = await classifyPortOwner(5476, {
    ...PID_1_GATEWAY,
    isLaunchdJob: async (pid) => { asked.push(pid); return false; },
  });
  assert.strictEqual(owner, "kirocrew");
  assert.deepStrictEqual(asked, [4242]);
});

test("classifyPortOwner: a PID-1 gateway launchd runs as a job stays 'service'", async () => {
  const owner = await classifyPortOwner(5476, { ...PID_1_GATEWAY, isLaunchdJob: async () => true });
  assert.strictEqual(owner, "service");
});

test("classifyPortOwner: an unreadable launchd job list keeps 'service'", async () => {
  for (const isLaunchdJob of [async () => null, async () => { throw new Error("launchctl failed"); }]) {
    assert.strictEqual(await classifyPortOwner(5476, { ...PID_1_GATEWAY, isLaunchdJob }), "service");
  }
});

test("classifyPortOwner: the job list is read only for a PID-1 holder", async () => {
  let asked = 0;
  const owner = await classifyPortOwner(5476, {
    ...PID_1_GATEWAY,
    getPpid: async () => "3310",
    isLaunchdJob: async () => { asked += 1; return true; },
  });
  assert.strictEqual(owner, "kirocrew");
  assert.strictEqual(asked, 0);
});

test("forceStopPort: evicts an orphan launchd runs no job for", async () => {
  const killed = [];
  let probes = 0;
  const res = await forceStopPort(5476, {
    ...PID_1_GATEWAY,
    getListenPids: async () => (probes++ === 0 ? [4242] : []),
    isLaunchdJob: async () => false,
    kill: (pid, sig) => killed.push([pid, sig]),
    sleep: async () => {},
  });
  assert.deepStrictEqual(killed, [[4242, "SIGKILL"]], "nothing restarts an orphan, so the kill frees the port");
  assert.strictEqual(res.serviceHolder, false);
  assert.strictEqual(res.freed, true);
});

test("forceStopPort: never SIGKILLs a launchd job, or a PID-1 holder whose job list is unreadable", async () => {
  for (const isLaunchdJob of [async () => true, async () => null]) {
    const killed = [];
    const res = await forceStopPort(5476, {
      ...PID_1_GATEWAY,
      isLaunchdJob,
      kill: (pid, sig) => killed.push([pid, sig]),
      sleep: async () => {},
    });
    assert.deepStrictEqual(killed, []);
    assert.strictEqual(res.serviceHolder, true);
    assert.strictEqual(res.freed, false);
  }
});

test("forceStopPort: still evicts a gateway this app spawned", async () => {
  const killed = [];
  let probes = 0;
  const res = await forceStopPort(5476, {
    // Second probe reports the port free, i.e. the kill took.
    getListenPids: async () => (probes++ === 0 ? [4242] : []),
    getCommand: async () => "python -m kiro_crew gateway --port 5476",
    getPpid: async () => "3310",
    kill: (pid, sig) => killed.push([pid, sig]),
    sleep: async () => {},
  });
  assert.deepStrictEqual(killed, [[4242, "SIGKILL"]]);
  assert.strictEqual(res.serviceHolder, false);
  assert.strictEqual(res.freed, true);
});

test("classifyPortOwner: an ssh -L forward is foreign, not ours", async () => {
  // The exact shape of the reported bug: the tunnel's local socket belongs to
  // ssh, while the gateway answering /api/health lives on another machine.
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [909],
    getCommand: async () => "ssh -NL 5476:localhost:5476 dev-dsk-example.amazon.com",
  });
  assert.strictEqual(owner, "foreign");
});

test("classifyPortOwner: a foreign verdict reports each holder's pid and command", async () => {
  // The refusal dialog names these, because nothing else tells the user which
  // program holds the port.
  const holders = [];
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [909],
    getCommand: async () => "ssh -NL 5476:localhost:5476 build-host\n",
    holders,
  });
  assert.strictEqual(owner, "foreign");
  assert.deepStrictEqual(holders, [{ pid: 909, command: "ssh -NL 5476:localhost:5476 build-host" }]);
});

test("classifyPortOwner: an unreadable command is reported unread, not as someone else's program", async () => {
  // The command readers answer "" when ps (or the Windows query) fails or runs
  // past its budget. The verdict is `unidentified` rather than `foreign`: the
  // adopt path still refuses it (holder-decision.js treats it exactly as it
  // treats `foreign`), so adopting a holder no one identified still cannot post
  // this machine's local secret to it — but the app-menu gate reads it as
  // inconclusive rather than as a proven foreign holder, which is what keeps a
  // transient probe failure from revoking the local user's menu rows. The
  // holder is still reported as unread instead of as a positively identified
  // program.
  const holders = [];
  const logs = [];
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [909],
    getCommand: async () => "",
    holders,
    log: (line) => logs.push(line),
  });
  assert.strictEqual(owner, "unidentified");
  assert.deepStrictEqual(holders, [{ pid: 909, command: null }]);
  assert.ok(!logs.some((line) => line.includes("NON-KiroCrew")), "an unread holder is not called non-Kiro-Crew");
  assert.ok(
    logs.some((line) => line.includes("whose command line could not be read")),
    "the log says the command could not be read",
  );
});

test("classifyPortOwner: this app's own live child is ours without a command read", async () => {
  // A Windows command read that times out (PowerShell past its budget, no WMIC
  // behind it) answers "". For the child this app spawned that must not decide
  // anything: the app holds that ChildProcess.
  const reads = [];
  const logs = [];
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [29292],
    getCommand: async (pid) => { reads.push(pid); return ""; },
    isOwnChild: (pid) => pid === 29292,
    log: (line) => logs.push(line),
  });
  assert.strictEqual(owner, "kirocrew");
  assert.deepStrictEqual(reads, [], "the command line is not read for our own child");
  assert.ok(logs.some((line) => line.includes("own gateway child pid=29292")));
});

test("classifyPortOwner: a holder that is not our child is still judged by its command", async () => {
  const holders = [];
  const isOwnChild = (pid) => pid === 29292;
  assert.strictEqual(await classifyPortOwner(5476, {
    getListenPids: async () => [909],
    getCommand: async () => "",
    isOwnChild,
    holders,
  }), "unidentified");
  assert.deepStrictEqual(holders, [{ pid: 909, command: null }]);
  assert.strictEqual(await classifyPortOwner(5476, {
    getListenPids: async () => [909],
    getCommand: async () => "ssh -NL 5476:localhost:5476 build-host",
    isOwnChild,
  }), "foreign");
});

test("classifyPortOwner: holders are reported only with a foreign verdict", async () => {
  const holders = [];
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [909, 4242],
    getCommand: async (pid) => (pid === 4242 ? "kirocrew gateway" : "ssh -NL 5476:localhost:5476 host"),
    holders,
  });
  assert.strictEqual(owner, "kirocrew");
  assert.deepStrictEqual(holders, []);
});

test("classifyPortOwner: no listener is 'none'", async () => {
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [],
    getCommand: async () => "",
  });
  assert.strictEqual(owner, "none");
});

test("classifyPortOwner: an unrunnable probe is 'unknown', never 'none'", async () => {
  // A swallowed ENOENT previously looked like "nothing is listening", which is
  // the dangerous direction: it would authorise an eviction.
  const enoent = Object.assign(new Error("spawn lsof ENOENT"), { code: "ENOENT" });
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => { throw enoent; },
    getCommand: async () => "",
  });
  assert.strictEqual(owner, "unknown");
});

test("classifyPortOwner: a holder whose command line cannot be read is 'unidentified'", async () => {
  // The netstat step SUCCEEDS and names a pid, then both command-line lookups
  // fail -- a PowerShell policy timeout with WMIC absent returns an empty
  // string (windowsProcessCommand). That is "could not look", not "someone
  // else holds the port": reporting `foreign` here revokes the local user's
  // menu over a probe hiccup, with no grace.
  //
  // It must NOT share `unknown` with the unrunnable-probe case above. That one
  // means nothing was found holding the port, and `holder-decision.js` fails
  // open on it and adopts; here a holder demonstrably EXISTS and only its name
  // is missing, so adopting would post this machine's `.local_secret` to a
  // process we could not identify. Pinned end to end by "win32 never prompts
  // for an unidentified listener" in gateway-supervisor.port-holders.test.js.
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [909],
    getCommand: async () => "",
  });
  assert.strictEqual(owner, "unidentified");
});

test("classifyPortOwner: a PROVEN foreign holder outranks an unreadable one", async () => {
  // Precedence matters: one holder we positively identified as not ours is
  // evidence of a foreign holder, and must not be softened to `unidentified`
  // just because a second pid's command line could not be read.
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [909, 4242],
    getCommand: async (pid) => (pid === 909 ? "" : "ssh -NL 5476:localhost:5476 host"),
  });
  assert.strictEqual(owner, "foreign");
});

test("classifyPortOwner: ours outranks an unreadable holder", async () => {
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [909, 4242],
    getCommand: async (pid) => (pid === 909 ? "" : "kirocrew gateway"),
  });
  assert.strictEqual(owner, "kirocrew");
});

test("classifyPortOwner: a from-source venv gateway on Windows is 'foreign' — accepted break", async () => {
  // ACCEPTED BREAK for this change, pinned here so the behaviour is on the
  // record rather than discovered. Windows identity is PATH-BOUND: the trusted
  // set holds the bundled launcher's own resolved interpreters plus whatever
  // this app spawned, and nothing else. A gateway run out of a source
  // checkout's virtualenv is in neither, so it classifies as `foreign` and the
  // app-menu gate greys every LOCAL_ONLY row in the main window on that build.
  // Teaching the trust predicate to resolve a venv's base prefix through
  // `pyvenv.cfg` is tracked as a follow-up, not done here.
  const bundledPython = "C:\\Program Files\\KiroCrew\\python.exe";
  const venvGatewayCommand =
    '"C:\\dev\\KiroCrew\\.venv\\Scripts\\python.exe" -m kiro_crew gateway --port 5476';
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => venvGatewayCommand,
    isKirocrew: (cmd) => isKirocrewCommand(cmd, { trustedExecutablePaths: [bundledPython] }),
  });
  assert.strictEqual(owner, "foreign");
  // It is specifically the PATH that fails, not the command shape: the very
  // same argv from the bundled interpreter is recognised as ours. That is what
  // makes this a trust-set gap rather than a parsing one.
  assert.ok(isKirocrewCommand(`"${bundledPython}" -m kiro_crew gateway --port 5476`, {
    trustedExecutablePaths: [bundledPython],
  }));
});

test("classifyPortOwner: ours wins when a mixed set holds the port", async () => {
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [909, 4242],
    getCommand: async (pid) => (pid === 4242 ? "kirocrew gateway" : "ssh -NL 5476:localhost:5476 host"),
  });
  assert.strictEqual(owner, "kirocrew");
});

test("classifyPortOwner: a composed edition's gateway classifies as ours, not foreign", async () => {
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => "/opt/edition/bin/python3.12 -s -P -m kirocrew_enterprise gateway --port 5476",
  });
  assert.strictEqual(owner, "kirocrew");
});

test("classifyPortOwner and forceStopPort share one KiroCrew matcher", async () => {
  // Drift between the two would let one mis-target a stranger's process.
  assert.ok(isKirocrewCommand("python -m kiro_crew gateway"));
  assert.ok(isKirocrewCommand("/Applications/KiroCrew.app/.../kirocrew"));
  assert.ok(!isKirocrewCommand("ssh -NL 5476:localhost:5476 host"));
  assert.ok(!isKirocrewCommand("ssh -NL 5476:localhost:5476 kirocrew"));
  // The matcher keys on the executable/module TOKEN, not a path substring:
  // an unrelated process merely living under a `kirocrew` home dir is foreign.
  assert.ok(!isKirocrewCommand("C:\\Users\\kirocrew\\OtherApp\\server.exe --port 5476"));
  assert.ok(!isKirocrewCommand("/home/kirocrew/some-other-server --port 5476"));
  assert.ok(!isKirocrewCommand("C:\\Users\\kirocrew\\python.exe -m http.server 5476"));
  assert.ok(!isKirocrewCommand("python app.py C:\\tmp\\kirocrew"));
  assert.ok(!isKirocrewCommand("python app.py -m kiro_crew"));
  // A POSIX `ps` line is unquoted, so an install path with a space arrives
  // split across tokens. Our own gateway must still be identified there, and a
  // later argument must still never pose as the executable.
  assert.ok(isKirocrewCommand("/Users/Jane Doe/Apps/KiroCrew.app/Contents/Resources/bin/kirocrew gateway --port 5476"));
  assert.ok(isKirocrewCommand("/Users/Jane Doe/venv/bin/python -m kiro_crew gateway"));
  assert.ok(!isKirocrewCommand("/tmp/evil --spoof /usr/local/bin/kirocrew"));
  assert.ok(!isKirocrewCommand("/tmp/evil /usr/local/bin/kirocrew"));
  assert.ok(!isKirocrewCommand("/tmp/dir with space/evil kirocrew --port 5476"));
  // Windows identity is path-bound: a matching basename at any other location
  // remains foreign and can never authorize taskkill.
  const trustedCli = "C:\\Program Files\\KiroCrew\\kirocrew.exe";
  const trustedBackend = "C:\\Program Files\\KiroCrew\\kirocrew-backend.exe";
  const trustedPython = "C:\\Program Files\\KiroCrew\\python.exe";
  assert.ok(isKirocrewCommand(`"${trustedCli}"`, {
    trustedExecutablePaths: [trustedCli],
  }));
  assert.ok(isKirocrewCommand(`"${trustedBackend}" --gateway`, {
    trustedExecutablePaths: [trustedBackend],
  }));
  assert.ok(isKirocrewCommand(`"${trustedPython}" -m kiro_crew gateway`, {
    trustedExecutablePaths: [trustedPython],
  }));
  assert.ok(!isKirocrewCommand("C:\\Temp\\kirocrew.exe gateway", {
    trustedExecutablePaths: [trustedCli],
  }));
});

test("isKirocrewCommand: a composed edition's `-m kirocrew_<edition>` gateway is ours", () => {
  // A companion package boots the gateway from its own top-level module so its
  // composition root runs instead of the core CLI. Hardcoding `kiro_crew` made
  // every such gateway a "foreign holder" the launcher refused to reuse. The
  // core must not learn any edition's name, so the match is the naming
  // convention `kirocrew_<edition>`, mirroring the Python side's
  // `_gateway_module_roots()`.
  assert.ok(isKirocrewCommand("python -m kirocrew_enterprise gateway"));
  assert.ok(isKirocrewCommand("/opt/edition/bin/python3.12 -s -P -m kirocrew_acme2 gateway --port 5476"));
  assert.ok(isKirocrewCommand("/Users/Jane Doe/venv/bin/python -m kirocrew_enterprise gateway"));
  const trustedPython = "C:\\Program Files\\KiroCrew\\python.exe";
  assert.ok(isKirocrewCommand(`"${trustedPython}" -m kirocrew_enterprise gateway`, {
    trustedExecutablePaths: [trustedPython],
  }));
  // Still only the FIRST execution selector: `-m` later in argv is an argument.
  assert.ok(!isKirocrewCommand("python app.py -m kirocrew_enterprise"));
  assert.ok(!isKirocrewCommand("python -c 'import x' -m kirocrew_enterprise"));
  // Exact top-level module only. A dotted submodule, a bare prefix, a
  // look-alike, mixed case or a hyphen never authorize a kill.
  assert.ok(!isKirocrewCommand("python -m kirocrew_enterprise.tools gateway"));
  assert.ok(!isKirocrewCommand("python -m kirocrew_ gateway"));
  assert.ok(!isKirocrewCommand("python -m kirocrew gateway"));
  assert.ok(!isKirocrewCommand("python -m kirocrew-enterprise gateway"));
  assert.ok(!isKirocrewCommand("python -m Kirocrew_Enterprise gateway"));
  assert.ok(!isKirocrewCommand("python -m kiro_crew_enterprise gateway"));
  assert.ok(!isKirocrewCommand("python -m mykirocrew_enterprise gateway"));
  assert.ok(!isKirocrewCommand("python -m kiro_crew.dashboard gateway"));
  assert.ok(!isKirocrewCommand("python -m"));
  // The module alone never authorizes a kill: the first positional after it
  // must be a server subcommand, mirroring `_KIROCREW_SERVER_SUBCOMMANDS`. A
  // process that merely imports a `kirocrew_*` module on our port stays foreign.
  assert.ok(isKirocrewCommand("python -m kirocrew_enterprise dashboard --port 5476"));
  assert.ok(isKirocrewCommand("python -m kirocrew_enterprise start"));
  assert.ok(!isKirocrewCommand("python -m kirocrew_backup"));
  assert.ok(!isKirocrewCommand("python -m kirocrew_backup serve --port 5476"));
  assert.ok(!isKirocrewCommand("python -m kirocrew_enterprise run gateway"));
  assert.ok(!isKirocrewCommand("python -m kirocrew_enterprise --port 5476 gateway"));
  assert.ok(!isKirocrewCommand("python -m kiro_crew"));
  assert.ok(!isKirocrewCommand("python -m kiro_crew run /tmp/spec.md"));
});

// ── service attestation ─────────────────────────────────────────────────────
// A service gateway launched through a wrapper whose spelling matches no
// recognised shape (a renamed hook bootstrap: `python …/bootstrap.py gateway`)
// classified "foreign" and the app refused its own port. Attestation -- the
// service manager's job pid plus this home's gateway.lock held open -- proves
// the listener is the installed service gateway whatever its launcher is
// called. It may only ever yield "service": never an eviction, never a kill.

const RENAMED_WRAPPER = "/x/python3.12 -s -P /home/u/.local/share/kirocrew/pyhook/bootstrap.py gateway --no-open";

test("classifyPortOwner: an attested service gateway with an unrecognised spelling is 'service'", async () => {
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => RENAMED_WRAPPER,
    attestServiceGateway: async () => true,
  });
  assert.strictEqual(owner, "service");
});

test("classifyPortOwner: without attestation the renamed wrapper stays foreign", async () => {
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => RENAMED_WRAPPER,
  });
  assert.strictEqual(owner, "foreign");
});

test("classifyPortOwner: a refusing attester changes nothing", async () => {
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => RENAMED_WRAPPER,
    attestServiceGateway: async () => false,
  });
  assert.strictEqual(owner, "foreign");
});

test("classifyPortOwner: a throwing attester fails closed to the spelling verdict", async () => {
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => RENAMED_WRAPPER,
    attestServiceGateway: async () => { throw new Error("launchctl failed"); },
  });
  assert.strictEqual(owner, "foreign");
});

test("classifyPortOwner: attestation never upgrades a recognised gateway to evictable", async () => {
  // Even for a canonical spelling the attested verdict is "service" (reuse,
  // never evict), never "kirocrew" (the only takeover-authorising outcome).
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => "python -m kiro_crew gateway --port 5476",
    attestServiceGateway: async () => true,
  });
  assert.strictEqual(owner, "service");
});

test("forceStopPort: never signals an attested service gateway, whatever its spelling", async () => {
  const killed = [];
  const res = await forceStopPort(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => RENAMED_WRAPPER,
    attestServiceGateway: async () => true,
    kill: (pid, sig) => killed.push([pid, sig]),
    sleep: async () => {},
  });
  assert.deepStrictEqual(killed, [], "an attested service gateway must not be signalled");
  assert.strictEqual(res.killed, 0);
  assert.strictEqual(res.serviceHolder, true);
  assert.strictEqual(res.freed, false);
});

test("forceStopPort: a refusing attester keeps the renamed wrapper untouchable foreign", async () => {
  const killed = [];
  const res = await forceStopPort(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => RENAMED_WRAPPER,
    attestServiceGateway: async () => false,
    kill: (pid, sig) => killed.push([pid, sig]),
    sleep: async () => {},
  });
  assert.deepStrictEqual(killed, [], "an unattested foreign holder must not be signalled");
  assert.strictEqual(res.serviceHolder, false);
  assert.strictEqual(res.foreignHolder, true);
});
