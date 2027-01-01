"use strict";
//
// Best-effort frozen-stack capture for a wedged gateway, taken BEFORE we
// SIGKILL it.
//
// When the liveness monitor declares the backend unresponsive, the asyncio loop
// is stuck on a frame we cannot see: the in-process faulthandler watchdog races
// (and loses to) this very SIGKILL, and a fully-starved loop often cannot dump
// itself anyway. py-spy reads a target's stacks from OUTSIDE via ptrace, so it
// works even on a starved process. We run it on the child PID just before the
// kill and write the all-thread dump next to the gateway log, so the post-
// restart crash report carries the actual frozen frame.
//
// Strictly best-effort: if py-spy is not installed, lacks ptrace permission
// (macOS typically needs sudo), or times out, we log why and return -- capture
// must NEVER block the kill beyond timeoutMs, and never throws.
//
const { execFile } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");

// Electron's PATH under launchd is minimal (no shell profile is sourced), so
// probe fixed install locations. py-spy runs with the owner's rights outside
// every sandbox, so on POSIX a copy is only run when every folder and symlink
// met while resolving it sits in a root-owned folder that is not
// group/other-writable, and it ends at a root-owned executable: a folder the
// user's agent can write (`pip --user` in ~/.local/bin, `cargo install` in
// ~/.cargo/bin, a user-owned Homebrew) could hold a planted file or link.
// PATH is not searched on POSIX for the same reason (it often leads with
// ~/.local/bin).
const PYSPY_CANDIDATES = ["/opt/homebrew/bin/py-spy", "/usr/local/bin/py-spy", "/usr/bin/py-spy"];
// Probed only so a copy there is named in the log; never run.
const PYSPY_USER_DIRS = [
  [".cargo", "bin"],
  [".local", "bin"],
];
const PYSPY_INSTALL_HINT = "have an administrator install py-spy into /usr/local/bin or /usr/bin";
const MAX_LINKS = 40;

function isRootOwned(st) {
  return st.uid === 0 && (st.mode & 0o022) === 0;
}

/**
 * Resolve `p` one path part at a time without following anything the user
 * controls. Each folder entered must be root-owned and not group/other-writable,
 * so every symlink met was made by root; the end must be a root-owned
 * executable file. Returns the resolved path, or null when not trusted. A
 * missing part throws (ENOENT) so the caller can tell "absent" from "untrusted".
 */
function trustedRealPath(p, lstatSync, readlinkSync) {
  if (!isRootOwned(lstatSync("/"))) return null;
  let todo = p.split("/").filter(Boolean);
  let cur = "/";
  let links = 0;
  while (todo.length) {
    const part = todo.shift();
    if (part === ".") continue;
    if (part === "..") {
      cur = path.posix.dirname(cur); // an ancestor of a checked folder is checked
      continue;
    }
    const next = path.posix.join(cur, part);
    const st = lstatSync(next);
    if (st.isSymbolicLink()) {
      if (++links > MAX_LINKS) return null;
      const target = String(readlinkSync(next));
      if (target.startsWith("/")) cur = "/";
      todo = [...target.split("/").filter(Boolean), ...todo];
      continue;
    }
    if (todo.length) {
      if (!st.isDirectory() || !isRootOwned(st)) return null;
      cur = next;
      continue;
    }
    if (!st.isFile() || !isRootOwned(st) || (st.mode & 0o111) === 0) return null;
    return next;
  }
  return null;
}

/**
 * Find a py-spy that is safe to run outside the sandbox.
 * @returns {{bin: string|null, skipped: string[]}} bin is the checked resolved
 *   path (null = none usable); skipped lists copies found but not run.
 */
function resolvePySpy({
  platform = process.platform,
  homedir = os.homedir,
  lstatSync = fs.lstatSync,
  readlinkSync = fs.readlinkSync,
} = {}) {
  // On Windows PATH (+.exe) is the only lookup, as in perf_sampler.
  if (platform === "win32") return { bin: "py-spy", skipped: [] };
  const skipped = [];
  for (const c of PYSPY_CANDIDATES) {
    try {
      lstatSync(c); // absent copies are not "skipped"
      // Run the resolved path that was checked, so a link swapped later cannot redirect it.
      const real = trustedRealPath(c, lstatSync, readlinkSync);
      if (real) return { bin: real, skipped };
    } catch (e) {
      if (e && e.code === "ENOENT") continue; // not there
      /* unreadable: not trusted */
    }
    skipped.push(c);
  }
  let home = "";
  try {
    home = homedir() || "";
  } catch {
    /* no home: nothing to name */
  }
  for (const parts of home ? PYSPY_USER_DIRS : []) {
    const c = path.posix.join(home, ...parts, "py-spy");
    try {
      lstatSync(c);
      skipped.push(c);
    } catch {
      /* not there */
    }
  }
  return { bin: null, skipped };
}

function defaultRun(bin, args, timeoutMs, cb) {
  // killSignal SIGKILL (not the default SIGTERM): py-spy attaches to the target
  // via ptrace and can sit in an uninterruptible wait that ignores SIGTERM, so
  // a polite TERM at the deadline may not actually stop it. SIGKILL guarantees
  // the child dies; the JS-side backstop timer below guarantees WE stop waiting
  // even in the pathological case where Node's own timeout doesn't fire.
  execFile(bin, args, { timeout: timeoutMs, killSignal: "SIGKILL", maxBuffer: 16 * 1024 * 1024, windowsHide: true }, cb);
}

/**
 * Dump all-thread stacks of `pid` via py-spy and write them under `dumpDir`.
 *
 * @param {object} o
 * @param {number} o.pid              gateway child pid to sample
 * @param {string} o.dumpDir          directory to write the dump into
 * @param {number} [o.timeoutMs=5000] hard cap so a hung py-spy can't delay the kill
 * @param {(msg: string) => void} [o.log]
 * @param {string} [o.bin]            py-spy path (defaults to a vetted lookup)
 * @param {string} [o.platform]       process.platform -- injectable for tests
 * @param {Function} [o.resolveBin]   py-spy lookup ({platform}) -> {bin, skipped} -- injectable for tests
 * @param {Function} [o.run]          (bin, args, timeoutMs, cb) -- injectable for tests
 * @param {Function} [o.writeFileSync]
 * @param {() => Date} [o.now]
 * @param {(fn: Function, ms: number) => any} [o.setTimeoutFn]
 * @param {(h: any) => void} [o.clearTimeoutFn]
 * @returns {Promise<{ok: boolean, path?: string, reason?: string}>} never rejects
 */
function capturePySpyDump({
  pid,
  dumpDir,
  timeoutMs = 5000,
  log = () => {},
  bin,
  platform = process.platform,
  resolveBin = resolvePySpy,
  run = defaultRun,
  writeFileSync = fs.writeFileSync,
  now = () => new Date(),
  setTimeoutFn = setTimeout,
  clearTimeoutFn = clearTimeout,
} = {}) {
  return new Promise((resolve) => {
    if (!pid) {
      log("py-spy dump skipped — no gateway pid");
      resolve({ ok: false, reason: "no pid" });
      return;
    }
    let exe = bin;
    if (!exe) {
      let found;
      try {
        found = resolveBin({ platform });
      } catch {
        found = { bin: null, skipped: [] };
      }
      exe = found.bin;
      if (!exe) {
        const why = found.skipped.length
          ? `py-spy at ${found.skipped.join(", ")} not run: only a root-owned system folder is trusted ` +
            `(a pip --user or cargo install copy is writable by the agent); ${PYSPY_INSTALL_HINT}`
          : `no runnable py-spy in /opt/homebrew/bin, /usr/local/bin or /usr/bin; ${PYSPY_INSTALL_HINT}`;
        log(`py-spy dump skipped — ${why}`);
        resolve({ ok: false, reason: why });
        return;
      }
    }
    let settled = false;
    let backstop = null;
    const done = (r) => {
      if (!settled) {
        settled = true;
        if (backstop !== null) clearTimeoutFn(backstop);
        resolve(r);
      }
    };
    // Authoritative JS-side deadline. Node's execFile timeout only SIGNALS the
    // child; if py-spy never receives/honors it (stuck in ptrace), the callback
    // would never fire and `await capturePySpyDump` would hang past timeoutMs,
    // stalling the recovery SIGKILL it runs before. This timer makes the promise
    // resolve regardless, honoring the module's "never block the kill beyond
    // timeoutMs" contract. Grace of 250ms so the normal execFile-timeout path
    // (which reports a specific reason) usually wins this race.
    backstop = setTimeoutFn(() => {
      log(`py-spy dump skipped — exceeded ${timeoutMs}ms (backstop); continuing with kill`);
      done({ ok: false, reason: "timeout" });
    }, timeoutMs + 250);
    if (backstop && typeof backstop.unref === "function") backstop.unref();
    try {
      run(exe, ["dump", "--pid", String(pid), "--nonblocking"], timeoutMs, (err, stdout, stderr) => {
        if (err) {
          const first = (((stderr && stderr.toString()) || err.message || "").split("\n")[0]) || "unknown error";
          const why =
            err.code === "ENOENT"
              ? `py-spy not installed (${platform === "darwin" ? "brew" : "pip"} install py-spy)`
              : `py-spy failed: ${first}`;
          log(`py-spy dump skipped — ${why}`);
          done({ ok: false, reason: why });
          return;
        }
        try {
          const ts = now().toISOString().replace(/[:.]/g, "-");
          const outPath = path.join(dumpDir, `py-spy-dump-${pid}-${ts}.txt`);
          writeFileSync(outPath, (stdout && stdout.toString()) || "(empty py-spy output)\n");
          log(`py-spy dump written before kill: ${outPath}`);
          done({ ok: true, path: outPath });
        } catch (e) {
          log(`py-spy dump write failed: ${e && e.message}`);
          done({ ok: false, reason: "write failed" });
        }
      });
    } catch (e) {
      // run() should never throw synchronously, but never let it block the kill.
      log(`py-spy dump invocation threw: ${e && e.message}`);
      done({ ok: false, reason: "invoke threw" });
    }
  });
}

module.exports = { capturePySpyDump, resolvePySpy, PYSPY_CANDIDATES, PYSPY_USER_DIRS };
