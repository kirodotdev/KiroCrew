"use strict";

// Windows-only integration test for the managed command timeout. The other
// timeout tests stub child_process; this one runs a real command under the
// real pinned cmd.exe, so it runs only on a Windows host (CI: the
// electron-test-windows job) and is skipped elsewhere.
//
// The premise: on Windows the managed command's child is cmd.exe, and ending
// cmd.exe alone leaves the program it started running and holding the pipes,
// so the call would settle only when that program ends by itself. The timeout
// must end the whole tree, so nothing it started is left running and the
// program's own work is cut short.
//
// No clock is read: the program is a Node child that prints one `echo` line a
// second, 31 in all. A run left to finish prints 31; a run the timeout cut
// short prints a few. Host load can only delay the kill, never make a
// cut-short run look like a finished one.
//
// The child's first act is to write its own pid to a file, so its identity is
// known from the child itself before any kill, with no process-list query
// racing the run. Only processes this test started are read or ended: the
// cmd.exe pid the run logs, and the pid the child wrote.

const { test } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { execFile } = require("node:child_process");

const { createManagedExec } = require("../runtime/update/managed-exec");

const IS_WIN = process.platform === "win32";
const skip = IS_WIN ? false : "the managed command runs under cmd.exe only on Windows";

const SYSTEM32 = `${process.env.SystemRoot || "C:\\Windows"}\\System32`;
const ECHOES = 31;
const NODE_IMAGE = path.basename(process.execPath);

// The program cmd.exe starts: argv[2] is the file it writes its pid to.
const CHILD_SOURCE = [
  "require('fs').writeFileSync(process.argv[2], String(process.pid));",
  `let n = 0; const t = setInterval(() => { process.stdout.write('echo\\n'); if (++n >= ${ECHOES}) clearInterval(t); }, 1000);`,
].join("\n");

function run(file, args) {
  return new Promise((resolve, reject) => {
    execFile(file, args, { encoding: "utf8", windowsHide: true, timeout: 15_000 }, (err, out) => {
      if (err) reject(err);
      else resolve(String(out));
    });
  });
}

// True while a process with this pid and image name is running.
async function isRunning(pid, image) {
  const out = await run(`${SYSTEM32}\\tasklist.exe`, ["/FI", `PID eq ${pid}`, "/FO", "CSV", "/NH"]);
  return out.toUpperCase().includes(`"${image.toUpperCase()}","${pid}"`);
}

function taskkill(pid) {
  return new Promise((resolve) => {
    execFile(`${SYSTEM32}\\taskkill.exe`, ["/F", "/PID", String(pid)], { windowsHide: true }, () => resolve());
  });
}

// The interval between reads of the real OS process list, which has no event
// to await; the loop that uses it is bounded.
const tick = () => new Promise((r) => setTimeout(r, 100)); // flake-ok: poll interval for real tasklist reads, no event exists

test("on Windows a timeout ends the real cmd.exe tree before its command finishes", { skip, timeout: 90_000 }, async () => {
  const lines = [];
  const log = { info: (m) => lines.push(String(m)), error: (m) => lines.push(String(m)) };
  const exec = createManagedExec({
    managed: { updateCommand: "", checkCommand: "" },
    managedPath: () => process.env.PATH,
    log,
  });
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "managed-exec-tree-"));
  const script = path.join(dir, "child.js");
  const pidFile = path.join(dir, "child.pid");
  fs.writeFileSync(script, CHILD_SOURCE);
  let childPid = 0;
  try {
    const pending = exec.runManagedCommand(`"${process.execPath}" "${script}" "${pidFile}"`, {
      timeout: 6000,
      label: "update command",
    });

    const started = lines.find((l) => l.startsWith("[update] managed update command started (pid "));
    assert.ok(started, lines.join("\n"));
    const cmdPid = Number(started.slice("[update] managed update command started (pid ".length, -1));
    assert.ok(Number.isInteger(cmdPid) && cmdPid > 0, started);

    const r = await pending;
    assert.deepStrictEqual({ timedOut: r.timedOut, failed: r.failed }, { timedOut: true, failed: true });

    assert.ok(fs.existsSync(pidFile), `the child never ran under cmd.exe; output: ${JSON.stringify(r.out)}`);
    childPid = Number(fs.readFileSync(pidFile, "utf8"));
    assert.ok(Number.isInteger(childPid) && childPid > 0, `child pid file holds ${JSON.stringify(String(childPid))}`);

    const echoed = (r.out.match(/^echo$/gm) || []).length;
    assert.ok(echoed < ECHOES, `the child printed ${echoed} echo lines, so it ran to the end instead of being cut short`);

    // Give the kernel up to a second to reap the tree before reading it.
    let childAlive = await isRunning(childPid, NODE_IMAGE);
    let cmdAlive = await isRunning(cmdPid, "cmd.exe");
    for (let i = 0; i < 10 && (childAlive || cmdAlive); i += 1) {
      await tick();
      childAlive = await isRunning(childPid, NODE_IMAGE);
      cmdAlive = await isRunning(cmdPid, "cmd.exe");
    }
    assert.strictEqual(childAlive, false, `the command cmd.exe started (pid ${childPid}) is still running after the timeout`);
    assert.strictEqual(cmdAlive, false, `cmd.exe pid ${cmdPid} is still running after the timeout`);
  } finally {
    if (childPid && await isRunning(childPid, NODE_IMAGE).catch(() => false)) await taskkill(childPid);
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
