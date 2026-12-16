"use strict";

// A Windows gateway left running from another install folder reads as a
// foreign port owner. resolveGatewayConflict offers a stop only once it is
// proven to be this data folder's Kiro Crew gateway.

const nodeFs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert");

const { createHolderDecision } = require("../runtime/gateway/holder-decision");
const { createPortHolders } = require("../runtime/gateway/port-holders");

const OLD_EXE = "C:\\Users\\u\\AppData\\Local\\Old Kiro Crew\\resources\\backend-dist\\python.exe";
const OLD_COMMAND = `"${OLD_EXE}" "${OLD_EXE}" -m kiro_crew gateway --no-open --port 5476`;
// The refusal names what the owner probe found on the port.
const FOREIGN_HOLDER = { foreignHolder: [{ pid: 4242, command: OLD_COMMAND }] };

function windowsHolder({
  response = 0,
  lock = { verdict: "captured", pid: 4242 },
  command = OLD_COMMAND,
  pids = [4242],
  health = { app: "kirocrew", version: "0.11.0" },
  commandAfterDialog = null,
  snapshotGatewayPortPids = async () => pids,
  fs = null,
  acceptsShutdown = false,
  portWaits = [],
  exitWaits = [],
  stopFails = false,
} = {}) {
  const dialogs = [];
  const stops = [];
  // How many tree kills had run when each shutdown request went out.
  const requests = [];
  const ownership = [];
  const probes = [];
  let dialogShown = false;
  const decision = createHolderDecision({
    app: { isPackaged: true, getVersion: () => "0.12.0" },
    store: { get: () => undefined },
    dialog: {
      async showMessageBox(options) { dialogs.push(options); dialogShown = true; return { response }; },
    },
    fs,
    path: path.win32,
    processObj: { platform: "win32", resourcesPath: "C:\\New\\resources", env: {} },
    port: 5476,
    isWindows: true,
    log: () => {},
    quitting: () => false,
    mainWindow: () => null,
    sendStatus: () => {},
    setTimeoutFn: (fn) => setImmediate(fn),
    getRunLocalGateway: () => true,
    setGatewayOwnership: (value) => ownership.push(value),
    probeGatewayPortOwner: async (_port, { holders } = {}) => {
      holders?.push({ pid: 4242, command: OLD_COMMAND });
      return "foreign";
    },
    snapshotGatewayPortPids,
    probeLockHolderPid: async (options) => { probes.push(options); return lock; },
    fetchHealthInfo: async () => health,
    fetchGatewayReadiness: async () => "ready",
    waitForPortFree: async () => (portWaits.length ? portWaits.shift() : true),
    waitForIncumbentExit: async () => (exitWaits.length ? exitWaits.shift() : "exited"),
    resolveFamilyConflict: async () => "family",
    windowsCommand: async () => (dialogShown && commandAfterDialog !== null ? commandAfterDialog : command),
    async windowsStopPid(pid, isTrustedCommand) {
      stops.push({ pid, trustsProven: isTrustedCommand(command), trustsOther: isTrustedCommand("\"C:\\x.exe\"") });
      if (stopFails) throw new Error(`Refusing taskkill for pid ${pid}: process identity changed`);
    },
    async requestGatewayShutdown() { requests.push(stops.length); return acceptsShutdown; },
  });
  return { decision, dialogs, stops, ownership, probes, requests };
}

test("a proven older Windows gateway is named in a dialog and stopped on request", async () => {
  const { decision, dialogs, stops } = windowsHolder({ response: 0 });
  assert.strictEqual(await decision.resolveGatewayConflict(), "spawn");
  assert.strictEqual(dialogs.length, 1);
  assert.deepStrictEqual(dialogs[0].buttons, ["Stop it and restart", "Use it", "Quit"]);
  assert.match(dialogs[0].detail, /Process 4242: .*Old Kiro Crew/);
  assert.match(dialogs[0].detail, /version: 0\.11\.0 \(this app is version 0\.12\.0\)/);
  assert.deepStrictEqual(stops, [{ pid: 4242, trustsProven: true, trustsOther: false }]);
});

test("Stop it and restart asks the gateway to shut down first and tree-kills only one that does not stop", async () => {
  const graceful = windowsHolder({ response: 0, acceptsShutdown: true });
  assert.strictEqual(await graceful.decision.resolveGatewayConflict(), "spawn");
  assert.deepStrictEqual(graceful.requests, [0]);
  assert.deepStrictEqual(graceful.stops, [], "a gateway that stopped itself is not tree-killed");
  // Refused the request, accepted it and still held the port, or released the
  // port and was still running after the exit wait.
  for (const [acceptsShutdown, portWaits, exitWaits] of [[false, [], []], [true, [false], []], [true, [], ["timeout"]]]) {
    const { decision, requests, stops } = windowsHolder({ response: 0, acceptsShutdown, portWaits, exitWaits });
    assert.strictEqual(await decision.resolveGatewayConflict(), "spawn");
    assert.deepStrictEqual(requests, [0], "the request goes out before the tree kill");
    assert.deepStrictEqual(stops, [{ pid: 4242, trustsProven: true, trustsOther: false }]);
  }
});

test("a failed tree kill starts this app's gateway only once the old one has exited", async () => {
  // It accepted the request, freed the port and exited as the kill began.
  const exited = windowsHolder({ response: 0, acceptsShutdown: true, exitWaits: ["timeout", "exited"], stopFails: true });
  assert.strictEqual(await exited.decision.resolveGatewayConflict(), "spawn");
  const alive = windowsHolder({ response: 0, exitWaits: ["timeout"], stopFails: true });
  assert.deepStrictEqual(await alive.decision.resolveGatewayConflict(), FOREIGN_HOLDER);
});

test("Use it adopts the proven gateway as a local one", async () => {
  const { decision, stops, ownership } = windowsHolder({ response: 1 });
  assert.strictEqual(await decision.resolveGatewayConflict(), "reuse");
  assert.deepStrictEqual(stops, []);
  assert.deepStrictEqual(ownership, ["reused-local"]);
});

test("Quit aborts and stops nothing", async () => {
  const { decision, stops } = windowsHolder({ response: 2 });
  assert.strictEqual(await decision.resolveGatewayConflict(), "abort");
  assert.deepStrictEqual(stops, []);
});

test("a gateway of the other release family is offered no Use it", async () => {
  const { decision, dialogs } = windowsHolder({ response: 1, health: { app: "kirocrew", version: "0.12.0-nightly.1" } });
  assert.strictEqual(await decision.resolveGatewayConflict(), "abort");
  assert.deepStrictEqual(dialogs[0].buttons, ["Stop it and restart", "Quit"]);
});

// The real Windows snapshot over a scripted netstat: `failures` runs fail before
// one names pid 4242 on the port.
function netstatSnapshot(failures) {
  let runs = 0;
  const holders = createPortHolders({
    fs: nodeFs, os, path,
    execFile(file, _args, _options, callback) {
      if (!String(file).toLowerCase().includes("netstat")) {
        callback(new Error(`unexpected command: ${file}`));
        return;
      }
      runs += 1;
      if (runs <= failures) callback(new Error("netstat unavailable"), "");
      else callback(null, "  TCP    127.0.0.1:5476         0.0.0.0:0              LISTENING       4242\r\n", "");
    },
    processObj: { resourcesPath: "", env: {} },
    dirname: "/virtual/electron",
    isWindows: true,
    log: () => {},
    getSpawnedExecutablePaths: () => [],
    sleep: async () => {},
    isPortBindable: async () => true,
  });
  return { snapshotGatewayPortPids: holders.snapshotGatewayPortPids, runs: () => runs };
}

test("one failed netstat run still proves this home's gateway and offers the dialog", async () => {
  const netstat = netstatSnapshot(1);
  const { decision, dialogs, stops } = windowsHolder({
    response: 0,
    snapshotGatewayPortPids: netstat.snapshotGatewayPortPids,
  });
  assert.strictEqual(await decision.resolveGatewayConflict(), "spawn");
  assert.strictEqual(dialogs.length, 1, "the second netstat attempt named the listener");
  assert.deepStrictEqual(dialogs[0].buttons, ["Stop it and restart", "Use it", "Quit"]);
  assert.deepStrictEqual(stops, [{ pid: 4242, trustsProven: true, trustsOther: false }]);
});

test("a netstat that never answers leaves the holder foreign with no dialog", async () => {
  const netstat = netstatSnapshot(Infinity);
  const { decision, dialogs, stops } = windowsHolder({
    snapshotGatewayPortPids: netstat.snapshotGatewayPortPids,
  });
  assert.deepStrictEqual(await decision.resolveGatewayConflict(), FOREIGN_HOLDER);
  assert.strictEqual(dialogs.length, 0);
  assert.deepStrictEqual(stops, []);
  assert.strictEqual(netstat.runs(), 2, "bounded: two attempts, then unknown");
});

test("a holder that is not this home's lock holder stays foreign with no dialog", async () => {
  for (const lock of [{ verdict: "captured", pid: 7 }, { verdict: "held", pid: null }, { verdict: "refused", pid: null }]) {
    const { decision, dialogs, stops } = windowsHolder({ lock });
    assert.deepStrictEqual(await decision.resolveGatewayConflict(), FOREIGN_HOLDER);
    assert.strictEqual(dialogs.length, 0);
    assert.deepStrictEqual(stops, []);
  }
});

test("a lock holder whose command line is not a Kiro Crew server stays foreign", async () => {
  for (const command of ['"C:\\Tools\\other.exe" serve', `"${OLD_EXE}" -m kiro_crew mcp-core`, ""]) {
    const { decision, dialogs } = windowsHolder({ command });
    assert.deepStrictEqual(await decision.resolveGatewayConflict(), FOREIGN_HOLDER);
    assert.strictEqual(dialogs.length, 0);
  }
});

test("a holder that changed while the dialog was open is not stopped", async () => {
  const { decision, stops, requests } = windowsHolder({ response: 0, commandAfterDialog: '"C:\\Tools\\other.exe" serve' });
  assert.deepStrictEqual(await decision.resolveGatewayConflict(), FOREIGN_HOLDER);
  assert.deepStrictEqual(stops, []);
  assert.deepStrictEqual(requests, [], "nor asked to shut down");
});

test("the lock probe is asked about this port, so a Windows run record can name the holder", async () => {
  const { decision, probes } = windowsHolder({ response: 2 });
  await decision.resolveGatewayConflict();
  assert.ok(probes.length > 0);
  for (const options of probes) assert.deepStrictEqual(options, { port: 5476 });
});

test("a holder that changed while the dialog was open is not adopted by Use it", async () => {
  const { decision, ownership } = windowsHolder({ response: 1, commandAfterDialog: '"C:\\Tools\\other.exe" serve' });
  assert.deepStrictEqual(await decision.resolveGatewayConflict(), FOREIGN_HOLDER);
  assert.deepStrictEqual(ownership, []);
});

test("only a command line that opens with a quoted, non-empty path names an executable", async () => {
  const quoted = windowsHolder({ response: 2 });
  await quoted.decision.resolveGatewayConflict();
  assert.match(quoted.dialogs[0].detail, /Process 4242: C:\\Users\\u\\AppData\\Local\\Old Kiro Crew\\resources\\backend-dist\\python\.exe\n/);
  const args = "-m kiro_crew gateway --no-open --port 5476";
  // No space in this path, so a parser that fell back to the first word would
  // find a Kiro Crew server here; only the quoted form may name one.
  const bare = "C:\\kc\\python.exe";
  for (const command of [`${bare} ${bare} ${args}`, `"${bare} ${bare} ${args}`, `"" ${bare} ${args}`]) {
    const { decision, dialogs } = windowsHolder({ command });
    assert.deepStrictEqual(await decision.resolveGatewayConflict(), FOREIGN_HOLDER);
    assert.strictEqual(dialogs.length, 0);
  }
});

test("the update stop's bundle check reads the listener's executable on Windows, without case", async () => {
  const executable = "c:\\new\\Resources\\backend-dist\\kirocrew-backend\\python.exe";
  const own = `"${executable}" ${executable} -m kiro_crew gateway --no-open --port 5476`;
  const { decision } = windowsHolder({ command: own });
  assert.strictEqual(await decision.isCurrentBundleGatewayForUpdate(), true);
  assert.strictEqual(await decision.isCurrentBundleGateway(), false, "every other caller keeps the Windows answer");
  const sibling = "C:\\New\\resources\\backend-dist-old\\python.exe";
  for (const command of [OLD_COMMAND, `"${sibling}" ${sibling} -m kiro_crew gateway --no-open --port 5476`]) {
    assert.strictEqual(await windowsHolder({ command }).decision.isCurrentBundleGatewayForUpdate(), false, command);
  }
  // A Toolbox-style install: the app runs through a `current` junction and
  // Windows reports the gateway by the version folder it resolved to.
  const resolvedExe = "C:\\Toolbox\\0.12.0\\resources\\backend-dist\\kirocrew-backend\\python.exe";
  const junction = windowsHolder({
    command: `"${resolvedExe}" ${resolvedExe} -m kiro_crew gateway --no-open --port 5476`,
    fs: { realpathSync: { native: () => "C:\\Toolbox\\0.12.0\\resources" } },
  });
  assert.strictEqual(await junction.decision.isCurrentBundleGatewayForUpdate(), true);
});

// The update stop's bundle check reads the same snapshot, so it answers "not
// this bundle's gateway" on a null one.
const OWN_EXE = "C:\\New\\resources\\backend-dist\\kirocrew-backend\\python.exe";
const OWN_COMMAND = `"${OWN_EXE}" ${OWN_EXE} -m kiro_crew gateway --no-open --port 5476`;

test("one failed netstat run still identifies this bundle's gateway for the update stop", async () => {
  const netstat = netstatSnapshot(1);
  const { decision } = windowsHolder({
    command: OWN_COMMAND,
    snapshotGatewayPortPids: netstat.snapshotGatewayPortPids,
  });
  assert.strictEqual(await decision.isCurrentBundleGatewayForUpdate(), true);
  assert.strictEqual(netstat.runs(), 2, "the second attempt named the listener");
});

test("a netstat that never answers still reads as not this bundle's gateway", async () => {
  const netstat = netstatSnapshot(Infinity);
  const { decision } = windowsHolder({
    command: OWN_COMMAND,
    snapshotGatewayPortPids: netstat.snapshotGatewayPortPids,
  });
  assert.strictEqual(await decision.isCurrentBundleGatewayForUpdate(), false);
  assert.strictEqual(netstat.runs(), 2, "bounded: two attempts, then unknown");
});
