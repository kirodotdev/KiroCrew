"use strict";

// The pre-update stop of the gateway LaunchAgent and its restart afterwards
// (runtime/gateway/launchd-service.js), against a fake launchctl and an
// in-memory marker.
const { test } = require("node:test");
const assert = require("node:assert");
const path = require("node:path");

const { createLaunchdService } = require("../runtime/gateway/launchd-service");

const MARKER = "/virtual/user-data/launchd-service-stopped-for-update";

function harness({ platform = "darwin", jobPid = 123, refuse = [], bound = [true], markerWriteFails = false } = {}) {
  const calls = [];
  const files = new Map();
  const logs = [];
  const probes = { count: 0 };
  const service = createLaunchdService({
    execFile(file, args, _options, callback) {
      assert.strictEqual(file, "/bin/launchctl");
      calls.push(args.join(" "));
      if (refuse.includes(args[0])) { callback(new Error("refused"), "", ""); return; }
      if (args[0] === "print") {
        const job = jobPid && args[1] === "gui/501/dev.kirocrew.gateway";
        callback(job ? null : new Error("Could not find service"), job ? `{\n\tstate = running\n\tpid = ${jobPid}\n}\n` : "", "");
        return;
      }
      callback(null, "", "");
    },
    fs: {
      mkdirSync() {},
      writeFileSync(file, data) {
        if (markerWriteFails) throw Object.assign(new Error("EACCES"), { code: "EACCES" });
        files.set(file, String(data));
      },
      readFileSync(file) {
        if (!files.has(file)) throw Object.assign(new Error("ENOENT"), { code: "ENOENT" });
        return files.get(file);
      },
      unlinkSync(file) { files.delete(file); },
    },
    path: path.posix,
    os: { homedir: () => "/virtual/home" },
    processObj: { platform, getuid: () => 501 },
    log: (line) => logs.push(line),
    getMarkerPath: () => MARKER,
    isPortBound: async () => { probes.count += 1; return bound.length > 1 ? bound.shift() : bound[0]; },
    sleep: async () => {},
  });
  return { service, calls, files, logs, probes };
}

test("the job running the gateway's pid is booted out and its domain recorded", async () => {
  const { service, calls, files } = harness();

  assert.strictEqual(await service.stopForUpdate(123), true);

  assert.deepStrictEqual(calls, ["print gui/501/dev.kirocrew.gateway", "bootout gui/501/dev.kirocrew.gateway"]);
  assert.strictEqual(files.get(MARKER), "gui/501\n");
});

test("a job running another pid, or no job, is left loaded", async () => {
  for (const jobPid of [999, 0]) {
    const { service, calls, files } = harness({ jobPid });
    assert.strictEqual(await service.stopForUpdate(123), false);
    assert.deepStrictEqual(calls, ["print gui/501/dev.kirocrew.gateway", "print user/501/dev.kirocrew.gateway"]);
    assert.strictEqual(files.size, 0);
  }
});

test("an unknown pid or another platform never runs launchctl", async () => {
  for (const [platform, pid] of [["darwin", 0], ["linux", 123], ["win32", 123]]) {
    const { service, calls } = harness({ platform });
    assert.strictEqual(await service.stopForUpdate(pid), false);
    assert.deepStrictEqual(calls, []);
  }
});

test("a refused bootout leaves no marker behind", async () => {
  const { service, files, logs } = harness({ refuse: ["bootout"] });

  assert.strictEqual(await service.stopForUpdate(123), false);

  assert.strictEqual(files.size, 0);
  assert.ok(logs.some((line) => line.includes("bootout gui/501/dev.kirocrew.gateway was refused")));
});

test("a marker that cannot be written keeps the job loaded", async () => {
  const { service, calls, logs } = harness({ markerWriteFails: true });

  assert.strictEqual(await service.stopForUpdate(123), false);

  assert.deepStrictEqual(calls, ["print gui/501/dev.kirocrew.gateway"], "no bootout runs");
  assert.ok(logs.some((line) => line.includes("not booting it out")));
});

test("without a marker the restore is a synchronous no-op", () => {
  const { service, calls } = harness();
  assert.strictEqual(service.restoreAfterUpdate(), null);
  assert.deepStrictEqual(calls, []);
});

test("the restore bootstraps the plist into the recorded domain and waits for the port", async () => {
  const { service, calls, files } = harness({ jobPid: 0, bound: [false, false, true] });
  files.set(MARKER, "gui/501\n");

  assert.strictEqual(await service.restoreAfterUpdate(), true);

  assert.deepStrictEqual(calls, [
    "print gui/501/dev.kirocrew.gateway",
    "bootstrap gui/501 /virtual/home/Library/LaunchAgents/dev.kirocrew.gateway.plist",
  ]);
  assert.strictEqual(files.size, 0, "the marker is spent");
  assert.strictEqual(service.restoreAfterUpdate(), null, "a second start restores nothing");
});

test("a failed bootstrap keeps the marker, so the next start retries it", async () => {
  const { service, calls, files, logs } = harness({ jobPid: 0, refuse: ["bootstrap"] });
  files.set(MARKER, "gui/501\n");

  assert.strictEqual(await service.restoreAfterUpdate(), false);
  assert.ok(logs.some((line) => line.includes("kirocrew service install")));
  assert.strictEqual(files.get(MARKER), "gui/501\n");

  assert.strictEqual(await service.restoreAfterUpdate(), false);
  assert.strictEqual(calls.filter((call) => call.startsWith("bootstrap ")).length, 2);
});

test("a job already loaded again counts as restored and spends the marker", async () => {
  const { service, calls, files } = harness();
  files.set(MARKER, "gui/501\n");

  assert.strictEqual(await service.restoreAfterUpdate(), true);

  assert.deepStrictEqual(calls, ["print gui/501/dev.kirocrew.gateway"], "nothing is bootstrapped over it");
  assert.strictEqual(files.size, 0);
});

test("a marker naming a domain this user does not own is dropped unused", () => {
  const { service, calls, files } = harness();
  files.set(MARKER, "system\n");

  assert.strictEqual(service.restoreAfterUpdate(), null);

  assert.deepStrictEqual(calls, []);
  assert.strictEqual(files.size, 0);
});

test("a restore before a quit loads the job without waiting for the port", async () => {
  const { service, calls, files, probes } = harness({ jobPid: 0, bound: [false] });
  files.set(MARKER, "gui/501\n");

  assert.strictEqual(await service.restoreAfterUpdate({ waitForBind: false }), true);

  assert.deepStrictEqual(calls, [
    "print gui/501/dev.kirocrew.gateway",
    "bootstrap gui/501 /virtual/home/Library/LaunchAgents/dev.kirocrew.gateway.plist",
  ]);
  assert.strictEqual(files.size, 0, "the marker is spent");
  assert.strictEqual(probes.count, 0, "the port is never probed");
});
