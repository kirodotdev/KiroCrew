"use strict";

// Know before Quit (#59548).
//
// A dashboard page tells the shell, through the preload's one setter
// (`unsavedEditAPI.set`), whether it holds an unsaved edit: one yes/no per
// window, no text, nothing stored. A Quit a person starts (the menu or its
// shortcut, the tray, the main window's close button set to quit) reads the
// count first:
//   - none: the quit runs exactly as it did before, and no page is touched;
//   - one or more: one native dialog asks BEFORE anything closes. Stay changes
//     nothing; Quit runs the same quit.
//
// Every fault ends as that same quit or as the one dialog, never as a quit
// that cannot happen and never as a hold nobody can see: a dialog that throws
// or rejects quits; a flag that never arrived reads as none; a flag left by a
// hung page asks. Roads that cannot wait for an answer (an update install, a
// signal, an OS logout or shutdown) never come here and quit as before.

const CHANNEL = "unsaved-edit:set";

/**
 * Keep the per-window flag.
 *
 * Only a window's own main frame may set it, and only with a boolean: an
 * iframe inside the page, or any other value, is dropped. The flag goes when
 * its document goes: another main-frame document committed (a reload
 * included), the page's renderer ending, or the contents being destroyed.
 *
 * @param {object} deps
 * @param {{on: (channel: string, fn: Function) => void}} deps.ipcMain
 * @param {{fromId: (id: number) => any}} deps.webContents
 * @param {{on: Function} | null} [deps.app] for the titles pages set themselves; none, no names
 * @returns {{count: () => number, titles: () => string[]}}
 */
function createUnsavedEdits({ ipcMain, webContents, app = null }) {
  const unsaved = new Set();
  const watched = new Set();
  // The title each page set itself (`<title>` or `document.title`), never one
  // the browser made from the address; a new document drops it.
  const pageTitles = new Map();
  if (app && app.on) app.on("web-contents-created", (_e, contents) => {
    const id = contents.id;
    contents.on("page-title-updated", (_ev, title, explicitSet) => { if (explicitSet === true) pageTitles.set(id, title); });
    contents.on("did-navigate", () => pageTitles.delete(id));
    contents.once("destroyed", () => pageTitles.delete(id));
  });

  function watch(contents) {
    const id = contents.id;
    if (watched.has(id)) return;
    watched.add(id);
    const clear = () => { unsaved.delete(id); };
    // Clear once a replacement main-frame document commits, a page or an
    // error page, not when a navigation starts: a started navigation can
    // still be refused (`will-navigate`, `will-redirect`), stopped, or end as
    // a 204 or a download, and then the edit is still open. An in-page move
    // commits neither event. ERR_ABORTED (-3) is a navigation that ended with
    // the old document still loaded, so it keeps the flag.
    contents.on("did-navigate", clear);
    contents.on("did-fail-provisional-load", (_event, code, _text, _url, isMainFrame) => {
      if (isMainFrame && code !== -3) clear();
    });
    contents.on("render-process-gone", clear);
    contents.once("destroyed", () => {
      clear();
      watched.delete(id);
    });
  }

  function mainFrameSender(event) {
    const contents = event && event.sender;
    const frame = event && event.senderFrame;
    if (!contents || !frame || contents.isDestroyed()) return null;
    const main = contents.mainFrame;
    if (!main || frame.processId !== main.processId || frame.routingId !== main.routingId) return null;
    return contents;
  }

  ipcMain.on("unsaved-edit:set", (event, value) => {
    if (typeof value !== "boolean") return;
    let contents = null;
    try {
      contents = mainFrameSender(event);
    } catch {
      contents = null;
    }
    if (!contents) return;
    watch(contents);
    if (value) unsaved.add(contents.id);
    else unsaved.delete(contents.id);
  });

  const live = () => [...unsaved].map((id) => webContents.fromId(id)).filter((c) => c && !c.isDestroyed());
  // A page-set title holding the window's own address, its host (with or
  // without the port) or a token= is not listed; case does not matter.
  const listed = (c) => {
    const t = pageTitles.get(c.id) || "";
    const lower = t.toLowerCase();
    const url = String(c.getURL()).toLowerCase();
    const host = /^https?:/.test(url) ? new URL(url).hostname : "";
    return t && !lower.includes("token=") && !(url && lower.includes(url)) && !(host && lower.includes(host)) ? t : "";
  };
  return { count: () => live().length, titles: () => live().map(listed) };
}

// Name up to three flagged windows by title, then "and N more" (untitled ones
// are counted there, not named). No named window, a count that moved, or any
// throw gives the plain sentence instead.
function unsavedDetail(n, titles) {
  const plain = n === 1 ? "A window has an edit that is not saved yet." : `${n} windows have edits that are not saved yet.`;
  try {
    const t = titles();
    const names = t.length === n ? t.filter((s) => typeof s === "string" && s.trim()).slice(0, 3).map((s) => `"${s.trim()}"`) : [];
    if (!names.length) return plain;
    if (n > names.length) names.push(`${n - names.length} more`);
    const last = names.pop();
    return `${names.length ? `${names.join(", ")} and ` : ""}${last} ${n === 1 ? "has an edit that is" : "have edits that are"} not saved yet.`;
  } catch {
    return plain;
  }
}

/**
 * Build the Quit a person starts.
 *
 * `quitAsking(quit)` runs `quit` at once when no window holds an unsaved edit.
 * Otherwise it shows one dialog and runs `quit` only on Quit. A second Quit
 * while the dialog is open runs `quit` at once: the person asked twice.
 *
 * @param {object} deps
 * @param {{showMessageBox: (options: object) => Promise<{response: number}>}} deps.dialog
 * @param {() => number} deps.countUnsaved
 * @param {() => string[]} [deps.unsavedTitles] the flagged windows' titles, for the detail line
 * @param {() => boolean} deps.isQuitting
 * @param {(msg: string) => void} [deps.log]
 * @returns {(quit: () => void) => void}
 */
function createUnsavedQuit({ dialog, countUnsaved, unsavedTitles = () => [], isQuitting, log = () => {} }) {
  let asking = false;
  return function quitAsking(quit) {
    let n = 0;
    try {
      n = countUnsaved();
    } catch (e) {
      log(`quit: unsaved count unreadable (${e && e.message}); quitting`);
      n = 0;
    }
    if (!(n > 0) || asking || isQuitting()) {
      quit();
      return;
    }
    asking = true;
    log(`quit: ${n} window(s) hold an unsaved edit; asking`);
    const settle = (go) => {
      asking = false;
      if (isQuitting()) return;
      if (go) quit();
    };
    let shown;
    try {
      shown = dialog.showMessageBox({
        type: "warning",
        title: "Unsaved changes",
        message: "Quit and lose your unsaved changes?",
        detail: unsavedDetail(n, unsavedTitles),
        buttons: ["Quit", "Stay"],
        // Return and Escape both keep the edit.
        defaultId: 1,
        cancelId: 1,
        noLink: true,
      });
    } catch (e) {
      log(`quit: unsaved dialog failed (${e && e.message}); quitting`);
      settle(true);
      return;
    }
    Promise.resolve(shown).then(
      // Only a real Stay keeps the app open; any other answer is the quit.
      (result) => settle(!(result && result.response === 1)),
      (e) => {
        log(`quit: unsaved dialog failed (${e && e.message}); quitting`);
        settle(true);
      },
    );
  };
}

module.exports = { CHANNEL, createUnsavedEdits, createUnsavedQuit, unsavedDetail };
