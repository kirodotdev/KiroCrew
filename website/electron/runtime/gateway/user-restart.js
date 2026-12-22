"use strict";

const { RESTART_CLAIM_REFUSED } = require("../../gateway-stop");

const RESTARTING_STATUS = "Restarting gateway…";

/**
 * Settings → About's "Restart gateway" in the desktop app: stop the gateway
 * this app spawned, start a fresh one, and reconnect the main window to it.
 *
 * The restart goes through the app instead of the gateway's own
 * `POST /api/restart` because that endpoint replaces the process with
 * `os.execv`, which this supervisor cannot follow. On macOS and Linux the pid
 * stays the same while the port is down until the successor binds, and the
 * liveness monitor reads six missed probes (about 50-60s) as a wedge and
 * SIGKILLs a successor that is still booting. On Windows CPython's `execv`
 * starts a new process and exits the old one, so the supervisor sees its child
 * exit, drops it, and quitting the app no longer stops the gateway. Stopping
 * and respawning here keeps the child, its liveness monitor and its quit stop
 * owned by the supervisor throughout.
 *
 * Only a gateway this app spawned and still runs is restarted, and only from
 * the main window while it is connected to it (an armed liveness monitor). An
 * adopted gateway (a terminal's, a service's) and a remote crew are not this
 * app's to stop, and a connect or recovery already in flight owns the gateway.
 */
function createUserRestart({
  backendUrl,
  log = () => {},
  mainWindow,
  quitting,
  isInstallingUpdate,
  paintLoadingScreen,
  sendStatus,
  getGatewayProcess,
  getGatewayOwnership,
  getLivenessMonitor,
  setLivenessMonitor,
  setRestartingGateway,
  setGatewayStartFailure,
  stopGatewayGracefully,
  respawnGateway,
  respawnSuperseded,
  showLoadingThenConnect,
}) {
  let inFlight = false;

  /**
   * Whether `window` may restart the gateway right now.
   *
   * @param {object} window  the sender's window, resolved by the trusted process.
   * @returns {boolean}
   */
  function canRestartGateway(window) {
    if (inFlight || quitting() || isInstallingUpdate()) return false;
    if (!window || window.isDestroyed() || window !== mainWindow()) return false;
    if (getGatewayOwnership() !== "spawned") return false;
    const child = getGatewayProcess();
    if (!child || child.exitCode !== null) return false;
    return !!getLivenessMonitor();
  }

  /**
   * Start the restart. Resolves before it finishes: the restart replaces the
   * page that asked, so that page cannot wait for its answer.
   *
   * @param {object} window
   * @param {object} [options]
   * @param {string} [options.source]  who asked, for the log line.
   * @param {() => Promise<boolean>} [options.beforeStop]  asked once the splash
   *        is up, right before the stop; false withdraws the restart and
   *        reconnects the window to the gateway that is still running.
   * @param {boolean} [options.quiet]  an unattended restart: the splash and the
   *        reconnect never raise or focus the window.
   * @param {string} [options.claim]  the claim the gateway granted for this restart.
   *        The gateway accepts the stop only while it stands; otherwise the restart
   *        is withdrawn, with no signal, as `beforeStop`'s false withdraws it.
   * @returns {"restarting"|"unavailable"}
   */
  function restartGateway(window, { source = "Settings", beforeStop = null, quiet = false, claim = "" } = {}) {
    if (!canRestartGateway(window)) return "unavailable";
    inFlight = true;
    void performRestart(window, { source, beforeStop, quiet, claim })
      .catch((error) => log(`gateway restart: failed: ${error && error.message}`))
      .finally(() => { inFlight = false; });
    return "restarting";
  }

  // The page the user was on, so the reconnect lands them back on it.
  function currentPath(window) {
    try {
      const url = new URL(window.webContents.getURL());
      return url.origin === backendUrl ? `${url.pathname}${url.search}${url.hash}` : "";
    } catch {
      return "";
    }
  }

  async function performRestart(window, { source, beforeStop, quiet, claim }) {
    log(`gateway restart: requested from ${source} — stopping the gateway this app runs`);
    const initialPath = currentPath(window);
    // Nothing was stopped: back to the gateway that is still running.
    const withdraw = async (why) => {
      log(`gateway restart: ${why}; reconnecting`);
      setRestartingGateway(false);
      if (window.isDestroyed() || quitting()) return;
      await showLoadingThenConnect(window, backendUrl, { initialPath, reconnect: quiet });
    };
    // The stop below is deliberate; the monitor would read it as a wedge.
    const monitor = getLivenessMonitor();
    if (monitor) {
      monitor.stop();
      setLivenessMonitor(null);
    }
    const child = getGatewayProcess();
    setRestartingGateway(true);
    await paintLoadingScreen(window, { reconnect: quiet });
    sendStatus(RESTARTING_STATUS);
    // An unattended restart asks once more right before the stop, so the time
    // the splash took cannot stand between its last answer and the stop.
    if (beforeStop && !(getGatewayProcess() === child && await beforeStop().catch(() => false))) {
      await withdraw(`${source} withdrew the restart before the stop`);
      return;
    }
    try {
      // A planned restart: the gateway records the chats this stop cuts so the
      // new process resumes them, on the same build too, as `POST /api/restart` does.
      await stopGatewayGracefully({ restart: claim || true });
    } catch (error) {
      if (error && error.code === RESTART_CLAIM_REFUSED) {
        await withdraw(error.message);
        return;
      }
      // The connect below still runs: a gateway left holding the port is then
      // met by the launch's own holder checks and dialogs, never a blank splash.
      log(`gateway restart: stopping the gateway failed: ${error && error.message}`);
    }
    // The stopped child's exit filed a start failure for it; the respawn must
    // not read that as its own.
    setGatewayStartFailure(null);
    setRestartingGateway(false);
    // Respawned even when the window closed meanwhile (the app lives on in the
    // tray), so the next window finds a gateway; only the connect needs it.
    if (quitting()) return;
    // Through the respawn owner, so a dialog Retry or an update install that
    // took over meanwhile is joined or wins instead of racing a second launch.
    if ((await respawnGateway()) === respawnSuperseded) return;
    if (window.isDestroyed() || quitting()) return;
    await showLoadingThenConnect(window, backendUrl, { initialPath, reconnect: quiet });
  }

  return { canRestartGateway, restartGateway };
}

module.exports = { RESTARTING_STATUS, createUserRestart };
