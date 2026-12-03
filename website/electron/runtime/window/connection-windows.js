"use strict";

const { dashboardRetryPath } = require("../../token-retry");
const { captureWindowState, sanitizeWindowState } = require("../../window-state");

// The connection windows of this run, kept in the app's store so the next
// launch can open them again.
const CONNECTION_WINDOWS_KEY = "connectionWindows";
// A hand-edited or damaged record must not open an unbounded number of windows.
const MAX_RESTORED_WINDOWS = 20;
const MAX_PATH_LENGTH = 2048;
const SAVE_DEBOUNCE_MS = 400;

/**
 * The dashboard route a reopened window loads: the path and query of `url`
 * when the gateway at `backendUrl` serves it, else `fallback` (the loading page
 * and the token prompt are local files). The sign-in token and the one-shot
 * `new` intent are dropped, so a reopened window never replays an old token and
 * never makes another blank chat.
 */
function restorablePath(url, backendUrl, fallback = "") {
  const route = dashboardRetryPath(url, backendUrl, null);
  if (route === null) return fallback;
  const target = new URL(route, backendUrl);
  target.searchParams.delete("new");
  const query = target.searchParams.toString();
  const path = `${target.pathname}${query ? `?${query}` : ""}`;
  return path.length <= MAX_PATH_LENGTH ? path : fallback;
}

/** The saved windows that are safe to open again, each rebuilt from checked parts. */
function readSavedWindows(saved) {
  if (!Array.isArray(saved)) return [];
  const windows = [];
  for (const raw of saved) {
    if (windows.length === MAX_RESTORED_WINDOWS) break;
    const port = raw && raw.port;
    if (!Number.isInteger(port) || port < 1 || port > 65535) continue;
    const backendUrl = `http://localhost:${port}`;
    let path = "/";
    try {
      path = restorablePath(new URL(String(raw.path || "/"), backendUrl).href, backendUrl, "/");
    } catch {
      // Not a URL at all: the gateway's own start page.
    }
    windows.push({ port, path, bounds: raw.bounds || null });
  }
  return windows;
}

/**
 * The record of open connection windows (menu New Connection Window… and New
 * Window), which the next launch opens again on the same gateways.
 *
 * Each window is saved while it is open: its gateway port, the dashboard page
 * it shows and its size and place. A window the user closes leaves the
 * record. A window that closes because the app is quitting stays in it, and
 * `forget()` is how a quit the user chose clears it. `restore()` opens the
 * last run's windows once, through `reopen`; until then they are kept in every
 * save.
 */
function createConnectionWindowRecord({
  store,
  isQuitting = () => false,
  displays = () => [],
  reopen,
  log = () => {},
  setTimeoutFn = setTimeout,
  clearTimeoutFn = clearTimeout,
}) {
  let pending = readSavedWindows(store.get(CONNECTION_WINDOWS_KEY));
  const open = new Map();

  // A write that fails (a full disk, a read-only folder) costs only the reopen,
  // never the window being opened or closed.
  function save() {
    try {
      store.set(CONNECTION_WINDOWS_KEY, [...pending, ...open.values()].slice(0, MAX_RESTORED_WINDOWS));
    } catch (error) {
      log(`connection windows: could not save the record: ${error && error.message}`);
    }
  }

  function boundsOf(win) {
    const state = captureWindowState(win);
    return state ? { x: state.x, y: state.y, width: state.width, height: state.height } : null;
  }

  /** Save `win`, a connection window on `backendUrl` opened at `path`, until it closes. */
  function track(win, { backendUrl, port, path = "" }) {
    const entry = {
      port,
      path: restorablePath(new URL(path || "/", backendUrl).href, backendUrl, "/"),
      bounds: boundsOf(win),
    };
    let timer = null;
    const saveSoon = () => {
      clearTimeoutFn(timer);
      timer = setTimeoutFn(() => {
        timer = null;
        save();
      }, SAVE_DEBOUNCE_MS);
    };
    const onNavigate = (url) => {
      const next = restorablePath(url, backendUrl, entry.path);
      if (next === entry.path) return;
      entry.path = next;
      saveSoon();
    };
    win.webContents.on("did-navigate", (_event, url) => onNavigate(url));
    win.webContents.on("did-navigate-in-page", (_event, url, isMainFrame) => {
      if (isMainFrame) onNavigate(url);
    });
    const onMove = () => {
      const bounds = boundsOf(win);
      if (!bounds) return;
      entry.bounds = bounds;
      saveSoon();
    };
    win.on("resize", onMove);
    win.on("move", onMove);
    win.on("closed", () => {
      clearTimeoutFn(timer);
      // A close after the quit began counts as the quit's, even one the user
      // makes while an update holds that quit; such a window comes back once.
      if (!isQuitting()) open.delete(win);
      save();
    });
    open.set(win, entry);
    save();
  }

  /**
   * Open the last run's windows again, each through `reopen` with its gateway
   * URL, port, route and checked size and place. Only the first call opens any.
   */
  function restore() {
    // A quit that began while the main window connected opens nothing now and
    // keeps the windows for the launch after it.
    if (isQuitting()) return;
    const saved = pending;
    pending = [];
    if (saved.length) log(`connection windows: reopening ${saved.length}`);
    for (const { port, path, bounds } of saved) {
      const { width, height, x, y } = sanitizeWindowState(bounds, {
        displays: displays(),
        restoreFullScreen: false,
      });
      const place = typeof x === "number" ? { x, y } : {};
      const failed = (error) => log(`connection windows: could not reopen :${port}: ${error && error.message}`);
      try {
        // Not awaited: a window whose gateway is down waits on its own loading
        // page while the others connect.
        Promise.resolve(reopen({
          backendUrl: `http://localhost:${port}`,
          port,
          path,
          bounds: { width, height, ...place },
        })).catch(failed);
      } catch (error) {
        failed(error);
      }
    }
    save();
  }

  /** Clear the record: after a Quit the user chose, no window comes back. */
  function forget() {
    pending = [];
    open.clear();
    save();
  }

  return { track, restore, forget };
}

module.exports = {
  CONNECTION_WINDOWS_KEY,
  MAX_RESTORED_WINDOWS,
  restorablePath,
  createConnectionWindowRecord,
};
