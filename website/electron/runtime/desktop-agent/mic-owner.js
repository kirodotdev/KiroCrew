"use strict";

// Which renderer holds the microphone, and the desktop agent's microphone step.
//
// When the panel starts listening it claims the mic, and every other dashboard
// renderer is told to stop its own voice input, so two documents never record
// at once. The setup step asks macOS for the grant only from the person's own
// click: the same recent-real-input check the Computer Use grant uses
// (computer-use-grant.js), because macOS shows an app one microphone prompt and
// it cannot be taken back. Reading the status never prompts.

const { hostsDashboard } = require("../../dashboard-session");
const { pressedJustBefore } = require("../../computer-use-grant");

/** Every answer the status read gives. */
const MIC_STATUSES = Object.freeze(["granted", "denied", "not-determined", "restricted", "unknown"]);

/**
 * @param {object} deps
 * @param {{ getAllWebContents: () => object[] }} deps.webContents Electron's module
 * @param {{ getMediaAccessStatus?: Function, askForMediaAccess?: Function }} deps.systemPreferences
 * @param {string} deps.platform `process.platform`
 * @param {string} deps.backendUrl the dashboard whose documents hear the stop
 * @param {(line: string) => void} [deps.log]
 */
function createMicOwner({ webContents, systemPreferences, platform, backendUrl, log = () => {} }) {
  /** The renderer that claimed the mic last, until it goes away. */
  let holder = null;
  let asking = null;
  /** Renderers already watched for going away: one watcher each, however often they claim. */
  const watched = new WeakSet();

  function status() {
    if (platform !== "darwin") return "unknown";
    try {
      const value = systemPreferences.getMediaAccessStatus("microphone");
      return MIC_STATUSES.includes(value) ? value : "unknown";
    } catch {
      return "unknown";
    }
  }

  /**
   * `claimant` takes the mic: every other dashboard document hears
   * `desktop-agent:stop-other-voice`, the claimant does not.
   */
  function claim(claimant) {
    if (!claimant || typeof claimant !== "object") return;
    holder = claimant;
    if (!watched.has(claimant)) {
      try {
        if (typeof claimant.once === "function") {
          claimant.once("destroyed", () => {
            if (holder === claimant) holder = null;
          });
          watched.add(claimant);
        }
      } catch {
        /* a claimant that cannot be watched is cleared on its next claim */
      }
    }
    let all = [];
    try {
      all = webContents.getAllWebContents();
    } catch (err) {
      log(`desktop agent mic: renderer list failed: ${err && err.message}`);
    }
    for (const wc of all) {
      if (!wc || wc === claimant) continue;
      try {
        if (wc.isDestroyed() || !hostsDashboard(wc, backendUrl)) continue;
        wc.send("desktop-agent:stop-other-voice");
      } catch {
        /* one renderer mid-teardown never stops the others hearing it */
      }
    }
  }

  /**
   * The setup step's ask. `arrival` is the real-input reading taken when the
   * call arrived (computer-use-grant.js `watchRealInput`).
   *
   * @returns {Promise<{granted: boolean, error: "" | "no_recent_input" | "unavailable"}>}
   */
  async function ask(arrival) {
    if (!pressedJustBefore(arrival)) return { granted: false, error: "no_recent_input" };
    if (platform !== "darwin" || !systemPreferences || typeof systemPreferences.askForMediaAccess !== "function") {
      return { granted: false, error: "unavailable" };
    }
    const now = status();
    if (now === "granted") return { granted: true, error: "" };
    // macOS answers a denied or restricted grant without a prompt; only the
    // person can change it, in System Settings.
    if (now === "denied" || now === "restricted") return { granted: false, error: "" };
    if (now !== "not-determined") return { granted: false, error: "unavailable" };
    // Two clicks that overlap share one prompt.
    if (!asking) {
      asking = Promise.resolve()
        .then(() => systemPreferences.askForMediaAccess("microphone"))
        .then((ok) => ({ granted: ok === true, error: "" }), (err) => {
          log(`desktop agent mic: ask failed: ${err && err.message}`);
          return { granted: false, error: "unavailable" };
        })
        .finally(() => {
          asking = null;
        });
    }
    return asking;
  }

  return { status, claim, ask, holder: () => holder };
}

module.exports = { createMicOwner, MIC_STATUSES };
