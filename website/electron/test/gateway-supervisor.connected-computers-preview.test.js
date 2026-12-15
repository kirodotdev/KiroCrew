"use strict";

// The desktop app's read of the connected-computers switch: asynchronous (a
// cold CLI start never holds the main thread), in the data home it hands its
// gateway, and an unknown read kept apart from an Off. Shared fakes live in
// gateway-supervisor-test-helpers.js.

const { test } = require("node:test");
const assert = require("node:assert");

const { harness } = require("./gateway-supervisor-test-helpers");

// The folder the harness hands the supervisor as its gateway's data home.
const GATEWAY_HOME = "/virtual/kirocrew-home";

function previewHarness(answer, { inheritedHome = GATEWAY_HOME, platform = "linux" } = {}) {
  const calls = [];
  const h = harness({
    processRef: {
      platform,
      arch: "x64",
      env: { KIROCREW_HOME: inheritedHome },
      resourcesPath: "/virtual/resources",
      kill() { throw new Error("process kill must not run in this harness"); },
    },
    execFileFn: (_file, args, options, callback) => {
      if (Array.isArray(args) && args[0] === "connected-computer" && args[1] === "preview") {
        calls.push(options && options.env);
        const { error = null, stdout = "" } = answer();
        queueMicrotask(() => callback(error, stdout, ""));
        return;
      }
      callback(new Error("no other command answers in this harness"));
    },
    execFileSyncFn: () => { throw new Error("the preview is never read synchronously"); },
  });
  return { ...h, calls };
}

test("the preview is read from the data home the app hands its gateway", async () => {
  const { supervisor, calls } = previewHarness(() => ({ stdout: JSON.stringify({ enabled: true, switch: true }) }), {
    inheritedHome: "/virtual/some-other-home",
  });
  assert.strictEqual(await supervisor.connectedComputersPreview(), true);
  assert.strictEqual(calls[0].KIROCREW_HOME, GATEWAY_HOME);
});

test("the read returns before the query answers, so it never holds the main thread", () => {
  const { supervisor } = previewHarness(() => ({ stdout: JSON.stringify({ switch: true }) }));
  assert.ok(supervisor.connectedComputersPreview() instanceof Promise);
});

test("an authoritative off reads as false", async () => {
  const { supervisor } = previewHarness(() => ({ stdout: JSON.stringify({ enabled: false, switch: false }) }));
  assert.strictEqual(await supervisor.connectedComputersPreview(), false);
});

test("a switch that is on but not enabled starts no host and is not an Off", async () => {
  // `enabled` is the authority that admits new work; `switch` alone never does.
  const { supervisor } = previewHarness(() => ({ stdout: JSON.stringify({ enabled: false, switch: true }) }));
  assert.strictEqual(await supervisor.connectedComputersPreview(), null);
});

test("an unreadable configuration reads as unknown, never as an Off", async () => {
  const { supervisor } = previewHarness(() => ({ stdout: JSON.stringify({ enabled: false, switch: null }) }));
  assert.strictEqual(await supervisor.connectedComputersPreview(), null);
});

test("a failed or timed-out query reads as unknown, never as an Off", async () => {
  const { supervisor } = previewHarness(() => ({ error: new Error("ETIMEDOUT") }));
  assert.strictEqual(await supervisor.connectedComputersPreview(), null);
});

test("an answer that is not JSON reads as unknown", async () => {
  const { supervisor } = previewHarness(() => ({ stdout: "not json" }));
  assert.strictEqual(await supervisor.connectedComputersPreview(), null);
});

test("on a system with no sharing plan nothing runs and the switch reads off", async () => {
  const { supervisor, calls } = previewHarness(() => ({ stdout: "{}" }), { platform: "freebsd" });
  assert.strictEqual(await supervisor.connectedComputersPreview(), false);
  assert.strictEqual(calls.length, 0);
});
