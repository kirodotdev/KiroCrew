"use strict";

/**
 * macOS: unpack a downloaded update beside the running app, so that the restart only
 * exchanges the two (mac-switch.py does it, once the app has ended).
 *
 * Without this the quit does everything: Squirrel.Mac unpacks the update, its ShipIt
 * copies it, checks the copy and moves it in, and then macOS looks through the new
 * version for malware before it lets it start. macOS keeps that last answer with the
 * files and through a rename, but not for a copy, so an update that ShipIt puts in can
 * never have it beforehand.
 *
 * What runs here is the same as there: the signature of the unpacked app has to meet the
 * requirement of the running one (SQRLCodeSignature.m), before any of its files runs and
 * again at the quit. The folder is this person's own, so an earlier check says nothing
 * about the files of now.
 *
 * Whatever is missing or goes wrong costs time and nothing else: install() then answers
 * false and Squirrel installs the same download. Nothing waits for the app to end but the
 * program that install() starts, so an app that is quit without the update stays as it is.
 */

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const childProcess = require("node:child_process");
const { chosenForStart, returnsWithoutUpdate } = require("../../opened-behind");

// A universal app has one gateway for each processor (find-bin.js), any other app the second.
const PYTHONS = [`kirocrew-backend-${process.arch}`, "kirocrew-backend"]
  .map((name) => path.join("Contents", "Resources", "backend-dist", name, "bin", "python3.12"));
// The zip unpacks to about three times its size. The rest stays free for the person.
const ROOM = 4;
// It takes under half a minute, on a slow disk a few. Past this the update is offered
// anyway, and Squirrel installs it.
const PREPARE_LIMIT_MS = 10 * 60 * 1000;
// The check at the quit takes 2 s, and up to 20 when its files have to come from a slow
// disk. The quit waits for it, and an app that nobody can quit is worse than Squirrel's way.
const CHECK_LIMIT_MS = 60 * 1000;
// By then the lane has asked for an update that lies here from the last run (30 s after the start).
const SWEEP_DELAY_MS = 5 * 60 * 1000;
const FOLDER = "unpacked-";

function createMacPrepare({
  log,
  app = path.resolve(process.execPath, "..", "..", ".."),
  // Of this app alone (a Nightly has its own), left out of backups by its place and of
  // Spotlight by its ending.
  root = path.join(os.homedir(), "Library", "Caches", `${path.basename(process.execPath)}-update.noindex`),
  spawn = childProcess.spawn,
  env = process.env,
  limitMs = PREPARE_LIMIT_MS,
  checkLimitMs = CHECK_LIMIT_MS,
}) {
  const python = PYTHONS.map((name) => path.join(app, name)).find((file) => fs.existsSync(file));
  // The new version, and after the exchange the old one. Without the ending .app, or
  // LaunchServices would know two apps for one name and could open this one for a link.
  const nextIn = (folder) => path.join(folder, "next");
  const refused = path.join(root, "refused");
  // The version that lies there, and the stamp of what confirm() has checked of it.
  let ready = null;
  let next = null;
  // What the running app demands of an update, once it has been read.
  let requirement = null;
  // Each prepare(), confirm() and sweep() takes a turn; work of an earlier turn stops.
  let turn = 0;
  let running = null;

  /**
   * Run a program and resolve its output. Its failure is an error that names it.
   *
   * `quietly` is for work beside the person's own: with the `utility` clamp macOS lets
   * theirs go first. Not `-b`: that also keeps it off the fast processors and holds back
   * its disk, and somebody who has clicked Download, or who looks at the install window of
   * a repeated install, waits for this.
   */
  function run(program, args, { quietly = false, ...options } = {}) {
    const [file, ...rest] = [...(quietly ? ["/usr/sbin/taskpolicy", "-c", "utility"] : []), program, ...args];
    return new Promise((resolve, reject) => {
      const child = spawn(file, rest, { stdio: ["ignore", "pipe", "pipe"], ...options });
      // A quit that installs nothing has nobody else to end it. What it did is not wanted
      // any more, so its end says nothing about the update.
      const end = () => { turn += 1; child.kill("SIGKILL"); };
      process.once("exit", end);
      let out = "";
      let said = "";
      child.stdout.on("data", (data) => { out += data; });
      child.stderr.on("data", (data) => { said += data; });
      child.once("error", reject);
      child.once("close", (code, signal) => {
        if (code === 0) resolve(out);
        else reject(new Error(`${program} ended with ${signal || code}: ${said.trim().slice(-300)}`));
      });
      const closed = new Promise((done) => { child.once("close", done); child.once("error", done); });
      const own = { child, closed };
      running = own;
      void closed.then(() => {
        process.removeListener("exit", end);
        if (running === own) running = null;
      });
    });
  }

  /** run() for turn `mine` alone. */
  const stepOf = (mine, { quietly }) => (program, args, options) => {
    if (turn !== mine) throw new Error("no longer wanted");
    return run(program, args, { ...options, quietly });
  };

  async function stop() {
    if (!running) return;
    const { child, closed } = running;
    child.kill("SIGKILL");
    await closed;
  }

  /** Arguments that have the app's Python run mac-switch.py. */
  const switchProgram = (...args) => {
    // Its own code comes out of the running app, not from a file somebody could change.
    const code = fs.readFileSync(require.resolve("./mac-switch.py"), "utf8");
    return ["-I", "-S", "-c", code, ...args];
  };

  /** What the app at `at` says of itself. */
  const says = async (key, at, step) => (
    await step("/usr/bin/plutil", ["-extract", key, "raw", path.join(at, "Contents", "Info.plist")])
  ).trim();

  /**
   * Squirrel's own check, with the system's tool for it. Rejects when the app at `at` fails it.
   * Resolves the name of the app's program, which is read first, so that the check covers it.
   */
  async function check(at, version, step) {
    if (!requirement) {
      // "designated => ...", with "# " before it when the signature only implies it.
      const own = (await step("/usr/bin/codesign", ["-d", "-r-", app])).split("designated => ")[1];
      if (!own) throw new Error("the running app has no signature to compare with");
      [requirement] = own.split("\n");
    }
    const program = await says("CFBundleExecutable", at, step);
    if (path.basename(program) !== program || ["", ".", ".."].includes(program)) throw new Error(`the update calls its program ${program}`);
    await step("/usr/bin/codesign", ["--verify", "--deep", "--strict", "--all-architectures", `-R=${requirement}`, at]);
    const is = await says("CFBundleShortVersionString", at, step);
    if (is !== version) throw new Error(`the update says that it is ${is}, not ${version}`);
    return program;
  }

  /** The folders of all attempts, of this run and of earlier ones. */
  async function folders() {
    const names = await fs.promises.readdir(root).catch(() => []);
    return names.filter((name) => name.startsWith(FOLDER)).map((name) => path.join(root, name));
  }

  /** Delete them all but `keep`. One that is still being filled stays for the next time. */
  async function clear(step, keep = null) {
    for (const folder of await folders()) {
      if (folder === keep) continue;
      // Not with `fs`: to Electron's, an app.asar in there is a folder.
      try { await step("/bin/rm", ["-rf", folder]); } catch (err) {
        log.info(`[update] left ${folder}: ${(err && err.message) || err}`);
      }
    }
  }

  /** Why this update is left to Squirrel, or "". */
  async function unsuited(version) {
    if (!python) return "this app has no Python of its own";
    if ((await fs.promises.readFile(refused, "utf8").catch(() => "")) === version) return "its exchange was refused before";
    // Squirrel asks for an administrator then (SQRLUpdater.m).
    for (const place of [app, path.dirname(app)]) {
      try { await fs.promises.access(place, fs.constants.W_OK); } catch { return `no permission to change ${place}`; }
    }
    await fs.promises.mkdir(root, { recursive: true });
    if ((await fs.promises.stat(root)).dev !== (await fs.promises.stat(app)).dev) return "the app is on another disk";
    return "";
  }

  async function hasRoom(file) {
    const { bavail, bsize } = await fs.promises.statfs(root);
    return bavail * bsize >= ROOM * (await fs.promises.stat(file)).size;
  }

  /**
   * How the folders for `file` begin. The download's name says for which processor it is
   * (KiroCrew-arm64.zip); the signature and the version are the same for each. Then comes
   * something of the attempt's own: after a crash the old app's `ditto` still fills its folder.
   */
  const folderFor = (file) => path.join(root, `${FOLDER}${path.basename(file)}-`);

  /** What an earlier run left whole of this download, or null: its folder and its program's name. */
  async function unpackedBefore(file, version, step) {
    for (const folder of await folders()) {
      if (!folder.startsWith(folderFor(file)) || !fs.existsSync(nextIn(folder))) continue;
      const program = await check(nextIn(folder), version, step).catch(() => null);
      if (program) return { folder, program };
    }
    return null;
  }

  /** Unpack `file` into a new folder and check it. Resolves the folder and the program's name. */
  async function unpack(file, version, step) {
    const folder = await fs.promises.mkdtemp(folderFor(file));
    let unpacking;
    try { unpacking = step("/usr/bin/ditto", ["-xk", "--noqtn", file, folder]); } catch (err) {
      // No longer wanted, and the sweep that ended this turn has not seen the folder.
      await fs.promises.rmdir(folder);
      throw err;
    }
    await unpacking;
    const name = (await fs.promises.readdir(folder)).find((entry) => entry.endsWith(".app"));
    if (!name) throw new Error("the download holds no app");
    await fs.promises.rename(path.join(folder, name), nextIn(folder));
    return { folder, program: await check(nextIn(folder), version, step) };
  }

  /**
   * Unpack `file` beside the app and have macOS look at it now, unless an earlier run has
   * unpacked it: the person quit without the update, or their quit did not get it in.
   * Never rejects.
   * @returns {Promise<{ready: boolean}>}
   */
  async function prepare(file, version) {
    ready = null;
    turn += 1;
    const mine = turn;
    const started = Date.now();
    await stop();
    const limit = setTimeout(() => {
      if (turn !== mine) return;
      log.info(`[update] not unpacked beside the app after ${limitMs} ms; Squirrel installs it at the quit`);
      void sweep();
    }, limitMs);
    const step = stepOf(mine, { quietly: true });
    const leave = (why) => {
      log.info(`[update] not unpacked beside the app: ${why}`);
      return { ready: false };
    };
    try {
      const why = await unsuited(version);
      if (why) return leave(why);
      let unpacked = await unpackedBefore(file, version, step);
      // Before the new one, for the room, and after it, when nothing fills an old one any more.
      await clear(step, unpacked && unpacked.folder);
      if (!unpacked) {
        if (!(await hasRoom(file))) return leave("not enough free disk space");
        unpacked = await unpack(file, version, step);
      }
      const { folder, program } = unpacked;
      // The first program that runs from a new app has macOS look through all of it, but
      // from a folder that is not called .app only through that program. As Node, with an
      // empty script: this starts no second Kiro Crew. And with nothing of this app's
      // environment, which can hold a key: somebody can have changed the program since its check.
      const named = path.join(folder, path.basename(app));
      await fs.promises.rename(nextIn(folder), named);
      await step(python, switchProgram("apart", path.join(named, "Contents", "MacOS", program), "-e", "1"), { env: { ELECTRON_RUN_AS_NODE: "1" } });
      await fs.promises.rename(named, nextIn(folder));
      await clear(step, folder);
      if (turn !== mine) return { ready: false };
      next = nextIn(folder);
      ready = { version, stamp: null };
      log.info(`[update] ${version} lies ready beside the app after ${Date.now() - started} ms`);
      return { ready: true };
    } catch (err) {
      if (turn === mine) {
        log.error("[update] could not unpack the update beside the app; Squirrel installs it at the quit", err);
        await sweep();
      }
      return { ready: false };
    } finally {
      clearTimeout(limit);
    }
  }

  /**
   * At the quit: whether the update still is what prepare() checked. Ends a preparation
   * that still runs. Never rejects, and answers within the limit. After a no Squirrel
   * unpacks the same download, so what lies here is deleted, to give it the room.
   */
  async function confirm() {
    const version = ready && ready.version;
    let stamp = null;
    ready = null;
    turn += 1;
    const mine = turn;
    let limit = null;
    const late = new Promise((resolve) => {
      limit = setTimeout(() => {
        log.error(`[update] the unpacked update is not checked after ${checkLimitMs} ms; Squirrel installs the download instead`);
        void sweep();
        resolve(false);
      }, checkLimitMs);
    });
    const checked = stop().then(async () => {
      if (!version) return false;
      const step = stepOf(mine, { quietly: false });
      // First: the exchange program finds a change from here on by it.
      stamp = (await step(python, switchProgram("stamp", next))).trim();
      await check(next, version, step);
      return true;
    }).catch((err) => {
      if (turn === mine) log.error("[update] the unpacked update has changed; Squirrel installs the download instead", err);
      return false;
    });
    const intact = await Promise.race([checked, late]);
    clearTimeout(limit);
    // Over with the limit, or with the app itself: at a log-out the update stays for the next quit.
    if (turn !== mine) return false;
    if (intact) ready = { version, stamp };
    else void sweep();
    return intact;
  }

  /**
   * Start the program that exchanges the two versions once this app has ended and opens
   * the app again: in front for a restart (`relaunch`), else behind what the person does then.
   * After a plain quit it opens nothing when the update does not go in for the second time.
   * Only what confirm() has checked goes in.
   * @returns {boolean} false when the caller has to run the installer
   */
  function install({ relaunch }) {
    if (!ready || !ready.stamp) return false;
    const { version, stamp } = ready;
    const again = relaunch || returnsWithoutUpdate();
    const failed = (err) => log.error("[update] the program that exchanges the versions did not start", err);
    try {
      // Made anew: somebody can have put a link there, which would lead the writing elsewhere.
      const said = path.join(root, "switch.log");
      fs.rmSync(said, { force: true });
      const out = fs.openSync(said, "wx");
      const child = spawn(
        python,
        switchProgram(String(process.pid), next, stamp, app, relaunch ? "1" : "0", again ? "1" : "0", refused, version),
        // `open` hands its environment on to the app. Besides this the new version gets the
        // login session's, as from the Dock, and nothing this app has set for itself.
        { cwd: root, detached: true, stdio: ["ignore", out, out], env: chosenForStart(env) },
      );
      fs.closeSync(out);
      // Node throws some refusals itself and emits the others.
      child.once("error", failed);
      child.unref();
      if (child.pid === undefined) return false;
    } catch (err) {
      failed(err);
      return false;
    }
    log.info(`[update] ${version} goes in when this app has ended, and opens ${relaunch ? "in front" : "behind"}`);
    return true;
  }

  /** Delete the unpacked update: it is not wanted any more, or it is a leftover. Never rejects. */
  async function sweep() {
    ready = null;
    turn += 1;
    const mine = turn;
    await stop();
    await clear(stepOf(mine, { quietly: true }));
  }

  /** Sweep once this start is over, unless an update waits there by then. */
  function sweepAfterStart(updateWaits) {
    const timer = setTimeout(() => { if (!updateWaits()) void sweep(); }, SWEEP_DELAY_MS);
    if (typeof timer.unref === "function") timer.unref();
  }

  return { prepare, confirm, install, sweep, sweepAfterStart };
}

module.exports = { createMacPrepare };
