"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const { clearCacheOnUpgrade, UPGRADE_CACHE_CLEAR_TIMEOUT_MS: BOUND } = require("../upgrade-cache");

function fakes(lastCacheVersion, { failClear = false } = {}) {
  const values = { lastCacheVersion };
  const calls = { clearCache: 0, clearStorageData: [] };
  const store = {
    get: (key, fallback) => (key in values ? values[key] : fallback),
    set: (key, value) => { values[key] = value; },
  };
  const session = {
    clearCache: async () => {
      calls.clearCache += 1;
      if (failClear) throw new Error("disk busy");
    },
    clearStorageData: async (options) => { calls.clearStorageData.push(options); },
  };
  return { store, session, values, calls };
}

const gateway = (version) => async () => ({ version });
const run = (deps, appVersion, probe) =>
  clearCacheOnUpgrade({ ...deps, appVersion, probe, log: () => {} });

test("a new app version clears the cache once and records the pair", async () => {
  const deps = fakes("0.9.0+0.9.0");
  assert.equal(await run(deps, "0.9.1", gateway("0.9.1")), true);
  assert.equal(deps.calls.clearCache, 1);
  assert.deepEqual(deps.calls.clearStorageData, [{ storages: ["serviceworkers", "cachestorage"] }]);
  assert.equal(deps.values.lastCacheVersion, "0.9.1+0.9.1");

  // The next launch on the same pair leaves the cache alone.
  assert.equal(await run(deps, "0.9.1", gateway("0.9.1")), false);
  assert.equal(deps.calls.clearCache, 1);
});

test("the same app and gateway versions do not clear the cache", async () => {
  const deps = fakes("0.9.1+0.9.1");
  assert.equal(await run(deps, "0.9.1", gateway("0.9.1")), false);
  assert.equal(deps.calls.clearCache, 0);
  assert.deepEqual(deps.calls.clearStorageData, []);
});

test("an older gateway kept after the upgrade does not use up the clear", async () => {
  const deps = fakes("0.9.0+0.9.0");
  await run(deps, "0.9.1", gateway("0.9.0"));
  // Restarted onto the current gateway: the same app version clears again.
  assert.equal(await run(deps, "0.9.1", gateway("0.9.1")), true);
  assert.equal(deps.calls.clearCache, 2);
});

test("a gateway that does not answer changes nothing", async () => {
  const deps = fakes("0.9.0+0.9.0");
  assert.equal(await run(deps, "0.9.1", async () => null), false);
  assert.equal(deps.calls.clearCache, 0);
  assert.equal(deps.values.lastCacheVersion, "0.9.0+0.9.0");
});

test("a failed clear leaves the pair unrecorded so the next launch retries", async () => {
  const deps = fakes("0.9.0+0.9.0", { failClear: true });
  assert.equal(await run(deps, "0.9.1", gateway("0.9.1")), false);
  assert.equal(deps.values.lastCacheVersion, "0.9.0+0.9.0");
});

// A clear that neither resolves nor rejects must not hold the boot. The waits
// below run on node:test's mocked setTimeout; setImmediate stays real, so a
// few turns of it drain the promise jobs a mocked tick releases.
// Longer than any bound: a launch reported on the loading screen this long.
const HUNG_FOR_MS = 10 * 60_000;
const PENDING = "pending";

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

async function drain() {
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));
}

function track(promise) {
  const seen = { state: PENDING };
  promise.then(
    (value) => { seen.state = "resolved"; seen.value = value; },
    (error) => { seen.state = "rejected"; seen.error = error; },
  );
  return seen;
}

function stalled(lastCacheVersion, { clearCache, clearStorageData } = {}) {
  const deps = fakes(lastCacheVersion);
  const lines = [];
  const session = {
    clearCache: () => { deps.calls.clearCache += 1; return clearCache ? clearCache() : Promise.resolve(); },
    clearStorageData: (options) => {
      deps.calls.clearStorageData.push(options);
      return clearStorageData ? clearStorageData() : Promise.resolve();
    },
  };
  const start = () => track(clearCacheOnUpgrade({
    session, store: deps.store, appVersion: "0.9.1", probe: gateway("0.9.1"), log: (line) => lines.push(line),
  }));
  return { ...deps, lines, start };
}

const never = () => new Promise(() => {});

for (const [hung, stub] of [
  ["clearCache()", { clearCache: never }],
  ["clearStorageData()", { clearStorageData: never }],
]) {
  test(`a ${hung} that never settles lets the boot go on and leaves the pair unrecorded`, async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const deps = stalled("0.9.0+0.9.0", stub);
    const seen = deps.start();
    await drain();
    t.mock.timers.tick(HUNG_FOR_MS);
    await drain();

    assert.equal(seen.state, "resolved", `still ${seen.state} after ${HUNG_FOR_MS} ms of a hung ${hung}`);
    assert.equal(seen.value, false);
    assert.equal(deps.values.lastCacheVersion, "0.9.0+0.9.0");
    assert.deepEqual(deps.lines, [
      `upgrade cache: clear timed out after ${BOUND} ms waiting on ${hung} (0.9.0+0.9.0 -> 0.9.1+0.9.1); the next launch retries`,
    ]);
    assert.ok(!deps.lines.some((line) => line.startsWith("upgrade cache: cleared")), deps.lines.join("\n"));
  });
}

test("the bound is 60 s", () => {
  assert.equal(BOUND, 60_000);
});

test("a slow clear that finishes inside the bound is not cut off", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const slow = deferred();
  const deps = stalled("0.9.0+0.9.0", { clearCache: () => slow.promise });
  const seen = deps.start();
  await drain();
  t.mock.timers.tick(BOUND - 1);
  await drain();
  assert.equal(seen.state, PENDING);

  slow.resolve();
  await drain();
  assert.equal(seen.value, true);
  assert.equal(deps.values.lastCacheVersion, "0.9.1+0.9.1");
  assert.deepEqual(deps.lines, ["upgrade cache: cleared (0.9.0+0.9.0 -> 0.9.1+0.9.1)"]);
});

test("a clearCache() that finishes after the bound records nothing and starts no second clear", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const late = deferred();
  const deps = stalled("0.9.0+0.9.0", { clearCache: () => late.promise });
  const seen = deps.start();
  await drain();
  t.mock.timers.tick(BOUND);
  await drain();
  assert.equal(seen.value, false);

  late.resolve();
  await drain();
  assert.deepEqual(deps.calls.clearStorageData, []);
  assert.equal(deps.values.lastCacheVersion, "0.9.0+0.9.0");
  assert.equal(deps.lines.length, 2, deps.lines.join("\n"));
  assert.match(deps.lines[0], /^upgrade cache: clear timed out .* waiting on clearCache\(\) /);
  assert.equal(deps.lines[1], "upgrade cache: clearCache() returned after the timeout; nothing recorded");
});

test("a clearStorageData() that finishes after the bound records nothing", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const late = deferred();
  const deps = stalled("0.9.0+0.9.0", { clearStorageData: () => late.promise });
  const seen = deps.start();
  await drain();
  t.mock.timers.tick(BOUND);
  await drain();
  assert.equal(seen.value, false);

  late.resolve();
  await drain();
  assert.equal(deps.values.lastCacheVersion, "0.9.0+0.9.0");
  assert.equal(deps.lines.length, 2, deps.lines.join("\n"));
  assert.match(deps.lines[0], /^upgrade cache: clear timed out .* waiting on clearStorageData\(\) /);
  assert.equal(deps.lines[1], "upgrade cache: clearStorageData() returned after the timeout; nothing recorded");
});

test("a clear that fails after the bound is not an unhandled rejection", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const unhandled = [];
  const onUnhandled = (reason) => unhandled.push(reason);
  process.on("unhandledRejection", onUnhandled);
  t.after(() => process.off("unhandledRejection", onUnhandled));
  const late = deferred();
  const deps = stalled("0.9.0+0.9.0", { clearCache: () => late.promise });
  const seen = deps.start();
  await drain();
  t.mock.timers.tick(BOUND);
  await drain();
  assert.equal(seen.value, false);

  late.reject(new Error("disk busy"));
  await drain();
  assert.deepEqual(unhandled, []);
  assert.equal(deps.values.lastCacheVersion, "0.9.0+0.9.0");
  assert.equal(deps.lines.length, 2, deps.lines.join("\n"));
  assert.equal(deps.lines[1], "upgrade cache: clearCache() failed after the timeout: disk busy");
});

for (const outcome of ["returns", "fails"]) {
  test(`a log that throws on timeout still lets the boot go on, and the late call that ${outcome} raises nothing`, async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const unhandled = [];
    const onUnhandled = (reason) => unhandled.push(reason);
    process.on("unhandledRejection", onUnhandled);
    t.after(() => process.off("unhandledRejection", onUnhandled));
    const late = deferred();
    const deps = fakes("0.9.0+0.9.0");
    const seen = track(clearCacheOnUpgrade({
      session: { clearCache: () => late.promise, clearStorageData: async () => {} },
      store: deps.store,
      appVersion: "0.9.1",
      probe: gateway("0.9.1"),
      log: () => { throw new Error("log closed"); },
    }));
    await drain();
    // A mocked tick runs the timer inline, so its throw surfaces here.
    assert.throws(() => t.mock.timers.tick(BOUND), /log closed/);
    await drain();
    assert.equal(seen.state, "resolved");
    assert.equal(seen.value, false);

    if (outcome === "returns") late.resolve(); else late.reject(new Error("disk busy"));
    await drain();
    assert.deepEqual(unhandled, []);
    assert.equal(deps.values.lastCacheVersion, "0.9.0+0.9.0");
  });
}

test("a clear that finishes in time stops its timer", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const deps = stalled("0.9.0+0.9.0");
  const seen = deps.start();
  await drain();
  assert.equal(seen.value, true);

  t.mock.timers.tick(HUNG_FOR_MS);
  await drain();
  assert.deepEqual(deps.lines, ["upgrade cache: cleared (0.9.0+0.9.0 -> 0.9.1+0.9.1)"]);
});
