"use strict";

// A failed handoff signals the successor and asks for the single-instance lock
// at once, while the successor can still hold it. The successor's exit is then
// the moment the lock is free, so the surviving app asks once more there.

const { EventEmitter } = require("node:events");
const path = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert/strict");

const { createSuccessorHandoff } = require("../runtime/gateway/successor-handoff");

const PORT = 5476;
const flush = async () => {
  for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setImmediate(resolve));
};

// One lock record shared by this app ("app") and the copies it starts; a copy
// takes the lock when it starts and gives it up when it exits.
function harness() {
  const state = { holder: "app", requests: 0, quitting: false, copies: [], timers: [], failures: [], logs: [] };
  const handoff = createSuccessorHandoff({
    app: {
      releaseSingleInstanceLock() { if (state.holder === "app") state.holder = null; },
      requestSingleInstanceLock() {
        state.requests += 1;
        if (state.holder === null) state.holder = "app";
        return state.holder === "app";
      },
    },
    // Nothing ever answers on the port, so the deadline ends the handoff.
    http: {
      get() {
        const request = new EventEmitter();
        setImmediate(() => request.emit("error", new Error("ECONNREFUSED")));
        return request;
      },
    },
    spawn() {
      const copy = Object.assign(new EventEmitter(), { pid: 4242 + state.copies.length, signalled: false });
      copy.kill = () => { copy.signalled = true; return true; };
      copy.start = () => {
        if (state.holder === null) state.holder = copy;
        copy.emit("spawn");
      };
      copy.exit = () => {
        if (state.holder === copy) state.holder = null;
        copy.emit("exit", 0, null);
      };
      state.copies.push(copy);
      return copy;
    },
    processObj: { execPath: "/virtual/kirocrew", argv: ["kirocrew"], env: {} },
    path,
    dirname: "/virtual/electron",
    port: PORT,
    backendUrl: `http://localhost:${PORT}`,
    log: (line) => state.logs.push(line),
    quitting: () => state.quitting,
    mainWindow: () => null,
    sendStatus: () => {},
    getLivenessMonitor: () => null,
    setLivenessMonitor: () => {},
    setTimeoutFn: (fn, ms) => { const timer = { fn, ms }; state.timers.push(timer); return timer; },
    clearTimeoutFn: (timer) => { state.timers = state.timers.filter((other) => other !== timer); },
  });
  const begin = async () => {
    void handoff.relaunchViaConfirmedSuccessor((outcome) => state.failures.push(outcome.reason));
    await flush();
    return state.copies.at(-1);
  };
  return { state, begin };
}

// A handoff that ran into its deadline while its copy still holds the lock.
async function failedHandoff() {
  const built = harness();
  const { state } = built;
  const copy = await built.begin();
  copy.start();
  await flush();
  state.timers.reduce((a, b) => (b.ms > a.ms ? b : a)).fn();
  assert.deepEqual(state.failures, ["successor-failed"]);
  assert.equal(copy.signalled, true);
  assert.equal(state.requests, 1);
  assert.equal(state.holder, copy, "the signalled copy still holds the lock");
  return { ...built, copy };
}

test("the lock is taken back when the stopped successor exits", async () => {
  const { state, copy } = await failedHandoff();
  copy.exit();
  assert.equal(state.requests, 2);
  assert.equal(state.holder, "app");
  assert.ok(state.logs.some((line) => line.startsWith("re-took the single-instance lock")));
  assert.deepEqual(state.failures, ["successor-failed"], "the failure is reported once");
});

test("the lock is not asked for again while this app quits", async () => {
  const { state, copy } = await failedHandoff();
  state.quitting = true;
  copy.exit();
  assert.equal(state.requests, 1);
  assert.equal(state.holder, null, "the next launch finds the lock free");
});

test("a copy that ends while this app quits leaves the lock free", async () => {
  const { state, begin } = harness();
  const copy = await begin();
  copy.start();
  state.quitting = true;
  copy.exit();
  assert.deepEqual(state.failures, ["successor-failed"], "the failure is still reported");
  assert.equal(state.holder, null, "the next launch finds the lock free");
});

test("an older successor's exit leaves the lock to a newer handoff", async () => {
  const { state, begin, copy } = await failedHandoff();
  const newer = await begin();
  assert.notEqual(newer, copy);
  copy.exit();
  assert.equal(state.requests, 1);
  newer.start();
  assert.equal(state.holder, newer);
});

for (const [how, end] of [
  ["exits because the lock is taken", async (_state, newer) => { newer.exit(); }],
  ["runs into its deadline", async (state, newer) => {
    await flush();
    state.timers.reduce((a, b) => (b.ms > a.ms ? b : a)).fn();
    newer.exit();
  }],
]) {
  test(`an older successor still holding the lock gives it back after a newer one ${how}`, async () => {
    const { state, begin, copy } = await failedHandoff();
    const newer = await begin();
    newer.start();
    await end(state, newer);
    assert.deepEqual(state.failures, ["successor-failed", "successor-failed"]);
    assert.equal(state.holder, copy, "the older copy held the lock all along");
    copy.exit();
    assert.equal(state.holder, "app");
  });
}
