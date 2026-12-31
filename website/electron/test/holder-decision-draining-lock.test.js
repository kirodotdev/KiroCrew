"use strict";

// A gateway that is shutting down releases its port before its gateway.lock,
// and one starting takes the lock before it binds. A launch that finds the port
// free while this data folder's lock is held by a live gateway waits for that
// process to exit or to start serving, because a spawn into the held lock exits
// at once and nothing starts it again.

const path = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert");

const { createHolderDecision } = require("../runtime/gateway/holder-decision");
const { createHomeLock } = require("../runtime/gateway/home-lock");

function unresponsive({ binding = "free", owner = null, holderPid = 0, holderThrows = false, exitVerdict = "exited", readiness = "ready" } = {}) {
  const waits = [];
  const statuses = [];
  const lookups = [];
  const decision = createHolderDecision({
    fs: {},
    app: { isPackaged: true, getVersion: () => "0.14.0" },
    store: { get: () => undefined },
    dialog: { async showMessageBox() { throw new Error("no dialog for a free port"); } },
    path: path.posix,
    processObj: { platform: "darwin", resourcesPath: "/Applications/KiroCrew.app/Contents/Resources", env: {} },
    port: 5476,
    isWindows: false,
    log: () => {},
    quitting: () => false,
    mainWindow: () => null,
    sendStatus: (message) => statuses.push(message),
    setTimeoutFn: (fn) => setImmediate(fn),
    getRunLocalGateway: () => true,
    setGatewayOwnership: () => {},
    probeGatewayPortOwner: async () => {
      if (owner === null) throw new Error("a free port has no owner to probe");
      return owner;
    },
    probeGatewayPortBinding: async () => { lookups.push("listener"); return binding; },
    snapshotGatewayPortPids: async () => [],
    sameHomeGatewayPid: async () => 0,
    async drainingLockHolderPid() {
      if (holderThrows) throw new Error("lsof failed");
      return holderPid;
    },
    async waitForIncumbentExit(pids, label, options = {}) {
      waits.push({ pids, label, serving: options.isServing ? await options.isServing() : null });
      return exitVerdict;
    },
    checkBackend: async () => true,
    fetchGatewayReadiness: async () => readiness,
    waitForPortFree: async () => true,
  });
  return { decision, waits, statuses, lookups };
}

test("a free port with this home's lock still held waits for that gateway to exit, then spawns", async () => {
  const { decision, waits, statuses } = unresponsive({ holderPid: 24348 });
  assert.strictEqual(await decision.resolveUnresponsiveHolder(), "spawn");
  assert.deepStrictEqual(waits, [{ pids: [24348], label: "lock holder", serving: true }]);
  assert.strictEqual(statuses.length, 1);
});

test("a lock holder that starts serving during the wait is adopted, not spawned over", async () => {
  const { decision } = unresponsive({ holderPid: 24348, exitVerdict: "serving" });
  assert.strictEqual(await decision.resolveUnresponsiveHolder(), "healthy");
});

test("a lock holder that answers while shutting down does not count as serving", async () => {
  const { decision, waits } = unresponsive({ holderPid: 24348, readiness: "shutting-down" });
  assert.strictEqual(await decision.resolveUnresponsiveHolder(), "spawn");
  assert.strictEqual(waits[0].serving, false);
});

test("a free port with no lock holder spawns at once", async () => {
  const { decision, waits, statuses } = unresponsive({ holderPid: 0 });
  assert.strictEqual(await decision.resolveUnresponsiveHolder(), "spawn");
  assert.deepStrictEqual(waits, []);
  assert.deepStrictEqual(statuses, []);
});

test("a holder that outlives the exit grace still gets the spawn it got before", async () => {
  const { decision, waits } = unresponsive({ holderPid: 24348, exitVerdict: "timeout" });
  assert.strictEqual(await decision.resolveUnresponsiveHolder(), "spawn");
  assert.strictEqual(waits.length, 1);
});

test("a failed lock holder check spawns as before", async () => {
  const { decision, waits } = unresponsive({ holderThrows: true });
  assert.strictEqual(await decision.resolveUnresponsiveHolder(), "spawn");
  assert.deepStrictEqual(waits, []);
});

test("a listener that closes between the binding and owner probes still waits for this home's lock holder", async () => {
  const { decision, waits } = unresponsive({ binding: "bound", owner: "none", holderPid: 24348, exitVerdict: "serving" });
  assert.strictEqual(await decision.resolveUnresponsiveHolder(), "healthy");
  assert.deepStrictEqual(waits.map((w) => w.pids), [[24348]]);
});

test("a port held by another program does not consult the lock", async () => {
  const { decision, waits } = unresponsive({ binding: "bound", owner: "foreign", holderPid: 24348 });
  assert.strictEqual(await decision.resolveUnresponsiveHolder(), "spawn");
  assert.deepStrictEqual(waits, []);
});

test("an unknown port binding does not consult the lock", async () => {
  const { decision, waits } = unresponsive({ binding: "unknown", holderPid: 24348 });
  assert.strictEqual(await decision.resolveUnresponsiveHolder(), "spawn");
  assert.deepStrictEqual(waits, []);
});

test("a refused connection with no lock holder spawns without a listener lookup", async () => {
  const { decision, waits, lookups } = unresponsive({ holderPid: 0 });
  assert.strictEqual(await decision.resolveUnresponsiveHolder({ refused: true }), "spawn");
  assert.deepStrictEqual(lookups, []);
  assert.deepStrictEqual(waits, []);
});

test("a refused connection still waits for this home's live lock holder", async () => {
  const { decision, waits, lookups } = unresponsive({ holderPid: 24348, exitVerdict: "serving" });
  assert.strictEqual(await decision.resolveUnresponsiveHolder({ refused: true }), "healthy");
  assert.deepStrictEqual(lookups, ["listener"]);
  assert.deepStrictEqual(waits.map((w) => w.pids), [[24348]]);
});

function homeLock({ recorded = "24348\n", alive = true, holds = true, isWindows = false, selfPid = 1000, regular = true } = {}) {
  const lsofAsks = [];
  const reads = [];
  const lock = createHomeLock({
    fs: {
      readFileSync(file) {
        reads.push(file);
        assert.strictEqual(file, "/virtual/data/gateway.lock");
        if (recorded === null) throw Object.assign(new Error("ENOENT"), { code: "ENOENT" });
        return recorded;
      },
      realpathSync: (file) => file,
      lstatSync(file) {
        assert.strictEqual(file, "/virtual/data/gateway.lock");
        if (recorded === null) throw Object.assign(new Error("ENOENT"), { code: "ENOENT" });
        return { isFile: () => regular };
      },
    },
    path: path.posix,
    execFile() { throw new Error("no CLI call"); },
    app: { isPackaged: true },
    processObj: {
      platform: "darwin",
      env: {},
      pid: selfPid,
      kill() {
        if (alive === true) return true;
        throw Object.assign(new Error(alive), { code: alive });
      },
    },
    home: "/virtual/data",
    port: 5476,
    isWindows,
    log: () => {},
    async lsofHoldsFile(pid, file) { lsofAsks.push({ pid, file }); return holds; },
    snapshotGatewayPortPids: async () => [],
    resolveGatewayBin: () => "/opt/kc/bin/kirocrew",
  });
  return { lock, lsofAsks, reads };
}

test("drainingLockHolderPid names a live pid that has this home's lock open", async () => {
  const { lock, lsofAsks } = homeLock();
  assert.strictEqual(await lock.drainingLockHolderPid(), 24348);
  assert.deepStrictEqual(lsofAsks, [{ pid: 24348, file: "/virtual/data/gateway.lock" }]);
});

test("drainingLockHolderPid counts a pid it may not signal (EPERM) as alive", async () => {
  const { lock } = homeLock({ alive: "EPERM" });
  assert.strictEqual(await lock.drainingLockHolderPid(), 24348);
});

test("drainingLockHolderPid is 0 for a recorded pid that has exited, without asking lsof", async () => {
  const { lock, lsofAsks } = homeLock({ alive: "ESRCH" });
  assert.strictEqual(await lock.drainingLockHolderPid(), 0);
  assert.deepStrictEqual(lsofAsks, []);
});

test("drainingLockHolderPid is 0 for a live pid that does not hold the lock (a reused number)", async () => {
  const { lock } = homeLock({ holds: false });
  assert.strictEqual(await lock.drainingLockHolderPid(), 0);
});

test("drainingLockHolderPid is 0 with no lock file, an unreadable pid, this process's own pid, or on Windows", async () => {
  assert.strictEqual(await homeLock({ recorded: null }).lock.drainingLockHolderPid(), 0);
  assert.strictEqual(await homeLock({ recorded: "not a pid" }).lock.drainingLockHolderPid(), 0);
  assert.strictEqual(await homeLock({ recorded: "1000" }).lock.drainingLockHolderPid(), 0);
  assert.strictEqual(await homeLock({ isWindows: true }).lock.drainingLockHolderPid(), 0);
});

test("drainingLockHolderPid never reads a lock path that is not a regular file (a FIFO would block, a symlink could name another home's lock)", async () => {
  const { lock, reads } = homeLock({ regular: false });
  assert.strictEqual(await lock.drainingLockHolderPid(), 0);
  assert.deepStrictEqual(reads, []);
});
