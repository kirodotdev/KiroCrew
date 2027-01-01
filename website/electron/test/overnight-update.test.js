"use strict";

// The desktop overnight update (runtime/update/overnight.js): every guard, the
// userStop=false restart, the one switch and the zone. No timers run: each test
// drives `step()` with a frozen clock and an explicit zone.

const { test, beforeEach } = require("node:test");
const assert = require("node:assert");

const overnight = require("../runtime/update/overnight");
const relaunchIntent = require("../relaunch-intent");

const ZONE = "America/Los_Angeles";
// 2026-12-09 00:05 PST, inside the night window.
const NIGHT_MS = Date.UTC(2026, 11, 9, 8, 5);
// 2026-12-09 07:00 PST, after it.
const MORNING_MS = Date.UTC(2026, 11, 9, 15, 0);

function memoryStore(initial = {}) {
  const data = { ...initial };
  return { data, get: (k, d) => (k in data ? data[k] : d), set: (k, v) => { data[k] = v; } };
}

function rig({
  at = NIGHT_MS,
  pending = "2.0.0",
  running = "1.0.0",
  own = true,
  local = own,
  setting = { enabled: true, zone: ZONE },
  store = memoryStore(),
  canInstallUnattended = true,
  random = () => 0,
} = {}) {
  const calls = [];
  const lane = {
    pendingVersion: () => pending,
    check: (options) => calls.push(options && options.installedOnly ? "local-check" : "check"),
    install: async (options) => { calls.push("install"); installOptions.push(options); },
    relaunch: (options) => { calls.push("relaunch"); relaunchOptions.push(options); },
  };
  const installOptions = [];
  const relaunchOptions = [];
  const gateway = {
    isOwn: async () => own,
    isLocal: async () => local,
    readSetting: async () => { calls.push("read-setting"); return setting; },
  };
  const logs = [];
  const cycle = overnight.createOvernightUpdate({
    lane,
    store,
    gateway,
    currentVersion: () => running,
    canInstallUnattended,
    now: () => at,
    random,
    readSystemZone: () => ZONE,
    log: { info: (m) => logs.push(m), error: (m) => logs.push(m) },
  });
  return { cycle, calls, store, logs, installOptions, relaunchOptions, restarts: () => calls.filter((c) => c === "relaunch").length };
}

beforeEach(() => relaunchIntent.resetForTests());

test("the overnight restart tells the lane it is unattended, so no install window opens and nobody has chosen the build", async () => {
  const r = rig();
  await r.cycle.step();
  assert.deepStrictEqual(r.installOptions, [{ unattended: true }]);
  assert.deepStrictEqual(r.relaunchOptions, [{ unattended: true }]);
});

test("inside the window it arms and restarts once, as a relaunch (userStop=false)", async () => {
  const r = rig();
  await r.cycle.step();
  assert.deepStrictEqual(r.calls.filter((c) => c !== "read-setting"), ["install", "relaunch"]);
  assert.deepStrictEqual(r.store.data[overnight.RECORD_KEY], { night: "2026-12-09", from: "1.0.0", to: "2.0.0", at: NIGHT_MS });
  // main.js stops the gateway with userStop = !quittingForUpdate && !osSessionEnding && !isRelaunching().
  assert.strictEqual(relaunchIntent.isRelaunching(), true, "the quit is a relaunch, so YOLO and chat trust are kept");
  // The stop says so: the gateway keeps the session yeses across it (decision 2026-12-28).
  assert.strictEqual(relaunchIntent.restartKind(), "overnight");
});

test("it does not wait for chats to finish: no idle census is asked (owner ruling)", async () => {
  const r = rig();
  await r.cycle.step();
  assert.strictEqual(r.restarts(), 1);
  assert.ok(!r.calls.some((c) => /idle|census/.test(c)));
});

test("at most one restart per night", async () => {
  const store = memoryStore();
  const first = rig({ store });
  await first.cycle.step();
  const second = rig({ store, pending: "2.0.1" });
  await second.cycle.step();
  assert.strictEqual(first.restarts(), 1);
  assert.strictEqual(second.restarts(), 0, "the night's record holds a second restart back");
});

test("outside the window nothing restarts", async () => {
  const r = rig({ at: MORNING_MS });
  await r.cycle.step();
  assert.strictEqual(r.restarts(), 0);
  assert.strictEqual(relaunchIntent.isRelaunching(), false);
});

test("before the night's jitter nothing restarts, and the wait ends at the jitter", async () => {
  // random 0.5 -> 10 minutes; 00:05 is 5 minutes short of it.
  const r = rig({ random: () => 0.5 });
  const wait = await r.cycle.step();
  assert.strictEqual(r.restarts(), 0);
  assert.strictEqual(wait, 5 * 60 * 1000);
});

test("the staged build must differ from the running one", async () => {
  const r = rig({ pending: "1.0.0", running: "1.0.0" });
  await r.cycle.step();
  assert.strictEqual(r.restarts(), 0);
});

test("a build that did not come in is marked, and the next night tries it again", () => {
  const store = memoryStore({
    [overnight.RECORD_KEY]: { night: "2026-12-08", from: "1.0.0", to: "2.0.0", at: 1 },
  });
  overnight.settleLastNight({ store, currentVersion: "1.0.0", log: { error: () => {} } });
  assert.strictEqual(store.data[overnight.FAILED_KEY], "2.0.0");
  assert.strictEqual(store.data[overnight.RECORD_KEY].settled, true);
  return (async () => {
    const same = rig({ store, pending: "2.0.0" });
    await same.cycle.step();
    assert.strictEqual(same.restarts(), 1, "the night skips nothing it can do (decision 2026-12-13)");
    const newer = rig({ store: memoryStore({ [overnight.FAILED_KEY]: "2.0.0" }), pending: "2.0.1" });
    await newer.cycle.step();
    assert.strictEqual(newer.restarts(), 1, "a different version still comes in");
  })();
});

test("a restart that brought the target in marks nothing as failed", () => {
  const store = memoryStore({
    [overnight.RECORD_KEY]: { night: "2026-12-08", from: "1.0.0", to: "2.0.0", at: 1 },
  });
  overnight.settleLastNight({ store, currentVersion: "2.0.0", log: { error: () => {} } });
  assert.strictEqual(store.data[overnight.FAILED_KEY], undefined);
  assert.deepStrictEqual(overnight.takeNoticeEnvironment(store), {});
});

test("a build that did not come in is handed to the next gateway started, once, for its bell entry", () => {
  const store = memoryStore({
    [overnight.RECORD_KEY]: { night: "2026-12-08", from: "1.0.0", to: "2.0.0", at: 1 },
  });
  overnight.settleLastNight({ store, currentVersion: "1.0.0", log: { error: () => {} } });
  overnight.settleLastNight({ store, currentVersion: "1.0.0", log: { error: () => {} } });
  assert.deepStrictEqual(overnight.takeNoticeEnvironment(store), { KIROCREW_OVERNIGHT_NOT_INSTALLED: "2.0.0" });
  assert.deepStrictEqual(overnight.takeNoticeEnvironment(store), {}, "a later gateway start posts nothing again");
  assert.strictEqual(overnight.failedVersion(store), "2.0.0", "Settings > About still names it");
});

test("a notice no gateway took is dropped once the app runs another version", () => {
  // No gateway was spawned on 1.0.0 (one was adopted), and the person installed the target before the next start.
  const store = memoryStore({
    [overnight.RECORD_KEY]: { night: "2026-12-08", from: "1.0.0", to: "2.0.0", at: 1 },
  });
  overnight.settleLastNight({ store, currentVersion: "1.0.0", log: { error: () => {} } });
  overnight.settleLastNight({ store, currentVersion: "2.0.0", log: { error: () => {} } });
  assert.deepStrictEqual(overnight.takeNoticeEnvironment(store), {});
});

test("OFF on the gateway's overnight_update stops it, and is kept for the lane", async () => {
  const r = rig({ setting: { enabled: false, zone: ZONE } });
  await r.cycle.step();
  assert.strictEqual(r.restarts(), 0);
  assert.strictEqual(overnight.overnightPreference(r.store), false);
});

test("an old autoDownloadUpdates value does not carry over; absent is OFF", async () => {
  const store = memoryStore({ autoDownloadUpdates: true });
  assert.strictEqual(overnight.overnightPreference(store), false);
  const r = rig({ store, setting: { enabled: null, zone: ZONE } });
  await r.cycle.step();
  assert.strictEqual(r.restarts(), 0, "an older gateway with no key leaves the default OFF");
});

test("a cached ON from the gateway's switch turns it on", () => {
  assert.strictEqual(overnight.overnightPreference(memoryStore({ [overnight.PREF_KEY]: true })), true);
  assert.strictEqual(overnight.overnightPreference(memoryStore({ [overnight.PREF_KEY]: "true" })), false);
  assert.strictEqual(overnight.overnightPreference({ get: () => { throw new Error("x"); } }), false);
});

test("a remote crew's gateway is never read and never restarted for", async () => {
  const r = rig({ own: false, local: false });
  await r.cycle.step();
  assert.strictEqual(r.restarts(), 0);
  assert.ok(!r.calls.includes("read-setting"), "a remote crew's switch is not read");
});

test("a gateway on this computer that this app did not start is read, and never restarted for", async () => {
  const r = rig({ own: false, local: true });
  await r.cycle.step();
  assert.ok(r.calls.includes("read-setting"), "its switch is read");
  assert.strictEqual(overnight.overnightPreference(r.store), true, "its ON is the app's");
  assert.strictEqual(r.restarts(), 0);
  assert.ok(r.logs.includes("[update] overnight update skipped for 2026-12-09: this app does not run the gateway it shows"));
});

test("an install that asks for a password never updates unattended", async () => {
  const r = rig({ canInstallUnattended: false });
  await r.cycle.step();
  assert.strictEqual(r.restarts(), 0);
});

test("Windows, macOS and a Linux AppImage update unattended; a .deb or .rpm does not", () => {
  assert.strictEqual(overnight.installsUnattended("win32", ""), true);
  assert.strictEqual(overnight.installsUnattended("darwin", ""), true);
  assert.strictEqual(overnight.installsUnattended("linux", "appimage"), true);
  assert.strictEqual(overnight.installsUnattended("linux", "package"), false);
  assert.strictEqual(overnight.installsUnattended("freebsd", ""), false);
});

test("failedVersion names the version settleLastNight marked, and \"\" otherwise", () => {
  assert.strictEqual(overnight.failedVersion(memoryStore()), "");
  assert.strictEqual(overnight.failedVersion(memoryStore({ [overnight.FAILED_KEY]: "2.0.0" })), "2.0.0");
  assert.strictEqual(overnight.failedVersion(memoryStore({ [overnight.FAILED_KEY]: 7 })), "");
  assert.strictEqual(overnight.failedVersion({ get: () => { throw new Error("x"); } }), "");
});

test("with nothing staged it runs one discovery check per night", async () => {
  const r = rig({ pending: null });
  await r.cycle.step();
  await r.cycle.step();
  assert.deepStrictEqual(r.calls.filter((c) => c === "check"), ["check"]);
  assert.strictEqual(r.restarts(), 0);
});

test("a night with nothing staged looks again locally every 15 minutes and restarts onto a later install", async () => {
  // Builder Toolbox installs at 01:46, after the night's first look at 00:05.
  let at = NIGHT_MS;
  let pending = null;
  const calls = [];
  const lane = {
    pendingVersion: () => pending,
    check: (options) => calls.push(options && options.installedOnly ? "local-check" : "check"),
    install: async () => calls.push("install"),
    relaunch: () => calls.push("relaunch"),
  };
  const cycle = overnight.createOvernightUpdate({
    lane,
    store: memoryStore(),
    gateway: { isOwn: async () => true, isLocal: async () => true, readSetting: async () => ({ enabled: true, zone: ZONE }) },
    currentVersion: () => "1.0.0",
    now: () => at,
    random: () => 0,
    readSystemZone: () => ZONE,
    log: { info: () => {}, error: () => {} },
  });
  await cycle.step();
  at += overnight.RECHECK_MS - 60 * 1000;
  await cycle.step();
  assert.deepStrictEqual(calls, ["check"]);
  at += 60 * 1000;
  await cycle.step();
  assert.deepStrictEqual(calls, ["check", "local-check"]);
  at = NIGHT_MS + (101 * 60 * 1000);
  pending = "2.0.0";
  await cycle.step();
  assert.deepStrictEqual(calls, ["check", "local-check", "install", "relaunch"]);
});

test("the zone: the gateway's zone when it loads, else the system zone", () => {
  assert.strictEqual(overnight.resolveZone("Asia/Tokyo", () => ZONE), "Asia/Tokyo");
  assert.strictEqual(overnight.resolveZone("Not/AZone", () => ZONE), ZONE);
  assert.strictEqual(overnight.resolveZone("", () => ""), "UTC");
  // 2026-12-09 08:05 UTC is 00:05 in Los Angeles and 17:05 in Tokyo.
  assert.deepStrictEqual(overnight.localClock(NIGHT_MS, ZONE), { night: "2026-12-09", minutes: 5 });
  assert.deepStrictEqual(overnight.localClock(NIGHT_MS, "Asia/Tokyo"), { night: "2026-12-09", minutes: 17 * 60 + 5 });
});

test("a midnight that springs forward still lands in the window (America/Santiago, 2026-09-06)", () => {
  // Chile moves 00:00 to 01:00 on 2026-09-06; 04:30 UTC is 01:30 local after the jump.
  const at = Date.UTC(2026, 8, 6, 4, 30);
  assert.deepStrictEqual(overnight.localClock(at, "America/Santiago"), { night: "2026-09-06", minutes: 90 });
});

test("a Tokyo zone from the gateway keeps a Los Angeles night out of the window", async () => {
  const r = rig({ setting: { enabled: true, zone: "Asia/Tokyo" } });
  await r.cycle.step();
  assert.strictEqual(r.restarts(), 0, "17:05 in Tokyo is not night");
});

function gateRig({ own = true, local = own, setting = { enabled: false, zone: ZONE }, store = memoryStore(), clock = { t: 0 } } = {}) {
  const timers = [];
  const known = [];
  const gate = overnight.createPreferenceGate({
    store,
    gateway: { isOwn: async () => own, isLocal: async () => local, readSetting: async () => setting },
    onKnown: () => known.push(true),
    graceMs: 60_000,
    retryMs: 5_000,
    now: () => clock.t,
    setTimer: (fn, ms) => { timers.push({ fn, ms }); return null; },
    log: { info: () => {}, error: () => {} },
  });
  return { gate, timers, known, clock, store };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));

test("no automatic download before the gateway's switch is read; a saved OFF holds", async () => {
  const r = gateRig({ setting: { enabled: false, zone: ZONE } });
  assert.strictEqual(r.gate.allowed(), false, "nothing read yet");
  r.gate.start();
  await settle();
  assert.strictEqual(r.gate.allowed(), false, "the gateway said off");
  assert.deepStrictEqual(r.known, [true]);
});

test("the switch read ON allows the download and asks for a check once", async () => {
  const r = gateRig({ setting: { enabled: true, zone: ZONE } });
  r.gate.start();
  await settle();
  assert.strictEqual(r.gate.allowed(), true);
  assert.strictEqual(r.known.length, 1);
});

test("a local gateway this app did not start: its ON with an empty cache allows the download", async () => {
  const r = gateRig({ own: false, local: true, setting: { enabled: true, zone: ZONE } });
  r.gate.start();
  await settle();
  assert.strictEqual(r.gate.allowed(), true, "the gateway's switch, not the app's empty cache");
  assert.strictEqual(r.known.length, 1);
});

test("a switch set in this window holds while the gateway does not answer, never from a remote crew", async () => {
  const quiet = { info: () => {}, error: () => {} };
  const notOwn = { isOwn: async () => false, isLocal: async () => true, readSetting: async () => null };
  const local = memoryStore();
  await overnight.savePreference({ store: local, gateway: notOwn, enabled: true, isLocal: () => true, log: quiet });
  assert.strictEqual(overnight.overnightPreference(local), true, "the person's ON is kept");
  await overnight.savePreference({ store: local, gateway: notOwn, enabled: false, isLocal: () => true, log: quiet });
  assert.strictEqual(overnight.overnightPreference(local), false, "the person's OFF is kept");
  const remote = memoryStore();
  await overnight.savePreference({ store: remote, gateway: notOwn, enabled: true, isLocal: () => false, log: quiet });
  assert.strictEqual(overnight.overnightPreference(remote), false, "a remote crew's switch is not this app's");
  const broken = memoryStore();
  await overnight.savePreference({ store: broken, gateway: notOwn, enabled: true, isLocal: () => { throw new Error("x"); }, log: quiet });
  assert.strictEqual(overnight.overnightPreference(broken), false);
  // A gateway on this computer, the app's own or not: its switch is read back,
  // whatever the window sent.
  for (const isOwn of [true, false]) {
    const read = memoryStore();
    const answering = { isOwn: async () => isOwn, isLocal: async () => true, readSetting: async () => ({ enabled: true, zone: ZONE }) };
    await overnight.savePreference({ store: read, gateway: answering, enabled: false, isLocal: () => true, log: quiet });
    assert.strictEqual(overnight.overnightPreference(read), true, `own=${isOwn}`);
  }
  // An older gateway answers without the switch: the person's value is kept.
  const older = memoryStore();
  const noSwitch = { isOwn: async () => false, isLocal: async () => true, readSetting: async () => ({ enabled: null, zone: ZONE }) };
  await overnight.savePreference({ store: older, gateway: noSwitch, enabled: true, isLocal: () => true, log: quiet });
  assert.strictEqual(overnight.overnightPreference(older), true, "an answer without the switch keeps the person's ON");
});

test("a save racing a read keeps the saved value: an answer from before the save writes nothing", async () => {
  const quiet = { info: () => {}, error: () => {} };
  const store = memoryStore({ [overnight.PREF_KEY]: true });
  const answers = [];
  const gateway = {
    isOwn: async () => true,
    isLocal: async () => true,
    readSetting: () => new Promise((resolve) => answers.push(resolve)),
  };
  // A background read is in flight when the person turns the switch off.
  const background = overnight.refreshPreference({ store, gateway, log: quiet });
  await settle();
  const save = overnight.savePreference({ store, gateway, enabled: false, isLocal: () => true, log: quiet });
  await settle();
  assert.strictEqual(answers.length, 2, "the save reads the gateway back");
  answers[1]({ enabled: false, zone: ZONE });
  await save;
  assert.strictEqual(overnight.overnightPreference(store), false, "the saved OFF");
  answers[0]({ enabled: true, zone: ZONE });
  await background;
  assert.strictEqual(overnight.overnightPreference(store), false, "the older answer does not undo the OFF");
});

test("a save whose read-back gets no answer keeps the saved value against a read from before it", async () => {
  const quiet = { info: () => {}, error: () => {} };
  const store = memoryStore({ [overnight.PREF_KEY]: true });
  const answers = [];
  const gateway = {
    isOwn: async () => false,
    isLocal: async () => true,
    readSetting: () => new Promise((resolve) => answers.push(resolve)),
  };
  const background = overnight.refreshPreference({ store, gateway, log: quiet });
  await settle();
  const save = overnight.savePreference({ store, gateway, enabled: false, isLocal: () => true, log: quiet });
  await settle();
  assert.strictEqual(answers.length, 2, "the save reads the gateway back");
  answers[1](null);
  await save;
  assert.strictEqual(overnight.overnightPreference(store), false, "the OFF set in the window");
  answers[0]({ enabled: true, zone: ZONE });
  await background;
  assert.strictEqual(overnight.overnightPreference(store), false, "the read from before the save writes nothing");
});

test("a save with no answer keeps nothing once a later save's read-back answered the switch", async () => {
  const quiet = { info: () => {}, error: () => {} };
  const store = memoryStore();
  const answers = [];
  const gateway = {
    isOwn: async () => false,
    isLocal: async () => true,
    readSetting: () => new Promise((resolve) => answers.push(resolve)),
  };
  // ON, then OFF before the ON's read-back answers; the ON's read-back then gets no answer.
  const on = overnight.savePreference({ store, gateway, enabled: true, isLocal: () => true, log: quiet });
  await settle();
  const off = overnight.savePreference({ store, gateway, enabled: false, isLocal: () => true, log: quiet });
  await settle();
  assert.strictEqual(answers.length, 2, "each save reads the gateway back");
  answers[1]({ enabled: false, zone: ZONE });
  await off;
  answers[0](null);
  await on;
  assert.strictEqual(overnight.overnightPreference(store), false, "the person's last click, OFF, holds");
});

test("two saves with no answer keep the last click, whichever read-back gives up first", async () => {
  const quiet = { info: () => {}, error: () => {} };
  for (const order of [[1, 0], [0, 1]]) {
    const store = memoryStore();
    const answers = [];
    const gateway = {
      isOwn: async () => false,
      isLocal: async () => true,
      readSetting: () => new Promise((resolve) => answers.push(resolve)),
    };
    const saves = [
      overnight.savePreference({ store, gateway, enabled: true, isLocal: () => true, log: quiet }),
    ];
    await settle();
    saves.push(overnight.savePreference({ store, gateway, enabled: false, isLocal: () => true, log: quiet }));
    await settle();
    assert.strictEqual(answers.length, 2, "each save reads the gateway back");
    for (const i of order) {
      answers[i](null);
      await saves[i];
    }
    assert.strictEqual(overnight.overnightPreference(store), false, `the last click, OFF, holds (read-backs give up in order ${order})`);
  }
});

test("a tick whose read a later read overtook, or whose read gets no answer after a save, restarts nothing, and the next tick follows the newer zone", async () => {
  const TOKYO = "Asia/Tokyo";
  const quiet = { info: () => {}, error: () => {} };
  // 01:00 in UTC, inside its night; 10:00 in Tokyo, outside it.
  const DAY_IN_TOKYO = Date.UTC(2026, 11, 9, 1, 0);
  // 00:05 in Tokyo.
  const NIGHT_IN_TOKYO = Date.UTC(2026, 11, 9, 15, 5);
  function raceRig() {
    const r = { at: DAY_IN_TOKYO, calls: [], answers: [], store: memoryStore(), own: async () => true };
    r.gateway = {
      isOwn: () => r.own(),
      isLocal: async () => true,
      readSetting: () => new Promise((resolve) => r.answers.push(resolve)),
    };
    r.cycle = overnight.createOvernightUpdate({
      lane: {
        pendingVersion: () => "2.0.0",
        check: () => {},
        install: async () => r.calls.push("install"),
        relaunch: () => r.calls.push("relaunch"),
      },
      store: r.store,
      gateway: r.gateway,
      currentVersion: () => "1.0.0",
      now: () => r.at,
      random: () => 0,
      readSystemZone: () => ZONE,
      log: quiet,
    });
    // The person sets Tokyo and turns the switch on; its read-back answers first.
    r.save = async () => {
      const save = overnight.savePreference({ store: r.store, gateway: r.gateway, enabled: true, isLocal: () => true, log: quiet });
      await settle();
      r.answers.at(-1)({ enabled: true, zone: TOKYO });
      await save;
    };
    r.tick = async (setting) => {
      const done = r.cycle.step();
      await settle();
      r.answers.at(-1)(setting);
      await done;
    };
    return r;
  }
  // Overtaken while its read is in flight.
  const inFlight = raceRig();
  const raced = inFlight.cycle.step();
  await settle();
  await inFlight.save();
  inFlight.answers[0]({ enabled: false, zone: "UTC" });
  await raced;
  assert.deepStrictEqual(inFlight.calls, [], "no restart by the older answer's UTC night");
  await inFlight.tick({ enabled: true, zone: TOKYO });
  assert.deepStrictEqual(inFlight.calls, [], "10:00 in Tokyo is not night");
  inFlight.at = NIGHT_IN_TOKYO;
  await inFlight.tick({ enabled: true, zone: TOKYO });
  assert.deepStrictEqual(inFlight.calls, ["install", "relaunch"]);
  // Overtaken while the tick asks whether this app runs the gateway.
  const asking = raceRig();
  // The save lands once, while the tick asks after its read is out.
  let saved = false;
  asking.own = async () => {
    if (!saved && asking.answers.length > 0) {
      saved = true;
      await asking.save();
    }
    return true;
  };
  await asking.tick({ enabled: true, zone: "UTC" });
  assert.deepStrictEqual(asking.calls, [], "no restart by the older answer's UTC night");
  asking.own = async () => true;
  asking.at = NIGHT_IN_TOKYO;
  await asking.tick({ enabled: true, zone: TOKYO });
  assert.deepStrictEqual(asking.calls, ["install", "relaunch"]);
  // A tick's read gets no answer after the save's read-back set the switch and the zone.
  const silent = raceRig();
  await silent.tick({ enabled: false, zone: "UTC" });
  await silent.save();
  await silent.tick(null);
  assert.deepStrictEqual(silent.calls, [], "no restart by the older answer's UTC night");
  silent.at = NIGHT_IN_TOKYO;
  await silent.tick(null);
  assert.deepStrictEqual(silent.calls, ["install", "relaunch"]);
});

test("a gateway that never answers keeps it off until the grace ends, then the cache decides", async () => {
  const r = gateRig({ own: false });
  r.gate.start();
  await settle();
  assert.strictEqual(r.gate.allowed(), false);
  assert.strictEqual(r.timers.length, 1, "it asks again");
  r.clock.t = 60_000;
  r.timers.shift().fn();
  await settle();
  assert.strictEqual(r.gate.allowed(), false, "no cached value: off, the default");
  assert.deepStrictEqual(r.known, [true]);
  const cached = gateRig({ own: false, store: memoryStore({ [overnight.PREF_KEY]: true }) });
  cached.gate.start();
  await settle();
  cached.clock.t = 60_000;
  cached.timers.shift().fn();
  await settle();
  assert.strictEqual(cached.gate.allowed(), true, "a cached ON decides after the grace");
});

test("an install that throws before the quit spends the night but marks no version failed", async () => {
  const r = rig();
  const throwing = overnight.createOvernightUpdate({
    lane: {
      pendingVersion: () => "2.0.0",
      check: () => {},
      install: async () => { throw new Error("boom"); },
      relaunch: () => { throw new Error("must not relaunch"); },
    },
    store: r.store,
    gateway: { isOwn: async () => true, isLocal: async () => true, readSetting: async () => ({ enabled: true, zone: ZONE }) },
    currentVersion: () => "1.0.0",
    now: () => NIGHT_MS,
    random: () => 0,
    readSystemZone: () => ZONE,
    log: { info: () => {}, error: () => {} },
  });
  await throwing.step();
  const rec = r.store.get(overnight.RECORD_KEY, null);
  assert.strictEqual(rec.night, "2026-12-09");
  assert.strictEqual(rec.to, undefined, "no target: the next start reads nothing as failed");
  overnight.settleLastNight({ store: r.store, currentVersion: "1.0.0", log: { error: () => {} } });
  assert.strictEqual(r.store.get(overnight.FAILED_KEY, ""), "");
});

// 2026-12-08 23:00 PST, the evening before NIGHT_MS's night.
const EVENING_MS = Date.UTC(2026, 11, 9, 7, 0);

function clockRig({ enabled = () => true, random = () => 0, store = memoryStore(), zone = () => ZONE, staged = () => null, install = async () => {} } = {}) {
  const clock = { at: EVENING_MS };
  const logs = [];
  const cycle = overnight.createOvernightUpdate({
    lane: { pendingVersion: staged, check: () => {}, install, relaunch: () => {} },
    store,
    gateway: { isOwn: async () => true, isLocal: async () => true, readSetting: async () => ({ enabled: enabled(), zone: zone() }) },
    currentVersion: () => "1.0.0",
    now: () => clock.at,
    random,
    readSystemZone: zone,
    log: { info: (m) => logs.push(m), error: (m) => logs.push(m) },
  });
  const missed = () => logs.filter((m) => m.includes("ended before the update could run"));
  return { cycle, clock, missed };
}

test("a night the computer slept through leaves one line at the first tick after it", async () => {
  const line = "[update] overnight update: the night of 2026-12-09 ended before the update could run (this computer may have been asleep, or its clock or time zone changed); the next night's window is 00:00 to 06:00 on 2026-12-10 (America/Los_Angeles)";
  // Asleep from the evening before until 07:00: no tick inside the window.
  const asleep = clockRig();
  await asleep.cycle.step();
  asleep.clock.at = MORNING_MS;
  await asleep.cycle.step();
  asleep.clock.at = MORNING_MS + 15 * 60 * 1000;
  await asleep.cycle.step();
  assert.deepStrictEqual(asleep.missed(), [line]);
  // Asleep again at 00:05, before the night's 00:10 time (random 0.5 -> 10 minutes).
  const early = clockRig({ random: () => 0.5 });
  await early.cycle.step();
  early.clock.at = NIGHT_MS;
  await early.cycle.step();
  early.clock.at = MORNING_MS;
  await early.cycle.step();
  assert.deepStrictEqual(early.missed(), [line]);
});

test("a night that ran, a night restarted in an earlier run, a run that began after it, and a switch off during it leave no missed-night line", async () => {
  const ran = clockRig();
  await ran.cycle.step();
  ran.clock.at = NIGHT_MS; // 00:05: the night looks, nothing staged
  await ran.cycle.step();
  ran.clock.at = MORNING_MS;
  await ran.cycle.step();
  const started = clockRig();
  started.clock.at = MORNING_MS;
  await started.cycle.step();
  started.clock.at = MORNING_MS + 15 * 60 * 1000;
  await started.cycle.step();
  let on = true;
  const off = clockRig({ enabled: () => on });
  await off.cycle.step();
  on = false;
  off.clock.at = NIGHT_MS;
  await off.cycle.step();
  on = true;
  off.clock.at = MORNING_MS;
  await off.cycle.step();
  // The night's restart ran in the run before: this one ticks at 00:07, before its own 00:15 time
  // (random 0.75 -> 15 minutes), and the computer sleeps until 07:00.
  const restarted = clockRig({
    random: () => 0.75,
    store: memoryStore({ [overnight.RECORD_KEY]: { night: "2026-12-09", from: "1.0.0", to: "2.0.0", at: NIGHT_MS } }),
  });
  restarted.clock.at = NIGHT_MS + 2 * 60 * 1000;
  await restarted.cycle.step();
  restarted.clock.at = MORNING_MS;
  await restarted.cycle.step();
  assert.deepStrictEqual([...ran.missed(), ...restarted.missed(), ...started.missed(), ...off.missed()], []);
});

test("a local date that a zone change brings back neither repeats a night's missed-night line nor names a night that ran or the switch was off for", async () => {
  const TOKYO = "Asia/Tokyo";
  const line = "[update] overnight update: the night of 2026-12-09 ended before the update could run (this computer may have been asleep, or its clock or time zone changed); the next night's window is 00:00 to 06:00 on 2026-12-10 (Asia/Tokyo)";
  const evening = Date.UTC(2026, 11, 8, 14, 0); // 2026-12-08 23:00 in Tokyo
  const midnight = Date.UTC(2026, 11, 8, 15, 5); // 2026-12-09 00:05 in Tokyo
  const morning = Date.UTC(2026, 11, 8, 22, 0); // 2026-12-09 07:00 in Tokyo
  let zone = TOKYO;
  const roundTrip = async (r) => {
    zone = ZONE;
    r.clock.at = morning + 15 * 60 * 1000; // 2026-12-08 14:15 in Los Angeles
    await r.cycle.step();
    zone = TOKYO;
    r.clock.at = morning + 30 * 60 * 1000; // 2026-12-09 07:30 in Tokyo
    await r.cycle.step();
  };
  // Asleep from the evening before until 07:00: the 07:00 tick names the night, the round trip again names none.
  const asleep = clockRig({ zone: () => zone });
  asleep.clock.at = evening;
  await asleep.cycle.step();
  asleep.clock.at = morning;
  await asleep.cycle.step();
  await roundTrip(asleep);
  assert.deepStrictEqual(asleep.missed(), [line]);
  // The switch off at 00:05 and on again only at 07:00: no line then, and none after the round trip.
  let on = true;
  const off = clockRig({ enabled: () => on, zone: () => zone });
  off.clock.at = evening;
  await off.cycle.step();
  on = false;
  off.clock.at = midnight;
  await off.cycle.step();
  on = true;
  off.clock.at = morning;
  await off.cycle.step();
  await roundTrip(off);
  assert.deepStrictEqual(off.missed(), []);
  // The night looks at 00:05, then a tick in Honolulu (2026-12-08 05:20, inside that date's window)
  // looks for another date before Tokyo's 07:00: the night that ran gets no line.
  const looked = clockRig({ zone: () => zone });
  looked.clock.at = evening;
  await looked.cycle.step();
  looked.clock.at = midnight;
  await looked.cycle.step();
  zone = "Pacific/Honolulu";
  looked.clock.at = midnight + 15 * 60 * 1000;
  await looked.cycle.step();
  zone = TOKYO;
  looked.clock.at = morning;
  await looked.cycle.step();
  assert.deepStrictEqual(looked.missed(), []);
  // The same detour with a staged build whose install throws: the 00:05 restart and the Honolulu one each
  // record their own date, and the night that tried to restart gets no line.
  const tried = clockRig({ zone: () => zone, staged: () => "2.0.0", install: async () => { throw new Error("boom"); } });
  tried.clock.at = evening;
  await tried.cycle.step();
  tried.clock.at = midnight;
  await tried.cycle.step();
  zone = "Pacific/Honolulu";
  tried.clock.at = midnight + 15 * 60 * 1000;
  await tried.cycle.step();
  zone = TOKYO;
  tried.clock.at = morning;
  await tried.cycle.step();
  assert.deepStrictEqual(tried.missed(), []);
});
