const { readFileSync: readSource } = require("./source-with-owners");
const { test } = require("node:test");
const assert = require("node:assert");
const { createLivenessMonitor, RESUME_GRACE_MS } = require("../gateway-liveness");

// Drive tick() directly with a stubbed probe — no timers, fully deterministic.
function harness({ results, failureThreshold, isWindowAlive = () => true } = {}) {
  let i = 0;
  const events = [];
  const m = createLivenessMonitor({
    // results[i] === true => probe resolves (alive); false => rejects (unresponsive)
    probe: () => (results[Math.min(i++, results.length - 1)]
      ? Promise.resolve()
      : Promise.reject(new Error("unresponsive"))),
    onUnresponsive: () => events.push("unresponsive"),
    onRecovered: () => events.push("recovered"),
    isWindowAlive,
    failureThreshold,
    log: () => {},
  });
  return { m, events };
}

test("healthy backend never fires recovery", async () => {
  const { m, events } = harness({ results: [true, true, true, true, true] });
  for (let k = 0; k < 5; k++) await m.tick();
  assert.deepStrictEqual(events, []);
  assert.strictEqual(m.getState().consecutiveFailures, 0);
});

test("fires onUnresponsive after threshold consecutive failures", async () => {
  const { m, events } = harness({ results: [false, false, false, false], failureThreshold: 3 });
  await m.tick(); // 1
  await m.tick(); // 2
  assert.deepStrictEqual(events, []);
  await m.tick(); // 3 -> trips
  assert.deepStrictEqual(events, ["unresponsive"]);
});

test("onUnresponsive fires exactly once per episode (debounced)", async () => {
  const { m, events } = harness({ results: [false, false, false, false, false, false], failureThreshold: 3 });
  for (let k = 0; k < 6; k++) await m.tick();
  assert.deepStrictEqual(events, ["unresponsive"]);
  // Once fired, further ticks are no-ops until stop()/start().
  assert.strictEqual(m.getState().fired, true);
});

test("a single failure then recovery does not fire, and emits recovered", async () => {
  const { m, events } = harness({ results: [false, false, true], failureThreshold: 3 });
  await m.tick(); // fail 1
  await m.tick(); // fail 2
  await m.tick(); // recover before threshold
  assert.deepStrictEqual(events, ["recovered"]);
  assert.strictEqual(m.getState().consecutiveFailures, 0);
});

test("the default threshold rides out a five-miss stall and trips once on the sixth", async () => {
  // A gateway busy with its startup work misses several probes and then answers.
  const stalled = harness({ results: [false, false, false, false, false, true] });
  for (let k = 0; k < 6; k++) await stalled.m.tick();
  assert.deepStrictEqual(stalled.events, ["recovered"]);

  const wedged = harness({ results: [false] });
  for (let k = 0; k < 5; k++) await wedged.m.tick();
  assert.deepStrictEqual(wedged.events, []);
  await wedged.m.tick();
  assert.deepStrictEqual(wedged.events, ["unresponsive"]);
  await wedged.m.tick();
  assert.deepStrictEqual(wedged.events, ["unresponsive"]);
});

test("failure counter resets after an intermittent success", async () => {
  // fail, fail, ok (reset), fail, fail -> still only 2 in a row, no fire
  const { m, events } = harness({ results: [false, false, true, false, false], failureThreshold: 3 });
  for (let k = 0; k < 5; k++) await m.tick();
  assert.deepStrictEqual(events, ["recovered"]);
});

test("stops itself when the window is gone", async () => {
  let alive = true;
  const m = createLivenessMonitor({
    probe: () => Promise.reject(new Error("x")),
    onUnresponsive: () => { throw new Error("should not fire after window close"); },
    isWindowAlive: () => alive,
    failureThreshold: 1,
    log: () => {},
  });
  m.start();
  alive = false;
  await m.tick(); // observes dead window -> stop(), no fire
  assert.strictEqual(m.getState().running, false);
});

test("start/stop lifecycle is idempotent and uses injected timers", () => {
  let id = 0;
  const cleared = [];
  const m = createLivenessMonitor({
    probe: () => Promise.resolve(),
    onUnresponsive: () => {},
    setIntervalFn: () => ++id,
    clearIntervalFn: (h) => cleared.push(h),
    intervalMs: 5,
  });
  m.start();
  assert.strictEqual(m.getState().running, true);
  const firstId = id;
  m.start(); // idempotent — no second timer
  assert.strictEqual(id, firstId);
  m.stop();
  assert.deepStrictEqual(cleared, [firstId]);
  assert.strictEqual(m.getState().running, false);
});

test("restart after firing re-arms for a new episode", async () => {
  const { m, events } = harness({ results: [false, false, false], failureThreshold: 3 });
  await m.tick();
  await m.tick();
  await m.tick();
  assert.deepStrictEqual(events, ["unresponsive"]);
  m.start(); // fresh episode
  assert.strictEqual(m.getState().fired, false);
  assert.strictEqual(m.getState().consecutiveFailures, 0);
  m.stop();
});

test("a probe still outstanding when the monitor stops is dropped, not read as a wedge", async () => {
  // A caller stops the monitor and then stops the gateway on purpose: the
  // probe that was already in flight fails because of that stop, and must not
  // trip recovery on the gateway being stopped.
  const events = [];
  let rejectProbe;
  let probes = 0;
  const m = createLivenessMonitor({
    probe: () => {
      probes += 1;
      if (probes < 3) return Promise.reject(new Error("unresponsive"));
      return new Promise((_resolve, reject) => { rejectProbe = reject; });
    },
    onUnresponsive: () => events.push("unresponsive"),
    onRecovered: () => events.push("recovered"),
    failureThreshold: 3,
    log: () => {},
  });
  await m.tick(); // 1
  await m.tick(); // 2
  const third = m.tick(); // outstanding
  m.stop();
  rejectProbe(new Error("connection refused"));
  await third;
  assert.deepStrictEqual(events, []);
  assert.strictEqual(m.getState().fired, false);
  assert.strictEqual(m.getState().consecutiveFailures, 2, "the dropped probe is not counted");
});

test("a probe that resolves after the monitor stops emits nothing", async () => {
  const events = [];
  let resolveProbe;
  let probes = 0;
  const m = createLivenessMonitor({
    probe: () => {
      probes += 1;
      if (probes < 2) return Promise.reject(new Error("unresponsive"));
      return new Promise((resolve) => { resolveProbe = resolve; });
    },
    onUnresponsive: () => events.push("unresponsive"),
    onRecovered: () => events.push("recovered"),
    failureThreshold: 3,
    log: () => {},
  });
  await m.tick(); // 1 failure
  const second = m.tick();
  m.stop();
  resolveProbe();
  await second;
  assert.deepStrictEqual(events, []);
});

// ---------------------------------------------------------------------------
// The probe the monitor polls WITH. Field report (Windows desktop, 0.6.x): a
// gateway whose event loop lagged 1-9s under a full test run answered every
// request, and was still force-killed — three 2s probes in a row timed out
// (log: `backend probe failed (1/3) … (3/3) … force-killing wedged gateway`),
// orphaning six subagents. The probe gets its own budget; the boot poll keeps
// its 2s because a slow answer there only means "poll again".
// ---------------------------------------------------------------------------

const { EventEmitter } = require("node:events");
const { createBackendProbe, LIVENESS_PROBE_TIMEOUT_MS } = require("../gateway-liveness");

// An http fake that records the options each GET is made with and lets the
// test decide how the request ends: answer(status), error(), or timeout().
function recordingHttp() {
  const calls = [];
  return {
    calls,
    get(url, options, callback) {
      const req = new EventEmitter();
      req.destroyed = false;
      req.destroy = () => { req.destroyed = true; };
      const call = {
        url,
        options,
        req,
        answer(statusCode) {
          const res = new EventEmitter();
          res.statusCode = statusCode;
          res.resumed = false;
          res.resume = () => { res.resumed = true; };
          callback(res);
          return res;
        },
        error() { req.emit("error", new Error("connection refused")); },
        timeout() { req.emit("timeout"); },
      };
      calls.push(call);
      return req;
    },
  };
}

test("the post-handoff probe waits longer than the boot poll before counting a miss", () => {
  // The boot poll's 2s is the number this must NOT be: a loop blocked 2-9s by
  // disk I/O still answers, and killing it orphans every subagent for nothing.
  assert.ok(LIVENESS_PROBE_TIMEOUT_MS > 2000, `budget ${LIVENESS_PROBE_TIMEOUT_MS}ms must exceed the 2s boot poll`);
  // …and no longer than one poll interval, so the next tick never finds it
  // still in flight and skips its count.
  assert.ok(LIVENESS_PROBE_TIMEOUT_MS <= 10_000, "one probe must not outlast the poll interval");
  const httpMod = recordingHttp();
  const probe = createBackendProbe({ httpMod, url: "http://localhost:5476/api/status" });
  void probe();
  assert.strictEqual(httpMod.calls.length, 1);
  assert.strictEqual(httpMod.calls[0].url, "http://localhost:5476/api/status");
  assert.deepStrictEqual(httpMod.calls[0].options, { timeout: LIVENESS_PROBE_TIMEOUT_MS });
});

test("the probe resolves on any non-5xx answer and drains the body", async () => {
  const httpMod = recordingHttp();
  const probe = createBackendProbe({ httpMod, url: "http://localhost:5476/api/status" });
  const pending = probe();
  const res = httpMod.calls[0].answer(200);
  await pending;
  assert.strictEqual(res.resumed, true, "the body is drained so the socket is released");
  const auth = probe();
  httpMod.calls[1].answer(401); // an auth wall still proves the loop is turning
  await auth;
});

test("the probe rejects on a 5xx, a connection error, and a timeout — destroying the timed-out request", async () => {
  const httpMod = recordingHttp();
  const probe = createBackendProbe({ httpMod, url: "http://localhost:5476/api/status", timeoutMs: 1234 });

  const fiveHundred = probe();
  httpMod.calls[0].answer(503);
  await assert.rejects(fiveHundred, /status 503/);

  const refused = probe();
  httpMod.calls[1].error();
  await assert.rejects(refused, /connection refused/);

  const silent = probe();
  assert.deepStrictEqual(httpMod.calls[2].options, { timeout: 1234 }, "the override reaches the request");
  httpMod.calls[2].timeout();
  await assert.rejects(silent, /no answer in 1234ms/);
  assert.strictEqual(httpMod.calls[2].req.destroyed, true, "a timed-out request must not linger");
});

test("the supervisor polls liveness with the wider probe, not the boot poll's checkBackend", () => {
  // A source-shape contract, like shell-contract.test.js: the fix is one line
  // in startLivenessMonitor, and a refactor that reverts it to checkBackend()
  // would silently reintroduce the 2s budget.
  const fs = require("node:fs");
  const path = require("node:path");
  const source = readSource(path.join(__dirname, "..", "gateway-supervisor.js"), "utf8");
  const start = source.indexOf("function startLivenessMonitor(");
  assert.ok(start >= 0, "startLivenessMonitor exists");
  const body = source.slice(start, source.indexOf("livenessMonitor.start();", start));
  assert.match(body, /probe:\s*createBackendProbe\(\{\s*httpMod:\s*http,\s*url:\s*HEALTH_URL\s*\}\)/);
  assert.doesNotMatch(body, /probe:\s*\(\)\s*=>\s*checkBackend\(/);
});

// A host suspend, on an injected wall clock: each planned probe holds for
// `heldMs` before it settles. A probe in flight when the host sleeps fails on
// wake, so its rejection lands the whole sleep after it started.
function suspendHarness(plan) {
  const clock = { t: 0 };
  const events = [];
  const m = createLivenessMonitor({
    probe: () => {
      const { ok, heldMs } = plan.shift();
      clock.t += heldMs;
      return ok ? Promise.resolve() : Promise.reject(new Error("unresponsive"));
    },
    onUnresponsive: () => events.push("unresponsive"),
    now: () => clock.t,
    failureThreshold: 3,
    intervalMs: 10_000,
    log: () => {},
  });
  return { m, events, clock };
}

const slept = { ok: false, heldMs: 600_000 }; // in flight through a 10-minute sleep
const timedOut = { ok: false, heldMs: 8_000 }; // failed at the probe's own budget

test("a probe failure held across a host suspend is not counted", async () => {
  const { m, events } = suspendHarness([slept, slept, slept]);
  for (let k = 0; k < 3; k++) await m.tick();
  assert.deepStrictEqual(events, []);
  assert.strictEqual(m.getState().consecutiveFailures, 0);
});

test("a real hang still trips on its third failure", async () => {
  const { m, events } = suspendHarness([timedOut, timedOut, timedOut]);
  await m.tick();
  await m.tick();
  assert.deepStrictEqual(events, []);
  await m.tick();
  assert.deepStrictEqual(events, ["unresponsive"]);
});

test("a suspend neither counts nor resets a run of real failures", async () => {
  const { m, events, clock } = suspendHarness([
    timedOut, timedOut, slept, ...Array(9).fill(timedOut),
  ]);
  for (let k = 0; k < 3; k++) await m.tick();
  assert.deepStrictEqual(events, []);
  assert.strictEqual(m.getState().consecutiveFailures, 2);
  for (let k = 0; k < 8; k++) {
    clock.t += 2_000;
    await m.tick();
  }
  assert.deepStrictEqual(events, []);
  assert.strictEqual(m.getState().consecutiveFailures, 2);
  clock.t += 2_000;
  await m.tick(); // the preserved run trips once the 90 s grace ends
  assert.deepStrictEqual(events, ["unresponsive"]);
});

test("a probe held across sleep starts grace without powerMonitor events", async () => {
  const { m, events, clock } = suspendHarness([slept, timedOut, timedOut, timedOut]);
  await m.tick();
  for (let k = 0; k < 3; k++) {
    clock.t += 2_000; // 8 s probe plus 2 s idle: starts one interval apart
    await m.tick();
  }
  assert.deepStrictEqual(events, []);
  assert.strictEqual(m.getState().consecutiveFailures, 0);
});

test("a probe that answers after a sleep still starts the grace", async () => {
  const sleptOk = { ok: true, heldMs: 600_000 }; // answered right after the wake
  const { m, events, clock } = suspendHarness([sleptOk, timedOut, timedOut, timedOut]);
  await m.tick();
  for (let k = 0; k < 3; k++) {
    clock.t += 2_000;
    await m.tick();
  }
  assert.deepStrictEqual(events, []);
  assert.strictEqual(m.getState().consecutiveFailures, 0);
});

test("a failure is read as a suspend only past two intervals", async () => {
  const atBound = { ok: false, heldMs: 20_000 };
  const pastBound = { ok: false, heldMs: 20_001 };
  const { m } = suspendHarness([atBound, pastBound]);
  await m.tick();
  assert.strictEqual(m.getState().consecutiveFailures, 1);
  await m.tick();
  assert.strictEqual(m.getState().consecutiveFailures, 1);
});

// After a wake the gateway can stay slow for tens of seconds without being
// wedged. Each probe here fails at its own 8 s budget, never across the
// sleep, so only the resume grace can spare it. `clock.t` is the wall clock.
function resumeHarness() {
  const clock = { t: 0 };
  const events = [];
  const m = createLivenessMonitor({
    probe: () => {
      clock.t += 8_000;
      return Promise.reject(new Error("unresponsive"));
    },
    onUnresponsive: () => events.push("unresponsive"),
    now: () => clock.t,
    intervalMs: 10_000,
    // Pinned: the cases count three failures, below the shipped default.
    failureThreshold: 3,
    log: () => {},
  });
  // One interval between ticks: the probe took 8 s, the timer waits 2 s more.
  const tickAfter = async (gapMs = 2_000) => { clock.t += gapMs; await m.tick(); };
  return { m, events, clock, tickAfter };
}

test("failures right after a powerMonitor resume are not counted", async () => {
  const { m, events, tickAfter } = resumeHarness();
  m.noteResume();
  for (let k = 0; k < 3; k++) await tickAfter();
  assert.deepStrictEqual(events, []);
  assert.strictEqual(m.getState().consecutiveFailures, 0);
});

test("a gap between ticks reads as a sleep and starts the grace", async () => {
  const { m, events, tickAfter } = resumeHarness();
  await tickAfter(); // ran before the sleep: one real failure
  assert.strictEqual(m.getState().consecutiveFailures, 1);
  await tickAfter(420_000); // first tick after a 7-minute sleep
  await tickAfter();
  await tickAfter();
  assert.deepStrictEqual(events, []);
  assert.strictEqual(m.getState().consecutiveFailures, 1);
});

test("a backend still failing once the grace ends trips as usual", async () => {
  const { m, events, clock, tickAfter } = resumeHarness();
  m.noteResume();
  for (let k = 0; k < 3; k++) await tickAfter(); // inside the grace
  assert.deepStrictEqual(events, []);
  assert.strictEqual(m.getState().consecutiveFailures, 0);
  // Keep ticking one interval apart until the next probe settles past the grace.
  while (clock.t < RESUME_GRACE_MS - 10_000) await tickAfter();
  assert.deepStrictEqual(events, []);
  assert.strictEqual(m.getState().consecutiveFailures, 0);
  for (let k = 0; k < 3; k++) await tickAfter();
  assert.deepStrictEqual(events, ["unresponsive"]);
});

test("ticks one interval apart are not a sleep", async () => {
  const { m, events, tickAfter } = resumeHarness();
  for (let k = 0; k < 3; k++) await tickAfter();
  assert.deepStrictEqual(events, ["unresponsive"]);
  assert.strictEqual(m.getState().consecutiveFailures, 3);
});
