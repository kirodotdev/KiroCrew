"use strict";

// The permission guide's window: a small panel under System Settings' window
// that holds the app's tile, for the person to drag into a Privacy & Security
// list.
//
// - `type: "panel"` on macOS: frameless, transparent, not resizable, at the
//   floating level so it stays above System Settings, and shown with
//   `showInactive()` so System Settings keeps focus. It never takes the
//   keyboard (`focusable: false`): macOS asks for the password right after the
//   drop, and what the person types must reach that window. A click and the
//   drag still reach the page (`acceptFirstMouse`). Its title stays
//   "Kiro Crew" whatever the page sets, which the Computer Use self denylist
//   matches.
// - It loads the dashboard's `/desktop-agent/guide?grant=<word>` route on the
//   dashboard's own origin, signed in the way the desktop agent's panel is
//   (the token exchange in token-retry.js, on the default session every
//   dashboard window shares). Its links open nothing and its top frame stays
//   on that origin.
// - `readFrame` reads System Settings' frame from the gateway through the
//   window's own session, which that sign-in left signed in, with a timeout,
//   and never rejects. It tells the gateway's answer of no window (null) apart
//   from a read that got no answer (undefined): a timeout, a failed request, a
//   non-2xx status, a body that does not parse or a frame that is not one.
// - Each open makes a new window and closes the one before; `close` destroys
//   it. Only the window open now reports going away (`onGone`).
//
// Electron, the preload path and the token mint are injected, so this file
// loads in plain Node.

const { dashboardUrlFor, loadDashboardWithToken } = require("../../token-retry");
const { validFrame, GUIDE_SIZE } = require("./placement");

const GUIDE_TITLE = "Kiro Crew";
const GUIDE_PATH = "/desktop-agent/guide";
const FRAME_PATH = "/api/computer-use/desktop-agent/settings-window";
/** How long one frame read may take before it counts as unanswered. */
const FRAME_TIMEOUT_MS = 1000;

/** The scheme and host of `url`, or "" when it has none. */
function originOf(url) {
  try {
    return new URL(String(url)).origin;
  } catch {
    return "";
  }
}

/** The guide's route for `grant`, on the dashboard at `backendUrl`. */
function guideUrlFor(backendUrl, grant) {
  return dashboardUrlFor(backendUrl, `${GUIDE_PATH}?grant=${encodeURIComponent(grant)}`);
}

/**
 * @param {object} deps
 * @param {Function} deps.BrowserWindow Electron's class
 * @param {string} deps.platform `process.platform`
 * @param {string} deps.backendUrl the dashboard this app runs
 * @param {string} deps.preloadPath the dashboard preload, resolved by main.js
 * @param {(url: string) => Promise<string>} deps.mintLocalToken
 * @param {(win: object) => boolean} deps.isLocalSurface
 * @param {(webContents: object, win: object) => () => void} deps.admitLocalSurface
 * @param {() => void} [deps.onGone] the open guide's window went away on its own
 * @param {(line: string) => void} [deps.log]
 */
function createGuideWindow({
  BrowserWindow,
  platform,
  backendUrl,
  preloadPath,
  mintLocalToken,
  isLocalSurface,
  admitLocalSurface,
  onGone = () => {},
  log = () => {},
}) {
  const dashboardOrigin = originOf(backendUrl);
  const frameUrl = dashboardUrlFor(backendUrl, FRAME_PATH);
  let win = null;
  let release = () => {};

  const alive = () => Boolean(win) && !win.isDestroyed();

  async function load(guide, grant) {
    let token = "";
    try {
      token = (await mintLocalToken(backendUrl)) || "";
    } catch (err) {
      log(`permission guide: sign-in token failed: ${err && err.message}`);
    }
    if (guide !== win || guide.isDestroyed()) return;
    await loadDashboardWithToken(guide.webContents, guideUrlFor(backendUrl, grant), token);
  }

  function lost(guide) {
    if (guide !== win) return;
    win = null;
    release();
    onGone();
  }

  function close() {
    const guide = win;
    win = null;
    release();
    release = () => {};
    if (!guide || guide.isDestroyed()) return;
    try {
      guide.destroy();
    } catch {
      /* already torn down */
    }
  }

  function open(grant) {
    close();
    const guide = new BrowserWindow({
      width: GUIDE_SIZE.width,
      height: GUIDE_SIZE.height,
      // "panel" is a macOS window type only; other platforms have no such value.
      ...(platform === "darwin" ? { type: "panel" } : {}),
      title: GUIDE_TITLE,
      show: false,
      frame: false,
      alwaysOnTop: true,
      resizable: false,
      minimizable: false,
      maximizable: false,
      fullscreenable: false,
      skipTaskbar: true,
      focusable: false,
      acceptFirstMouse: true,
      hasShadow: true,
      // The page draws the guide; around its rounded corners is the desktop.
      transparent: true,
      backgroundColor: "#00000000",
      webPreferences: {
        preload: preloadPath,
        contextIsolation: true,
        nodeIntegration: false,
        backgroundThrottling: false,
      },
    });
    win = guide;
    // The window facade's locality check reads the backend a window shows.
    guide._mcBackendUrl = backendUrl;
    guide.setAlwaysOnTop(true, "floating");

    const wc = guide.webContents;
    release = admitLocalSurface(wc, guide);
    // The dashboard preload asks this on every load; only an explicit false
    // exposes its local-only bridges, as for a dashboard window.
    wc.ipc.on("dashboard:is-remote-gateway", (event) => {
      let remote = true;
      try {
        remote = !(guide === win && alive() && isLocalSurface(guide) === true);
      } catch (err) {
        log(`permission guide: locality check failed: ${err && err.message}`);
      }
      event.returnValue = remote;
    });
    // The preload asks this too, synchronously, so it must be answered. The
    // guide keeps its own frame and reserves no caption space.
    wc.ipc.on("dashboard:linux-frameless", (event) => {
      event.returnValue = false;
    });
    // So is the connected-computers bridge ask; the guide never shares this computer.
    wc.ipc.on("dashboard:connected-computers-bridge", (event) => {
      event.returnValue = false;
    });
    guide.on("page-title-updated", (event) => event.preventDefault());
    wc.setWindowOpenHandler(() => ({ action: "deny" }));
    const holdOrigin = (event, url) => {
      if (originOf(url) !== dashboardOrigin) event.preventDefault();
    };
    wc.on("will-navigate", holdOrigin);
    wc.on("will-redirect", holdOrigin);
    wc.on("will-attach-webview", (event) => event.preventDefault());
    wc.on("render-process-gone", (_event, details) => {
      log(`permission guide: renderer gone (${details && details.reason})`);
      lost(guide);
      try {
        guide.destroy();
      } catch {
        /* already torn down */
      }
    });
    guide.on("closed", () => lost(guide));
    load(guide, grant).catch((err) => log(`permission guide: load failed: ${err && err.message}`));
    return guide;
  }

  /** The guide's size in points: GUIDE_SIZE is its page's, which has the
   *  dashboard's zoom, as every page of that origin. */
  function size() {
    const zoom = alive() ? win.webContents.getZoomFactor() : 1;
    return { width: Math.ceil(GUIDE_SIZE.width * zoom), height: Math.ceil(GUIDE_SIZE.height * zoom) };
  }

  /** Move the guide to `bounds`, and show it, without activating the app, if it is not showing. */
  function place(bounds) {
    if (!alive()) return;
    const now = win.getBounds();
    if (now.x !== bounds.x || now.y !== bounds.y || now.width !== bounds.width || now.height !== bounds.height) {
      win.setBounds(bounds);
    }
    if (!win.isVisible()) win.showInactive();
  }

  /**
   * System Settings' frame from the gateway; null when it answered no window
   * (`{"frame": null}`); undefined when the read got no answer. Never rejects.
   */
  async function readFrame() {
    if (!alive()) return undefined;
    try {
      const response = await win.webContents.session.fetch(frameUrl, {
        signal: AbortSignal.timeout(FRAME_TIMEOUT_MS),
      });
      if (!response || response.ok !== true) return undefined;
      const body = await response.json();
      if (!body || typeof body !== "object" || !("frame" in body)) return undefined;
      if (body.frame === null) return null;
      return validFrame(body.frame) || undefined;
    } catch {
      return undefined;
    }
  }

  return {
    open,
    close,
    size,
    place,
    readFrame,
    /** Whether `webContents` is the open guide's own document. */
    isGuideContents: (webContents) => alive() && Boolean(webContents) && webContents === win.webContents,
    isOpen: () => alive(),
    /** Where the open guide is now, or null. */
    bounds: () => (alive() ? win.getBounds() : null),
  };
}

module.exports = {
  createGuideWindow,
  guideUrlFor,
  originOf,
  GUIDE_TITLE,
  GUIDE_PATH,
  FRAME_PATH,
  FRAME_TIMEOUT_MS,
};
