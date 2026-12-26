"use strict";

/**
 * The gateway's graceful stop at a Windows session end.
 *
 * Windows shutdown, restart and sign-out end the app without a quit: Electron
 * emits `session-end` on each window (BaseWindow, not App) and never
 * `before-quit`. The quit path is where the app posts `/api/shutdown` to the
 * gateway it supervises, so without this the gateway gets no graceful stop at
 * all: Windows ends it and its kiro-cli runtimes, the next boot reclaims a
 * stale lock, and the sessions that were open are recorded as crashed.
 *
 * `session-end` starts the same fire-and-forget stop a tray quit makes. It does
 * not hold the session end: Windows gives the app a few seconds, so the stop is
 * started early, not awaited.
 *
 * Whichever of the session end and the quit stops the gateway first owns the
 * stop, so a quit that follows a session end does not stop it twice, and a
 * session end that follows a quit does not either. Repeated quits keep their
 * present behaviour: each one still stops, as before this module.
 *
 * @param {{
 *   platform?: string,
 *   stop: (options: {userStop: boolean, restart: boolean}) => void,
 *   onSessionEnd?: () => void,
 *   log?: (line: string) => void,
 * }} deps
 *   `stop` is the supervisor's `stopOnQuit`. `onSessionEnd` runs first on every
 *   session end, before the stop, so the caller can note that the OS is ending
 *   the session.
 * @returns {{watch: (win: object) => void, claimQuitStop: () => boolean}}
 */
function createSessionEndStop({
  platform = process.platform,
  stop,
  onSessionEnd = () => {},
  log = () => {},
} = {}) {
  if (typeof stop !== "function") throw new Error("createSessionEndStop: stop is required");

  // "quit" or "session-end": which path stopped the gateway first, or null.
  let owner = null;
  const watched = new WeakSet();

  function handleSessionEnd() {
    try {
      onSessionEnd();
    } catch {
      // The stop below matters more than the caller's note.
    }
    if (owner !== null) return;
    owner = "session-end";
    log("session end: Windows is ending the session; stopping the gateway");
    stop({ userStop: false, restart: false });
  }

  /**
   * Listen for `session-end` on a main window. Called for every main window the
   * app builds, so a window recreated after the first one is watched too. A
   * no-op off Windows, where Electron never emits the event.
   */
  function watch(win) {
    if (platform !== "win32" || !win || typeof win.once !== "function") return;
    if (typeof win.isDestroyed === "function" && win.isDestroyed()) return;
    if (watched.has(win)) return;
    watched.add(win);
    win.once("session-end", handleSessionEnd);
  }

  /**
   * Whether the quit path should stop the gateway: false once a session end has
   * stopped it, else true. A true answer makes the quit the owner, so a session
   * end that follows does not stop it again.
   */
  function claimQuitStop() {
    if (owner === "session-end") return false;
    owner = "quit";
    return true;
  }

  return { watch, claimQuitStop };
}

module.exports = { createSessionEndStop };
