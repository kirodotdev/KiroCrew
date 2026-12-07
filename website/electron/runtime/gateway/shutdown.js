"use strict";

const {
  stopGatewayGracefully: stopGatewayProcessGracefully,
  postShutdown,
  gatewayStillRunningError,
  markUserStop,
} = require("../../gateway-stop");
const { windowsProcessCommand, windowsTaskkill, windowsTaskkillTree } = require("../../windows-port");
const { waitForServiceRebind, waitForProcessExit } = require("../../gateway-recovery");
const { secretCandidates } = require("../../home-dir");

// How long the pre-update stop waits for an adopted gateway to release the port
// once it accepted the stop. The backend's own shutdown finishes inside an 18s
// hard deadline, so this covers a full graceful stop with margin.
const ADOPTED_UPDATE_STOP_TIMEOUT_MS = 30_000;
// How long a process the stopped gateway left running from this bundle gets
// between its SIGTERM and SIGKILL before an update.
const BUNDLE_LEFTOVER_GRACE_MS = 5_000;

/**
 * Stopping the gateway: the graceful stop of the child this app spawned (on
 * quit and before an update), the pre-update stop of an adopted gateway that
 * runs from this app's own bundle, and the two tree kills -- the Windows one
 * the graceful stop uses, with timeouts tightened to fit the shutdown
 * deadline, and the wedge kill (a descendant sweep on POSIX, a taskkill /T of
 * the spawned child on Windows, with no command-line identity read).
 *
 * Which occasion gets which stop is the supervisor's call. The graceful stop
 * clears the child slots once the child is gone.
 *
 * @param {object} deps
 * @param {() => object|null} deps.getGatewayProcess  the child this app spawned.
 * @param {(child: object|null) => void} deps.setGatewayProcess  clears that
 *        slot once the child is stopped.
 * @param {(paths: string[]) => void} deps.setSpawnedExecutablePaths  clears the
 *        executables that child was spawned from, together with it.
 * @param {() => boolean} deps.getRunLocalGateway  whether this launch runs a
 *        local gateway at all.
 * @param {() => string} deps.getGatewayOwnership  how the gateway on the port is
 *        owned; only an adopted one is stopped before an update.
 */
function createShutdown({
  fs,
  path,
  http,
  processObj,
  port: PORT,
  backendUrl: BACKEND_URL,
  isWindows: IS_WIN,
  log: glog,
  setTimeoutFn,
  getGatewayProcess,
  setGatewayProcess,
  setSpawnedExecutablePaths,
  getRunLocalGateway,
  getGatewayOwnership,
  probeGatewayPortBinding,
  waitForPortFree,
  isCurrentBundleGateway,
  snapshotGatewayPortPids,
  sameHomeGatewayPid,
  runGatewayStop,
  posixDescendantPids,
  psCommand,
  psIdentity,
  isTrustedWindowsGatewayCommand,
  windowsTaskkillTreeFn = windowsTaskkillTree,
}) {
  // The command a refused update names for stopping the adopted gateway by
  // hand. A service-managed gateway is stopped through its service (the CLI's
  // `stop` without --port stops the service first), because a signal to the
  // process alone lets the service manager start it again. Any other adopted
  // gateway gets the same lock-checked command the stale/stuck dialogs name.
  function adoptedGatewayStopCommand() {
    return getGatewayOwnership() === "reused-service" ? "kirocrew stop" : `kirocrew stop --port ${PORT}`;
  }

  // The spawned child's bundle descendants, as the last graceful stop listed them.
  let bundleLeftoverCandidates = [];

  /**
   * POST /api/shutdown, then POSIX SIGTERM -> SIGKILL or the bounded Windows
   * tree kill, for the child this app spawned. Quit runs it, and the pre-update
   * stop (stopGatewayForUpdate) awaits it before swapping bundle bytes.
   * Ownership intentionally remains "spawned" after stop: if an update install
   * fails, the recovery hook must know it is allowed to respawn the child that
   * the updater deliberately stopped.
   */
  // `userStop` is true only for a Quit the user chose: the gateway then ends the
  // YOLO and chat trust it keeps across every other exit (an update, a restart).
  // `restart` is true when the app relaunches right after this stop.
  // `listLeftovers` is true only for the update stop, whose caller awaits it
  // before quitAndInstall. A Quit does not hold Electron open, so it must reach
  // markUserStop and the POST without first waiting on `ps` reads.
  async function stopGatewayGracefully({ timeoutMs = 15000, userStop = false, restart = false, listLeftovers = false } = {}) {
    const gateway = getGatewayProcess();
    if (!gateway || gateway.exitCode !== null) {
      // The gateway this app spawned is already gone (a crash not yet relaunched,
      // its child cleared): a Quit is still a stop the user chose, so its next boot
      // ends the grants. An adopted or remote gateway is not this Quit's to end.
      if (userStop && getGatewayOwnership() === "spawned") {
        markUserStop({ kirocrewHome: path.dirname(secretCandidates()[0]), fsMod: fs, pathMod: path });
      }
      setGatewayProcess(null);
      setSpawnedExecutablePaths([]);
      return;
    }
    glog("Stopping gateway gracefully...");
    // Listed while the child is still up (its stop re-parents the tree).
    if (listLeftovers) bundleLeftoverCandidates = await spawnedGatewayDescendants();
    // Resolve the home at call time: the gateway publishes its listener entries
    // there. postShutdown sends only the entry for the listener BACKEND_URL
    // dials, never the home-wide `.local_secret`.
    const currentHome = path.dirname(secretCandidates()[0]);
    await stopGatewayProcessGracefully(gateway, {
      backendUrl: BACKEND_URL,
      kirocrewHome: currentHome,
      timeoutMs,
      userStop,
      restart,
      // 3s PowerShell + 2s WMIC + 5s taskkill fits inside the 18s hard
      // shutdown deadline. The tree sweep is awaited because taskkill can emit
      // the parent's exit while descendants are still being reaped.
      killTreeFn: killGatewayTreeOnWindowsBounded,
      log: glog,
      // POSIX: the child may be a launcher shim that forked the gateway. These
      // let the stop find and stop that gateway once the shim is gone.
      listDescendantsFn: posixDescendantPids,
      getCommandFn: psCommand,
      signalPidFn: (pid, signal) => processObj.kill(pid, signal),
    });
    setGatewayProcess(null);
    setSpawnedExecutablePaths([]);
  }

  /**
   * The stop both update lanes await before they replace the app's files.
   *
   * The child this app spawned is stopped exactly as on quit. A gateway the app
   * ADOPTED (found already serving and reused) is stopped too when it runs from
   * this app's own backend-dist: it loads modules lazily from those files, so a
   * swap under it leaves the old process importing new code into old in-memory
   * modules, and every chat call fails until it is restarted. Any other holder
   * (a tunnel, a separate CLI or service install) runs from files the update
   * does not touch and is left alone.
   *
   * The adopted gateway is asked to stop through POST /api/shutdown with this
   * home's secret, so it flushes and exits itself. When it does not accept that,
   * Linux falls back to the CLI's pid-pinned stop, exactly as the stuck-gateway
   * "Stop and restart" does, and only for the pid proven to hold this home's
   * gateway.lock. Elsewhere there is no pidfd to pin a signal to the checked
   * process, so nothing is signalled.
   *
   * On POSIX the spawned child's descendants are listed before it is stopped,
   * and any of them still running from this bundle once it is gone (a kiro-cli
   * or MCP child the gateway did not reap) is stopped too: Squirrel.Mac's ShipIt
   * aborts the swap with "App Still Running Error" while one is alive.
   *
   * Rejects with GATEWAY_STILL_RUNNING (gateway-stop.js) when a gateway from
   * this bundle is still running afterwards: still holding the port, released
   * it but not exited, or started again by a service manager; or when such a
   * leftover outlives SIGKILL. The lane then refuses the swap instead of
   * running it.
   */
  // `restart`: the app relaunches after the install (the overnight update, a
  // Restart now), so the gateway records the chats it cuts for the next start.
  async function stopGatewayForUpdate({
    timeoutMs = 15000,
    adoptedTimeoutMs = ADOPTED_UPDATE_STOP_TIMEOUT_MS,
    restart = false,
    leftoverGraceMs = BUNDLE_LEFTOVER_GRACE_MS,
    leftoverPollMs = 200,
  } = {}) {
    await stopGatewayGracefully({ timeoutMs, restart, listLeftovers: true });
    // Kept until the leftovers are gone, so a retry after a refusal checks them again.
    await stopBundleLeftovers(bundleLeftoverCandidates, { graceMs: leftoverGraceMs, pollMs: leftoverPollMs });
    bundleLeftoverCandidates = [];
    if (!getRunLocalGateway()) return;
    if (getGatewayOwnership() !== "reused-local" && getGatewayOwnership() !== "reused-service") return;
    if (!(await isCurrentBundleGateway())) return;
    const incumbentPids = await snapshotGatewayPortPids(PORT);
    const pid = incumbentPids?.length === 1 ? incumbentPids[0] : 0;
    glog(`update: the adopted gateway on :${PORT} (pid ${pid || "?"}) runs from this app's bundle — stopping it before the update`);
    // postShutdown sends only the entry this gateway published for the
    // listener BACKEND_URL dials, never the home-wide `.local_secret`.
    let accepted = await postShutdown({
      backendUrl: BACKEND_URL,
      kirocrewHome: path.dirname(secretCandidates()[0]),
      httpMod: http,
      fsMod: fs,
      pathMod: path,
      restart,
    });
    if (!accepted && pid && processObj.platform === "linux" && (await sameHomeGatewayPid()) === pid) {
      glog(`update: :${PORT} did not accept /api/shutdown — using the pid-pinned stop for pid ${pid}`);
      accepted = await runGatewayStop(pid);
    }
    if (!accepted) {
      glog(`update: the adopted gateway on :${PORT} did not accept a stop`);
    } else if (await waitForPortFree(adoptedTimeoutMs)) {
      // A graceful stop releases the port before the process exits, and the
      // draining process still loads code from these files, so the swap waits
      // for the exit itself.
      const exit = await waitForProcessExit({
        pids: incumbentPids,
        isAlive: (probePid) => {
          try { processObj.kill(probePid, 0); return true; }
          catch (error) { return Boolean(error && error.code === "EPERM"); }
        },
        sleep: (ms) => new Promise((resolve) => setTimeoutFn(resolve, ms)),
        timeoutMs: adoptedTimeoutMs,
      });
      if (exit !== "exited") {
        glog(`update: pid ${pid} released :${PORT} but is still running — refusing to replace its files`);
        throw gatewayStillRunningError(PORT, adoptedGatewayStopCommand());
      }
      if (getGatewayOwnership() === "reused-service") {
        // A service manager can start the gateway again from the same files.
        // Give it the same bounded rebind grace the launch paths do, so a
        // restarted gateway is seen before the swap rather than during it.
        await waitForServiceRebind({
          isPortBound: async () => (await probeGatewayPortBinding(PORT)) !== "free",
          sleep: (ms) => new Promise((resolve) => setTimeoutFn(resolve, ms)),
        });
      }
    }
    if (await isCurrentBundleGateway()) {
      glog(`update: a gateway from this app's bundle still holds :${PORT} — refusing to replace its files`);
      throw gatewayStillRunningError(PORT, adoptedGatewayStopCommand());
    }
    glog(`update: no gateway from this app's bundle holds :${PORT}`);
  }

  // The spawned child's descendants that run from this bundle, each with the
  // identity (start time and command line) read while the child is still up.
  // A live descendant whose identity could not be read is kept with a null
  // identity: it is never signalled, and the stop refuses while it lives.
  // Windows is left out: its graceful stop already tree-kills the child.
  async function spawnedGatewayDescendants() {
    const gateway = getGatewayProcess();
    if (IS_WIN || !processObj.resourcesPath || !gateway || gateway.exitCode !== null || !gateway.pid) return [];
    const bundleRoot = path.resolve(processObj.resourcesPath) + path.sep;
    let pids = [];
    try { pids = await posixDescendantPids(gateway.pid); } catch { return []; }
    const entries = [];
    for (const pid of Array.isArray(pids) ? pids : []) {
      const identity = await readIdentity(pid);
      if (identity === null ? pidIsAlive(pid) : identity.includes(bundleRoot)) entries.push({ pid, identity });
    }
    return entries;
  }

  // null when ps could not answer, "" when it reports no such pid.
  async function readIdentity(pid) {
    try {
      const identity = await psIdentity(pid);
      return identity === null ? null : String(identity || "");
    } catch {
      return null;
    }
  }

  function pidIsAlive(pid) {
    try { processObj.kill(pid, 0); return true; }
    catch (error) { return Boolean(error && error.code === "EPERM"); }
  }

  // The start time alone (lstart's five fields): a process that execs or
  // rewrites its arguments keeps it, so only a reused pid changes it.
  function birthOf(identity) {
    return identity.trim().split(/\s+/).slice(0, 5).join(" ");
  }

  // The recorded descendants not yet proven gone, each with `confirmed` set
  // when its start time matched on this read. A pid that exited and was reused
  // starts at another time, so it never matches and counts as gone; one whose
  // identity cannot be read now, or was not read at listing, stays unconfirmed.
  async function stillRunning(entries) {
    const running = [];
    for (const entry of entries) {
      if (!pidIsAlive(entry.pid)) continue;
      const identity = entry.identity === null ? null : await readIdentity(entry.pid);
      if (identity === null) running.push({ ...entry, confirmed: false });
      else if (identity && birthOf(identity) === birthOf(entry.identity)) running.push({ ...entry, confirmed: true });
    }
    return running;
  }

  async function waitForExit(entries, graceMs, pollMs) {
    const until = Date.now() + graceMs;
    let running = await stillRunning(entries);
    while (running.length && Date.now() < until) {
      await new Promise((resolve) => setTimeoutFn(resolve, pollMs));
      running = await stillRunning(running);
    }
    return running;
  }

  // Only a confirmed pid is signalled, and only if its start time still matches
  // on a read taken right before its own signal, with no other read between.
  async function signalAll(entries, signal) {
    for (const { pid, identity, confirmed } of entries) {
      if (!confirmed) continue;
      const current = await readIdentity(pid);
      if (!current || birthOf(current) !== birthOf(identity)) continue;
      try { processObj.kill(pid, signal); }
      catch (error) { glog(`update: ${signal} pid=${pid} failed: ${error && error.message}`); }
    }
  }

  // Rejects with GATEWAY_STILL_RUNNING when one is still alive after SIGKILL,
  // or still alive with an identity ps could not read, so the lane refuses the
  // swap ShipIt would abort.
  async function stopBundleLeftovers(entries, { graceMs, pollMs }) {
    let running = await stillRunning(entries);
    if (!running.length) return;
    glog(`update: ${running.length} process(es) from this app's bundle outlived the gateway — stopping them before the update`);
    await signalAll(running, "SIGTERM");
    running = await waitForExit(running, graceMs, pollMs);
    if (!running.length) return;
    await signalAll(running, "SIGKILL");
    running = await waitForExit(running, graceMs, pollMs);
    if (!running.length) return;
    glog(`update: pid(s) ${running.map((entry) => entry.pid).join(", ")} from this app's bundle survived SIGKILL or could not be identified — refusing to replace its files`);
    throw gatewayStillRunningError(PORT, "");
  }

  function killGatewayTreeOnWindowsBounded(pid) {
    return windowsTaskkill(pid, {
      isTrustedCommand: isTrustedWindowsGatewayCommand,
      getCommandFn: (probePid) => windowsProcessCommand(probePid, {
        powershellTimeoutMs: 3000,
        wmicTimeoutMs: 2000,
      }),
      timeoutMs: 5000,
    });
  }

  // Wedge recovery has no graceful endpoint: the loop serving it is frozen.
  // POSIX lets the parent reap its own children; Windows requires a tree kill or
  // detached kiro-cli/MCP descendants survive with the data-home locks.
  async function killGatewayProcessTree(gateway, signal) {
    // A child killed by a signal exits with exitCode null and signalCode set.
    if (!gateway || gateway.exitCode !== null || gateway.signalCode) return;
    const killPid = () => {
      try { gateway.kill(signal); }
      catch (error) { glog(`${signal} failed: ${error && error.message}`); }
    };
    if (!gateway.pid) { killPid(); return; }
    if (!IS_WIN) {
      // The child may be a launcher that forked the real gateway (a package
      // manager's shim) instead of exec'ing it. Killing only the child leaves
      // that gateway alive, re-parented to init, holding the port and lock --
      // and a PPID-1 holder is then treated as service-managed and never
      // evicted. List the tree BEFORE the kill re-parents it.
      const descendants = await posixDescendantPids(gateway.pid);
      for (const pid of descendants) {
        try { processObj.kill(pid, signal); }
        catch (error) { glog(`${signal} descendant pid=${pid} failed: ${error && error.message}`); }
      }
      if (descendants.length) glog(`${signal} sent to ${descendants.length} descendant(s) of pid=${gateway.pid}`);
      killPid();
      return;
    }
    // `gateway` is the live ChildProcess this app spawned (exitCode and
    // signalCode checked above), and Windows does not reuse a pid while that handle is open, so the
    // command-line identity read proves nothing here. Skipping it keeps a slow
    // read on a busy machine from turning the tree kill into a parent-only kill.
    try {
      await windowsTaskkillTreeFn(gateway.pid);
    } catch (error) {
      glog(`tree kill failed (${error && error.message}) — falling back to a single-pid kill`);
      killPid();
    }
  }

  return {
    stopGatewayGracefully,
    stopGatewayForUpdate,
    killGatewayProcessTree,
  };
}

module.exports = { createShutdown };
