"use strict";
const { test } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const { execFileSync } = require("node:child_process");
const os = require("node:os");
const path = require("node:path");
const { createLivenessMonitor, createBackendProbe } = require("../gateway-liveness");
const { createStallDeadlineReader, DEADLINE_MARGIN_MS } = require("../gateway-stall-deadline");

const PID = 4242;
const NOW = 1_800_000_000_000;

function dumpText(pid, due) {
  return "# KiroCrew loop-stall crash dump — opened 20261222T100000Z version=1 install=/x\n" // brand-ok
    + `# PID: ${pid} @ host/pid:[1] start=9\n`
    + `# If thread stacks appear below, the event loop wedged and faulthandler fired. alarm-due=${due}\n\n`;
}

function reader(t, files, { childPid = PID, ...deps } = {}) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "stall-deadline-"));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  const dir = path.join(home, "logs", "crash-dumps");
  if (files) {
    fs.mkdirSync(dir, { recursive: true });
    for (const [name, text] of Object.entries(files)) fs.writeFileSync(path.join(dir, name), text);
  }
  const logs = [];
  const hasTime = createStallDeadlineReader({
    fs, path, home, childPid: () => childPid, log: (m) => logs.push(m), now: () => NOW, ...deps,
  });
  return { hasTime, logs, dir };
}

const at = (offsetMs) => String((NOW + offsetMs) / 1000);
const only = (pid, due) => ({ "loopstall-20261222T100000Z.txt": dumpText(pid, due) });

test("a deadline still ahead, or passed by no more than the margin, gives the gateway time", async (t) => {
  assert.strictEqual(await reader(t, only(PID, at(20_000))).hasTime(), true);
  assert.strictEqual(await reader(t, only(PID, at(-DEADLINE_MARGIN_MS))).hasTime(), true);
});

for (const [name, files, opts, said] of [
  ["a deadline passed by more than the margin", only(PID, at(-DEADLINE_MARGIN_MS - 1000)), {}, /passed 16s ago/],
  ["another gateway's file", only(PID + 1, at(20_000)), {}, /none of 1 dump files is for gateway pid 4242/],
  ["no alarm armed", only(PID, "----------"), {}, /no stall deadline armed/],
  ["no dump directory", null, {}, /no stall deadline to read/],
  ["an empty dump directory", {}, {}, /none of 0 dump files/],
]) {
  test(`${name} gives no time and says why`, async (t) => {
    const { hasTime, logs } = reader(t, files, opts);
    assert.strictEqual(await hasTime(), false);
    assert.match(logs.join("\n"), said);
  });
}

test("a pipe under a dump's name gives no time and does not hold the monitor", {
  skip: process.platform === "win32" && "no named pipes in the file system", timeout: 10_000,
}, async (t) => {
  let pipe;
  // Before the folder goes: lets go of a reader that did block, so a failure ends the run.
  t.after(() => fs.closeSync(fs.openSync(pipe, "r+")));
  const { hasTime, logs, dir } = reader(t, {});
  pipe = path.join(dir, "loopstall-20261222T100000Z.txt");
  execFileSync("mkfifo", [pipe]);
  assert.strictEqual(await hasTime(), false);
  assert.match(logs.join("\n"), /not a regular file/);
});

test("a link under a dump's name is not followed", {
  skip: process.platform === "win32" && "links need a privilege there",
}, async (t) => {
  const { hasTime, dir } = reader(t, { "elsewhere.txt": dumpText(PID, at(20_000)) });
  fs.symlinkSync(path.join(dir, "elsewhere.txt"), path.join(dir, "loopstall-20261222T100000Z.txt"));
  assert.strictEqual(await hasTime(), false);
});

test("a gateway this app did not spawn is not asked about", async (t) => {
  const { hasTime, logs } = reader(t, only(PID, at(20_000)), { childPid: null });
  assert.strictEqual(await hasTime(), false);
  assert.deepStrictEqual(logs, []);
});

test("the gateway's newest file decides, so a restart in place is read from its own file", async (t) => {
  const { hasTime } = reader(t, {
    "loopstall-20261222T100000Z.txt": dumpText(PID, at(20_000)),
    "loopstall-20261222T110000Z.txt": dumpText(PID, at(-60_000)),
    "last-healthy-boot": "x",
  });
  assert.strictEqual(await hasTime(), false);
});

test("a newer file of another gateway on the same data home does not hide the deadline", async (t) => {
  const { hasTime } = reader(t, {
    ...only(PID, at(20_000)),
    "loopstall-20261222T110000Z.txt": dumpText(PID + 1, at(-60_000)),
    "loopstall-20261222T120000Z.txt": "",
  });
  assert.strictEqual(await hasTime(), true);
});

test("a dump folder that never answers gives no time instead of holding the monitor", { timeout: 10_000 }, async (t) => {
  const { hasTime, logs } = reader(t, null, {
    fs: { ...fs, promises: { ...fs.promises, readdir: () => new Promise(() => {}) } },
    setTimeoutFn: (fn) => { queueMicrotask(fn); },
  });
  assert.strictEqual(await hasTime(), false);
  assert.match(logs.join("\n"), /does not answer/);
});

function monitor({ error, hasTime }) {
  const events = [];
  let answer = null;
  const m = createLivenessMonitor({
    probe: () => (answer ? Promise.resolve() : Promise.reject(error)),
    gatewayHasTime: async () => { events.push("asked"); return hasTime(); },
    onUnresponsive: () => events.push("unresponsive"),
    onRecovered: () => events.push("recovered"),
    log: (message) => { if (/waiting/.test(message)) events.push("logged"); },
  });
  return {
    m, events, recover: () => { answer = true; },
    ticks: async (n) => { for (let i = 0; i < n; i++) await m.tick(); },
  };
}
const timedOut = () => Object.assign(new Error("no answer"), { timedOut: true });

test("a slow gateway with time left is kept past six misses and recovers", async () => {
  const run = monitor({ error: timedOut(), hasTime: () => true });
  await run.ticks(12);
  assert.ok(!run.events.includes("unresponsive"));
  assert.strictEqual(run.events.filter((e) => e === "logged").length, 1);
  run.recover();
  await run.ticks(1);
  assert.strictEqual(run.events.at(-1), "recovered");
});

test("a stuck gateway is ended at the first miss after its time is up", async () => {
  let left = 3;
  const run = monitor({ error: timedOut(), hasTime: () => left-- > 0 });
  await run.ticks(8);
  assert.ok(!run.events.includes("unresponsive"));
  await run.ticks(1);
  assert.strictEqual(run.events.at(-1), "unresponsive");
});

test("five minutes without an answer end the gateway whatever time it has", async () => {
  const run = monitor({ error: timedOut(), hasTime: () => true });
  await run.ticks(29);
  assert.ok(!run.events.includes("unresponsive"));
  await run.ticks(1);
  assert.strictEqual(run.events.at(-1), "unresponsive");
});

test("a refused connection or a 5xx does not wait", async () => {
  for (const error of [new Error("connect ECONNREFUSED"), new Error("status 503")]) {
    const run = monitor({ error, hasTime: () => true });
    await run.ticks(6);
    assert.deepStrictEqual(run.events, ["unresponsive"]);
  }
});

test("a monitor stopped while it asks fires nothing", async () => {
  let answer;
  const run = monitor({ error: timedOut(), hasTime: () => new Promise((resolve) => { answer = resolve; }) });
  await run.ticks(5);
  const last = run.m.tick();
  while (!answer) await Promise.resolve();
  run.m.stop();
  answer(false);
  await last;
  assert.ok(!run.events.includes("unresponsive"));
});

test("only the probe's own timeout is marked as one", async () => {
  const fail = (event) => ({
    get: () => ({
      on(name, fn) { if (name === event) queueMicrotask(() => fn(new Error("refused"))); },
      destroy() {},
    }),
  });
  await assert.rejects(createBackendProbe({ httpMod: fail("timeout"), url: "u" })(), { timedOut: true });
  await assert.rejects(createBackendProbe({ httpMod: fail("error"), url: "u" })(), (e) => e.timedOut === undefined);
});
