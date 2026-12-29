// The start-time retry of a macOS install that did not land
// (runtime/update/install-retry.js): the record the feed lane writes before it
// hands the update to Squirrel, the decision at the next start, and the drive
// of the feed lane that installs the same build again.
const { test } = require("node:test");
const assert = require("node:assert");

const {
  RECORD_KEY,
  FAILED_KEY,
  MAX_START_RETRIES,
  noteInstall,
  missed,
  planAtStart,
  retryAtStart,
  failedTarget: failedTargetOn,
  forgetSettled,
  waitsForQuit,
  leaveForNextQuit,
} = require("../runtime/update/install-retry");

const failedTarget = (store, version) => failedTargetOn(store, version, "darwin");

function memoryStore(initial = {}) {
  const data = { ...initial };
  return {
    data,
    get: (key, fallback) => (key in data ? data[key] : fallback),
    set: (key, value) => { data[key] = value; },
  };
}

const quiet = { info: () => {}, error: () => {} };
const exists = () => true;

test("a start on the version the install left installs it again", () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  const plan = planAtStart({ store, currentVersion: "0.16.1", fileExists: exists, log: quiet });
  assert.deepStrictEqual(plan, { action: "retry", to: "0.16.2" });
  assert.strictEqual(store.data[RECORD_KEY].tries, 1, "the retry is counted before it runs");
});

test("a start on any other version clears the record and does nothing", () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  assert.deepStrictEqual(planAtStart({ store, currentVersion: "0.16.2", fileExists: exists, log: quiet }), { action: "none" });
  assert.strictEqual(store.data[RECORD_KEY], null);
  assert.strictEqual(failedTarget(store, "0.16.2"), "");
});

test("the first start of an update that came in is not held up by the questions of a retry", () => {
  const store = memoryStore();
  assert.strictEqual(missed(store, "0.16.2"), false);
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  assert.strictEqual(missed(store, "0.16.1"), true, "still the version it left");
  assert.ok(store.data[RECORD_KEY], "planAtStart() reads it after this");
  assert.strictEqual(missed(store, "0.16.2"), false);
  assert.strictEqual(store.data[RECORD_KEY], null);
});

test("no record, or a record with the wrong shape, does nothing", () => {
  assert.deepStrictEqual(planAtStart({ store: memoryStore(), currentVersion: "1.0.0", fileExists: exists, log: quiet }), { action: "none" });
  const store = memoryStore({ [RECORD_KEY]: { from: 1, to: null } });
  assert.deepStrictEqual(planAtStart({ store, currentVersion: "1.0.0", fileExists: exists, log: quiet }), { action: "none" });
});

test(`retries stop after ${MAX_START_RETRIES}, and About is told which version did not install`, () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  for (let i = 0; i < MAX_START_RETRIES; i += 1) {
    assert.strictEqual(planAtStart({ store, currentVersion: "0.16.1", fileExists: exists, log: quiet }).action, "retry");
    // The retry's own quit-time install writes the record again.
    noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  }
  assert.deepStrictEqual(planAtStart({ store, currentVersion: "0.16.1", fileExists: exists, log: quiet }), { action: "gave-up", to: "0.16.2" });
  assert.strictEqual(store.data[RECORD_KEY], null);
  assert.strictEqual(failedTarget(store, "0.16.1"), "0.16.2");
  // Once the app runs another version, the notice is gone.
  assert.strictEqual(failedTarget(store, "0.16.2"), "");
});

test("on Windows the start after an install that did not come in says so, and tries nothing", () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "C:\\cache\\Setup.exe" });
  assert.strictEqual(failedTargetOn(store, "0.16.1", "win32"), "0.16.2");
  assert.strictEqual(failedTargetOn(store, "0.16.2", "win32"), "", "it came in");
  assert.strictEqual(failedTargetOn(memoryStore(), "0.16.1", "win32"), "", "no install was tried");
  // Only macOS installs again at start (main.js retryInstallAtStart).
  const main = require("node:fs").readFileSync(require("node:path").join(__dirname, "..", "main.js"), "utf8");
  assert.match(main, /async function retryInstallAtStart\(probeGateway\) \{\n {2}if \(process\.platform !== "darwin"/);
});

test("a start on the new version forgets the install, so an older version put back by hand is not told that it failed", () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "C:\\cache\\Setup.exe" });
  forgetSettled(store, "0.16.1", { osPlatform: "win32", argv: ["KiroCrew.exe", "--updated"] });
  assert.strictEqual(failedTargetOn(store, "0.16.1", "win32"), "0.16.2", "the version it left still tells it");
  forgetSettled(store, "0.16.2", { osPlatform: "win32", argv: ["KiroCrew.exe", "--updated"] });
  assert.strictEqual(failedTargetOn(store, "0.16.1", "win32"), "");
});

test("on Windows a person who opens the app while the installer may still unpack is not told that it failed", () => {
  const MINUTE = 60 * 1000;
  const QUIT = 1_800_000_000_000;
  for (const [name, osPlatform, argv, minutes, told] of [
    ["opened by the person at once: the installer leaves the update for the next quit", "win32", ["KiroCrew.exe"], 0, ""],
    ["and 9 minutes later", "win32", ["KiroCrew.exe"], 9, ""],
    ["opened after every installer has ended", "win32", ["KiroCrew.exe"], 10, "0.16.2"],
    ["started by the installer, which could not install", "win32", ["KiroCrew.exe", "--updated"], 0, "0.16.2"],
    ["macOS tries again at start", "darwin", ["app"], 0, "0.16.2"],
  ]) {
    const store = memoryStore();
    noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "C:\\cache\\Setup.exe" }, QUIT);
    forgetSettled(store, "0.16.1", { osPlatform, argv, now: QUIT + minutes * MINUTE });
    assert.strictEqual(failedTargetOn(store, "0.16.1", "win32"), told, name);
    // A start by hand right afterwards forgets only what never failed.
    if (osPlatform !== "win32") continue;
    forgetSettled(store, "0.16.1", { osPlatform, argv: ["KiroCrew.exe"], now: QUIT + minutes * MINUTE });
    assert.strictEqual(failedTargetOn(store, "0.16.1", "win32"), told, `${name}, and opened again`);
  }
});

test("an update that waits for the next quit waits until it is in, or has failed", () => {
  const store = memoryStore();
  const start = (version, argv, now) => forgetSettled(store, version, { osPlatform: "win32", argv, now });
  const waits = () => waitsForQuit(store, "0.16.1", "0.16.2");
  noteInstall(store, { from: "0.16.1", to: "0.16.2", asked: true }, 1_800_000_000_000);
  assert.strictEqual(waits(), false, "its installer runs");
  start("0.16.1", ["KiroCrew.exe"], 1_800_000_000_000);
  assert.strictEqual(waits(), true);
  assert.strictEqual(waitsForQuit(store, "0.16.1", "0.16.3"), false, "for no other version");
  assert.strictEqual(waitsForQuit(store, "0.16.1", undefined), false, "nor for the switch in Settings");
  // Windows was shut down without a quit, and the app is opened days later.
  start("0.16.1", ["KiroCrew.exe"], 1_900_000_000_000);
  assert.strictEqual(waits(), true);
  assert.strictEqual(failedTargetOn(store, "0.16.1", "win32"), "", "it has not failed");
  start("0.16.1", ["KiroCrew.exe", "--updated"], 1_900_000_000_000);
  assert.strictEqual(waits(), false);
  assert.strictEqual(failedTargetOn(store, "0.16.1", "win32"), "0.16.2");
  start("0.16.2", ["KiroCrew.exe"], 1_900_000_000_000);
  assert.strictEqual(store.data[RECORD_KEY], null);
});

test("the update a person chose waits however late they open the app after a plain quit without it", () => {
  const QUIT = 1_800_000_000_000;
  const LATE = QUIT + 11 * 60 * 1000;
  const store = memoryStore();
  const start = (argv, now) => forgetSettled(store, "0.16.1", { osPlatform: "win32", argv, now });
  noteInstall(store, { from: "0.16.1", to: "0.16.2", asked: true }, QUIT);
  start(["KiroCrew.exe"], LATE);
  assert.strictEqual(waitsForQuit(store, "0.16.1", "0.16.2"), true);
  start(["KiroCrew.exe"], LATE + 1);
  assert.strictEqual(waitsForQuit(store, "0.16.1", "0.16.2"), true, "at every start until it is in");
  // A restart that failed is told in About, at every later start too.
  noteInstall(store, { from: "0.16.1", to: "0.16.2" }, LATE);
  start(["KiroCrew.exe", "--updated"], LATE);
  start(["KiroCrew.exe"], LATE + 1);
  assert.strictEqual(waitsForQuit(store, "0.16.1", "0.16.2"), false);
  assert.strictEqual(failedTargetOn(store, "0.16.1", "win32"), "0.16.2");
});

test("a Mac update that a quit leaves out waits for the next one, and is no failure", () => {
  for (const asked of [true, false]) {
    const store = memoryStore();
    leaveForNextQuit(store, quiet);
    assert.deepStrictEqual(store.data, {}, "nothing to leave");
    noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip", asked });
    assert.strictEqual(missed(store, "0.16.1"), true, "its installer had it");
    leaveForNextQuit(store, quiet);
    forgetSettled(store, "0.16.1", { osPlatform: "darwin", argv: ["app"] });
    assert.strictEqual(waitsForQuit(store, "0.16.1", "0.16.2"), asked, "a click is asked for only where nobody has clicked");
    assert.strictEqual(failedTarget(store, "0.16.1"), "");
    assert.strictEqual(missed(store, "0.16.1"), false, "no start opens the install window for it");
    assert.deepStrictEqual(planAtStart({ store, currentVersion: "0.16.1", fileExists: exists, log: quiet }), { action: "none" });
    // The next quit hands it to an installer, which is ended half way.
    noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
    assert.strictEqual(waitsForQuit(store, "0.16.1", "0.16.2"), false);
    assert.deepStrictEqual(planAtStart({ store, currentVersion: "0.16.1", fileExists: exists, log: quiet }), { action: "retry", to: "0.16.2" });
  }
});

test("a log-out leaves a chosen update on record as one that waits, and a start on it drops that", () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", asked: true, waits: true });
  assert.strictEqual(missed(store, "0.16.1"), false);
  assert.strictEqual(waitsForQuit(store, "0.16.1", "0.16.2"), true);
  assert.strictEqual(waitsForQuit(store, "0.16.1", "0.16.3"), false);
  assert.strictEqual(missed(store, "0.16.2"), false);
  assert.strictEqual(store.data[RECORD_KEY], null);
});

test("the updater's start forgets it", () => {
  const { harness } = require("./ipc-registrar-test-helpers");
  const h = harness({ storeValues: { [RECORD_KEY]: { from: "9.8.6", to: "9.8.7", file: null, tries: 0 } } });
  h.registerUpdater(h.registrar); // the harness's app is 9.8.7
  assert.strictEqual(h.store.data[RECORD_KEY], null);
});

for (const governance of ["governed", "unknown"]) {
  test(`a policy that is ${governance} defers the retry and spends no try`, () => {
    const store = memoryStore();
    noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
    const plan = planAtStart({ store, currentVersion: "0.16.1", fileExists: exists, governance, log: quiet });
    assert.deepStrictEqual(plan, { action: "deferred", to: "0.16.2" });
    assert.strictEqual(store.data[RECORD_KEY].tries, 0);
    assert.strictEqual(failedTarget(store, "0.16.1"), "");
  });
}

test("a gateway that may still be running defers the retry and spends no try", () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  const plan = planAtStart({ store, currentVersion: "0.16.1", fileExists: exists, gatewayRunning: true, log: quiet });
  assert.deepStrictEqual(plan, { action: "deferred", to: "0.16.2" });
  assert.strictEqual(store.data[RECORD_KEY].tries, 0);
  // Once the gateway is gone, the next start retries.
  assert.strictEqual(planAtStart({ store, currentVersion: "0.16.1", fileExists: exists, log: quiet }).action, "retry");
});

test("a deferral still clears a record the app has already moved past", () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  const plan = planAtStart({ store, currentVersion: "0.16.2", fileExists: exists, governance: "governed", gatewayRunning: true, log: quiet });
  assert.deepStrictEqual(plan, { action: "none" });
  assert.strictEqual(store.data[RECORD_KEY], null);
});

test("a downloaded file that is gone gives up at once, with no retry", () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  const plan = planAtStart({ store, currentVersion: "0.16.1", fileExists: () => false, log: quiet });
  assert.deepStrictEqual(plan, { action: "gave-up", to: "0.16.2" });
  assert.strictEqual(failedTarget(store, "0.16.1"), "0.16.2");
});

test("a new install to another version starts its own count and clears the old notice", () => {
  const store = memoryStore({ [FAILED_KEY]: { from: "0.16.1", to: "0.16.2" } });
  noteInstall(store, { from: "0.16.1", to: "0.16.3", file: "/cache/update.zip" });
  assert.strictEqual(store.data[RECORD_KEY].tries, 0);
  assert.strictEqual(failedTarget(store, "0.16.1"), "");
});

test("an overnight install drops an earlier Restart now's record, so nothing retries at night", () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip", unattended: true });
  assert.strictEqual(store.data[RECORD_KEY], null);
  // The start after a night install that did not land: no install window.
  assert.deepStrictEqual(planAtStart({ store, currentVersion: "0.16.1", fileExists: exists, log: quiet }), { action: "none" });
});

test("noteInstall ignores a record with no versions or the same version", () => {
  const store = memoryStore();
  noteInstall(store, { from: "", to: "0.16.2" });
  noteInstall(store, { from: "0.16.2", to: "0.16.2" });
  assert.strictEqual(store.data[RECORD_KEY], undefined);
});

/** A feed lane whose check finds `offered`, whose download stages it, and which logs each call. */
function fakeLane({ offered = "0.16.2", checkNever = false, autoDownloadMs = 0, noOffered = false, stagedOnCheck = false } = {}) {
  const calls = [];
  let found = null;
  let staged = null;
  let downloading = false;
  return {
    calls,
    check: () => {
      calls.push("check");
      if (checkNever) return new Promise(() => {});
      found = offered;
      // The "staged" verdict: the offered build is the one already in the cache.
      if (stagedOnCheck) staged = found;
      if (autoDownloadMs && found) {
        downloading = true;
        setTimeout(() => { downloading = false; staged = found; }, autoDownloadMs);
      }
      return Promise.resolve();
    },
    download: async () => {
      calls.push("download");
      if (downloading) return;
      if (found) staged = found;
    },
    pendingVersion: () => staged,
    ...(noOffered ? {} : { offeredVersion: () => found }),
    flags: () => ({ downloading }),
    install: async () => { calls.push("install"); },
    relaunch: () => { calls.push("relaunch"); },
  };
}

test("the retry checks, downloads, arms and restarts through the lane", async () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  const lane = fakeLane();
  const outcome = await retryAtStart({ lane, store, to: "0.16.2", log: quiet });
  assert.strictEqual(outcome, "relaunching");
  assert.deepStrictEqual(lane.calls, ["check", "download", "install", "relaunch"]);
  assert.strictEqual(failedTarget(store, "0.16.1"), "");
});

test("a feed that has moved past the approved version installs nothing at start", async () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  const lane = fakeLane({ offered: "0.16.3" });
  const outcome = await retryAtStart({ lane, store, to: "0.16.2", log: quiet });
  assert.strictEqual(outcome, "superseded");
  // No download either: an explicit download would count as consent, and the
  // next ordinary quit would install 0.16.3.
  assert.deepStrictEqual(lane.calls, ["check"], "0.16.3 is never downloaded, armed or installed without the person");
  assert.strictEqual(store.data[RECORD_KEY], null, "the retry is dropped");
  assert.strictEqual(failedTarget(store, "0.16.1"), "", "nothing failed, so About shows no failure notice");
});

test("a lane that cannot say what it offers does not install another version at start", async () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  const lane = fakeLane({ offered: "0.16.3", noOffered: true });
  const outcome = await retryAtStart({ lane, store, to: "0.16.2", log: quiet });
  assert.strictEqual(outcome, "superseded");
  assert.ok(!lane.calls.includes("install") && !lane.calls.includes("relaunch"));
});

test("the approved build still in the cache is installed with no new download", async () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  const lane = fakeLane({ stagedOnCheck: true });
  const outcome = await retryAtStart({ lane, store, to: "0.16.2", log: quiet });
  assert.strictEqual(outcome, "relaunching");
  assert.deepStrictEqual(lane.calls, ["check", "install", "relaunch"]);
});

test("the retry waits for an automatic download the check started", async () => {
  const lane = fakeLane({ autoDownloadMs: 30 });
  const outcome = await retryAtStart({ lane, store: memoryStore(), to: "0.16.2", log: quiet, sleep: (ms) => new Promise((r) => setTimeout(r, Math.min(ms, 10))) });
  assert.strictEqual(outcome, "relaunching");
  assert.deepStrictEqual(lane.calls, ["check", "download", "install", "relaunch"]);
});

test("a feed that offers nothing ends the retry and records the failure", async () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  planAtStart({ store, currentVersion: "0.16.1", fileExists: exists, log: quiet });
  const lane = fakeLane({ offered: null });
  const outcome = await retryAtStart({ lane, store, to: "0.16.2", log: quiet });
  assert.strictEqual(outcome, "failed");
  assert.ok(!lane.calls.includes("relaunch"), "nothing staged, so nothing restarts");
  assert.strictEqual(failedTarget(store, "0.16.1"), "0.16.2");
  assert.strictEqual(store.data[RECORD_KEY], null);
});

test("a check that never answers ends at the deadline, and the old version starts", async () => {
  const store = memoryStore();
  noteInstall(store, { from: "0.16.1", to: "0.16.2", file: "/cache/update.zip" });
  const lane = fakeLane({ checkNever: true });
  const outcome = await retryAtStart({ lane, store, to: "0.16.2", log: quiet, deadlineMs: 20 });
  assert.strictEqual(outcome, "failed");
  assert.deepStrictEqual(lane.calls, ["check"]);
  assert.strictEqual(failedTarget(store, "0.16.1"), "0.16.2");
});

test("a lane call that throws ends the retry instead of rejecting", async () => {
  const lane = fakeLane();
  lane.download = async () => { throw new Error("boom"); };
  assert.strictEqual(await retryAtStart({ lane, store: memoryStore(), to: "0.16.2", log: quiet }), "failed");
});

// Source pins: the wiring has no seam a unit test can drive.
const fs = require("node:fs");
const path = require("node:path");
const read = (rel) => fs.readFileSync(path.join(__dirname, "..", rel), "utf8");

test("main.js tries the install again before the main window, after the start-time apply", () => {
  const main = read("main.js");
  const body = main.slice(main.indexOf("app.whenReady().then("));
  const apply = body.indexOf("runStartupApply(");
  const retry = body.indexOf("await retryInstallAtStart(startupGatewayProbe)");
  // Any arguments: main passes window options here.
  const mainWindow = body.indexOf("windows.createMainWindow(");
  assert.ok(apply !== -1 && retry !== -1 && mainWindow !== -1);
  assert.ok(apply < retry && retry < mainWindow, "the retry runs after the managed apply and before the main window");
  assert.match(body, /if \(await retryInstallAtStart\(startupGatewayProbe\) === "relaunching"\) return;/);
  // The same gateway probe holds back both the managed apply and the retry.
  assert.match(body, /probeGateway: startupGatewayProbe,/);
  const fn = main.slice(main.indexOf("async function retryInstallAtStart("), main.indexOf("async function offerRelocationIfUnupdatable("));
  assert.match(fn, /governance = readPolicyGovernance\(\)/);
  assert.match(fn, /governance,\n\s+gatewayRunning,/);
  assert.ok(fn.indexOf("readPolicyGovernance()") < fn.indexOf("installRetry.planAtStart("), "policy is read before a try is spent");
  // A start with no record, or after an install that came in, probes no gateway and reads
  // no policy: the probe alone takes most of a second when nothing answers on the port.
  const nothingMissed = fn.indexOf("if (!installRetry.missed(store, app.getVersion())) return \"none\";");
  assert.ok(nothingMissed !== -1 && nothingMissed < fn.indexOf("readPolicyGovernance()") && nothingMissed < fn.indexOf("await probeGateway()"));
  assert.match(main, /installSplash,\n\}\);/, "the registrar gets the install window");
});

test("the registrar records each install and hands About the failed version", () => {
  const reg = read("ipc-registrar.js");
  assert.match(reg, /onInstallStarting: \(install\) => installRetry\.noteInstall\(store, install\)/);
  assert.match(reg, /installRetryFailed: installRetry\.failedTarget\(store, app\.getVersion\(\)\)/);
  assert.ok(read("package.json").includes('"runtime/update/install-retry.js"'), "the module ships in the app");
});
