// A quit the OS sends while it ends the session (powerMonitor `shutdown`: a macOS
// restart, shutdown or logout, or a Linux reboot or shutdown) never runs the
// marker's updateCommand: the OS would wait on it for as long as it runs. The arm
// stays for the start-time apply. Any other quit applies as before.
const { test } = require("node:test");
const assert = require("node:assert");
const { EventEmitter } = require("node:events");
const cp = require("node:child_process");
const path = require("node:path");
const { readFileSync } = require("node:fs");

const { initAutoUpdate } = require("../auto-update");
const { createUpdateArm } = require("../runtime/update/update-arm");
const { makeDeps } = require("./auto-update-test-helpers");

const MANAGED = { managedBy: "m", updateCommand: "apply", checkCommand: "check" };

async function drainTurns() {
  for (let i = 0; i < 100; i += 1) await new Promise((r) => setImmediate(r));
}

function memoryStore() {
  const m = new Map();
  return { get: (k, d) => (m.has(k) ? m.get(k) : d), set: (k, v) => m.set(k, v), delete: (k) => m.delete(k) };
}

// A managed update (armed by Install, or only found while the update switch is
// on), a quit bus with Electron's once semantics, and a spawn spy whose check
// offers 2.0.0 until the update command has run.
async function armedLane(t, { sessionEnding, stopGateway = async () => {}, foundOnly = false }) {
  const { deps } = makeDeps({ externallyManaged: MANAGED });
  let listeners = [];
  const exits = [];
  deps.app.once = (ev, fn) => { if (ev === "before-quit") listeners.push(fn); };
  deps.app.removeListener = (ev, fn) => { listeners = listeners.filter((l) => l !== fn); };
  deps.app.exit = (code) => exits.push(code);
  deps.stopGateway = stopGateway;
  deps.getAutoDownloadPreference = () => foundOnly;
  deps.updateArm = createUpdateArm({ store: memoryStore() });
  deps.isOsSessionEnding = sessionEnding;
  const commands = [];
  const orig = cp.spawn;
  cp.spawn = (command) => {
    commands.push(command);
    const child = new EventEmitter();
    child.stdout = new EventEmitter();
    child.stderr = new EventEmitter();
    setImmediate(() => {
      if (command === "check" && !commands.includes("apply")) child.stdout.emit("data", Buffer.from("2.0.0"));
      child.emit("close", 0, null);
    });
    return child;
  };
  t.after(() => { cp.spawn = orig; });
  const u = initAutoUpdate(deps);
  await u.check();
  if (!foundOnly) await u.install();
  commands.length = 0;
  const requestQuit = () => {
    const firing = listeners;
    listeners = [];
    let prevented = false;
    for (const fn of firing) fn({ preventDefault: () => { prevented = true; } });
    return prevented;
  };
  return { requestQuit, commands, exits, updateArm: deps.updateArm };
}

test("a quit after the OS began ending the session is not held and runs no update command; the arm stays", async (t) => {
  const lane = await armedLane(t, { sessionEnding: () => true });
  assert.strictEqual(lane.requestQuit(), false, "the OS's quit goes through at once");
  await drainTurns();
  assert.ok(!lane.commands.includes("apply"), "no update command runs at session end");
  assert.deepStrictEqual(lane.exits, [], "nothing is left to exit the app: the quit was never held");
  assert.strictEqual(lane.updateArm.read().version, "2.0.0", "the next start applies the arm");
});

test("a session end seen while the gateway stops exits without running the update command; the arm stays", async (t) => {
  let ending = false;
  const lane = await armedLane(t, { sessionEnding: () => ending, stopGateway: async () => { ending = true; } });
  assert.strictEqual(lane.requestQuit(), true, "the quit is held for the gateway stop");
  await drainTurns();
  assert.ok(!lane.commands.includes("apply"), "no update command runs once the session is ending");
  assert.deepStrictEqual(lane.exits, [0], "the app exits");
  assert.strictEqual(lane.updateArm.read().version, "2.0.0", "the next start applies the arm");
});

test("an update found but not armed is not armed at session end either: the next check offers it again", async (t) => {
  const lane = await armedLane(t, { sessionEnding: () => true, foundOnly: true });
  assert.strictEqual(lane.updateArm.read(), null, "the switch alone arms nothing");
  assert.strictEqual(lane.requestQuit(), false, "the OS's quit goes through at once");
  await drainTurns();
  assert.ok(!lane.commands.includes("apply"), "no update command runs at session end");
  assert.strictEqual(lane.updateArm.read(), null, "as on Windows, a found update is not turned into an arm");
});

test("a quit with no session end still applies the found update while the switch is on", async (t) => {
  const lane = await armedLane(t, { sessionEnding: () => false, foundOnly: true });
  assert.strictEqual(lane.requestQuit(), true);
  await drainTurns();
  assert.strictEqual(lane.commands.filter((c) => c === "apply").length, 1, "the update command ran once");
  assert.deepStrictEqual(lane.exits, [0]);
});

test("a quit with no session end still applies the armed update", async (t) => {
  const lane = await armedLane(t, { sessionEnding: () => false });
  assert.strictEqual(lane.requestQuit(), true);
  await drainTurns();
  assert.strictEqual(lane.commands.filter((c) => c === "apply").length, 1, "the update command ran once");
  assert.deepStrictEqual(lane.exits, [0]);
  assert.strictEqual(lane.updateArm.read(), null, "an apply that finished clears the arm");
});

test("main.js hands its OS session-end flag through the registrar to the update lane", () => {
  const root = path.join(__dirname, "..");
  assert.match(readFileSync(path.join(root, "main.js"), "utf8"), /isOsSessionEnding: \(\) => osSessionEnding,/);
  const registrar = readFileSync(path.join(root, "ipc-registrar.js"), "utf8");
  const start = registrar.indexOf("updater = initAutoUpdate({");
  assert.notStrictEqual(start, -1);
  assert.match(registrar.slice(start, registrar.indexOf("});", start)), /\n\s+isOsSessionEnding,\n/);
});
