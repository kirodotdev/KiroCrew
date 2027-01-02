"use strict";

// The desktop agent's panel: a small island at the top center of the display
// under the pointer, shown without activating Kiro Crew, so the app the person
// was using stays in front and stays the agent's target until they click in
// the panel.
//
// - The window is frameless and transparent: the page draws what it shows in
//   the theme's tokens (the input pill, the run's small mark, the opened
//   island), and the window takes its size. The page measures it and reports
//   both dimensions (`fitSize`); the window keeps its top-left corner, and
//   takes the width clamped to [PANEL_MIN_WIDTH, PANEL_MAX_WIDTH] and the
//   height to [PANEL_MIN_HEIGHT, PANEL_MAX_HEIGHT] at once. The page animates
//   its own surface inside it, and asks for room before the surface grows and
//   for less once it has shrunk.
//   The page's sizes are CSS pixels and the window's are points. The page has
//   the dashboard's zoom, which Chromium keeps for the whole origin, so every
//   size is taken in CSS pixels and turned into points in one place
//   (`inPoints`), and the page tells its size again when the zoom changes.
//   No vibrancy: a macOS material follows the system's light or dark, not the
//   theme the page paints its text in, so a custom palette would put its text
//   on the wrong material. The shadow is the window's own, which macOS draws
//   from the page's opaque shapes (with no corners of the window's own,
//   `roundedCorners: false`), and it is redrawn after each fit, a size
//   the window already has included: the surface may have changed shape
//   inside it.
// - The top-left corner is the spot of the orb the panel rests as
//   (panel-placement.js `placeOrigin`): the orb is centered on the display,
//   under the menu bar, and every face grows right and down from it, so the
//   orb never moves when the size changes. Its first size is the orb, as large
//   as the person chose it (`orb`). The page tells how large it draws the orb with
//   each size, and the window is placed for that one: a page that says nothing
//   draws PANEL_ORB_SIZE.
//
// - `type: "panel"` on macOS gives it the non-activating panel style: showing
//   it (`showInactive()`) or making it the key window does not activate the
//   app. It is on every Space, above ordinary windows. A shortcut press or the
//   tray's Ask also makes it the key window, so typing reaches it while the app
//   in front stays in front. A click in the panel does activate the app: the
//   window server lets a click pass without that only for a real NSPanel, and
//   Electron's "panel" is an NSWindow. The gateway tells input on the panel from
//   input to the app by the page's marks, and the app that was in front has the front back once the panel hides
//   (front-return.js).
// - Kiro Crew keeps its Dock tile, and stays the active app, while the panel
//   shows and after it hides. On macOS the call that puts the panel on every
//   Space and over full-screen apps would otherwise turn the app into an
//   accessory: its tile leaves the Dock, and an app that was active gives
//   that up, so the panel made from the main window loses the keys. The call
//   passes `skipTransformProcessType`, so the process type never changes; the
//   panel style alone keeps the panel over full-screen apps.
// - It is content-protected, so it never shows in a screenshot, a recording or
//   a screen share, as the desktop window host's windows are.
// - Its title stays "Kiro Crew" whatever the page sets, which the Computer Use
//   self denylist matches, so the panel is never a target.
// - It loads the dashboard's `/desktop-agent` route on the dashboard's own
//   origin, signed in the way the dashboard window is (the token exchange in
//   token-retry.js, on the default session every dashboard window shares).
// - It is created on first use and reused; a renderer that dies is replaced on
//   the next show.
// - Every way its window hides reaches the owner through the window's own
//   `hide` event (`onHidden`): this file's hide() and macOS alike, and every
//   way it shows through `show` (`onShown`). The document cannot see either:
//   with `backgroundThrottling` off its `visibilityState` stays visible. `notify`
//   tells the document the panel shows now, and never one that loads later.
// - A display added, removed or changed while it is shown (a dock undocked, a
//   resolution changed, a menu bar hidden) places it again on the display it is
//   on while that display is still there, and on the display under the pointer
//   once it is gone, so it never stays where a display was.
//
// Electron, the preload path and the token mint are injected, so this file
// loads in plain Node.

const { createTokenRetryHandler, dashboardUrlFor, loadDashboardWithToken } = require("../../token-retry");
const { EXTERNAL_URLS } = require("../../external-scheme");
const { orbSize, placeOrigin, rememberInset, PANEL_ORB_MOST, PANEL_ORB_SIZE } = require("./panel-placement");

/** The widest the panel gets, main's cap: the largest orb and the widest pill, 8 and 352 pt,
 *  beside it. */
const PANEL_MAX_WIDTH = PANEL_ORB_MOST + 360;
/** The narrowest and the shortest the panel gets: the orb of a page from before
 *  it grew, whose window would else take clicks beside it. */
const PANEL_MIN_WIDTH = 36;
const PANEL_MIN_HEIGHT = 36;
/** The most the panel grows to; past it, a card's body scrolls. */
const PANEL_MAX_HEIGHT = 360;
/** The orb alone, at its usual size. */
const PANEL_FIRST_SIZE = Object.freeze({ width: PANEL_ORB_SIZE, height: PANEL_ORB_SIZE });
const PANEL_TITLE = "Kiro Crew";
const PANEL_PATH = "/desktop-agent";
/** A press this soon, in ms, after the window got its keys is the one that gave
 *  it them. */
const FIRST_CLICK_MS = 200;
/** How long after it went down that press may still go on (`pressAgain`), in ms: as long as the
 *  page waits for the count it asks for, which a busy computer answers late. */
const PRESS_AGAIN_MS = 800;
/** A load that the next one replaced (Chromium). */
const ERR_ABORTED = -3;
/** A page that is loaded this long, in ms, and did not report is no working panel. */
const REPORTS_WITHIN_MS = 10_000;
/** Electron `screen` events after which a shown panel is placed again. */
const DISPLAY_EVENTS = Object.freeze(["display-added", "display-removed", "display-metrics-changed"]);

const isFiniteNumber = (value) => typeof value === "number" && Number.isFinite(value);

/**
 * The size the page reported, in CSS pixels, or null for anything but an
 * object whose `width` and `height` are both finite numbers (ignored). Whole
 * pixels, rounded up so the page's last row and column are never cut, the
 * width within [PANEL_MIN_WIDTH, PANEL_MAX_WIDTH] and the height within
 * [PANEL_MIN_HEIGHT, PANEL_MAX_HEIGHT]. Pure.
 *
 * @param {unknown} value
 * @returns {{width: number, height: number}|null}
 */
function clampPanelSize(value) {
  if (!value || typeof value !== "object") return null;
  const { width, height } = value;
  if (!isFiniteNumber(width) || !isFiniteNumber(height)) return null;
  return {
    width: Math.min(PANEL_MAX_WIDTH, Math.max(PANEL_MIN_WIDTH, Math.ceil(width))),
    height: Math.min(PANEL_MAX_HEIGHT, Math.max(PANEL_MIN_HEIGHT, Math.ceil(height))),
  };
}

/** *size*, in CSS pixels, as the page draws it at *zoom*: whole points,
 *  rounded up. */
const inPoints = (size, zoom) => ({ width: Math.ceil(size.width * zoom), height: Math.ceil(size.height * zoom) });

/**
 * Where the panel goes: its top-left corner at `origin`, the orb's spot
 * (`placeOrigin`), so a new size keeps the left and top edges and the face
 * grows right and down. Never wider than the work area nor past its right
 * edge: a face wider than the room right of the orb moves left only as far as
 * that edge needs. Never taller than the room under the menu bar, so the orb
 * stays under it: the page scrolls its face there (`room`). Pure.
 *
 * @param {{x: number, y: number, width: number, height: number}} workArea
 * @param {{x: number, y: number}} origin
 * @param {{width: number, height: number}} [size] the page's size now in points, PANEL_FIRST_SIZE before it reported one
 * @returns {{x: number, y: number, width: number, height: number}}
 */
function panelBounds(workArea, origin, size = PANEL_FIRST_SIZE) {
  const width = Math.min(size.width, Math.max(1, Math.floor(workArea.width)));
  const y = Math.max(workArea.y, origin.y);
  const height = Math.min(size.height, Math.max(1, Math.floor(workArea.y + workArea.height - y)));
  const x = Math.max(workArea.x, Math.min(origin.x, workArea.x + workArea.width - width));
  return { x: Math.round(x), y: Math.round(y), width, height };
}

/** The scheme and host of `url`, or "" when it has none. */
function originOf(url) {
  try {
    return new URL(String(url)).origin;
  } catch {
    return "";
  }
}

/**
 * @param {object} deps
 * @param {Function} deps.BrowserWindow Electron's class
 * @param {{ getCursorScreenPoint: Function, getDisplayNearestPoint: Function,
 *   getAllDisplays?: Function, on?: Function, removeListener?: Function }} deps.screen
 * @param {string} deps.platform `process.platform`
 * @param {string} deps.backendUrl the dashboard this app runs
 * @param {string} deps.preloadPath the dashboard preload, resolved by main.js
 * @param {(url: string) => Promise<string>} deps.mintLocalToken
 * @param {(win: object) => boolean} deps.isLocalSurface whether the window's
 *   gateway is this machine's (the window facade's check)
 * @param {(webContents: object, win: object) => () => void} deps.admitLocalSurface
 *   lets the local-dashboard gate resolve the panel's sender to the panel
 * @param {(url: string) => void} [deps.openExternal] for a link the page opens
 * @param {() => void} [deps.onGone] the panel's document went away (closed,
 *   reloading, its renderer died)
 * @param {() => void} [deps.onHidden] the panel's window hid, whatever hid it
 * @param {() => void} [deps.onShown] the panel's window shows, whatever showed it, or was placed again
 * @param {{ looked: () => void, tookKeys: () => void, pressed: () => void, typed: () => void, keysLeft: () => void, shown: () => void, hiding: (hasKeys: boolean) => unknown, giving: () => boolean }} [deps.front]
 *   gives the front back to the app a click on the panel took it from (front-return.js)
 * @param {number} [deps.orb] the orb's size the person chose, in CSS pixels
 * @param {(line: string) => void} [deps.log]
 */
function createPanelWindow({
  BrowserWindow,
  screen,
  platform,
  backendUrl,
  preloadPath,
  mintLocalToken,
  isLocalSurface,
  admitLocalSurface,
  openExternal = () => {},
  onGone = () => {},
  onHidden = () => {},
  onShown = () => {},
  front = { looked: () => {}, tookKeys: () => {}, pressed: () => {}, typed: () => {}, keysLeft: () => {}, shown: () => {}, hiding: () => {}, giving: () => false },
  orb = PANEL_ORB_SIZE,
  log = () => {},
}) {
  const dashboardOrigin = originOf(backendUrl);
  let win = null;
  let loaded = false;
  /** The last load of the page ended with no page. */
  let failed = false;
  /** When the page finished loading. */
  let loadedAt = 0;
  /** The document that last reported (`heard`). */
  let reported = -1;
  /** The page's size in CSS pixels, and that of the orb in it, kept across a hide, a reload
   *  and a new window. */
  let size = { width: orb, height: orb, orb };
  /** Where the panel was last placed: the display's id, its work area, the
   *  orb's spot on it, and the page's zoom and the orb's size then. A fit at both
   *  keeps the spot. */
  let spot = null;
  /** Menu bar heights by display id, from each display placed on while its
   *  menu bar showed (`rememberInset`). */
  const insets = new Map();
  /** Channels a send asked for before the document could hear them. */
  const pending = new Set();
  let unadmit = () => {};
  /** Whether the display events are watched; from the first window on, as `screen` needs the app ready. */
  let watchingDisplays = false;
  /** Counts the panel's documents: one more for each new window (a renderer
   *  that died is replaced by one) and each navigation of its top frame to
   *  another document, as it starts and as it commits. Never reused, so a
   *  number names one document only (`panelDocument`). */
  let documents = 0;
  /** When `show` asked for keys that have not come yet. */
  let focusedAt = -Infinity;
  /** The left press that activated the panel last, its release once that came, and when it
   *  went down, until the page wants them (`pressAgain`). */
  let activating = null;

  const alive = () => Boolean(win) && !win.isDestroyed();

  /** The page's zoom: points per CSS pixel. */
  const zoomNow = () => (alive() ? win.webContents.getZoomFactor() : 1);

  function flush() {
    if (!alive() || !loaded) return;
    for (const channel of [...pending]) {
      pending.delete(channel);
      try {
        win.webContents.send(channel);
      } catch (err) {
        log(`desktop agent panel: send ${channel} failed: ${err && err.message}`);
      }
    }
  }

  async function load() {
    if (!alive()) return;
    const wc = win.webContents;
    let token = "";
    try {
      token = (await mintLocalToken(backendUrl)) || "";
    } catch (err) {
      log(`desktop agent panel: sign-in token failed: ${err && err.message}`);
    }
    if (!alive() || wc !== win.webContents) return;
    await loadDashboardWithToken(wc, dashboardUrlFor(backendUrl, PANEL_PATH), token);
  }

  function create() {
    watchDisplays();
    const bounds = boundsUnderPointer();
    const panel = new BrowserWindow({
      ...bounds,
      // "panel" is a macOS window type only; other platforms have no such value.
      // The panel mostly shows without the keys, over the app the person is in.
      // Without this macOS spends the first click on making it the key window and
      // says nothing of it, and a close button needs two (`before-mouse-event`).
      ...(platform === "darwin" ? { type: "panel", acceptFirstMouse: true } : {}),
      title: PANEL_TITLE,
      show: false,
      frame: false,
      alwaysOnTop: true,
      resizable: false,
      minimizable: false,
      maximizable: false,
      fullscreenable: false,
      skipTaskbar: true,
      hasShadow: true,
      // macOS else cuts the window to its own corners, and draws the shadow and its
      // rim for that rounded square: a square frame around the round icon.
      roundedCorners: false,
      // The page draws the island; around its rounded corners is the desktop.
      transparent: true,
      backgroundColor: "#00000000",
      webPreferences: {
        preload: preloadPath,
        contextIsolation: true,
        nodeIntegration: false,
        backgroundThrottling: false,
      },
    });
    win = panel;
    passing = false;
    loaded = false;
    documents += 1;
    // The window facade's locality check reads the backend a window shows.
    panel._mcBackendUrl = backendUrl;
    panel.setAlwaysOnTop(true, "floating");
    // Without skipTransformProcessType, macOS makes the app an accessory here:
    // no Dock tile, and an active app hands the keys to the next app.
    panel.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true, skipTransformProcessType: true });
    // Never in the person's screenshots, recordings or screen shares.
    panel.setContentProtection(true);
    panel.on("resize", () => redrawShadow());
    panel.on("hide", () => {
      if (panel !== win) return;
      setPassing(false);
      onHidden();
    });
    panel.on("show", () => {
      if (panel === win) onShown();
    });

    const wc = panel.webContents;
    // The click that activates the panel does nothing on the page, as without
    // `acceptFirstMouse`, whatever it lands on: a person may click only to get
    // here, and a draft would go or a card be answered. One press for each time
    // the keys come, heard before them or right after; the next one goes on,
    // however soon, and keys the app gave itself (`show`) have none. The page is
    // told where that press went down and came up: it is input on the panel, which
    // no run waits for, and one button takes such a click.
    //
    // The keys are told of by the contents and by the window, and either may stay
    // silent on macOS: the contents as another window of this app takes the keys,
    // the window as they come to a panel of an app that is not active. So both are
    // heard, and no event is trusted to come: after one press was stopped every
    // later one goes on until the keys are seen to go.
    let hasKeys = false;
    /** When keys came whose press is still to be heard, or null. */
    let owedSince = null;
    /** A press was stopped since the keys last went. */
    let stopped = false;
    /** The activating press is held. */
    let first = false;
    activating = null;
    const tell = (down, { x, y }) => notify("desktop-agent:first-click", { down, x: x / zoomNow(), y: y / zoomNow(), when: Date.now() });
    const recent = (at) => performance.now() - at < FIRST_CLICK_MS;
    const keysCame = () => {
      if (hasKeys) return;
      hasKeys = true;
      owedSince = recent(focusedAt) ? null : performance.now();
      focusedAt = -Infinity;
    };
    const keysWent = () => {
      front.keysLeft();
      hasKeys = stopped = false;
      owedSince = null;
      focusedAt = -Infinity;
    };
    for (const from of [wc, panel]) {
      from.on("focus", keysCame);
      from.on("blur", keysWent);
    }
    wc.on("before-input-event", (_event, input) => {
      if (input.type !== "keyDown") return;
      activating = null;
      front.typed();
    });
    wc.on("before-mouse-event", (event, mouse) => {
      if (mouse.type === "mouseUp" && mouse.button === "left" && first) {
        first = false;
        if (activating) activating.up = mouse;
        tell(false, mouse);
      }
      if (mouse.type !== "mouseDown") {
        if (!hasKeys) front.looked();
        return;
      }
      front.pressed();
      // The person went on: the press before does not come after this one.
      activating = null;
      const activates = !stopped && (!hasKeys || (owedSince !== null && recent(owedSince)));
      owedSince = null;
      first = activates && mouse.button === "left";
      if (!activates) return;
      stopped = true;
      event.preventDefault();
      if (first) activating = { down: mouse, up: null, at: performance.now() };
      tell(true, mouse);
    });
    unadmit = admitLocalSurface(wc, panel);
    // The dashboard preload asks this on every load; only an explicit false
    // exposes its local-only bridges, as for a dashboard window.
    wc.ipc.on("dashboard:is-remote-gateway", (event) => {
      let remote = true;
      try {
        remote = !(alive() && panel === win && isLocalSurface(panel) === true);
      } catch (err) {
        log(`desktop agent panel: locality check failed: ${err && err.message}`);
      }
      event.returnValue = remote;
    });
    // The preload asks this too, synchronously, so it must be answered. The
    // panel has no caption controls to reserve space for.
    wc.ipc.on("dashboard:linux-frameless", (event) => {
      event.returnValue = false;
    });
    // So is the connected-computers bridge ask; the panel never shares this computer.
    wc.ipc.on("dashboard:connected-computers-bridge", (event) => {
      event.returnValue = false;
    });
    panel.on("page-title-updated", (event) => event.preventDefault());
    // A web link, or one of the System Settings panes the main window's handler
    // opens too (the Permissions card's Open System Settings): the same
    // allowlist, matched on the raw string. Anything else opens nothing.
    wc.setWindowOpenHandler(({ url }) => {
      const target = String(url || "");
      if (target.startsWith("https://") || target.startsWith("http://") || EXTERNAL_URLS.includes(target)) {
        try {
          openExternal(target);
        } catch {
          /* a link that cannot open is not the panel's failure */
        }
      }
      return { action: "deny" };
    });
    const holdOrigin = (event, url) => {
      if (originOf(url) !== dashboardOrigin) event.preventDefault();
    };
    wc.on("will-navigate", holdOrigin);
    wc.on("will-redirect", holdOrigin);
    wc.on("will-attach-webview", (event) => event.preventDefault());
    wc.on("did-start-navigation", (_event, _url, isInPlace, isMainFrame) => {
      if (isMainFrame !== true || isInPlace) return;
      documents += 1;
      loaded = false;
      setPassing(false);
      onGone();
    });
    // The top frame's new document is in: what the one before sent while it
    // was on its way names an older document than this one's calls.
    wc.on("did-navigate", () => {
      documents += 1;
    });
    wc.on("did-finish-load", () => {
      loaded = true;
      loadedAt = performance.now();
      flush();
    });
    // A gateway that rotated its secret answers 403: sign in again, as the
    // dashboard window does.
    const retry = createTokenRetryHandler(() => load());
    wc.on("did-navigate", (_event, _url, httpCode) => {
      retry(httpCode).catch((err) => log(`desktop agent panel: sign-in retry failed: ${err && err.message}`));
    });
    wc.on("render-process-gone", (_event, details) => {
      log(`desktop agent panel: renderer gone (${details && details.reason})`);
      if (panel === win) win = null;
      loaded = false;
      onGone();
      try {
        panel.destroy();
      } catch {
        /* already torn down */
      }
    });
    panel.on("closed", () => {
      unadmit();
      if (panel === win) win = null;
      loaded = false;
      pending.clear();
      onGone();
    });
    wc.on("did-fail-load", (_event, code, _description, _url, isMainFrame) => {
      if (isMainFrame === true && code !== ERR_ABORTED) failed = true;
    });
    start();
    return panel;
  }

  function start() {
    // What is sent from here on is for the page that comes.
    failed = loaded = false;
    load().catch((err) => log(`desktop agent panel: load failed: ${err && err.message}`));
  }

  /** Whether `webContents` is the panel's own document. */
  const isPanelContents = (webContents) => alive() && Boolean(webContents) && webContents === win.webContents;

  /** The bounds for the page's size with the orb's spot on `display`, which
   *  becomes the spot a fit keeps. */
  function placeOn(display) {
    rememberInset(insets, display);
    const zoom = zoomNow();
    const origin = placeOrigin(display, insets, Math.ceil(size.orb * zoom));
    spot = { id: display.id, area: display.workArea, origin, zoom, orb: size.orb };
    return panelBounds(spot.area, spot.origin, inPoints(size, zoom));
  }

  function boundsUnderPointer() {
    return placeOn(screen.getDisplayNearestPoint(screen.getCursorScreenPoint()));
  }

  /** The display the panel was last placed on, as it is now: null once it is
   *  gone, or when the displays cannot be listed. */
  function placedDisplay() {
    if (!spot || spot.id === undefined || spot.id === null || typeof screen.getAllDisplays !== "function") return null;
    return screen.getAllDisplays().find((display) => Boolean(display) && display.id === spot.id) || null;
  }

  /** The panel's bounds on its display as it is now, while that display is
   *  there, else on the display under the pointer. */
  function boundsAgain() {
    const display = placedDisplay();
    return display ? placeOn(display) : boundsUnderPointer();
  }

  /** A display changed: a shown panel is placed again, and its page is told as
   *  at a show, since a move at the same size tells it nothing. */
  function placeAgain() {
    if (!alive() || !win.isVisible()) return;
    try {
      win.setBounds(boundsAgain());
      onShown();
    } catch (err) {
      log(`desktop agent panel: placing again failed: ${err && err.message}`);
    }
  }

  function watchDisplays() {
    if (watchingDisplays || typeof screen.on !== "function") return;
    watchingDisplays = true;
    for (const name of DISPLAY_EVENTS) screen.on(name, placeAgain);
  }

  function unwatchDisplays() {
    if (!watchingDisplays) return;
    watchingDisplays = false;
    if (typeof screen.removeListener !== "function") return;
    for (const name of DISPLAY_EVENTS) screen.removeListener(name, placeAgain);
  }

  /** A transparent window's shadow is drawn from its shape when it is made;
   *  the page's shape changes, so on macOS its shadow is drawn again. */
  function redrawShadow() {
    if (platform !== "darwin" || !alive()) return;
    try {
      win.invalidateShadow();
    } catch {
      /* a shadow that cannot be redrawn is not the panel's failure */
    }
  }

  /** Whether clicks go to what lies under the window, as last set on it. */
  let passing = false;
  function setPassing(on) {
    if (passing === on || !alive()) return;
    passing = on;
    // The moves still reach the page, which says when the pointer is on it again.
    if (on) win.setIgnoreMouseEvents(true, { forward: true });
    else win.setIgnoreMouseEvents(false);
  }

  /**
   * Deliver `channel`, with *payload* if any, to the document the panel shows now, at
   * once. Never kept for a document that loads later: it says what the
   * window is doing now.
   */
  function notify(channel, ...payload) {
    if (!alive()) return false;
    try {
      win.webContents.send(channel, ...payload);
    } catch (err) {
      log(`desktop agent panel: send ${channel} failed: ${err && err.message}`);
      return false;
    }
    return true;
  }

  /** The panel's window, with its page on the way or there. One that failed to load is tried
   *  again: loaded for a routine, nobody saw it fail. So is one that loaded and never reported. */
  function ensure() {
    if (!alive()) return create();
    const silent = loaded && reported !== documents && performance.now() - loadedAt > REPORTS_WITHIN_MS;
    if (failed || silent) start();
    return win;
  }

  return {
    /**
     * Show the panel with the orb at the top center of the display under the
     * pointer, without activating the app. With `focus` it also becomes the
     * key window, so the person's typing reaches it: a "panel" window takes
     * key without activating the app (Electron skips the activation for this
     * type), so the app in front stays in front.
     */
    show({ focus = false } = {}) {
      const panel = ensure();
      front.shown();
      if (!panel.isVisible()) {
        panel.setBounds(boundsUnderPointer());
        panel.showInactive();
      }
      if (focus === true) {
        focusedAt = performance.now();
        const had = panel.isFocused();
        panel.focus();
        if (!had) front.tookKeys();
      } else if (!panel.isFocused()) {
        front.looked();
      }
      return panel;
    },
    /** The page reported, so it works. */
    heard() {
      reported = documents;
    },
    /** Have the panel's page loaded, and show nothing. */
    load() {
      ensure();
    },
    hide() {
      if (!alive() || !win.isVisible()) return;
      void front.hiding(win.isFocused());
      win.hide();
    },
    /** The page has no use for the keys: they go back to where the person was, and the
     *  panel stays in view (front-return.js). */
    giveKeys() {
      if (alive() && win.isVisible() && win.isFocused() && front.giving()) win.blur();
    },
    /** The page found that the keys count as here still, so the press that activated the
     *  panel goes on to it after all, and with it its release when that came already: a
     *  later one goes on by itself. The panel has the keys now, so neither is stopped
     *  again. Once a click is over for the person, or they pressed something else here, it is
     *  not made. Answers whether it was. */
    pressAgain() {
      const press = activating;
      activating = null;
      if (!press || !alive() || !win.isVisible() || !win.isFocused() || performance.now() - press.at >= PRESS_AGAIN_MS) return false;
      for (const one of [press.down, press.up]) {
        if (one) win.webContents.sendInputEvent({ type: one.type, button: "left", x: one.x, y: one.y, clickCount: one.clickCount ?? 1 });
      }
      return true;
    },
    /** Where the pointer is, in the page's CSS pixels from its corner, also outside the window.
     *  Null while the panel does not show. */
    pointerAt() {
      if (!alive() || !win.isVisible()) return null;
      const { x, y } = screen.getCursorScreenPoint();
      const at = win.getBounds();
      return { x: (x - at.x) / zoomNow(), y: (y - at.y) / zoomNow() };
    },
    /**
     * Take the size the page reported, in CSS pixels. Not two finite numbers: ignored.
     * Otherwise clamped (`clampPanelSize`), at the orb's spot the panel was
     * placed at, so its top-left corner stays where it is
     * while the page's zoom and the orb's size (`value.icon`) do; at a new one of
     * either the orb is centered again.
     * The shadow is drawn again even when the size is the window's already.
     * Returns whether the window changed.
     */
    fitSize(value) {
      const next = clampPanelSize(value);
      if (next === null) return false;
      size = { ...next, orb: orbSize(value.icon) };
      if (!alive() || !spot) return false;
      const target = spot.zoom === zoomNow() && spot.orb === size.orb ? panelBounds(spot.area, spot.origin, inPoints(next, spot.zoom)) : boundsAgain();
      const now = win.getBounds();
      if (now.x === target.x && now.y === target.y && now.width === target.width && now.height === target.height) {
        redrawShadow();
        return false;
      }
      win.setBounds(target);
      return true;
    },
    /** The page says whether the pointer is over a clear corner of the window:
     *  a click there is for the app under it, which macOS would not give it. */
    passClicks(on) {
      setPassing(on === true);
    },
    /** The room the page has, in whole CSS pixels, when its display holds less
     *  than the size it reported at its zoom; else null. */
    room() {
      if (!alive() || !spot) return null;
      const asked = inPoints(size, spot.zoom);
      const has = panelBounds(spot.area, spot.origin, asked);
      if (has.width === asked.width && has.height === asked.height) return null;
      return {
        width: Math.min(size.width, Math.floor(has.width / spot.zoom)),
        height: Math.min(size.height, Math.floor(has.height / spot.zoom)),
      };
    },
    isVisible: () => alive() && win.isVisible(),
    /** Deliver `channel` (no payload) to the panel's document, once it has loaded. */
    send(channel) {
      if (!alive()) return false;
      pending.add(channel);
      flush();
      return true;
    },
    /** Forget a `send` of `channel` still waiting for the document to load. */
    drop(channel) {
      pending.delete(channel);
    },
    notify,
    isPanelContents,
    /**
     * Which document the panel shows now, for `webContents` the panel's own: a
     * number that a new window and a navigation to another document each
     * change, and that no later document gets again. Null for any other
     * webContents, a window whose renderer died included.
     */
    panelDocument: (webContents) => (isPanelContents(webContents) ? documents : null),
    webContents: () => (alive() ? win.webContents : null),
    dispose() {
      pending.clear();
      unwatchDisplays();
      if (alive()) {
        try {
          win.destroy();
        } catch {
          /* already torn down */
        }
      }
      win = null;
    },
  };
}

module.exports = {
  createPanelWindow,
  clampPanelSize,
  panelBounds,
  PANEL_FIRST_SIZE,
  PANEL_ORB_SIZE,
  PANEL_MAX_WIDTH,
  PANEL_MIN_WIDTH,
  PANEL_MIN_HEIGHT,
  PANEL_MAX_HEIGHT,
  PANEL_TITLE,
  PANEL_PATH,
  DISPLAY_EVENTS,
};
