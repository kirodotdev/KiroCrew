"use strict";

/**
 * The native menu's sharing actions for a window on a Remote Crew while no
 * local gateway runs (issue 29949, G1).
 *
 * Every step is native and every value has a trusted source:
 * - which crew: the window's own launch port, turned into the id of a
 *   connection THIS APP configured (`desktop-<port>`); the host refuses any id
 *   the app's own store did not name, so no page picks the target (B13);
 * - what the dialog says: read back from the host (the crew name from the app's
 *   store, the local tool list from this computer's MCP config);
 * - the folder: the OS picker; the tools: one native yes/no each (default No);
 * - the grant: written by the host with the local gateway's own share path,
 *   OS keyring and Off generation.
 * The local opt-in is not here: the preview is turned on only in a local
 * gateway's Settings > Developer > Feature Previews, and while it is off no
 * sharing item shows.
 * No page can reach any of this: there is no IPC channel for it, only menu
 * items. Off and revoke only narrow.
 */

const { askNative } = require("./connected-computers");

const DESCRIBE_TIMEOUT_MS = 10000;
// One SSH enrollment, with ssh's own connect budget and the remote's answer.
const SHARE_TIMEOUT_MS = 180000;
const STATUS_TIMEOUT_MS = 10000;
const REVOKE_TIMEOUT_MS = 30000;
// A message box holds a handful of buttons; more grants are listed, not offered.
const MAX_STATUS_BUTTONS = 6;

const ENGAGED = new Set(["running", "starting", "restarting", "elsewhere", "failed"]);

/**
 * Which sharing menu items show for a host state. Every item stays hidden
 * while sharing cannot work here: unsupported, stopped, the local preview
 * switch off ("disabled"), still being read ("checking") or unreadable
 * ("unknown"). Only a host that was spawned can show them.
 */
function menuVisibility(state) {
  const on = ENGAGED.has(state);
  return { share: on, status: on, off: on };
}

const NOT_RUNNING = {
  elsewhere: [
    "The Kiro Crew gateway on this computer manages sharing.",
    "Open its dashboard and use Settings > Connected computers.",
  ],
  failed: [
    "Sharing could not start on this computer.",
    "The details are in the app log. Quit and reopen the app to try again.",
  ],
  starting: ["Sharing is still starting.", "Try again in a moment."],
  restarting: ["Sharing is restarting.", "Try again in a moment."],
  unavailable: [
    "Sharing this computer is not available here.",
    "This system has no way to keep a shared folder fenced, so sharing stays off.",
  ],
  disabled: [
    "Sharing this computer is turned off.",
    "It is a feature preview that is off in this computer's Kiro Crew settings.",
  ],
  stopped: ["Sharing is not running.", "Quit and reopen the app to try again."],
};

/**
 * The switch as read: true on, false off, null unknown (a failed read). Never
 * rejects. The read is the Python flag authority's, including the edition and
 * Shared Crew exclusions; a read that finds it off also records that Off in the
 * data home (every active grant is revoked there), so no app's own storage
 * keeps it.
 *
 * @param {{readPreview: () => Promise<boolean | null>}} deps
 * @returns {Promise<boolean | null>}
 */
async function sharingSwitchOn({ readPreview }) {
  try {
    const value = await readPreview();
    return value === true || value === false ? value : null;
  } catch {
    return null;
  }
}

/**
 * One "Stop <folder>" button per share, named by the folder's last part. Two
 * shares of folders with the same name also name their Remote Crew.
 */
function stopLabels(grants) {
  const base = (g) => {
    const parts = String(g.root || "").split(/[\\/]+/).filter(Boolean);
    return parts.length ? parts[parts.length - 1] : String(g.root || "/");
  };
  const names = grants.map(base);
  return grants.map((g, i) => {
    const repeated = names.filter((n) => n === names[i]).length > 1;
    const crew = g.gateway_label || g.instance_id;
    return repeated && crew ? `Stop ${names[i]} (${crew})` : `Stop ${names[i]}`;
  });
}

function createDesktopSharing({
  dialog,
  host,
  getWindow = () => null,
  getTargetPort,
  // The launcher an AppImage bundles (absolute), or "" where `kirocrew` is on PATH.
  getBundledCli = () => "",
  log = () => {},
}) {
  // The command the user can run here, quoted the way the token prompt quotes it.
  function offCommand() {
    let cli = "";
    try {
      cli = String(getBundledCli() || "").trim();
    } catch {
      cli = "";
    }
    const bin = cli ? (/\s/.test(cli) ? `"${cli}"` : cli) : "kirocrew";
    return `${bin} connected-computer off`;
  }

  function show(fn, opts) {
    const parent = getWindow();
    return parent ? fn.call(dialog, parent, opts) : fn.call(dialog, opts);
  }

  function notice(type, message, detail) {
    return show(dialog.showMessageBox, { type, buttons: ["OK"], defaultId: 0, noLink: true, message, detail });
  }

  async function explainNotRunning(state) {
    const [message, detail] = NOT_RUNNING[state] || NOT_RUNNING.stopped;
    await notice("info", message, detail);
    return { ok: false, code: state };
  }

  async function shareThisComputer() {
    const state = host.state();
    if (state !== "running") return explainNotRunning(state);
    // No cached keyring check: `describe` asks the keyring now, so a keyring
    // unlocked after the host started is used, and one locked since is refused.
    const instanceId = `desktop-${Number(getTargetPort())}`;
    const described = await host.request("describe", { instance_id: instanceId }, { timeoutMs: DESCRIBE_TIMEOUT_MS });
    if (!described || described.ok !== true || !described.instance) {
      const code = (described && described.code) || "describe_failed";
      if (code === "protection_unavailable") {
        await notice(
          "warning",
          "This computer cannot keep a sharing credential safe.",
          "Kiro Crew keeps it in the system keychain or keyring, and none is available. Nothing was shared.",
        );
      } else if (code === "unknown_instance") {
        await notice(
          "info",
          "This window is not a Remote Crew this app reaches over SSH.",
          "Set its SSH host with Connection > Set Remote Host…, then share again.",
        );
      } else {
        await notice("error", "Could not prepare sharing.", (described && described.error) || code);
      }
      return { ok: false, code };
    }
    const asked = await askNative(
      described.instance.name,
      described.mcp,
      { dialog, window: getWindow() },
      described.confinement,
    );
    if (!asked) return { ok: false, code: "cancelled" };
    const reply = await host.request(
      "share",
      // The token this describe opened: the host spends exactly this consent.
      { instance_id: instanceId, consent: described.consent, root: asked.root, mcp: asked.mcp },
      { timeoutMs: SHARE_TIMEOUT_MS },
    );
    if (reply && reply.ok === true && reply.grant) {
      await notice("info", `Shared with ${described.instance.name}.`, `Folder: ${reply.grant.root}`);
      return { ok: true, grant: reply.grant };
    }
    const code = (reply && reply.code) || "share_failed";
    if (code === "timeout" || code === "host_exited") {
      // No answer is not a refusal: the grant may already be saved.
      await notice(
        "warning",
        "Sharing did not answer.",
        "It may have finished. Check Connection > Sharing Status before trying again.",
      );
    } else {
      await notice("error", "Nothing was shared.", (reply && reply.error) || code);
    }
    log(`connected computers: share refused (${code})`);
    return { ok: false, code };
  }

  async function showSharingStatus() {
    const state = host.state();
    if (state !== "running") return explainNotRunning(state);
    const reply = await host.request("status", {}, { timeoutMs: STATUS_TIMEOUT_MS });
    if (!reply || reply.ok !== true || !Array.isArray(reply.grants)) {
      await notice("error", "Could not read sharing status.", (reply && reply.code) || "status_failed");
      return { ok: false, code: (reply && reply.code) || "status_failed" };
    }
    const active = reply.grants.filter((g) => g && g.status !== "revoked" && g.state !== "revoked");
    if (active.length === 0) {
      await notice("info", "This computer is not shared with any Remote Crew.", "");
      return { ok: true, revoked: null };
    }
    const lines = active.map((g) => `${g.root}  on ${g.gateway_label || g.instance_id}  (${g.state})`);
    const offered = active.slice(0, MAX_STATUS_BUTTONS);
    const choice = await show(dialog.showMessageBox, {
      type: "info",
      buttons: ["Done", ...stopLabels(offered)],
      defaultId: 0,
      cancelId: 0,
      noLink: true,
      message: `Shared with ${active.length} Remote Crew${active.length === 1 ? "" : "s"}`,
      detail: lines.join("\n"),
    });
    const picked = choice && choice.response > 0 ? offered[choice.response - 1] : null;
    if (!picked) return { ok: true, revoked: null };
    const sure = await show(dialog.showMessageBox, {
      type: "warning",
      buttons: ["Stop Sharing", "Cancel"],
      defaultId: 1,
      cancelId: 1,
      noLink: true,
      message: `Stop sharing ${picked.root}?`,
      detail: "Work running there stops now.",
    });
    if (!sure || sure.response !== 0) return { ok: true, revoked: null };
    const ended = await host.request("revoke", { grant_id: picked.grant_id }, { timeoutMs: REVOKE_TIMEOUT_MS });
    if (ended && ended.ok === true) {
      await notice("info", "Stopped sharing.", picked.root);
      return { ok: true, revoked: ended.revoked };
    }
    await notice("error", "Could not stop sharing.", (ended && (ended.error || ended.code)) || "revoke_failed");
    return { ok: false, code: (ended && ended.code) || "revoke_failed" };
  }

  async function turnOffSharing() {
    const state = host.state();
    if (state !== "running") {
      if (state === "elsewhere") return explainNotRunning(state);
      // No host runs here, so no connector does either; the CLI writes the Off.
      await notice(
        "info",
        "Sharing is not running in this app.",
        `To turn off every share on this computer, run: ${offCommand()}`,
      );
      return { ok: false, code: state };
    }
    const sure = await show(dialog.showMessageBox, {
      type: "warning",
      buttons: ["Turn Off", "Cancel"],
      defaultId: 1,
      cancelId: 1,
      noLink: true,
      message: "Turn off sharing with every Remote Crew?",
      detail: "Work running on this computer stops now. Each Remote Crew is told when it can be reached.",
    });
    if (!sure || sure.response !== 0) return { ok: false, code: "cancelled" };
    const reply = await host.request("off", {}, { timeoutMs: REVOKE_TIMEOUT_MS });
    if (reply && reply.ok === true) {
      const count = Array.isArray(reply.revoked) ? reply.revoked.length : 0;
      await notice("info", `Turned off ${count} share${count === 1 ? "" : "s"}.`, "");
      return { ok: true, revoked: reply.revoked || [] };
    }
    await notice(
      "error",
      "Could not confirm that sharing is off.",
      `Run: ${offCommand()}`,
    );
    return { ok: false, code: (reply && reply.code) || "off_failed" };
  }

  // One sharing flow at a time: a menu click while its dialogs are open (a
  // remote window can send one, windows-menu-model CONSENT_DIALOG_ITEM_IDS)
  // opens nothing more.
  let flowOpen = false;
  function oneAtATime(flow) {
    return async () => {
      if (flowOpen) return { ok: false, code: "busy" };
      flowOpen = true;
      try {
        return await flow();
      } finally {
        flowOpen = false;
      }
    };
  }

  return Object.freeze({
    shareThisComputer: oneAtATime(shareThisComputer),
    showSharingStatus: oneAtATime(showSharingStatus),
    turnOffSharing: oneAtATime(turnOffSharing),
  });
}

module.exports = {
  createDesktopSharing,
  stopLabels,
  sharingSwitchOn,
  menuVisibility,
  SHARE_TIMEOUT_MS,
  MAX_STATUS_BUTTONS,
};
