"use strict";

// An older gateway for this data folder that runs from neither this app's
// bundle nor its sibling version folder (another install tree, a runtime
// copy). Off Windows it is proven this home's by its gateway.lock, then warned
// about and offered a stop when no service restarts it. One case runs from the
// bundle instead: a service-managed gateway is never offered the stop.

const path = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert");

const { createHolderDecision } = require("../runtime/gateway/holder-decision");
const { createHomeLock } = require("../runtime/gateway/home-lock");

const OTHER_TREE_COMMAND = "/opt/kirocrew-runtime/0.13.1/bin/python3.12 -m kiro_crew gateway --no-open --port 5476";
// The same gateway, started from this app's own bundle.
const BUNDLE_COMMAND =
  "/Applications/KiroCrew.app/Contents/Resources/backend-dist/bin/python3.12 -m kiro_crew gateway --no-open --port 5476";
const STOP_BUTTONS = ["Stop and restart", "Continue with existing gateway", "Quit"];
const TERMINAL_CGROUP = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/vte-spawn-1.scope\n";
const USER_UNIT_CGROUP = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/kirocrew.service\n";

function homeHolder({
  choose = "Continue with existing gateway",
  lockPid = 4242,
  lockPidAfterDialog = null,
  localOwner = "kirocrew",
  isPackaged = true,
  health = { app: "kirocrew", version: "0.13.1" },
  platform = "darwin",
  cgroup = TERMINAL_CGROUP,
  command = OTHER_TREE_COMMAND,
} = {}) {
  const dialogs = [];
  const stops = [];
  const ownership = [];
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
        const response = options.buttons.indexOf(choose);
        assert.notStrictEqual(response, -1, `the dialog has no "${choose}" button`);
        return { response };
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
    psCommand: async () => command,
    psPpid: async () => "99",
    sameHomeGatewayPid: async () => (dialogShown && lockPidAfterDialog !== null ? lockPidAfterDialog : lockPid),
    async runPortStop() { stops.push("port"); port.held = false; return true; },
    async runGatewayStop() { throw new Error("the stale stop is the port stop, never the pid-pinned one"); },
    fetchHealthInfo: async () => health,
    fetchGatewayReadiness: async () => "ready",
    waitForPortFree: async () => !port.held,
    waitForIncumbentExit: async () => "exited",
    resolveFamilyConflict: async () => "family",
    isLaunchdJob: async () => true,
  });
  return { decision, dialogs, stops, ownership };
}

test("an older gateway holding this home's lock from another tree is warned about and offered a stop", async () => {
  const { decision, dialogs, stops, ownership } = homeHolder();
  assert.strictEqual(await decision.resolveGatewayConflict(), "reuse");
  assert.strictEqual(dialogs.length, 1);
  assert.strictEqual(dialogs[0].message, "The gateway is still running an older version.");
  assert.deepStrictEqual(dialogs[0].buttons, STOP_BUTTONS);
  assert.strictEqual(dialogs[0].cancelId, 1, "Escape continues; it never stops the gateway");
  assert.match(dialogs[0].detail, /app is version 0\.14\.0\. The gateway is still running version 0\.13\.1/);
  assert.deepStrictEqual(stops, [], "Continue stops nothing");
  assert.deepStrictEqual(ownership, ["reused-local"]);
});

test("Stop and restart stops this home's older gateway and starts the bundled backend", async () => {
  for (const platform of ["darwin", "linux"]) {
    const { decision, stops } = homeHolder({ choose: "Stop and restart", platform });
    assert.strictEqual(await decision.resolveGatewayConflict(), "spawn", platform);
    assert.deepStrictEqual(stops, ["port"], platform);
  }
});

test("a holder replaced while the dialog was open is not stopped on the first answer; the app asks again", async () => {
  const { decision, dialogs, stops } = homeHolder({ choose: "Stop and restart", lockPidAfterDialog: 5151 });
  assert.strictEqual(await decision.resolveGatewayConflict(), "spawn");
  assert.strictEqual(dialogs.length, 2, "the new holder gets its own dialog");
  assert.deepStrictEqual(stops, ["port"], "one stop, after the second answer");
});

test("Quit aborts and stops nothing", async () => {
  const { decision, stops } = homeHolder({ choose: "Quit" });
  assert.strictEqual(await decision.resolveGatewayConflict(), "abort");
  assert.deepStrictEqual(stops, []);
});

test("a holder that left the port while the dialog was open is replaced without a stop", async () => {
  const { decision, stops } = homeHolder({ choose: "Stop and restart", lockPidAfterDialog: 0 });
  assert.strictEqual(await decision.resolveGatewayConflict(), "spawn");
  assert.deepStrictEqual(stops, []);
});

test("an unproven, service-owned, same-version or unpackaged holder keeps today's silent reuse", async () => {
  for (const options of [
    { lockPid: 0 },
    { localOwner: "service" },
    { health: { app: "kirocrew", version: "0.14.0" } },
    { health: { app: "kirocrew", version: "0.15.0" } },
    { isPackaged: false },
    // A systemd user unit's gateway: its parent is the per-user manager, so
    // it reads as a plain local owner, and its unit would restart it.
    { platform: "linux", cgroup: USER_UNIT_CGROUP },
    { platform: "linux", cgroup: null },
  ]) {
    const { decision, dialogs, stops } = homeHolder({ choose: "Stop and restart", ...options });
    assert.strictEqual(await decision.resolveGatewayConflict(), "reuse", JSON.stringify(options));
    assert.strictEqual(dialogs.length, 0, JSON.stringify(options));
    assert.deepStrictEqual(stops, []);
  }
});

// A service manager would start the old gateway again, so a stop is not offered.
test("a service-managed older gateway from this app's bundle is warned about with no stop offered", async () => {
  const { decision, dialogs, stops } = homeHolder({ localOwner: "service", command: BUNDLE_COMMAND });
  assert.strictEqual(await decision.resolveGatewayConflict(), "reuse");
  assert.strictEqual(dialogs.length, 1);
  assert.deepStrictEqual(dialogs[0].buttons, ["Continue with existing gateway", "Quit"]);
  assert.deepStrictEqual(stops, []);
});

// --expect-pid is the owning app's stop: with it the CLI would not refuse a
// gateway that another running desktop app supervises.
test("the port stop is `kirocrew stop --port` with the grants kept and no pid pin", async () => {
  const calls = [];
  const lock = createHomeLock({
    fs: {},
    path: path.posix,
    execFile(file, args, options, callback) {
      calls.push(args);
      callback(null, "", "");
    },
    app: { isPackaged: true },
    processObj: { platform: "linux", env: {} },
    home: "/virtual/home",
    port: 5476,
    isWindows: false,
    log: () => {},
    lsofHoldsFile: async () => false,
    snapshotGatewayPortPids: async () => [],
    resolveGatewayBin: () => "/opt/kc/bin/kirocrew",
  });
  assert.strictEqual(await lock.runPortStop(), true);
  assert.deepStrictEqual(calls, [["stop", "--port", "5476", "--keeps-grants"]]);
});
