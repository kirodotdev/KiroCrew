"use strict";

/**
 * Windows: unpack a downloaded update beside the running install, so that the
 * restart only swaps folders (build/installer-switch.nsh does both).
 *
 * The downloaded, already verified installer is started a first time with
 * --prepare while the app runs, and at the quit a second time to install it.
 * Anything that goes wrong in between costs time and nothing else: each run checks
 * what an earlier one left, and unpacks again when it is not complete.
 *
 * An all-users install cannot be prepared (the app may not write there), nor
 * can an installer from before --prepare, which a channel move can offer. Then
 * install() answers false and the caller runs the installer the ordinary way.
 */

const fs = require("node:fs");
const path = require("node:path");
const childProcess = require("node:child_process");
const { windowsSystemRoot } = require("../../find-bin");

// The version resource entry of an installer that knows --prepare. An older one
// would open its setup wizard, so it is never started with that option.
const MARK = Buffer.from("KiroPrepare", "utf16le");
// The resources sit in the installer's stub, before the packed files.
const MARK_WITHIN_BYTES = 1024 * 1024;
const NO_SPACE_EXIT_CODE = 5;
// Unpacking takes under a minute. Past this the update is offered anyway, and
// the installer the quit starts waits for the rest.
const PREPARE_LIMIT_MS = 5 * 60 * 1000;
// By then the first start of a new version is over, and an update that lies unpacked
// from the day before is found again (the lane checks 30 s after the start).
const SWEEP_DELAY_MS = 5 * 60 * 1000;
// Every folder name the installer uses inside the install: .0 to .9.
const OWN_FOLDERS = Array.from({ length: 10 }, (_, n) => `.${n}`);
// Runs the gateway and its helpers.
const PYTHON = path.join("resources", "backend-dist", "kirocrew-backend", "python.exe");

function createWinPrepare({
  log,
  root = path.dirname(process.execPath),
  spawn = childProcess.spawn,
  limitMs = PREPARE_LIMIT_MS,
}) {
  // The installer that --prepare was started on and that knows it, else null.
  let installer = null;

  async function knowsPrepare(file) {
    const handle = await fs.promises.open(file, "r");
    try {
      const { buffer, bytesRead } = await handle.read(Buffer.alloc(MARK_WITHIN_BYTES), 0, MARK_WITHIN_BYTES, 0);
      return buffer.subarray(0, bytesRead).includes(MARK);
    } finally {
      await handle.close();
    }
  }

  function exitCode(file, args) {
    return new Promise((resolve, reject) => {
      // Verbatim: neither NSIS's /D= nor cmd takes a path the way Node quotes it.
      const child = spawn(file, args, { argv0: `"${file}"`, detached: true, stdio: "ignore", windowsHide: true, windowsVerbatimArguments: true });
      const limit = setTimeout(() => resolve("still running"), limitMs);
      child.once("error", (err) => { clearTimeout(limit); reject(err); });
      child.once("exit", (code) => { clearTimeout(limit); resolve(code); });
      child.unref();
    });
  }

  /**
   * Delete what earlier updates left in the install: the version the last one
   * replaced, and copies nobody waits for any more. A folder is renamed to `.0x`
   * first, which fails while an installer still fills it, and its programs go before
   * the rest, which fails while one of them runs: what is in use stays whole for a
   * later sweep. So an earlier sweep's `.0x` can be there, and goes first.
   */
  async function sweep() {
    for (const name of OWN_FOLDERS) {
      const folder = path.join(root, name);
      const claimed = `${folder}x`;
      try {
        await remove(claimed);
        if (!fs.existsSync(folder)) continue;
        await fs.promises.rename(folder, claimed);
        await remove(claimed);
      } catch (err) {
        log.info(`[update] left ${name} in the install folder: ${(err && err.message) || err}`);
      }
    }
  }

  async function remove(folder) {
    const entry = fs.lstatSync(folder, { throwIfNoEntry: false });
    if (!entry) return;
    // Of a folder link only the link goes, and nothing of what it leads to.
    if (entry.isSymbolicLink()) { fs.unlinkSync(folder); return; }
    for (const program of [path.basename(process.execPath), PYTHON]) {
      await fs.promises.rm(path.join(folder, program), { force: true });
    }
    // rd in a process of its own: 21,000 deletions stay off the app's own threads.
    // It treats the links further down the same way.
    const cmd = path.join(windowsSystemRoot(fs) || "C:\\Windows", "System32", "cmd.exe");
    await exitCode(cmd, ["/d", "/c", `rd /s /q "\\\\?\\${folder}"`]);
  }

  /** Sweep once this start is over, unless an update waits there by then. */
  function sweepAfterStart(updateWaits) {
    const timer = setTimeout(() => { if (!updateWaits()) void sweep(); }, SWEEP_DELAY_MS);
    if (typeof timer.unref === "function") timer.unref();
  }

  /**
   * Unpack `file` beside the install, unless an earlier run has done that: the person
   * shut Windows down without a quit, or opened the app again while the last quit's
   * installer unpacked. Never rejects.
   * @returns {Promise<{ready: boolean, error?: Error}>} `error` when the disk has no
   *   room for this update, prepared or not
   */
  async function prepare(file) {
    installer = null;
    try {
      if (!file || !(await knowsPrepare(file))) return { ready: false };
      const started = Date.now();
      installer = file;
      // /D= has to come last and takes no quotes.
      const code = await exitCode(file, ["--prepare", "/NCRC", `/D=${root}`]);
      log.info(`[update] unpacked beside the install: exit ${code} after ${Date.now() - started} ms`);
      if (code === 0) return { ready: true };
      if (code !== "still running") installer = null;
      if (code !== NO_SPACE_EXIT_CODE) return { ready: false };
      return { ready: false, error: Object.assign(new Error("not enough free disk space for the update"), { code: "ENOSPC" }) };
    } catch (err) {
      installer = null;
      log.error("[update] could not unpack the update beside the install", err);
      return { ready: false };
    }
  }

  /**
   * Start the installer that swaps the folders. It waits for this app to end.
   * Throws when Windows does not start it (a damaged file, a policy, a scanner):
   * no other way to run the same file would help.
   * @returns {boolean} false when nothing was prepared
   */
  function install({ relaunch }) {
    if (!installer) return false;
    // /NCRC skips the installer's own checksum of 400 MB: electron-updater has
    // checked the sha512 and the signature of this file.
    const args = ["--updated", "/S", "/NCRC", "/currentuser", ...(relaunch ? ["--force-run"] : [])];
    log.info(`[update] starting ${installer} ${args.join(" ")}`);
    const child = spawn(installer, args, { detached: true, stdio: "ignore" });
    // Node throws some refusals itself and emits the others.
    child.once("error", (err) => log.error("[update] the prepared installer did not start", err));
    child.unref();
    if (child.pid === undefined) throw new Error("the prepared installer did not start");
    return true;
  }

  return { prepare, install, sweep, sweepAfterStart };
}

module.exports = { createWinPrepare };
