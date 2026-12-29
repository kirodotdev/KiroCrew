// A managed update apply logs the command's pid when it starts and its outcome,
// run time and output size when it ends, never the output text; a timeout reads
// as a timeout, not as "exited 1"; a check run logs nothing (#36690).
const { test } = require("node:test");
const assert = require("node:assert");
const { EventEmitter } = require("node:events");
const cp = require("node:child_process");
const fs = require("node:fs");

const { createManagedExec } = require("../runtime/update/managed-exec");
const { runArmedApply } = require("../runtime/update/armed-apply");

function recordingLog() {
  const lines = [];
  return { lines, log: { info: (m) => lines.push(String(m)), error: (m) => lines.push(String(m)) } };
}

function execFor(updateCommand, log, checkCommand = "") {
  return createManagedExec({ managed: { updateCommand, checkCommand }, managedPath: () => process.env.PATH, log });
}

test("a failed apply logs its pid at start and its exit, run time and output size at the end", async () => {
  const { lines, log } = recordingLog();
  // The secret-shaped text must reach the buffer but never the log.
  const exec = execFor("echo PROBE-SECRET-token=abc123 && exit 3", log);
  const result = await runArmedApply({ exec, version: "9.9.9", log });

  assert.deepStrictEqual(result, { ok: false, message: "managed update command exited 3" });
  const start = lines.find((l) => l.startsWith("[update] managed update command started (pid "));
  assert.ok(start, lines.join("\n"));
  const pid = start.slice("[update] managed update command started (pid ".length, -1);
  assert.ok(Number.isInteger(Number(pid)) && Number(pid) > 0, start);
  const end = lines.find((l) => l.startsWith("[update] managed update command ended: exit 3, ran "));
  assert.ok(end, lines.join("\n"));
  assert.ok(end.endsWith(" bytes of output") && !end.includes(" 0 bytes"), end);
  for (const line of lines) {
    assert.ok(!line.includes("PROBE-SECRET") && !line.includes("abc123"), line);
  }
});

test("a timeout kill is logged and reported as a timeout, never as exited 1", async (t) => {
  const orig = cp.spawn;
  const origExecFile = cp.execFile;
  t.after(() => { cp.spawn = orig; cp.execFile = origExecFile; });
  // On a Windows host the timeout runs taskkill; never let it reach a real
  // pid. A failed taskkill is logged and falls back to child.kill() below.
  cp.execFile = (file, args, opts, cb) => setImmediate(() => cb(Object.assign(new Error("taskkill stubbed"), { code: 1 })));
  // A child that never exits on its own: only the timeout's kill closes it.
  cp.spawn = () => {
    const child = new EventEmitter();
    child.pid = 4242;
    child.stdout = new EventEmitter();
    child.stderr = new EventEmitter();
    child.kill = () => setImmediate(() => child.emit("close", null, "SIGTERM"));
    return child;
  };
  const { lines, log } = recordingLog();
  const exec = execFor("pkgtool update", log);
  const r = await exec.runManagedCommand("pkgtool update", { timeout: 1, label: "update command" });
  assert.strictEqual(r.timedOut, true);
  assert.strictEqual(r.failed, true);
  const fallback = process.platform === "win32" ? ["[update] managed command tree kill failed: 1; single kill used"] : [];
  assert.deepStrictEqual(lines.slice(0, 1 + fallback.length), ["[update] managed update command started (pid 4242)", ...fallback]);
  const ended = lines[1 + fallback.length];
  assert.ok(ended.startsWith("[update] managed update command ended: timed out after 1 ms, ran "), ended);
  assert.ok(!lines.join("\n").includes("exit 1"), lines.join("\n"));

  const fakeExec = { ...exec, runUpdateCommand: async () => r };
  const applied = await runArmedApply({ exec: fakeExec, version: "9.9.9", log });
  assert.strictEqual(applied.ok, false);
  assert.strictEqual(applied.message, "managed update command timed out after 30 minutes");
});

// On Windows the child is cmd.exe: killing it alone leaves the command it
// started running and holding the pipes, so the timeout must end the tree.
function asWindows(t) {
  const desc = Object.getOwnPropertyDescriptor(process, "platform");
  Object.defineProperty(process, "platform", { ...desc, value: "win32" });
  t.after(() => Object.defineProperty(process, "platform", desc));
}

function fakeWindowsChild(pid) {
  const child = new EventEmitter();
  child.pid = pid;
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.killed = false;
  child.kill = () => { child.killed = true; setImmediate(() => child.emit("close", 1, null)); };
  return child;
}

test("on Windows a timeout ends the command's whole process tree with taskkill", { timeout: 5_000 }, async (t) => {
  const origSpawn = cp.spawn;
  const origExecFile = cp.execFile;
  t.after(() => { cp.spawn = origSpawn; cp.execFile = origExecFile; });
  asWindows(t);
  const child = fakeWindowsChild(4245);
  cp.spawn = () => child;
  const calls = [];
  cp.execFile = (file, args, opts, cb) => {
    calls.push({ file, args });
    // taskkill /T ends cmd.exe and the command under it; the pipes then close.
    setImmediate(() => { child.emit("close", 1, null); cb(null, "", ""); });
  };
  const { lines, log } = recordingLog();
  const exec = execFor("pkgtool update", log);
  const r = await exec.runManagedCommand("pkgtool update", { timeout: 1, label: "update command" });
  assert.strictEqual(calls.length, 1);
  assert.match(calls[0].file, /\\System32\\taskkill\.exe$/i);
  assert.deepStrictEqual(calls[0].args, ["/T", "/F", "/PID", "4245"]);
  assert.strictEqual(child.killed, false, "the tree kill replaces the single cmd.exe kill");
  assert.ok(!lines.some((l) => l.includes("tree kill failed")), lines.join("\n"));
  assert.deepStrictEqual({ timedOut: r.timedOut, failed: r.failed }, { timedOut: true, failed: true });
});

// The shell and taskkill sit under the Windows directory the kernel names,
// never under a SystemRoot the user's own environment points elsewhere.
test("on Windows the shell and taskkill ignore a planted SystemRoot", { timeout: 5_000 }, async (t) => {
  const origSpawn = cp.spawn;
  const origExecFile = cp.execFile;
  const origRoot = process.env.SYSTEMROOT;
  t.after(() => {
    cp.spawn = origSpawn;
    cp.execFile = origExecFile;
    if (origRoot === undefined) delete process.env.SYSTEMROOT;
    else process.env.SYSTEMROOT = origRoot;
  });
  asWindows(t);
  // Spelled as a SYSTEM process carries it: the name's case must not matter.
  process.env.SYSTEMROOT = "C:\\Planted";
  const realpath = fs.realpathSync.native;
  t.mock.method(fs.realpathSync, "native",
    (p) => (p === "\\\\?\\GLOBALROOT\\SystemRoot" ? "\\\\?\\D:\\Windows" : realpath(p)));
  const child = fakeWindowsChild(4247);
  const shells = [];
  cp.spawn = (command, opts) => { shells.push(opts.shell); return child; };
  const killers = [];
  cp.execFile = (file, args, opts, cb) => {
    const roots = Object.entries(opts.env ?? {}).filter(([k]) => k.toLowerCase() === "systemroot");
    killers.push({ file, roots });
    setImmediate(() => { child.emit("close", 1, null); cb(null, "", ""); });
  };
  const { log } = recordingLog();
  await execFor("pkgtool update", log).runManagedCommand("pkgtool update", { timeout: 1 });
  assert.deepStrictEqual(shells, ["D:\\Windows\\System32\\cmd.exe"]);
  assert.deepStrictEqual(killers, [
    { file: "D:\\Windows\\System32\\taskkill.exe", roots: [["SystemRoot", "D:\\Windows"]] },
  ]);
});

// Records the lines logged by the time the fallback kill runs.
function linesAtKill(child, lines) {
  const seen = { atKill: null };
  const kill = child.kill;
  child.kill = () => { seen.atKill = [...lines]; kill(); };
  return seen;
}

test("on Windows a taskkill that fails logs its exit code, then kills the child", { timeout: 5_000 }, async (t) => {
  const origSpawn = cp.spawn;
  const origExecFile = cp.execFile;
  t.after(() => { cp.spawn = origSpawn; cp.execFile = origExecFile; });
  asWindows(t);
  const child = fakeWindowsChild(4246);
  cp.spawn = () => child;
  // execFile's error for a non-zero exit: the message names the path and
  // carries taskkill's output; only the exit code may reach the log.
  const failed = Object.assign(
    new Error("Command failed: C:\\Windows\\System32\\taskkill.exe /T /F /PID 4246\nERROR: The process \"4246\" not found."),
    { code: 128, signal: null },
  );
  cp.execFile = (file, args, opts, cb) => setImmediate(() => cb(failed));
  const { lines, log } = recordingLog();
  const seen = linesAtKill(child, lines);
  const exec = execFor("pkgtool update", log);
  const r = await exec.runManagedCommand("pkgtool update", { timeout: 1, label: "update command" });
  assert.strictEqual(child.killed, true);
  assert.strictEqual(r.timedOut, true);
  assert.deepStrictEqual(seen.atKill, [
    "[update] managed update command started (pid 4246)",
    "[update] managed command tree kill failed: 128; single kill used",
  ]);
  assert.strictEqual(lines.filter((l) => l.includes("tree kill failed")).length, 1, lines.join("\n"));
});

test("on Windows a taskkill that throws on spawn logs the error code, then kills the child", { timeout: 5_000 }, async (t) => {
  const origSpawn = cp.spawn;
  const origExecFile = cp.execFile;
  t.after(() => { cp.spawn = origSpawn; cp.execFile = origExecFile; });
  asWindows(t);
  const child = fakeWindowsChild(4247);
  cp.spawn = () => child;
  cp.execFile = () => { throw Object.assign(new Error("spawn C:\\Windows\\System32\\taskkill.exe ENOENT"), { code: "ENOENT" }); };
  const { lines, log } = recordingLog();
  const seen = linesAtKill(child, lines);
  const exec = execFor("pkgtool update", log);
  const r = await exec.runManagedCommand("pkgtool update", { timeout: 1, label: "update command" });
  assert.strictEqual(child.killed, true);
  assert.deepStrictEqual({ timedOut: r.timedOut, failed: r.failed }, { timedOut: true, failed: true });
  assert.deepStrictEqual(seen.atKill, [
    "[update] managed update command started (pid 4247)",
    "[update] managed command tree kill failed: ENOENT; single kill used",
  ]);
  assert.strictEqual(lines.filter((l) => l.includes("tree kill failed")).length, 1, lines.join("\n"));
});

test("a command that exits in time is not timed out while a helper still holds its pipes", async (t) => {
  const orig = cp.spawn;
  t.after(() => { cp.spawn = orig; });
  let killed = false;
  // The shell exits at once; its background helper keeps the pipes open, so
  // `close` arrives only after the 1 ms deadline has passed.
  cp.spawn = () => {
    const child = new EventEmitter();
    child.pid = 4243;
    child.stdout = new EventEmitter();
    child.stderr = new EventEmitter();
    child.kill = () => { killed = true; };
    process.nextTick(() => {
      child.stdout.emit("data", Buffer.from("9.9.9\n"));
      child.emit("exit", 0, null);
      setTimeout(() => child.emit("close", 0, null), 20);
    });
    return child;
  };
  const { log } = recordingLog();
  const exec = execFor("unused", log, "pkgtool check");
  const r = await exec.runManagedCommand("pkgtool check", { timeout: 1 });
  assert.strictEqual(killed, false, "a command that already exited must not be killed");
  assert.deepStrictEqual({ code: r.code, failed: r.failed, timedOut: r.timedOut }, { code: 0, failed: false, timedOut: false });
  assert.strictEqual(r.stdout, "9.9.9\n");
});

test("an update command that cannot start says so instead of exited 1", async () => {
  const { log } = recordingLog();
  const exec = execFor("unused", log);
  const fakeExec = { ...exec, runUpdateCommand: async () => ({ code: 1, failed: true, timedOut: false, signal: null }) };
  const applied = await runArmedApply({ exec: fakeExec, version: "9.9.9", log });
  assert.strictEqual(applied.message, "managed update command could not run");
});

test("a check run adds no log line", async () => {
  const { lines, log } = recordingLog();
  const exec = execFor("unused", log, "echo 9.9.9");
  const r = await exec.runManagedCommand("echo 9.9.9", { timeout: exec.MANAGED_CHECK_TIMEOUT_MS });
  assert.strictEqual(r.code, 0);
  assert.deepStrictEqual(lines, []);
});
