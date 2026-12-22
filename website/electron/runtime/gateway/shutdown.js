"use strict";

const {
  stopGatewayGracefully: stopGatewayProcessGracefully,
  postShutdown,
  gatewayStillRunningError,
  markUserStop,
  RESTART_CLAIM_REFUSED,
} = require("../../gateway-stop");
const { windowsProcessCommand, windowsTaskkill, windowsTaskkillTree } = require("../../windows-port");
const { waitForServiceRebind, waitForProcessExit } = require("../../gateway-recovery");
const { secretCandidates } = require("../../home-dir");

// How long the pre-update stop waits for an adopted gateway to release the port
// once it accepted the stop. The backend's own shutdown is budgeted at 20s (10s
// cooperative plus 10s margin, gateway_shutdown_budget.py), so this covers a
// full graceful stop with margin.
const ADOPTED_UPDATE_STOP_TIMEOUT_MS = 30_000;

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
  //
  // A call made while a stop runs joins it and returns its promise, so an update
  // on quit (main.js's quit listener and the update lane's stop) sends one
  // /api/shutdown. A joining Quit still leaves its user-stop mark, under the
  // same ownership test as the gone-child branch below. A joining relaunch
  // whose running stop did not say `restart` sends one more request with only
  // that flag, while the child this app spawned is still live, and awaits both.
  let stopInFlight = null;
  let restartSent = false;
  async function stopGatewayGracefully(options = {}) {
    if (stopInFlight) {
      if (options.userStop && getGatewayOwnership() === "spawned") {
        markUserStop({ kirocrewHome: path.dirname(secretCandidates()[0]), fsMod: fs, pathMod: path });
      }
      const gateway = getGatewayProcess();
      if (options.restart && !restartSent && gateway && gateway.exitCode === null) {
        restartSent = true;
        const told = postShutdown({
          backendUrl: BACKEND_URL,
          kirocrewHome: path.dirname(secretCandidates()[0]),
          httpMod: http,
          fsMod: fs,
          pathMod: path,
          restart: true,
        });
        return Promise.all([stopInFlight, told.catch(() => false)]).then(() => {});
      }
      return stopInFlight.catch((error) => {
        // The running stop was a claimed restart's, and the gateway refused it, so
        // nothing stopped. This caller's own stop still has to.
        if (!error || error.code !== RESTART_CLAIM_REFUSED) throw error;
        return stopGatewayGracefully(options);
      });
    }
    restartSent = Boolean(options.restart);
    stopInFlight = stopGatewayOnce(options).finally(() => { stopInFlight = null; });
    return stopInFlight;
  }

  async function stopGatewayOnce({ timeoutMs = 15000, userStop = false, restart = false } = {}) {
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
      // 3s PowerShell + 2s WMIC + 5s taskkill fits inside this stop's own hard
      // deadline, 18s (timeoutMs, 15s by default, plus the 3s safety net in
      // gateway-stop.js). The tree sweep is awaited because taskkill can emit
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
   * Rejects with GATEWAY_STILL_RUNNING (gateway-stop.js) when a gateway from
   * this bundle is still running afterwards: still holding the port, released
   * it but not exited, or started again by a service manager. The lane then
   * refuses the swap instead of running it.
   */
  // `restart`: the app relaunches after the install (the overnight update, a
  // Restart now), so the gateway records the chats it cuts for the next start.
  async function stopGatewayForUpdate({
    timeoutMs = 15000,
    adoptedTimeoutMs = ADOPTED_UPDATE_STOP_TIMEOUT_MS,
    restart = false,
  } = {}) {
    await stopGatewayGracefully({ timeoutMs, restart });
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
