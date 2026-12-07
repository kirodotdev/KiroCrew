"use strict";
// The update-found system notification, and the shell's copy of the switch that
// keeps it quiet.
//
// The feed lane raises one notification per discovered version
// (`lastNudgedVersion`). It is raised from the main process, before any window
// is asked, so the dashboard's "Remind me about updates" switch
// (`dashboard.update_reminders`, Settings > About) cannot be read at that
// moment: the shell keeps its own copy, `updateReminders`, on by default, which
// the dashboard writes through `update:set-reminders` each time its window has
// read the setting. The dashboard sends `true` while the gateway requires the
// update, so a required update still notifies.

const REMINDERS_KEY = "updateReminders";
const NUDGED_KEY = "lastNudgedVersion";

/**
 * @param {object} deps
 * @param {{name: string}} deps.app
 * @param {{get: Function, set: Function}} deps.store  the shell's electron-store
 * @param {Function} deps.Notification  Electron's Notification class
 * @param {() => void} deps.showMainWindow  what a click on the notification does
 * @returns {(version: string, opts?: {autoDownload?: boolean}) => void}
 */
function createUpdateFoundNotice({ app, store, Notification, showMainWindow }) {
  return (version, { autoDownload = false } = {}) => {
    // Reminders off: nothing is raised. Checked before the once-per-version
    // record is written, so a version found while they were off still
    // notifies once they are on again.
    if (store.get(REMINDERS_KEY, true) === false) return;
    if (!version || store.get(NUDGED_KEY, "") === version) return;
    store.set(NUDGED_KEY, version);
    try {
      const notification = new Notification({
        title: `${app.name} update available`,
        body: autoDownload
          ? `Version ${version} is downloading and will install the next time you quit. `
            + "Manage in Settings > About."
          : `Version ${version} is ready. Open Settings > About to download and install.`,
      });
      notification.on("click", showMainWindow);
      notification.show();
    } catch {
      // Native notifications are optional; discovery still succeeds.
    }
  };
}

/**
 * Store the dashboard's copy of the switch. Only a boolean is accepted, and an
 * unchanged value writes nothing.
 *
 * @param {{get: Function, set: Function}} store
 * @param {unknown} enabled
 * @returns {{ok: true} | {ok: false, error: string}}
 */
function setUpdateReminders(store, enabled) {
  if (typeof enabled !== "boolean") {
    return { ok: false, error: `invalid value: ${typeof enabled}` };
  }
  if (store.get(REMINDERS_KEY, true) !== enabled) store.set(REMINDERS_KEY, enabled);
  return { ok: true };
}

module.exports = { createUpdateFoundNotice, setUpdateReminders };
