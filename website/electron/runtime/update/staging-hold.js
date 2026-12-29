"use strict";

// The longest a quit is held while Squirrel.Mac stages the update. A healthy
// ~900MB stage takes about 40s; this bound only keeps a wedged installer from
// leaving an app the user can never quit.
const STAGING_QUIT_HOLD_MAX_MS = 10 * 60 * 1000;
// How long after `before-quit-for-update` Squirrel's own quit may take before the
// app exits anyway. Squirrel has already staged the update by then, so its handoff
// to ShipIt takes well under a second; this only bounds a stall.
const DARWIN_HANDOFF_DEADLINE_MS = 60 * 1000;

/**
 * Hold every quit while Squirrel.Mac stages the update.
 *
 * On darwin quitAndInstall() returns at once and Squirrel then pulls the zip
 * over the loopback proxy, unpacks and verifies it, about 40s for a real
 * build. Until `before-quit-for-update` fires, ShipIt is not armed, so any quit
 * in that window -- a second Cmd+Q, Quit from the Dock or tray, the window's
 * close button -- kills the stage and the app reopens on the OLD
 * version with no error. Both install paths stop holding before they call
 * quitAndInstall() (the manual path removes deferredInstallOnQuit, the quit
 * path's once-listener is spent), so this hold is the only guard there.
 *
 * Released when the installer takes over, when the install fails
 * (feed-lane.js, reportUpdaterFailure, replays a held quit), or after
 * STAGING_QUIT_HOLD_MAX_MS. A log-out, a restart or a shut-down of the Mac is not
 * held: the stage is lost, and the update waits for the next quit.
 * Darwin only: the Windows and Linux installers quit the app themselves at
 * once, and holding that quit would block the install.
 *
 * @param {{app: object, osPlatform: string, log: object, isOsSessionEnding: () => boolean, onSessionEnd: () => void, onStuck: (limitMs: number) => void}} deps
 *   `onSessionEnd` runs when the end of the session takes the stage with it, `onStuck` when
 *   the installer has not taken over within the limit.
 */
function createStagingHold({ app, osPlatform, log, isOsSessionEnding, onSessionEnd, onStuck }) {
  let hold = null;
  let quitHeld = false;

  function start(reason) {
    if (osPlatform !== "darwin" || hold) return;
    const onQuit = (event) => {
      if (isOsSessionEnding()) {
        log.info(`[update] the OS is ending the session while the installer stages the update (${reason}): the quit goes on`);
        release();
        onSessionEnd();
        return;
      }
      event.preventDefault();
      // Re-armed per quit, the pattern deferredInstallOnQuit uses.
      app.once("before-quit", onQuit);
      if (quitHeld) return;
      quitHeld = true;
      log.info(`[update] quit requested while the installer stages the update (${reason}): holding it`);
    };
    const timer = setTimeout(() => {
      log.error(`[update] installer did not take over within ${STAGING_QUIT_HOLD_MAX_MS}ms (${reason}): no longer holding quits`);
      onStuck(STAGING_QUIT_HOLD_MAX_MS);
    }, STAGING_QUIT_HOLD_MAX_MS);
    if (typeof timer.unref === "function") timer.unref();
    hold = { onQuit, timer };
    quitHeld = false;
    app.once("before-quit", onQuit);
  }

  /** Stop holding quits. Returns whether a quit was held, so a caller can replay it. */
  function release() {
    if (!hold) return false;
    app.removeListener("before-quit", hold.onQuit);
    clearTimeout(hold.timer);
    hold = null;
    const held = quitHeld;
    quitHeld = false;
    return held;
  }

  return { start, release, holds: () => hold !== null, quitHeld: () => quitHeld };
}

/**
 * Darwin half of the exit failsafe (feed-lane.js, forceExitFailsafe): wait for
 * Squirrel's own quit, which proves ShipIt has the install request, before arming
 * the exit timer with `arm`. If a window is still open after `windowLimitMs`,
 * destroy it: `destroy()` skips the `close` event a window can veto, and the empty
 * window list is what lets Electron call Squirrel.
 *
 * @param {{app: object, log: object, getAllWindows: () => object[], isInstalling: () => boolean, windowLimitMs: number}} deps
 */
function awaitDarwinHandoff({ app, log, getAllWindows, isInstalling, windowLimitMs }, reason, arm) {
  let handedOff = false;
  const onHandoffQuit = () => {
    handedOff = true;
    clearTimeout(windowBackstop);
    clearTimeout(handoffDeadline);
    log.info(`[update] the installer waits for this app to end (${reason}); arming the exit failsafe`);
    arm();
  };
  // Last resort when Squirrel's quit never comes. Without it a handoff that
  // stalls leaves a running app with no windows. An install failure reported
  // in the meantime ends the install and owns the recovery, so it is left
  // alone.
  const handoffDeadline = setTimeout(() => {
    if (handedOff || !isInstalling()) return;
    log.error(`[update] Squirrel did not quit the app within ${DARWIN_HANDOFF_DEADLINE_MS}ms of the installer taking over (${reason}): exiting`);
    try { app.exit(0); } catch { process.exit(0); }
  }, DARWIN_HANDOFF_DEADLINE_MS);
  if (typeof handoffDeadline.unref === "function") handoffDeadline.unref();
  const windowBackstop = setTimeout(() => {
    if (handedOff) return;
    let open = [];
    try { open = (getAllWindows() || []).filter((w) => w && !w.isDestroyed()); } catch { open = []; }
    if (open.length === 0) return;
    log.error(`[update] ${open.length} window(s) still open ${windowLimitMs}ms after the installer took over (${reason}): closing them so Squirrel can hand off to ShipIt`);
    for (const w of open) {
      try { w.destroy(); } catch { /* already gone */ }
    }
  }, windowLimitMs);
  if (typeof windowBackstop.unref === "function") windowBackstop.unref();
  log.info(`[update] installer took over (${reason}): waiting for the windows to close and Squirrel to hand off`);
  app.once("before-quit", onHandoffQuit);
}

module.exports = { createStagingHold, awaitDarwinHandoff };
