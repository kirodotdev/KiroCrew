"use strict";

// An older gateway for this data folder that runs from neither this app's
// bundle nor its sibling version folder (another install tree, a runtime
// copy). Off Windows it is proven this home's by its gateway.lock, then
// replaced when no service restarts it: by itself when idle, after one dialog
// when running work.

const path = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert");

const { createHolderDecision } = require("../runtime/gateway/holder-decision");
const { createHomeLock } = require("../runtime/gateway/home-lock");

const OTHER_TREE_COMMAND = "/opt/kirocrew-runtime/0.13.1/bin/python3.12 -m kiro_crew gateway --no-open --port 5476";
const TERMINAL_CGROUP = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/vte-spawn-1.scope\n";
const USER_UNIT_CGROUP = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/kirocrew.service\n";
// A shell that itself runs as a user service (tmux): its children share the cgroup.
const USER_SERVICE_SHELL_CGROUP = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/tmux.service\n";
// A gateway in a subgroup below its unit: no line ends in `.service`.
const UNIT_SUBGROUP_CGROUP = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/kirocrew.service/sub\n";
// cgroup v1/hybrid: a controller line that names only the per-user manager.
const V1_USER_MANAGER_CGROUP = "5:pids:/user.slice/user-1000.slice/user@1000.service\n0::/user.slice/user-1000.slice/user@1000.service/app.slice/vte-spawn-1.scope\n";
const BUSY = { state: "busy", turns: 1, background: 0 };

// `choose` is "stop" (the dialog's default button) or "keep" (its cancel
// button, also Escape). The gateway answers every idle ask with `idle`, and
// refuses /api/shutdown, so a stop is always the lock-checked port stop.
function homeHolder({
  choose = "keep",
  idle = BUSY,
  lockPid = 4242,
  lockPidAfterDialog = null,
  localOwner = "kirocrew",
  isPackaged = true,
  health = { app: "kirocrew", version: "0.13.1" },
  platform = "darwin",
  cgroup = TERMINAL_CGROUP,
  drainingPid = 0,
} = {}) {
  const dialogs = [];
  const exitWaits = [];
  const stops = [];
  const ownership = [];
  const idleAsks = [];
  const port = { held: true };
  let dialogShown = false;
  const decision = createHolderDecision({
    fs: {
      promises: {
        async readFile(file) {
          assert.strictEqual(file, "/proc/4242/cgroup");
          if (cgroup === null) throw new Error("ENOENT");
          return cgroup;
        },
      },
    },
    app: { isPackaged, getVersion: () => "0.14.0" },
    store: { get: () => undefined },
    dialog: {
      async showMessageBox(options) {
        dialogs.push(options);
        dialogShown = true;
        if (lockPidAfterDialog === 0) port.held = false;
        assert.strictEqual(options.buttons.length, 2);
        return { response: choose === "stop" ? options.defaultId : options.cancelId };
      },
    },
    path: path.posix,
    processObj: { platform, resourcesPath: "/Applications/KiroCrew.app/Contents/Resources", env: {} },
    port: 5476,
    isWindows: false,
    log: () => {},
    quitting: () => false,
    mainWindow: () => null,
    sendStatus: () => {},
    setTimeoutFn: (fn) => setImmediate(fn),
    getRunLocalGateway: () => true,
    setGatewayOwnership: (value) => ownership.push(value),
    probeGatewayPortOwner: async () => localOwner,
    probeGatewayPortBinding: async () => (port.held ? "bound" : "free"),
    snapshotGatewayPortPids: async () => (port.held ? [4242] : []),
    psCommand: async () => OTHER_TREE_COMMAND,
    psPpid: async () => "99",
    // Leads its own group: no supervisor would start it again.
    psGroup: async (pid) => `${pid}`,
    sameHomeGatewayPid: async () => (dialogShown && lockPidAfterDialog !== null ? lockPidAfterDialog : lockPid),
    async askGatewayIdle(options = {}) { idleAsks.push(options); return idle; },
    async postShutdown() { stops.push("shutdown"); return false; },
    async runPortStop() { stops.push("port"); port.held = false; return true; },
    async runGatewayStop() { throw new Error("an older gateway is stopped through its port, not its pid"); },
    fetchHealthInfo: async () => health,
    fetchGatewayReadiness: async () => "ready",
    waitForPortFree: async () => !port.held,
    async waitForIncumbentExit(pids, label) { exitWaits.push({ pids, label }); return "exited"; },
    drainingLockHolderPid: async () => drainingPid,
    resolveFamilyConflict: async () => "family",
    isLaunchdJob: async () => true,
  });
  return { decision, dialogs, stops, ownership, idleAsks, exitWaits };
}

test("an older gateway holding this home's lock from another tree is asked about while it runs work", async () => {
  const { decision, dialogs, stops, ownership, idleAsks } = homeHolder();
  assert.strictEqual(await decision.resolveGatewayConflict(), "reuse");
  assert.strictEqual(dialogs.length, 1);
  assert.strictEqual(dialogs[0].buttons.length, 2);
  assert.strictEqual(dialogs[0].cancelId, 1, "Escape keeps the gateway; it never stops it");
  assert.match(dialogs[0].message, /0\.14\.0/);
  assert.match(dialogs[0].message, /0\.13\.1/);
  assert.deepStrictEqual(idleAsks, [{}]);
  assert.deepStrictEqual(stops, [], "Keep stops nothing");
  assert.deepStrictEqual(ownership, ["reused-local"]);
});

test("Keep lasts while the app runs: the same decision reuses the kept gateway without asking", async () => {
  const { decision, dialogs, idleAsks } = homeHolder();
  assert.strictEqual(await decision.resolveGatewayConflict(), "reuse");
  assert.strictEqual(await decision.resolveGatewayConflict(), "reuse");
  assert.strictEqual(dialogs.length, 1);
  assert.strictEqual(idleAsks.length, 1);
});

test("this home's idle older gateway is replaced on macOS and Linux with the port stop", async () => {
  for (const platform of ["darwin", "linux"]) {
    // A gateway that counts cron runs and has none.
    const { decision, dialogs, stops } = homeHolder({ idle: { state: "idle", cronClaims: 0 }, platform });
    assert.strictEqual(await decision.resolveGatewayConflict(), "spawn", platform);
    assert.strictEqual(dialogs.length, 0, platform);
    assert.deepStrictEqual(stops, ["port"], platform);
  }
});

test("a holder replaced while the dialog was open is not stopped on the first answer; the app asks again", async () => {
  const { decision, dialogs, stops } = homeHolder({ choose: "stop", lockPidAfterDialog: 5151 });
  assert.strictEqual(await decision.resolveGatewayConflict(), "spawn");
  assert.strictEqual(dialogs.length, 2, "the new holder gets its own dialog");
  assert.deepStrictEqual(stops, ["port"], "one stop, after the second answer");
});

test("a holder that left the port while the dialog was open is replaced without a stop", async () => {
  const { decision, stops, exitWaits } = homeHolder({ choose: "stop", lockPidAfterDialog: 0 });
  assert.strictEqual(await decision.resolveGatewayConflict(), "spawn");
  assert.deepStrictEqual(stops, []);
  assert.deepStrictEqual(exitWaits, [], "no lock holder, so nothing to wait for");
});

test("a holder that left the port but still holds this home's lock is waited for before the spawn", async () => {
  const { decision, stops, exitWaits } = homeHolder({ choose: "stop", lockPidAfterDialog: 0, drainingPid: 4242 });
  assert.strictEqual(await decision.resolveGatewayConflict(), "spawn");
  assert.deepStrictEqual(stops, []);
  assert.deepStrictEqual(exitWaits, [{ pids: [4242], label: "lock holder" }]);
});

test("an unproven, service-owned, same-version or unpackaged holder is reused with no dialog", async () => {
  for (const options of [
    { lockPid: 0 },
    { localOwner: "service" },
    { health: { app: "kirocrew", version: "0.14.0" } },
    { health: { app: "kirocrew", version: "0.15.0" } },
    { isPackaged: false },
    // A systemd user unit's gateway: its parent is the per-user manager, so
    // it reads as a plain local owner, and its unit would restart it.
    { platform: "linux", cgroup: USER_UNIT_CGROUP },
    // shortcut: a gateway started from a shell that runs as a user service
    // is refused with the units that would restart theirs.
    { platform: "linux", cgroup: USER_SERVICE_SHELL_CGROUP },
    // Below a unit, the unit would restart it.
    { platform: "linux", cgroup: UNIT_SUBGROUP_CGROUP },
    { platform: "linux", cgroup: V1_USER_MANAGER_CGROUP },
    { platform: "linux", cgroup: null },
  ]) {
    const { decision, dialogs, stops, idleAsks } = homeHolder({ choose: "stop", idle: { state: "idle", cronClaims: 0 }, ...options });
    assert.strictEqual(await decision.resolveGatewayConflict(), "reuse", JSON.stringify(options));
    assert.strictEqual(dialogs.length, 0, JSON.stringify(options));
    assert.deepStrictEqual(idleAsks, [], JSON.stringify(options));
    assert.deepStrictEqual(stops, []);
  }
});

test("a Linux gateway from a terminal tab is replaced", async () => {
  const { decision, stops } = homeHolder({ idle: { state: "idle", cronClaims: 0 }, platform: "linux", cgroup: TERMINAL_CGROUP });
  assert.strictEqual(await decision.resolveGatewayConflict(), "spawn");
  assert.deepStrictEqual(stops, ["port"]);
});

function portStopCalls(platform, judgedPid) {
  const calls = [];
  const lock = createHomeLock({
    fs: {},
    path: path.posix,
    execFile(file, args, options, callback) {
      calls.push(args);
      callback(null, "", "");
    },
    app: { isPackaged: true },
    processObj: { platform, env: {} },
    home: "/virtual/home",
    port: 5476,
    isWindows: false,
    log: () => {},
    lsofHoldsFile: async () => false,
    snapshotGatewayPortPids: async () => [],
    resolveGatewayBin: () => "/opt/kc/bin/kirocrew",
  });
  return lock.runPortStop(judgedPid).then((ok) => ({ ok, calls }));
}

// On Linux the stop is pinned to the pid the app checked; with --keeps-grants
// the CLI keeps the port stop's refusals for that pair.
test("on Linux the stop of an older gateway is pinned to the pid the app checked", async () => {
  const { ok, calls } = await portStopCalls("linux", 4242);
  assert.strictEqual(ok, true);
  assert.deepStrictEqual(calls, [["stop", "--port", "5476", "--expect-pid", "4242", "--keeps-grants"]]);
});

test("off Linux the stop of an older gateway is the lock-checked port stop, with no pid pin", async () => {
  const { ok, calls } = await portStopCalls("darwin", 4242);
  assert.strictEqual(ok, true);
  assert.deepStrictEqual(calls, [["stop", "--port", "5476", "--keeps-grants"]]);
});
