"use strict";

/**
 * The connection windows that come back after the app relaunches (#46793).
 *
 * Connection → New Connection Window… (and New Session Window) builds a window
 * on some gateway port, and nothing else records it. So a relaunch (the
 * update's Restart now, a managed apply, the GPU fallback) used to bring back
 * only the main window. This owner keeps the ports of the connection windows
 * that are open and, on a quit that is a relaunch, writes them to the app's
 * store; the next launch takes the list once and opens one window per port.
 *
 * A quit the user chose clears the list, and the next launch clears it as it
 * reads it, so a window the user closed never comes back.
 *
 * A relaunching quit with no connection window open writes nothing. An update
 * install closes every window before its second `before-quit`, and a relaunch
 * can come before this launch has read the list (a start-time apply, the GPU
 * fallback during boot): an empty write there would drop the list that the
 * next launch still has to restore.
 */

const STORE_KEY = "relaunchConnectionWindows";
// shortcut: a fixed cap keeps a hand-edited store from opening hundreds of
// windows; raise it if someone really keeps more connection windows open.
const MAX_WINDOWS = 16;

/** The same range the New Connection Window prompt accepts. */
function isConnectionPort(port) {
  return Number.isInteger(port) && port >= 1 && port <= 65535;
}

function createRelaunchWindows({ store }) {
  // Insertion order is open order, so windows come back in the order they were opened.
  const open = new Map();

  /** Track a connection window on `port` until it closes. */
  function track(win, port) {
    if (!win || !isConnectionPort(port)) return;
    open.set(win, port);
    if (typeof win.on === "function") win.on("closed", () => open.delete(win));
  }

  /** The ports of the connection windows open now, one entry per window. */
  function openPorts() {
    const ports = [];
    for (const [win, port] of open) {
      if (typeof win.isDestroyed === "function" && win.isDestroyed()) continue;
      ports.push(port);
    }
    return ports;
  }

  /**
   * On `before-quit`: keep the open windows for a relaunch, forget them otherwise.
   * Also called before a successor handoff, whose `app.exit` skips `before-quit`.
   * @returns {boolean} whether a list was written.
   */
  function rememberOnQuit(relaunching) {
    if (!relaunching) {
      store.delete(STORE_KEY);
      return false;
    }
    const ports = openPorts().slice(0, MAX_WINDOWS);
    if (!ports.length) return false;
    store.set(STORE_KEY, ports);
    return true;
  }

  /** The ports a relaunch left, read once: the record is cleared as it is read. */
  function takeRemembered() {
    const raw = store.get(STORE_KEY);
    store.delete(STORE_KEY);
    if (!Array.isArray(raw)) return [];
    return raw.filter(isConnectionPort).slice(0, MAX_WINDOWS);
  }

  return { track, openPorts, rememberOnQuit, takeRemembered };
}

module.exports = { createRelaunchWindows, STORE_KEY, MAX_WINDOWS };
