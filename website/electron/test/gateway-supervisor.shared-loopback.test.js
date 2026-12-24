"use strict";

// The host-capability IPC gate trusts the `localhost` origin. When our gateway
// records that another process holds its other loopback family on the port
// (run/gateway-<port>.login-host), `localhost` may reach that process, so the
// gate's port-owner probe must not answer "ours", even when the other holder
// is not in the pid list or the pid probe cannot run. Shared fakes live in gateway-supervisor-test-helpers.js.

const { test } = require("node:test");
const assert = require("node:assert");

const { harness } = require("./gateway-supervisor-test-helpers");

const SPAWNED_PID = 1234;

// netstat names our spawned child as the only holder, or fails every run when
// `state.netstatDown`; command reads fail, so the verdict rests on the
// own-child rule.
const state = { netstatDown: false, onNetstat: null };
function execFileFn(file, _args, _options, callback) {
  const tool = String(file).toLowerCase();
  if (tool.includes("netstat") && state.netstatDown) {
    callback(Object.assign(new Error("Command failed: netstat.exe -ano"), { killed: true }));
    return;
  }
  if (tool.includes("netstat")) {
    if (state.onNetstat) state.onNetstat();
    callback(null, `  TCP    127.0.0.1:5476         0.0.0.0:0              LISTENING       ${SPAWNED_PID}\r\n`, "");
    return;
  }
  callback(Object.assign(new Error(`Command failed: ${file}`), { killed: true }));
}

function windowsHarness(initial) {
  const box = { loginHost: initial };
  state.box = box;
  return harness({
    execFileFn,
    processRef: {
      platform: "win32",
      arch: "x64",
      env: { KIROCREW_HOME: "/virtual/kirocrew-home" },
      resourcesPath: "/virtual/resources",
      kill() { throw new Error("no such process"); },
    },
    fsMod: {
      constants: { X_OK: 1 },
      mkdirSync() {},
      accessSync() {
        const error = new Error("not found");
        error.code = "ENOENT";
        throw error;
      },
      existsSync() { return false; },
      openSync() { return 41; },
      closeSync() {},
      readFileSync(file) {
        if (box.loginHost !== null && String(file).endsWith("gateway-5476.login-host")) return box.loginHost;
        const error = new Error(`ENOENT: ${file}`);
        error.code = "ENOENT";
        throw error;
      },
    },
  });
}

test("probePrimaryPortOwner: our gateway that reports another holder on its other family is not ours", async () => {
  const { supervisor } = windowsHarness("127.0.0.1\n");
  assert.strictEqual(await supervisor.start(), true);
  assert.strictEqual(await supervisor.probePrimaryPortOwner(), "foreign");
  assert.strictEqual(await supervisor.ownsLocalListener(), false);
});

test("probePrimaryPortOwner: our gateway with no such record stays ours", async () => {
  const { supervisor } = windowsHarness(null);
  assert.strictEqual(await supervisor.start(), true);
  assert.strictEqual(await supervisor.probePrimaryPortOwner(), "kirocrew");
});

test("probePrimaryPortOwner: the record decides even when the pid probe cannot run", async () => {
  state.netstatDown = true;
  try {
    const shared = windowsHarness("127.0.0.1\n").supervisor;
    assert.strictEqual(await shared.probePrimaryPortOwner(), "foreign");
    const plain = windowsHarness(null).supervisor;
    assert.strictEqual(await plain.probePrimaryPortOwner(), "unknown");
  } finally {
    state.netstatDown = false;
  }
});

test("probePrimaryPortOwner: a listener lost while the pid probe runs is not ours", async () => {
  const { supervisor } = windowsHarness(null);
  assert.strictEqual(await supervisor.start(), true);
  const box = state.box;
  state.onNetstat = () => { box.loginHost = "127.0.0.1\n"; };
  try {
    assert.strictEqual(await supervisor.probePrimaryPortOwner(), "foreign");
  } finally {
    state.onNetstat = null;
  }
});
