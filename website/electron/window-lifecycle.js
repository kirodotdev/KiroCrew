"use strict";

const fs = require("fs");
const path = require("path");

const {
  createTokenRetryHandler,
  dashboardRetryPath,
  dashboardUrlFor,
  loadDashboardWithToken,
} = require("./token-retry");
const { createRendererRecovery, withSafeReload, hasSafeReload } = require("./renderer-recovery");
const { createRendererExhaustedNotice } = require("./renderer-exhausted-notice");
const { createHangRecovery, endHungRenderer } = require("./hang-recovery");
const { armSplashHistoryClear, fileShellPageBasename } = require("./splash-history");
const { armSwipeHistory, browserPanelUnderCursor } = require("./swipe-history");
const { armScrollTouch, readNaturalScrolling } = require("./scroll-touch");
const { hideToTray, cancelPendingTrayHide, shouldKeepAppHidden } = require("./hide-to-tray");
const {
  createCloseHandler,
  getCloseAction,
  setCloseAction,
} = require("./close-action");
const { createCloseHideWiring } = require("./close-hide-notice");
const { getTrayIcon, setTrayIcon } = require("./tray-icon");
const { createMinimizeToTray } = require("./minimize-to-tray");
const { attachHtmlFullScreen } = require("./html-fullscreen");
const { menuBarCanOverlap } = require("./fullscreen-top-reserve");
const {
  watchFullScreenTransitions,
  repairStalledFullScreenExit,
} = require("./fullscreen-transition-watch");
const {
  classifyNavigation,
  createNavigationGuard,
  createRedirectGuard,
  createWindowOpenHandler,
  sendOpenFailed,
} = require("./external-scheme");
const { sanitizeWindowState, captureWindowState } = require("./window-state");
const { stepZoomFactor } = require("./zoom");
const { registerCaptureSurface } = require("./capture-trust");
const { isLoopbackUrl } = require("./browser-view");
const { shownRelayPane } = require("./relay-crew-window");
const { runAnnotateOp } = require("./browser-annotate");
const { attachContextMenu } = require("./context-menu");
const {
  TUNNEL_OPTION_LABEL,
  parseRemoteCrewFields,
  remoteCrewDraft,
  saveRemoteCrewConfig,
  tunnelOptionHint,
} = require("./remote-crew-setup");
const {
  getRemoteHostConfig,
  getRemoteHostConfigForUrl,
  getRemoteHostDefaultNameForUrl,
  isSelectablePort,
  retireLegacyEmptyPortHost,
  setRemoteHostConfig,
} = require("./host-config");
const { defaultedPort, portIsSchemeDefault } = require("./gateway-auth-hint");
const { openPathHardened } = require("./open-path");
const { DEFAULT_REMOTE_BIN, DEFAULT_REMOTE_PATH } = require("./remote-token");
const { identityFamily } = require("./instance-guard");
const { decideLinuxFrame, applyWindowControl } = require("./linux-frame");
const { buildMenuTemplate } = require("./app-menu");
const { TEXT_SIZE_TIERS } = require("./text-size");
const { serializeMenuItems, executeMenuItem } = require("./windows-menu-model");
const {
  SYMBOL_DARK: WINDOWS_TITLEBAR_SYMBOL_DARK,
  SYMBOL_LIGHT: WINDOWS_TITLEBAR_SYMBOL_LIGHT,
  OVERLAY_BACKGROUND: WINDOWS_TITLEBAR_BACKGROUND,
} = require("./windows-titlebar");
const { attachFrameLoadLogging } = require("./frame-load-log");
const { attachWindowFocusLog } = require("./window-focus-log");
const { attachPaneAssetJournal } = require("./pane-asset-journal");
const { relayPaneLoadFailures } = require("./pane-load-failure");
const { createMemoryWatchLog } = require("./memory-watch-log");
const { createCageTrace } = require("./cage-trace");
const { profilingEnabled } = require("./perf-metrics");
const {
  HEADER_CSS_PX,
  trafficLightPositionForZoom,
  createWindowChrome,
} = require("./runtime/window/chrome");
const { createWindowPrompts } = require("./runtime/window/prompts");
const { createSessionSecurity } = require("./runtime/window/session-security");
const { injectLinuxCaptionControls } = require("./runtime/window/linux-captions");
const { wireWillDownloadOnce } = require("./download-handler");
const { attachBrowserPanels } = require("./runtime/window/browser-panels");
const { createRelaunchWindows } = require("./runtime/window/relaunch-windows");

const BROWSER_PARTITION = "persist:kirocrew-browser";
const FULLSCREEN_SETTLE_MS = [250, 1500];
const DASHBOARD_SETTLE_MS = 1500;
// A display rearrange (monitor hot-plug, or dragging the window to a screen
// with a different backing scale factor) changes the window's content bounds,
// but macOS reports the new geometry slightly AFTER the display event fires. An
// immediate recompute plus bounded deferred passes settle the WebContentsView
// onto the new scale — the same rationale as FULLSCREEN_SETTLE_MS. Without it
// the child view keeps its old-scale bounds until the next resize/move/paint,
// which surfaces as the dashboard briefly ghosting across both displays.
const DISPLAY_SETTLE_MS = [0, 250, 1500];
const WINDOW_SAVE_DEBOUNCE_MS = 400;
const WINDOWS_TITLEBAR_MENU_IDS = new Set([
  "file-menu",
  "edit-menu",
  "view-menu",
  "connection-menu",
  "window-menu",
  "help-menu",
]);

/**
 * The dashboard session's request headers with the Referer cut down.
 *
 * The dashboard URL can carry its sign-in token, so no request sends it. A frame
 * the page embeds keeps the referring page's origin, never its path or query:
 * an embed host such as YouTube refuses to play without one (its Error 153), and
 * the dashboard CSP `frame-src` already limits frames to the origins it admits
 * (an app's are the `ui.frameSources` the owner approved). Every other request
 * sends no Referer. Chromium never sends one a page's policy withholds, so this
 * only ever narrows.
 */
function dashboardRequestHeaders(details) {
  const headers = { ...details.requestHeaders };
  const referer = headers.Referer;
  delete headers.Referer;
  if (referer && details.resourceType === "subFrame") {
    let origin = "null";
    try {
      origin = new URL(referer).origin;
    } catch {
      /* no usable referrer: send none */
    }
    if (origin !== "null") headers.Referer = `${origin}/`;
  }
  return headers;
}

/**
 * Own every dashboard window and the security policy of the sessions they use.
 *
 * Electron is injected so node:test can load this module without a live
 * Electron runtime. Runtime collaborators stay deliberately narrow: gateway
 * boot/recovery remains outside and crosses this boundary through the single
 * connectWindow callback.
 */
function createWindowLifecycle(options) {
  const {
    electron,
    store,
    backendUrl,
    port,
    glog = () => {},
    // The launch log's path, named in the dead-renderer error dialog so the
    // user can attach it to a report.
    logPath = () => "",
    // Whether a dashboard document has finished loading in this run (the
    // gpu-crash-fallback latch). Tells the dead-renderer dialog a renderer that
    // never started from one that crashed later.
    dashboardLoaded = () => false,
    readInternalSecret = () => "",
    mintLocalToken,
    fetchRemoteToken,
    isQuitting = () => false,
    requestQuit,
    stopsGatewayOnQuit = () => false, // a gateway this app started is running
    connectWindow,
    // Re-apply the launch port's managed-tunnel choice after a save here, so
    // ticking or un-ticking it takes effect without a relaunch.
    syncTunnel = () => {},
    platform = process.platform,
    env = process.env,
    // Shared single-use registry of downloads the renderer explicitly asked
    // for; passed to the will-download handler so only announced downloads
    // auto-save (see download-expectations.js).
    downloadExpectations = null,
  } = options || {};

  if (!electron) throw new Error("createWindowLifecycle: electron is required");
  if (!store) throw new Error("createWindowLifecycle: store is required");
  if (!backendUrl) throw new Error("createWindowLifecycle: backendUrl is required");
  if (!Number.isInteger(port)) throw new Error("createWindowLifecycle: port is required");
  if (typeof mintLocalToken !== "function") {
    throw new Error("createWindowLifecycle: mintLocalToken is required");
  }
  // Shared by every window, and kept in memory only, so a "Don't ask again"
  // ends when the app quits.
  const rememberedEditorTargets = new Set();
  if (typeof fetchRemoteToken !== "function") {
    throw new Error("createWindowLifecycle: fetchRemoteToken is required");
  }
  if (typeof requestQuit !== "function") {
    throw new Error("createWindowLifecycle: requestQuit is required");
  }
  if (typeof connectWindow !== "function") {
    throw new Error("createWindowLifecycle: connectWindow is required");
  }

  const {
    app,
    BaseWindow,
    BrowserWindow,
    WebContentsView,
    shell,
    dialog,
    Tray,
    Menu,
    nativeImage,
    nativeTheme,
    webContents,
    session,
    desktopCapturer,
    systemPreferences,
    screen,
    contentTracing,
  } = electron;

  const IS_MAC = platform === "darwin";
  const IS_WINDOWS = platform === "win32";
  const IS_WIN = IS_WINDOWS;
  const IS_LINUX = platform === "linux";
  // Decide once: every window in the process must agree about native versus
  // client-side decorations.
  const LINUX_FRAME_DECISION = IS_LINUX
    ? decideLinuxFrame({ env, override: store.get("linuxFrameless") })
    : null;
  const LINUX_FRAMELESS = !!(LINUX_FRAME_DECISION && LINUX_FRAME_DECISION.frameless);

  let mainWindow = null;
  let tray = null;
  let appMenu = null;
  // The fullscreen-transition watch for the current main window. Its `pending()`
  // is what keeps a close-to-tray exit from abandoning a transition AppKit is
  // still animating, which is the cause of the orphan overlay rather than a
  // symptom of it.
  let fullScreenWatch = null;

  // The primary window owns both the cheap memory trajectory and the bounded
  // process-wide cage trace. Keeping record, crash flush, and quit stop behind
  // one façade prevents sibling-window samples from being attributed to this
  // renderer and prevents another owner from stopping contentTracing.
  const memoryWatchLog = createMemoryWatchLog();
  const cageTrace = createCageTrace({
    contentTracing,
    // Fixed ordinal slots bound disk use across launches; gateway-launch.log
    // carries the timestamp that correlates a slot with a renderer death.
    tracePath: (slot) => path.join(app.getPath("logs"), `cage-trace-${slot}.json`),
    log: glog,
  });

  // The cohesive owners this facade composes, in the order the process first
  // needs them. Each receives only what it reads; window state stays here.
  const {
    syncNativeTheme,
    positionTrafficLights,
    reconcileZoomChrome,
    trackZoomChrome,
    setThemeAccent,
    handleFocusMode,
    handleWatchFocusCursor,
    setThemeMode,
    setTitlebarMode,
    getZoom,
    setZoom,
    stepZoom,
    getFontSize,
    setFontSize,
    trackFontSizeChrome,
  } = createWindowChrome({
    BaseWindow,
    nativeTheme,
    screen,
    store,
    log: glog,
    isMac: IS_MAC,
    isWindows: IS_WINDOWS,
    windowForWebContents,
  });
  const { getModalCSS, promptConnectionPort, renameFocusedWindow } = createWindowPrompts({
    BaseWindow,
    BrowserWindow,
    nativeTheme,
    store,
    getMainWindow: () => mainWindow,
  });
  const relaunchWindows = createRelaunchWindows({ store });
  const { configureSessionSecurity, handleMicDenied } = createSessionSecurity({
    session,
    webContents,
    desktopCapturer,
    systemPreferences,
    dialog,
    shell,
    isMac: IS_MAC,
    partition: BROWSER_PARTITION,
  });

  // BaseWindow.fromWebContents does not exist. Match the dashboard view
  // explicitly so every window-scoped IPC action targets its sender's window.
  function windowForWebContents(wc) {
    for (const win of BaseWindow.getAllWindows()) {
      try {
        if (win._mcView && win._mcView.webContents === wc) return win;
      } catch {
        // Window is mid-teardown.
      }
    }
    return null;
  }

  // Is this window's gateway genuinely on THIS machine? A loopback URL is
  // necessary but NOT sufficient: a remote gateway reached over a tunnel also
  // presents as localhost, so additionally require that no remote host is
  // configured for the window's OWN port (each window carries its backendUrl;
  // the factory's port is only the primary window's, so a secondary remote
  // window must not read the primary's config). Shared by the host-presence
  // heartbeat and the wsl:detect sender gate so the two security decisions
  // cannot drift apart.
  //
  // The key comes from `defaultedPort`, not `URL.port`, because the URL API
  // leaves a scheme's default port empty: on `http://localhost:80` the raw
  // property is `""`, the lookup asks for `remoteHosts[""]`, misses, and a
  // tunnelled crew reads as a gateway on this machine -- after which the
  // heartbeat sends this machine's internal secret over that tunnel.
  //
  // The lookup goes through `getRemoteHostConfigForUrl` rather than the port
  // alone so a crew an older version recorded UNDER that empty key still reads
  // as remote. Resolving the key without honouring those records would turn a
  // store that was safe by accident into the exposure above.
  //
  // The store is the single source of truth for the remote verdict. On a
  // scheme-default port (:80/:443) the 'Set Remote Host…' Clear is REFUSED, so
  // the record cannot be dropped from under a live `ssh -L` tunnel and a later
  // default-port window still resolves REMOTE from the store. On a selectable
  // port a Clear that removes the record is the user's own reconfiguration, and
  // every window reads that same store, so no per-window latch is needed.
  function isGatewayLocalForWindow(win) {
    if (!win || win.isDestroyed() || !win._mcBackendUrl) return false;
    const url = win._mcBackendUrl;
    if (!isLoopbackUrl(url)) return false; // non-loopback: reached off-box, never local
    // The store is the source of truth. A crew record under this URL's resolved
    // key (including the legacy empty key) marks the window remote; its absence
    // marks it local. On a scheme-default port the Clear is REFUSED, so the
    // record cannot be dropped from under a live tunnel; on a selectable port a
    // Clear that removes the record is the user's own reconfiguration, and a
    // fresh window reads that same store, so no window-scoped latch is needed.
    return !getRemoteHostConfigForUrl(store, url)?.host;
  }

  function setupWindowContents(win, windowBackendUrl) {
    const windowPort = defaultedPort(windowBackendUrl);
    let customName = null;
    // isGatewayLocalForWindow reads this.
    win._mcBackendUrl = windowBackendUrl;

    const view = new WebContentsView({
      webPreferences: {
        preload: path.join(__dirname, "preload.js"),
        contextIsolation: true,
        nodeIntegration: false,
        // Frameless Linux is a launch-time decision, not a platform constant.
        // The preload reads this argument to reserve caption-control space.
        additionalArguments: LINUX_FRAMELESS ? ["--kc-linux-frameless"] : [],
        // Content text size, the durable half (chrome.js holds the why). Both
        // keys: standard alone leaves monospace at Chromium's 13px.
        defaultFontSize: getFontSize(),
        defaultMonospaceFontSize: getFontSize(),
      },
    });
    // The preload asks this on every load, so a crew configured or cleared for
    // the port applies from the next load. The ask is synchronous: the listener
    // is on this view's own WebContents before anything loads, and every path
    // answers, so the renderer never waits on a reply that does not come.
    view.webContents.ipc.on("dashboard:is-remote-gateway", (event) => {
      let remote = true;
      try {
        remote = !isGatewayLocalForWindow(win);
      } catch (err) {
        glog(`dashboard:is-remote-gateway: ${err && err.message}`);
      }
      event.returnValue = remote;
    });
    view.setBackgroundColor("#00000000");
    win.contentView.addChildView(view);

    // Arm before any handoff. Boot, reconnect and token-prompt pages share this
    // WebContents; leaving one in history lets mouse Back reach a dead-end shell.
    armSplashHistoryClear(view.webContents, {
      isAlive: () => !win.isDestroyed() && !view.webContents.isDestroyed(),
      log: glog,
    });
    // Mouse software such as Logitech's Options sends Back/Forward to macOS apps
    // as swipes; the dashboard, or the browser panel under the cursor, takes each
    // as a history step.
    armSwipeHistory(win, view.webContents, {
      isAlive: () => !win.isDestroyed() && !view.webContents.isDestroyed(),
      panelUnderCursor: () => browserPanelUnderCursor(win, screen.getCursorScreenPoint()),
    });
    // The trackpad's real finger-down / finger-up, so a two-finger drag in the
    // dashboard releases on the lift-off instead of a guessed gap (macOS only).
    // It also tells the page the Natural scrolling setting, which decides
    // which way the fingers moved for a given wheel sign.
    armScrollTouch(view.webContents, {
      platform,
      isAlive: () => !win.isDestroyed() && !view.webContents.isDestroyed(),
      readNatural: () => readNaturalScrolling(systemPreferences),
    });
    // A replaced renderer reads the font size captured in webPreferences above,
    // which predates any pick the user has made since. Re-push it per load.
    trackFontSizeChrome(view);
    relayPaneLoadFailures(view.webContents); // a failed pane load reaches the dashboard

    // Teardown order is load-bearing: no embedded view may outlive the page it
    // is composited over. Close the dashboard WebContents only after releasing
    // every embedded panel.
    win.on("closed", () => {
      if (win._mcBrowserPanels) {
        for (const id of [...win._mcBrowserPanels.keys()]) win._mcDestroyBrowserPanel(id);
      }
      view.webContents.close();
    });

    function updateViewBounds() {
      if (win.isDestroyed()) return;
      const { width, height } = win.getContentBounds();
      view.setBounds({ x: 0, y: 0, width, height });
      // Embedded browser panels are partial rectangles in the same content
      // area, so a host-window resize invalidates their clamp too.
      if (win._mcBrowserPanels) {
        for (const entry of win._mcBrowserPanels.values()) entry.manager.refreshBounds();
      }
    }

    updateViewBounds();
    win.on("resize", updateViewBounds);

    // `menuBarOverlap` tells the renderer whether to keep its menu-bar band
    // clear: false when macOS already placed the fullscreen window below the
    // menu bar (a notched built-in display).
    const sendFullScreen = () => {
      if (win.isDestroyed() || view.webContents.isDestroyed()) return;
      // `pageRaised`: a video raised this fullscreen and leaves it on Esc, so
      // the renderer's "Press F11 to exit" hint stays out of its way.
      view.webContents.send("fullscreen-changed", win.isFullScreen(), {
        menuBarOverlap: menuBarCanOverlap(win, screen),
        pageRaised: win._mcHtmlFullScreen?.raisedWindow() === true,
      });
    };

    // Fullscreen events can precede the window manager's final reflow. Keep the
    // immediate recompute (no flash where reflow is synchronous) and bounded
    // deferred passes, including the late backstop slow Linux WMs need. Each
    // pass re-sends the fullscreen state too, because the menu-bar verdict reads
    // the window's position, which is only final once the reflow lands.
    let fullscreenSettleTimers = [];
    const scheduleFullscreenSettle = () => {
      for (const timer of fullscreenSettleTimers) clearTimeout(timer);
      fullscreenSettleTimers = [
        ...FULLSCREEN_SETTLE_MS.map((ms) => setTimeout(updateViewBounds, ms)),
        ...FULLSCREEN_SETTLE_MS.map((ms) => setTimeout(sendFullScreen, ms)),
      ];
    };
    win.on("closed", () => {
      for (const timer of fullscreenSettleTimers) clearTimeout(timer);
      fullscreenSettleTimers = [];
    });
    win.on("enter-full-screen", () => {
      updateViewBounds();
      // Windows and Linux emit this before the page's `enter-html-full-screen`
      // (html-fullscreen.js), so a video's claim, and with it `pageRaised`, is
      // only readable on the next turn. macOS emits it after, and its layout
      // wants the state at once.
      if (IS_MAC) sendFullScreen();
      else setImmediate(sendFullScreen);
      scheduleFullscreenSettle();
    });
    win.on("leave-full-screen", () => {
      updateViewBounds();
      sendFullScreen();
      scheduleFullscreenSettle();
    });

    // Electron raises the BaseWindow when a page element goes DOM-fullscreen.
    // Retain who raised it, so persistence never mistakes a video-raised
    // transition for the user's launch preference.
    win._mcHtmlFullScreen = attachHtmlFullScreen({
      win,
      webContents: view.webContents,
    });

    win.on("show", updateViewBounds);
    win.on("restore", updateViewBounds);
    win.on("move", updateViewBounds);

    // A display rearrange does not reliably fire a "resize"/"move" on the
    // window, yet it changes the backing scale factor and content bounds. Bind
    // the screen-level display events and re-run the reflow on a settle
    // schedule so the child view tracks the new geometry instead of ghosting on
    // the old display. Paired with an unbind in "closed" below — the bind/unbind
    // discipline the pet-overlay leak (#4673) established: a screen listener
    // that outlives its window keeps firing against a destroyed view.
    let displaySettleTimers = [];
    const onDisplayReflow = () => {
      if (win.isDestroyed()) return;
      for (const timer of displaySettleTimers) clearTimeout(timer);
      displaySettleTimers = DISPLAY_SETTLE_MS.map((ms) =>
        ms === 0 ? (updateViewBounds(), null) : setTimeout(updateViewBounds, ms),
      ).filter(Boolean);
    };
    const DISPLAY_EVENTS = ["display-metrics-changed", "display-added", "display-removed"];
    if (screen && typeof screen.on === "function") {
      for (const event of DISPLAY_EVENTS) screen.on(event, onDisplayReflow);
    }
    win.on("closed", () => {
      for (const timer of displaySettleTimers) clearTimeout(timer);
      displaySettleTimers = [];
      if (screen && typeof screen.removeListener === "function") {
        for (const event of DISPLAY_EVENTS) screen.removeListener(event, onDisplayReflow);
      }
    });

    view.webContents.on("did-finish-load", () => {
      updateViewBounds();
      sendFullScreen();
      setTimeout(updateViewBounds, DASHBOARD_SETTLE_MS);
    });

    // BaseWindow has no webContents. Preserve the shell's compatibility alias
    // before any caller can load the splash or dashboard into this window.
    win.webContents = view.webContents;

    function applyTitle() {
      // Resolve the name through the URL so a title an older version pinned under
      // the empty key on a scheme-default port still renders until the record is
      // retired onto the resolved key. Reading `getRemoteHostConfig(store,
      // windowPort)` alone would miss it and the suffix would revert to `[:80]`.
      const remoteName = getRemoteHostDefaultNameForUrl(store, windowBackendUrl);
      if (!IS_WIN) {
        const suffix = customName || remoteName || `[:${windowPort}]`;
        win.setTitle(`Kiro Crew ${suffix}`);
        return;
      }
      // Windows omits the default local port; secondary/remote windows retain a
      // suffix so they remain distinguishable in the taskbar.
      let suffix = customName || remoteName || "";
      if (!suffix && windowPort && String(windowPort) !== "5476") {
        suffix = `[:${windowPort}]`;
      }
      win.setTitle(suffix ? `Kiro Crew ${suffix}` : "Kiro Crew");
    }

    win._mcSetCustomName = (name) => {
      customName = name;
      applyTitle();
    };
    win._mcGetCustomName = () => customName;
    // The dashboard SPA is a capture surface (the chat composer's snip and the
    // web-preview crop). Registered against the gateway origin THIS window was
    // opened on, so a secondary window pointed at a remote gateway is bound to
    // its own origin and never to a sibling's.
    registerCaptureSurface(view.webContents, windowBackendUrl);
    win._mcView = view;

    // One native Preview view per dashboard panel (runtime/window/browser-panels.js).
    const browserPanels = attachBrowserPanels(win, view, {
      WebContentsView,
      shell,
      partition: BROWSER_PARTITION,
      log: glog,
    });

    // The dashboard's own webContents, so the link block also gets the origin --
    // which is what turns a `/abs/path` link into a bare-path copy instead of a
    // useless localhost URL. The embedded browser panel passes no origin: an
    // arbitrary site's same-origin pathname is not a local file.
    attachContextMenu(view.webContents, { getAppOrigin: () => windowBackendUrl });

    trackZoomChrome(win, view);

    // Frameless macOS exposes a native system context menu on the drag region.
    win.on("system-context-menu", (event, point) => {
      event.preventDefault();
      Menu.buildFromTemplate([
        { label: "Rename Window…", click: () => renameCurrentWindow() },
        { label: "Set Remote Host…", click: () => promptRemoteHost() },
        { label: "Refresh Token", click: () => refreshToken() },
        { type: "separator" },
        { label: "New Connection Window…", click: () => openNewConnectionWindow() },
      ]).popup({ window: win, x: point.x, y: point.y });
    });

    view.webContents.on("did-finish-load", applyTitle);
    view.webContents.on("page-title-updated", (event) => {
      event.preventDefault();
      applyTitle();
    });

    view.webContents.on("did-finish-load", () => {
      // Every frameless platform needs a drag region. It collapses with the
      // focus-mode header: app-region hit-testing happens before DOM pointer
      // hit-testing, so pointer-events:none alone cannot stop an invisible drag
      // strip from swallowing the transcript's mouse input.
      if (IS_MAC || IS_WIN || LINUX_FRAMELESS) {
        view.webContents.insertCSS(`
          #electron-drag-bar {
            position: fixed;
            top: 0; left: 0; right: ${IS_WIN ? "var(--mc-win-drag-reserve, 138px)" : LINUX_FRAMELESS ? "108px" : "0"};
            height: 42px;
            -webkit-app-region: drag;
            z-index: 99999;
            pointer-events: none;
          }
          a, button, input, select, textarea,
          [role="button"], [tabindex], iframe {
            -webkit-app-region: no-drag;
          }
          body.mc-focus-mode #electron-drag-bar {
            height: 0;
          }
          body.mc-focus-mode.mc-focus-chrome #electron-drag-bar {
            height: 42px;
          }
        `);
        view.webContents.executeJavaScript(`
          if (!document.getElementById('electron-drag-bar')) {
            const bar = document.createElement('div');
            bar.id = 'electron-drag-bar';
            document.body.prepend(bar);
          }
        `);
      }

      // Frameless Linux has no OS caption controls, so the shell draws them.
      if (LINUX_FRAMELESS) injectLinuxCaptionControls(win, view);

      view.webContents.executeJavaScript(
        `getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()`,
      ).then((bg) => {
        if (bg && !win.isDestroyed()) win.setBackgroundColor(bg);
      }).catch(() => {});
      syncNativeTheme(view, win);
    });

    // Native themeSource is process-global, so a focused connection window must
    // refresh it from its own dashboard before native chrome is painted.
    win.on("focus", () => syncNativeTheme(view, win));
    // On re-activation the platform re-resolves which child view receives
    // keystrokes and may pick a hidden browser view again; each panel heals
    // that by handing focus back to the dashboard view (see browser-view.js
    // header note 3). A visible or unfocused panel is left alone.
    win.on("focus", () => {
      for (const entry of browserPanels.values()) entry.manager.reclaimFocus();
    });
    // After the browser panels' hand-back above, so a focus line shows where it left focus.
    attachWindowFocusLog(win, view, { window: win === mainWindow ? "main" : "connection", log: glog });

    // Same-origin windows remain in-app. Cross-origin web URLs and the audited
    // custom-scheme allowlist go to the OS; every other target fails closed.
    const windowOpenHandler = createWindowOpenHandler({
      openExternal: (url) => shell.openExternal(url),
      getAppOrigin: () => windowBackendUrl,
      confirmOpen: async (url) => {
        const { response, checkboxChecked } = await dialog.showMessageBox(win, {
          type: "question",
          buttons: ["Open", "Cancel"],
          defaultId: 0,
          cancelId: 1,
          message: "Open this link in your editor?",
          detail: url,
          checkboxLabel: "Don't ask again for this machine until Kiro Crew quits",
        });
        return { open: response === 0, remember: checkboxChecked === true };
      },
      rememberedEditorTargets,
      log: glog,
      onOpenFailed: (url, source) => sendOpenFailed(source || view.webContents, url),
    });
    // An allowed same-origin window.open (the session pop-out) is a child window
    // Electron creates on its own. Give it, and each of its own children, the
    // same handler, or its external links open yet another in-app window.
    // A pane iframe can top-navigate the dashboard (or a pop-out) to its own
    // document, which would then hold the dashboard's session grants. Refuse
    // every renderer-started navigation off this window's own origin.
    const navigationGuard = createNavigationGuard({
      getAppOrigin: () => windowBackendUrl,
      log: glog,
    });
    // Only a window opened on a blob: (a widget's "Open in new tab") may load
    // one; a window opened on a route runs the dashboard and keeps the strict guard.
    const blobPopoutNavigationGuard = createNavigationGuard({
      getAppOrigin: () => windowBackendUrl,
      allowOwnBlob: true,
      log: glog,
    });
    const redirectGuard = createRedirectGuard({
      getAppOrigin: () => windowBackendUrl,
      log: glog,
    });
    const armWindowOpen = (contents, guard) => {
      contents.setWindowOpenHandler((details) => windowOpenHandler(details, contents));
      contents.on("will-navigate", guard);
      contents.on("will-redirect", redirectGuard);
      contents.on("did-create-window", (child, details) => {
        const openedOnBlob = typeof details?.url === "string" && details.url.startsWith("blob:");
        armWindowOpen(child.webContents, openedOnBlob ? blobPopoutNavigationGuard : navigationGuard);
      });
    };
    armWindowOpen(view.webContents, navigationGuard);
    // The token prompt hands a pasted token over by navigating to the dashboard
    // with it in the address; sign in the way the shell's own loads do instead.
    // Every other navigation is left to the guard, whose allow test this repeats.
    view.webContents.on("will-navigate", (event, url) => {
      if (fileShellPageBasename(view.webContents.getURL()) !== "token-prompt.html") return;
      if (classifyNavigation(url, windowBackendUrl) !== "allow") return;
      const token = new URL(url).searchParams.get("token");
      if (!token) return;
      event.preventDefault();
      const target = dashboardUrlFor(windowBackendUrl, dashboardRetryPath(url, windowBackendUrl));
      void loadDashboardWithToken(view.webContents, target, token);
    });

    // Do not leak the dashboard URL/token as a Referer (dashboardRequestHeaders).
    // This listener remains attached at the same per-window setup point; moving
    // it to a one-time global policy would be a behavior change.
    view.webContents.session.webRequest.onBeforeSendHeaders((details, callback) => {
      callback({ requestHeaders: dashboardRequestHeaders(details) });
    });

    // Give renderer-triggered downloads (e.g. the Portability "Download Export
    // (.zip)" button's <a download> blob) a real save path. The dashboard view
    // is a WebContentsView under a BaseWindow, which Chromium cannot parent a
    // native "Save As" dialog to, so without this the DownloadItem never
    // resolves a path and nothing lands on disk (issue #13047). Attached once
    // per session (every window shares the default session), so N windows do
    // not stack N handlers.
    //
    // Because the single handler is shared by every window, it must resolve the
    // dashboard origin for the window that OWNS each download rather than
    // capturing one window's URL: a later window on a different gateway (the
    // remote-host secondary windows main supports) would otherwise fail the
    // origin checks and its export would never land. `resolveDashboardUrl` maps
    // the download's own `webContents` back to its window's `_mcBackendUrl`;
    // `dashboardUrl` is the fallback for the first window / an unmatched sender.
    wireWillDownloadOnce(view.webContents.session, {
      app,
      log: glog,
      dashboardUrl: windowBackendUrl,
      resolveDashboardUrl: (wc) => windowForWebContents(wc)?._mcBackendUrl,
      pending: downloadExpectations,
      platform,
    });

    return view;
  }

  function applyDashboardChrome(opts, { includeIcon = false } = {}) {
    if (IS_MAC) {
      opts.titleBarStyle = "hidden";
      opts.trafficLightPosition = trafficLightPositionForZoom(1);
    }
    if (IS_WINDOWS) {
      opts.titleBarStyle = "hidden";
      opts.autoHideMenuBar = true;
      opts.titleBarOverlay = {
        color: WINDOWS_TITLEBAR_BACKGROUND,
        symbolColor: nativeTheme.shouldUseDarkColors
          ? WINDOWS_TITLEBAR_SYMBOL_DARK
          : WINDOWS_TITLEBAR_SYMBOL_LIGHT,
        height: HEADER_CSS_PX,
      };
    }
    if (LINUX_FRAMELESS) {
      opts.frame = false;
      // Keep the application menu reachable with Alt without stacking a native
      // menu bar above the dashboard's own header.
      opts.autoHideMenuBar = true;
    }
    if (includeIcon && (IS_WIN || IS_LINUX)) {
      const iconFile = identityFamily(app.getVersion()) === "nightly"
        && fs.existsSync(path.join(__dirname, "icon-nightly.png"))
        ? "icon-nightly.png"
        : "icon.png";
      opts.icon = path.join(__dirname, iconFile);
    }
    return opts;
  }

  function persistMainWindowState() {
    const state = captureWindowState(mainWindow, {
      // DOM fullscreen belongs to the playing element, not the user's launch
      // preference. The bridge is the only owner that can identify it.
      transientFullScreen:
        mainWindow?._mcHtmlFullScreen?.raisedWindow() === true,
    });
    if (state) store.set("windowState", state);
  }

  function createWindow() {
    const state = sanitizeWindowState(store.get("windowState"), {
      displays: screen.getAllDisplays().map((display) => ({
        workArea: display.workArea,
      })),
      defaults: { width: 1280, height: 860 },
      minSize: { width: 550, height: 600 },
      // Only macOS shows a way out of fullscreen (window-state.js explains).
      restoreFullScreen: IS_MAC,
    });

    const opts = applyDashboardChrome({
      width: state.width,
      height: state.height,
      minWidth: 550,
      minHeight: 600,
      backgroundColor: "#0f1117",
    }, { includeIcon: true });

    // Restore fullscreen/always-on-top as constructor options so the window
    // never flashes in the wrong state. Normal bounds remain the restore frame.
    if (state.fullScreen) opts.fullscreen = true;
    if (state.alwaysOnTop) opts.alwaysOnTop = true;
    if (typeof state.x === "number" && typeof state.y === "number") {
      opts.x = state.x;
      opts.y = state.y;
    }

    mainWindow = new BaseWindow(opts);
    if (IS_WINDOWS && typeof mainWindow.setMenuBarVisibility === "function") {
      mainWindow.setMenuBarVisibility(false);
    }
    setupWindowContents(mainWindow, backendUrl);

    // Persist continuously (debounced), then synchronously on real quit so the
    // final geometry cannot be lost behind a pending timer.
    let saveTimer = null;
    const persist = persistMainWindowState;
    const persistDebounced = () => {
      if (saveTimer) clearTimeout(saveTimer);
      saveTimer = setTimeout(persist, WINDOW_SAVE_DEBOUNCE_MS);
    };
    mainWindow.on("resize", persistDebounced);
    mainWindow.on("move", persistDebounced);
    // Entering fullscreen is persisted after the debounce, not inside the emit:
    // whether a page or the user raised the window is only known once both of
    // Electron's events for the raise have landed, and their order differs by
    // platform.
    mainWindow.on("enter-full-screen", persistDebounced);
    mainWindow.on("leave-full-screen", persist);

    // Journal the terminal events so a stalled transition is legible in
    // gateway-launch.log; until this existed a frozen fullscreen exit left no
    // evidence anywhere. The watch below is the only detector the main process
    // has for that stall (fullscreen-transition-watch.js explains why), and its
    // repair is the only thing that clears the AppKit overlay short of a quit.
    mainWindow.on("enter-full-screen", () => {
      glog(`fullscreen: entered bounds=${JSON.stringify(mainWindow.getBounds())}`);
    });
    mainWindow.on("leave-full-screen", () => {
      glog(`fullscreen: left bounds=${JSON.stringify(mainWindow.getBounds())}`);
    });
    fullScreenWatch = watchFullScreenTransitions(mainWindow, {
      isMac: IS_MAC,
      onStall: ({ target, fullScreen, visible, elapsedMs }) => {
        glog(
          `fullscreen: ${target ? "enter" : "exit"} transition did not complete` +
            ` after ${elapsedMs}ms (isFullScreen=${fullScreen} visible=${visible})`,
        );
        if (target) return; // an unfinished ENTER has no known overlay to clear
        const outcome = repairStalledFullScreenExit({
          app,
          win: mainWindow,
          isMac: IS_MAC,
          keepHidden: () => shouldKeepAppHidden(mainWindow),
        });
        glog(
          `fullscreen: stalled exit repair hidden=${outcome.hidden}` +
            ` unhideScheduled=${outcome.unhideScheduled}`,
        );
      },
      onArm: ({ target }) => {
        glog(`fullscreen: ${target ? "enter" : "exit"} transition started`);
      },
      // A transition abandoned mid-animation orphans its overlay just as a stall
      // does, and its replacement fires normally so nothing else notices. The
      // close path no longer causes this (hide-to-tray serialises its exit), but
      // a user toggling fullscreen twice inside one animation still can, and
      // AppKit gives no way to reach the overlay other than this repair.
      onAbort: ({ target, fullScreen, visible, elapsedMs }) => {
        const keepHiddenNow = shouldKeepAppHidden(mainWindow);
        glog(
          `fullscreen: ${target ? "enter" : "exit"} transition abandoned after ${elapsedMs}ms` +
            ` (isFullScreen=${fullScreen} visible=${visible} pendingTrayHide=${keepHiddenNow})`,
        );
        const outcome = repairStalledFullScreenExit({
          app,
          win: mainWindow,
          isMac: IS_MAC,
          keepHidden: () => shouldKeepAppHidden(mainWindow),
        });
        glog(
          `fullscreen: abandoned transition repair hidden=${outcome.hidden}` +
            ` unhideScheduled=${outcome.unhideScheduled}`,
        );
      },
    });

    // A 403 means the gateway secret may have rotated. Re-enter through the
    // same local-then-remote token order used at boot. A recovery reload keeps
    // its `safe=1` through the retry: a bare URL here reopens the remembered
    // chat, and the crash that chat caused repeats.
    let retrySafe = false;
    const onNavigate = createTokenRetryHandler(async () => {
      let tokenValue = await mintLocalToken(backendUrl);
      if (!tokenValue) {
        ({ token: tokenValue } = await fetchRemoteToken(port));
      }
      if (tokenValue && !mainWindow.isDestroyed()) {
        const target = retrySafe ? withSafeReload(backendUrl) : backendUrl;
        await loadDashboardWithToken(mainWindow.webContents, target, tokenValue);
      }
    });
    mainWindow.webContents.on("did-navigate", (_event, url, httpCode) => {
      retrySafe = hasSafeReload(url);
      onNavigate(httpCode).catch((error) => {
        console.error("Token retry failed:", error);
      });
    });

    // Journal frame-level load outcomes into gateway-launch.log. The remote-crew
    // panes are iframes of THIS webContents, and until this existed a pane that
    // never became a live document left no evidence anywhere: the remote gateway
    // keeps no HTTP access log and a packaged app has no devtools console. The
    // navigation lines are what separate "never requested" from "requested and
    // refused" — the two failures that look identical on screen.
    //
    // `backendUrl` is passed as the trusted origin: it is the ONE document whose
    // `[pane]` journal lines are the dashboard's own. Being the top frame is not
    // enough on its own, because a pane can navigate the top-level window to a
    // remote document and inherit that position.
    attachFrameLoadLogging(mainWindow.webContents, glog, backendUrl);
    // The pane's module graph is the one load stage no renderer-side line can
    // report: a stalled hashed-chunk fetch leaves the entry module unevaluated,
    // so nothing of ours runs in that frame to say so. The main process sees the
    // request either way. See pane-asset-journal.js.
    attachPaneAssetJournal(mainWindow.webContents.session, glog, backendUrl);

    function reloadDashboard() {
      if (mainWindow.isDestroyed()) return;
      (async () => {
        let tokenValue = await mintLocalToken(backendUrl);
        if (!tokenValue) {
          ({ token: tokenValue } = await fetchRemoteToken(port));
        }
        if (mainWindow.isDestroyed()) return;
        // `safe=1`: do not reopen the chat that may have caused the crash.
        await loadDashboardWithToken(mainWindow.webContents, withSafeReload(backendUrl), tokenValue);
      })().catch((error) => {
        glog(`renderer recovery reload failed: ${error && error.message}`);
      });
    }

    const rendererExhaustedNotice = createRendererExhaustedNotice({
      dialog,
      openExternal: (url) => shell.openExternal(url),
      requestQuit,
      // "Try again" in the dialog: a fresh reload budget, then one more load.
      // `rendererRecovery` is created just below; this runs only after the
      // dialog it belongs to, long after both exist.
      retry: () => {
        rendererRecovery.reset();
        reloadDashboard();
      },
      dashboardLoaded,
      parentWindow: () => mainWindow,
      isQuitting,
      platform,
      logPath,
      log: glog,
    });

    const rendererRecovery = createRendererRecovery({
      isQuitting,
      log: glog,
      describeProcesses: () => {
        const metrics = app.getAppMetrics() || [];
        let totalCpu = 0;
        let totalMb = 0;
        let worst = null;
        for (const metric of metrics) {
          const cpu = (metric.cpu && metric.cpu.percentCPUUsage) || 0;
          const mb = ((metric.memory && metric.memory.workingSetSize) || 0) / 1024;
          totalCpu += cpu;
          totalMb += mb;
          if (!worst || mb > worst.mb) {
            worst = { type: metric.type, pid: metric.pid, mb, cpu };
          }
        }
        const parts = [
          `procs=${metrics.length}`,
          `totalCpu=${totalCpu.toFixed(1)}%`,
          `totalWorkingSet=${Math.round(totalMb)}MB`,
        ];
        if (worst) {
          parts.push(
            `largest=${worst.type}:${worst.pid}@${Math.round(worst.mb)}MB/${worst.cpu.toFixed(1)}%`,
          );
        }
        return parts.join(" ");
      },
      reload: reloadDashboard,
      // The budget is spent: say so on screen. A dead renderer leaves the
      // window black with no text, so this is the only readable error the
      // user gets (renderer-exhausted-notice.js). Never awaited here: the
      // dialog outlives this event handler.
      onGiveUp: (info) => {
        void rendererExhaustedNotice.show(info);
      },
    });

    // A renderer that HANGS never reaches the `render-process-gone` handler
    // below: it emits `unresponsive` instead, and with no listener the window
    // stayed frozen until the user rebooted (#8264). Convert a sustained hang
    // into the crash the bounded recovery already heals; `responsive` within
    // the grace window cancels the kill so a transient stall keeps its state.
    const hangRecovery = createHangRecovery({
      isQuitting,
      log: glog,
      forceCrash: () => {
        if (mainWindow.isDestroyed() || mainWindow.webContents.isDestroyed()) return;
        const outcome = endHungRenderer(mainWindow.webContents, {
          underTranslation: process.platform === "darwin" && app.runningUnderARM64Translation === true,
        });
        if (outcome !== "force-crashed") glog(`hung renderer under Rosetta: ${outcome} by pid`);
      },
    });
    mainWindow.webContents.on("unresponsive", () => hangRecovery.handleUnresponsive());
    mainWindow.webContents.on("responsive", () => hangRecovery.handleResponsive());

    mainWindow.webContents.on("render-process-gone", (_event, details) => {
      // Flush the trajectory before the terminal event so the log stays causal.
      // An in-flight content trace is write-or-lose: stopRecording is the only
      // operation that lands it, and a renderer death is its most useful end.
      for (const line of memoryWatchLog.flush()) glog(line);
      void cageTrace.stopForCrash();
      // A hung renderer can die on its own inside the grace window; the armed
      // force-crash must not survive into the reloaded replacement renderer.
      hangRecovery.handleGone();
      rendererRecovery.handleGone(details || {});
    });

    mainWindow.on("close", createCloseHandler({
      isQuitting,
      getAction: () => getCloseAction(store),
      cancelPendingHide: () => {
        glog("close: quitting (closeAction=quit)");
        cancelPendingTrayHide(mainWindow);
      },
      requestQuit,
      hide: () => {
        // macOS must leave its native fullscreen Space before hiding or the Space
        // becomes an orphaned black surface, and the hide that follows is an
        // app-level one: AppKit may have left a full-display overlay on screen
        // that only `app.hide()` can reach (see hide-to-tray.js).
        glog(`close: hiding to tray (fullScreen=${mainWindow.isFullScreen()})`);
        // A hand-edited config can switch the close button to hide while the
        // icon is off; bring the icon back before the window goes, so it is
        // never hidden with no way back.
        syncTray();
        hideToTray(mainWindow, {
          log: glog,
          // isFullScreen() already reports the target while AppKit is still
          // exiting. Carry the watch target so the helper attaches to that exit
          // instead of issuing another toggle or treating the window as stable.
          transitionTarget: fullScreenWatch ? fullScreenWatch.pending() : null,
          // The exit must not be issued while AppKit is still animating; the watch
          // is what knows how long the window has been still. Its terminal-exit
          // clock also covers AppKit's final order-in after pending() clears.
          quietFor: () => (fullScreenWatch ? fullScreenWatch.quietFor() : Infinity),
          exitSettlingFor: () => (
            fullScreenWatch ? fullScreenWatch.exitSettlingFor() : Infinity
          ),
        });
        closeHide.noticeOnHide(); // once per install (close-hide-notice.js)
      },
      persist: () => {
        if (saveTimer) {
          clearTimeout(saveTimer);
          saveTimer = null;
        }
        persist();
      },
    }));
    mainWindow.on("minimize", minimizeToTray.minimizeHandler(mainWindow));

    return mainWindow;
  }

  // A tray hide out of fullscreen hides the whole APP (hide-to-tray.js explains
  // why: it is the only call that also orders out AppKit's abandoned overlay).
  // A hidden app ignores `win.show()`, so every user-intent show has to unhide
  // the app first. Harmless when the app was never hidden, and macOS-only
  // because `app.hide()` is.
  function unhideApp() {
    if (!IS_MAC || typeof app.show !== "function") return;
    try {
      app.show();
    } catch {
      /* best effort — the window show below is what the user asked for */
    }
  }

  // A focused show answers an explicit user gesture (a relaunch, the tray's
  // Show item, a notification click) that usually reaches the app while another
  // app is frontmost. On macOS 14+ `win.focus()` alone orders the window in
  // without activating the app, so the other app keeps the keyboard and stays
  // in front; steal activation the way the summon hotkey and the gateway-error
  // reveal do. A show without `focus` never activates the app.
  function activateApp() {
    if (!IS_MAC || typeof app.focus !== "function") return;
    try {
      app.focus({ steal: true });
    } catch {
      /* best effort — the window is already shown and focused */
    }
  }

  function showMainWindow({ focus = false } = {}) {
    if (!mainWindow || mainWindow.isDestroyed()) return false;
    cancelPendingTrayHide(mainWindow);
    unhideApp();
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    if (focus) {
      mainWindow.focus();
      activateApp();
    }
    return true;
  }

  function activateMainWindow() {
    if (!mainWindow || mainWindow.isDestroyed()) return false;
    // An activate racing a fullscreen-exit hide must win before isVisible is
    // consulted, otherwise the deferred handler hides the window afterwards.
    cancelPendingTrayHide(mainWindow);
    unhideApp();
    if (!mainWindow.isVisible()) mainWindow.show();
    return true;
  }

  const showFromTray = () => { showMainWindow({ focus: true }); }; // tray Show item and icon click
  const closeHide = createCloseHideWiring({
    app, Menu, Notification: electron.Notification, store, platform, log: glog, stopsGatewayOnQuit,
    getMainWindow: () => mainWindow, getTray: () => tray, showMainWindow, onShow: showFromTray, onQuit: requestQuit,
    onNewConnection: () => openNewConnectionWindow(), onOpenConfig: () => openPathHardened(shell, store.path),
  });

  function createTray() {
    const nightly = identityFamily(app.getVersion()) === "nightly";
    const iconFile = nightly && fs.existsSync(path.join(__dirname, "icon-nightly.png"))
      ? "icon-nightly.png"
      : "icon.png";
    let icon;
    const templatePath = path.join(__dirname, "trayTemplate.png");
    if (IS_MAC && fs.existsSync(templatePath)) {
      // AppKit recolors template images for light/dark/tinted menu bars. The
      // filename supplies @2x automatically; keep the explicit flag too.
      icon = nativeImage.createFromPath(templatePath);
      icon.setTemplateImage(true);
    } else {
      if (IS_MAC) {
        console.warn("tray: trayTemplate.png missing, falling back to colour icon");
      }
      icon = nativeImage
        .createFromPath(path.join(__dirname, iconFile))
        .resize({ width: 18, height: 18 });
    }
    tray = new Tray(icon);
    tray.setToolTip(app.name);
    closeHide.refreshTrayMenu();
    tray.on("click", showFromTray);
    return tray;
  }

  // Create or remove the tray icon to match the stored choice (tray-icon.js).
  function syncTray() {
    const { show } = getTrayIcon(store, { isMac: IS_MAC });
    if (show && !tray) {
      createTray();
    } else if (!show && tray) {
      tray.destroy();
      tray = null;
    }
  }

  // Returns the stored value, which the Settings switch renders. The close
  // button decides whether the tray icon may be hidden, so the icon follows.
  function setCloseActionAndLog(value) {
    const written = setCloseAction(store, value);
    glog(`closeAction set to ${written}`);
    syncTray();
    return written;
  }

  function setTrayIconAndLog(show) {
    const state = setTrayIcon(store, show, { isMac: IS_MAC });
    glog(`showTrayIcon set to ${state.show}`);
    syncTray();
    return state;
  }

  // Minimize to tray needs a tray to bring the window back (minimize-to-tray.js).
  const minimizeToTray = createMinimizeToTray({ store, platform, trayShown: () => tray !== null, log: glog });

  async function promptRemoteHost() {
    const focused = BaseWindow.getFocusedWindow() || mainWindow;
    if (!focused || focused.isDestroyed() || !focused._mcBackendUrl) return;
    // Keyed with `defaultedPort` so the entry this form WRITES lands under the
    // same key `isGatewayLocalForWindow` READS. A raw `URL.port` is "" on a
    // scheme-default port, so the two would disagree on :80 and a crew the user
    // configured here would classify as a gateway on this machine.
    const focusedPort = defaultedPort(focused._mcBackendUrl);
    // Read through the resolver so a crew an older version left under the empty
    // key pre-fills this form: stating it again is what moves the record onto
    // the resolved key, and the write below retires the old one.
    const config = getRemoteHostConfigForUrl(store, focused._mcBackendUrl);
    const currentHost = config?.host || "";
    const currentBin = config?.binPath || DEFAULT_REMOTE_BIN;
    const currentRemotePort = config?.remotePort || "";
    const currentRemotePath = config?.remotePath || "";
    // The app keeps a tunnel only for the port it launched on, so this form
    // offers the option there alone; for any other tab it carries the stored
    // choice over unchanged.
    const isLaunchPort = String(focusedPort) === String(port);
    const offerTunnel = isLaunchPort && !IS_WINDOWS;
    const currentManageTunnel = remoteCrewDraft(config || {}, { tunnelByDefault: offerTunnel }).manageTunnel;

    const css = await getModalCSS();
    const esc = (value) => value
      .replace(/&/g, "&amp;")
      .replace(/"/g, "&quot;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
    const promptWin = new BrowserWindow({
      width: 480,
      height: offerTunnel ? 520 : 400,
      resizable: false,
      useContentSize: true,
      parent: focused,
      modal: true,
      backgroundColor: "#00000000",
      webPreferences: { nodeIntegration: false, contextIsolation: true },
    });
    const html = `<!DOCTYPE html><html><head><style>
      ${css}
    </style></head><body>
      <label>Remote host for :${focusedPort}</label>
      <input id="h" value="${esc(currentHost)}" placeholder="myhost.corp.example.com" autofocus>
      <div class="hint">Leave empty to use local token (no SSH).</div>
      <label>kirocrew binary path</label>
      <input id="b" value="${esc(currentBin)}" placeholder="${DEFAULT_REMOTE_BIN}">
      <label>Remote port <span style="font-weight:normal;opacity:0.6">(default: same as tab = ${focusedPort})</span></label>
      <input id="rp" value="${esc(currentRemotePort)}" placeholder="${focusedPort}">
      <label>Remote PATH <span style="font-weight:normal;opacity:0.6">(default: ${DEFAULT_REMOTE_PATH})</span></label>
      <input id="pa" value="${esc(currentRemotePath)}" placeholder="${DEFAULT_REMOTE_PATH}">
      ${offerTunnel ? `<label style="display:flex;align-items:center;gap:6px"><input type="checkbox" id="mt" style="width:auto"${currentManageTunnel ? " checked" : ""}> ${TUNNEL_OPTION_LABEL}</label>
      <div class="hint">${esc(tunnelOptionHint(focusedPort))}</div>` : ""}
      <div class="row"><button class="ok" onclick="save()">Save</button>
      <button class="cancel" onclick="window.close()">Cancel</button></div>
      <script>
        function save() {
          document.title = JSON.stringify({
            host: document.getElementById('h').value.trim(),
            binPath: document.getElementById('b').value.trim(),
            remotePort: document.getElementById('rp').value.trim(),
            remotePath: document.getElementById('pa').value.trim(),
            // Read from the checkbox where this form offers it; elsewhere the
            // stored choice rides through unchanged, never silently dropped.
            manageTunnel: ${offerTunnel ? "document.getElementById('mt').checked" : currentManageTunnel ? "true" : "false"},
          });
          window.close();
        }
        document.addEventListener('keydown', event => {
          // Enter on a focused button is that button's own press: Cancel must not save.
          if (event.key === 'Enter' && !(event.target instanceof HTMLButtonElement)) save();
          if (event.key === 'Escape') window.close();
        });
      </script>
    </body></html>`;
    promptWin.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(html)}`);
    promptWin.setMenu(null);

    let savedTitle = null;
    promptWin.on("page-title-updated", (_event, title) => {
      savedTitle = title;
    });
    promptWin.on("closed", () => {
      try {
        const fields = parseRemoteCrewFields(savedTitle);
        if (fields) {
          const { host } = fields;
          const parent = focused && !focused.isDestroyed() ? focused : null;
          // A record an older version left under the empty key is superseded by
          // what the user states here, but only ONCE that statement is durable.
          // Retiring first would erase the record on a write that is refused --
          // and `saveRemoteCrewConfig` refuses an unselectable port outright, so
          // on an http window whose port resolves to 80 no write can ever
          // succeed. The crew would then read as a gateway on this machine, with
          // no way back, and X-Internal-Secret would go through the tunnel.
          //
          // Only a URL whose port is its scheme's default could have produced
          // that record, so a window on any other port leaves it alone.
          const retireLegacy = () => {
            if (portIsSchemeDefault(focused._mcBackendUrl)) {
              retireLegacyEmptyPortHost(store, focusedPort);
            }
          };
          if (!host) {
            // A scheme-default port (:80/:443) can't hold a per-port record the
            // user can rewrite (saveRemoteCrewConfig refuses to WRITE such a
            // port), so a crew reached on one is marked remote either by the
            // empty-key legacy record OR by a legacy record left under the
            // resolved key "80"/"443" itself. Deleting the resolved-key record
            // AND retiring the legacy one here would leave a FRESH default-port
            // window later reading no crew at all, so isGatewayLocalForWindow
            // classifies the loopback window as a local gateway and the
            // host-presence heartbeat sends X-Internal-Secret through the
            // still-open ssh tunnel. A tunnelled crew must keep its record.
            //
            // There is no in-app probe that a scheme-default port is positively
            // local (a :80 write is refused by saveRemoteCrewConfig), so the only
            // fail-closed answer is to REFUSE the Clear and keep the record
            // intact -- a future default-port window still resolves REMOTE from
            // the store itself, not merely from a window-scoped latch. Resolve
            // through getRemoteHostConfigForUrl (not the empty key alone) so a
            // host under the resolved "80"/"443" key is also caught. Direct the
            // user to reopen the crew on a selectable port and clear it there,
            // where a per-port record can be written and removed.
            if (
              portIsSchemeDefault(focused._mcBackendUrl)
              && getRemoteHostConfigForUrl(store, focused._mcBackendUrl)?.host
            ) {
              dialog.showMessageBox(parent, {
                type: "error",
                title: "Can't clear remote host from this tab",
                message:
                  `This crew was reached on a default port (:${focusedPort}), so the app can't change or clear its remote-host setting from this tab. The setting is kept on purpose so this window is never mistaken for a local gateway while the connection is open. To stop reaching this crew, close this tab (and stop the "ssh -L :${focusedPort}" tunnel if you started one). A crew opened on a selectable port (for example "ssh -L 7777:…") can be cleared from its own tab.`,
              });
              return;
            }
            // Clearing belongs to this surface: the shared writer stores a crew
            // and refuses an empty host. A scheme-default port with a host-bearing
            // legacy record was already intercepted by the refusal above, and on
            // any other port there is no empty-key record to retire, so no
            // retirement runs here.
            setRemoteHostConfig(store, focusedPort, {});
            if (isLaunchPort) syncTunnel();
            const cleared = `Remote host for :${focusedPort} cleared (using local token)`;
            console.log(cleared);
            dialog.showMessageBox(parent, { message: cleared, type: "info" });
            return;
          }
          const { saved, error } = saveRemoteCrewConfig(store, focusedPort, fields);
          if (!saved) {
            dialog.showMessageBox(parent, {
              type: "error",
              title: "Invalid Input",
              message: error,
            });
            return;
          }
          if (isLaunchPort) syncTunnel();
          retireLegacy();
          const message = `Remote host for :${focusedPort} set to ${host}`;
          console.log(message);
          dialog.showMessageBox(parent, { message, type: "info" });
        }
      } catch (error) {
        console.error("Failed to parse remote host settings:", error.message);
      }
    });
  }

  async function refreshToken() {
    const win = BaseWindow.getFocusedWindow() || mainWindow;
    if (!win || win.isDestroyed() || !win._mcBackendUrl) return;
    const targetUrl = win._mcBackendUrl;
    const targetPort = defaultedPort(targetUrl);

    let tokenValue = await mintLocalToken(targetUrl);
    let sshError = null;
    if (!tokenValue) {
      ({ token: tokenValue, error: sshError } = await fetchRemoteToken(targetPort));
    }
    if (win.isDestroyed()) return;
    if (tokenValue) {
      await loadDashboardWithToken(win.webContents, targetUrl, tokenValue);
      return;
    }
    // Resolver, not the port alone: a crew an older version left under the empty
    // key is still the crew this tab reaches, and saying none is configured
    // would send the reader to a form that shows the host they already set.
    const config = getRemoteHostConfigForUrl(store, targetUrl);
    dialog.showMessageBox(win, {
      type: "warning",
      title: "Token Refresh",
      message: "Could not fetch a fresh token.",
      // Three states, not two. `fetchRemoteToken` keys its own lookup by port, so
      // on a record this resolver reached under the empty key it returns without
      // running ssh at all -- and reporting that as "SSH failed" describes an
      // attempt that never happened and sends the reader to check a connection
      // nothing used.
      //
      // On the crew-configured branch the remedy depends on whether the tab's
      // own port can hold a crew at all. `isSelectablePort` gates on
      // `Number.isInteger`, and `defaultedPort` returns a STRING, so the port is
      // coerced with `Number(...)` before the test -- passing the raw string
      // makes the predicate always false and sends every port down the
      // unselectable branch.
      //
      // On an unselectable port (http :80) `saveRemoteCrewConfig` refuses every
      // Save, so re-entering the host cannot help. But the remedy must NOT be
      // Clear: on a live `ssh -L 80:` tunnel the crew record is the only thing
      // marking this window remote, and clearing it makes `isGatewayLocalForWindow`
      // read the still-open loopback window as a gateway on THIS machine -- after
      // which the idle heartbeat puts `X-Internal-Secret` through the tunnel,
      // which a tunnelled crew must never allow. So direct the user to
      // reopen the crew on a selectable port instead, leaving the record intact.
      detail: sshError
        ? `SSH to ${config?.host || "the remote host"} failed.\n\n${sshError}`
        : config?.host
          ? isSelectablePort(Number(targetPort))
            ? `No token could be fetched for ${config.host}, and no SSH attempt was made.`
              + " Re-enter the host with 'Set Remote Host…' from the Tab menu so it's"
              + " saved for this tab."
            : `No token could be fetched for ${config.host}, and this tab's port (${targetPort})`
              + " can't be used to save one. Reconnect the crew on a different local"
              + " port (for example \"ssh -L 7777:…\" instead of :" + targetPort + "), then open that tab."
          : "No remote host configured for this tab. Use 'Set Remote Host…' from the Tab menu.",
    });
  }

  function createConnectionWindow(
    connectionBackendUrl,
    connectionPort,
    initialPath = "",
  ) {
    const connOpts = applyDashboardChrome({
      width: 1280,
      height: 860,
      minWidth: 550,
      minHeight: 600,
      backgroundColor: "#0f1117",
    });
    const connWin = new BaseWindow(connOpts);
    if (IS_WINDOWS && typeof connWin.setMenuBarVisibility === "function") {
      connWin.setMenuBarVisibility(false);
    }
    setupWindowContents(connWin, connectionBackendUrl);
    relaunchWindows.track(connWin, connectionPort);

    // initialPath can carry a one-shot intent (/chat?new=1). The retry target
    // must follow the URL that actually failed before token retry runs, or a 403
    // would replay the consumed intent and mint a second blank session.
    let retryTarget = initialPath;
    const onNavigate = createTokenRetryHandler(async () => {
      let tokenValue = await mintLocalToken(connectionBackendUrl);
      if (!tokenValue) {
        ({ token: tokenValue } = await fetchRemoteToken(connectionPort));
      }
      if (tokenValue && !connWin.isDestroyed()) {
        const target = dashboardUrlFor(connectionBackendUrl, retryTarget);
        await loadDashboardWithToken(connWin.webContents, target, tokenValue);
      }
    });
    connWin.webContents.on("did-navigate", (_event, url, httpCode) => {
      retryTarget = dashboardRetryPath(
        url,
        connectionBackendUrl,
        retryTarget,
      );
      onNavigate(httpCode).catch((error) => {
        console.error("Token retry failed:", error);
      });
    });
    return connWin;
  }

  async function openNewSessionWindow() {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    const win = createConnectionWindow(backendUrl, port, "/chat?new=1");
    await connectWindow(win, backendUrl, { initialPath: "/chat?new=1" });
  }

  async function openNewConnectionWindow() {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    // The tray reaches this during a deferred fullscreen hide; showing a modal
    // is user intent and must cancel that pending hide first.
    cancelPendingTrayHide(mainWindow);
    unhideApp();
    mainWindow.show();

    await promptConnectionPort(() => mainWindow, async (connectionPort) => {
      if (!mainWindow || mainWindow.isDestroyed()) return;

      const connectionBackendUrl = `http://localhost:${connectionPort}`;
      const connWin = createConnectionWindow(
        connectionBackendUrl,
        connectionPort,
      );
      await connectWindow(connWin, connectionBackendUrl);
    });
  }

  // A relaunch brings back each connection window the last run kept open, on
  // its own gateway port, at the dashboard root: a New Session Window's
  // one-shot /chat?new=1 is not replayed.
  function restoreConnectionWindows() {
    for (const connectionPort of relaunchWindows.takeRemembered()) {
      const connectionBackendUrl = `http://localhost:${connectionPort}`;
      const connWin = createConnectionWindow(connectionBackendUrl, connectionPort);
      Promise.resolve(connectWindow(connWin, connectionBackendUrl)).catch((error) => {
        glog(`relaunch: connection window on :${connectionPort} failed to connect: ${error && error.message}`);
      });
    }
  }

  function renameCurrentWindow() {
    renameFocusedWindow();
  }

  function focusedDashboardWebContents() {
    const win = BaseWindow.getFocusedWindow();
    if (win) {
      const views = win.contentView && win.contentView.children;
      if (views && views.length > 0) {
        const mainView = views.find((candidate) => {
          try {
            return !!(
              candidate.webContents
              && candidate.webContents.getURL()
            );
          } catch {
            return false;
          }
        });
        if (mainView) return mainView.webContents;
      }
      // Plain BrowserWindows (modal prompts) retain their ordinary WebContents.
      if (win.webContents) return win.webContents;
    }
    return webContents.getFocusedWebContents();
  }

  function focusedDashboardWindow() {
    return [BaseWindow.getFocusedWindow(), mainWindow].find(
      (win) => win && !win.isDestroyed() && win._mcView,
    );
  }

  function openSettingsPage(tab) {
    const win = focusedDashboardWindow();
    if (!win) return;
    cancelPendingTrayHide(win);
    unhideApp();
    if (win.isMinimized()) win.restore();
    win.show();
    win.focus();
    const wc = win._mcView.webContents;
    if (wc && !wc.isDestroyed()) {
      wc.send("navigate", tab ? `/settings/${tab}` : "/settings");
    }
  }

  function toggleAlwaysOnTop() {
    const win = focusedDashboardWindow();
    if (!win) return;
    try {
      win.setAlwaysOnTop(!win.isAlwaysOnTop());
      const menu = Menu.getApplicationMenu();
      const item = menu && menu.getMenuItemById("keep-on-top");
      if (item) item.checked = win.isAlwaysOnTop();
    } catch {
      // Window is mid-teardown.
    }
    // The preference belongs to the main window state, matching the existing
    // single persisted record even when the command came from a connection.
    persistMainWindowState();
  }

  function zoomMenuItem(apply) {
    return () => {
      // Match the sibling reload/devtools handlers: a BaseWindow has no
      // top-level webContents, so getFocusedWebContents() returns null here and
      // zoom would silently no-op. focusedDashboardWebContents() reaches the
      // dashboard view nested in the contentView.
      const wc = focusedDashboardWebContents();
      if (!wc) return;
      apply(wc);
      // Chromium applies zoom per-origin, so same-origin sibling windows move
      // together and every native caption inset must be reconciled — the macOS
      // traffic lights AND the Windows overlay height, both of which track zoom.
      for (const win of BaseWindow.getAllWindows()) {
        reconcileZoomChrome(win);
      }
    };
  }

  function pickFontSize(px) {
    const chosen = setFontSize(px);
    try {
      const tier = TEXT_SIZE_TIERS.find((candidate) => candidate.px === chosen);
      const menu = Menu.getApplicationMenu();
      const item = tier && menu && menu.getMenuItemById(tier.id);
      // Only the chosen item. Writing `checked = false` over the siblings
      // fights Electron's own radio-group handling, and the symptom was the
      // menu showing the last tier whatever the user picked.
      if (item) item.checked = true;
    } catch {
      // Menu is mid-rebuild; the next build seeds checked from the store.
    }
  }

  function buildApplicationMenu() {
    appMenu = Menu.buildFromTemplate(buildMenuTemplate({
      isMac: IS_MAC,
      appName: app.name,
      openSettings: () => openSettingsPage(),
      openAbout: () => openSettingsPage("about"),
      // A relay Crew tab in front takes Reload, as its own window did,
      // instead of the dashboard reloading and closing every tab.
      reload: () => {
        const pane = shownRelayPane(BaseWindow.getFocusedWindow());
        if (pane) { pane.menuReload({ ignoreCache: false }); return; }
        const wc = focusedDashboardWebContents();
        if (wc) wc.reload();
      },
      forceReload: () => {
        const pane = shownRelayPane(BaseWindow.getFocusedWindow());
        if (pane) { pane.menuReload({ ignoreCache: true }); return; }
        const wc = focusedDashboardWebContents();
        if (wc) wc.reloadIgnoringCache();
      },
      toggleDevTools: () => {
        const wc = focusedDashboardWebContents();
        if (wc) wc.toggleDevTools();
      },
      zoomActualSize: zoomMenuItem((wc) => wc.setZoomFactor(1)),
      zoomIn: zoomMenuItem((wc) => {
        wc.setZoomFactor(stepZoomFactor(wc.getZoomFactor(), +1));
      }),
      zoomOut: zoomMenuItem((wc) => {
        wc.setZoomFactor(stepZoomFactor(wc.getZoomFactor(), -1));
      }),
      currentFontSize: getFontSize(),
      setFontSize: pickFontSize,
      alwaysOnTop: !!(store.get("windowState") || {}).alwaysOnTop,
      toggleAlwaysOnTop,
      toggleFocusMode: () => {
        const win = focusedDashboardWindow();
        const wc = win && win._mcView.webContents;
        if (wc && !wc.isDestroyed()) wc.send("focus-mode:toggle");
      },
      openNewSessionWindow: () => openNewSessionWindow(),
      openNewConnectionWindow: () => openNewConnectionWindow(),
      renameCurrentWindow: () => renameCurrentWindow(),
      promptRemoteHost: () => promptRemoteHost(),
      refreshToken: () => refreshToken(),
      openConfigFile: () => openPathHardened(shell, store.path),
    }));
    Menu.setApplicationMenu(appMenu);
    return appMenu;
  }

  // senderIsLocal is threaded down from the ipc-registrar boundary the same
  // way it reaches `executeMenu` — computed once via `assertLocalDashboard`
  // and cached per WebContents, then handed here. `serializeMenuItems`
  // marks LOCAL_ONLY leaves `enabled: false` for a remote sender so a
  // connection window paints a greyed row rather than an enabled one that
  // silently no-ops when clicked. Strict `=== true` matches the fail-closed
  // rule executeMenuItem uses.
  function menuItems(sender, id, senderIsLocal) {
    if (!(IS_WINDOWS || LINUX_FRAMELESS) || !WINDOWS_TITLEBAR_MENU_IDS.has(id)) return [];
    const menu = appMenu || Menu.getApplicationMenu();
    const item = menu && menu.getMenuItemById(id);
    const win = windowForWebContents(sender);
    if (!item || !item.submenu || !win || win.isDestroyed()) return [];
    return serializeMenuItems(item, senderIsLocal === true);
  }

  // Returns whether the click DISPATCHED. `app-menu:execute` answers the
  // renderer with it, and the renderer refetches its rows on a `false` — so a
  // bare `return` here (reporting `undefined` for a guard refusal) would
  // silently become "dispatched" at the strict check on the IPC boundary. Every
  // exit says so explicitly.
  function executeMenu(sender, id, index, senderIsLocal) {
    if (
      !(IS_WINDOWS || LINUX_FRAMELESS)
      || !WINDOWS_TITLEBAR_MENU_IDS.has(id)
      || !Number.isInteger(index)
    ) return false;
    const menu = appMenu || Menu.getApplicationMenu();
    const topLevelItem = menu && menu.getMenuItemById(id);
    const win = windowForWebContents(sender);
    if (!win || win.isDestroyed()) return false;
    // sender is the focused dashboard WebContents: titlebar menu interaction
    // itself gives it focus, which is what Electron role items expect.
    //
    // `senderIsLocal` is computed once at the IPC boundary in
    // ipc-registrar.js via `assertLocalDashboard` (origin + local-gateway +
    // primary-port-owner). Forwarded here with strict `=== true` so any
    // non-boolean (undefined from a caller that forgot the arg, a truthy
    // proxy, a stringy value) drops to the LOCAL_ONLY refusal branch.
    return executeMenuItem(topLevelItem, index, win, sender, senderIsLocal === true);
  }

  function setDevMode(enabled) {
    const menu = Menu.getApplicationMenu();
    const item = menu && menu.getMenuItemById("devtools-toggle");
    if (item) item.visible = !!enabled;
  }

  function handleWindowControl(sender, action, senderFrame) {
    const win = windowForWebContents(sender);
    if (!win) return;
    if (LINUX_FRAMELESS) {
      applyWindowControl(win, action);
      return;
    }
    // Off Linux the OS draws the captions, so this channel stays closed to the
    // dashboard. The one admission is `close` from the splash (loading.html):
    // it is painted into this window with no chrome of its own, and on macOS
    // the window may have no reachable close control at that moment -- native
    // fullscreen hides the traffic lights, and focus mode hides them in
    // windowed mode with nothing left to restore them once the dashboard
    // document is gone. `close` runs the window's own close handler, which
    // hides to tray and leaves fullscreen first, exactly like the native
    // button. Admission uses the immutable URL of the top-level frame that sent
    // the IPC; the WebContents current URL may change before this handler runs.
    // The page is named by exactly one literal: the splash is the only shell
    // page that carries a close control. The token prompt is a transient shell
    // page for history pruning (splash-history.js) but sends nothing on this
    // channel, so it gets no admission on it. fileShellPageBasename yields ""
    // for anything that is not a file: URL, so a dashboard route that merely
    // mentions loading.html never matches, and junk fails closed.
    if (
      action !== "close"
      || fileShellPageBasename(sendingMainFrameUrl(sender, senderFrame)) !== "loading.html"
    ) return;
    applyWindowControl(win, "close");
  }

  function sendingMainFrameUrl(sender, senderFrame) {
    try {
      if (!senderFrame || senderFrame !== sender?.mainFrame) return "";
      return typeof senderFrame.url === "string" ? senderFrame.url : "";
    } catch {
      return ""; // missing, malformed, or torn down: fail closed
    }
  }

  function panelForSender(sender, panelId, opts) {
    const owner = windowForWebContents(sender);
    if (!owner || !owner._mcBrowserPanel) return null;
    return owner._mcBrowserPanel(panelId, opts);
  }

  function browserOpen(sender, panelId, url) {
    const panel = panelForSender(sender, panelId);
    return panel ? panel.manager.open(url) : null;
  }

  function browserNavigate(sender, panelId, url) {
    const panel = panelForSender(sender, panelId);
    return panel ? panel.manager.navigate(url) : null;
  }

  function browserSetBounds(sender, panelId, rect, viewport) {
    // Layout reports must never create a native page by themselves.
    const panel = panelForSender(sender, panelId, { create: false });
    return panel ? panel.manager.setPanelBounds(rect, viewport) : null;
  }

  function browserSetOverlay(sender, panelId, active) {
    const panel = panelForSender(sender, panelId, { create: false });
    return panel ? panel.manager.setOverlayActive(active) : null;
  }

  function browserSetInactive(sender, panelId, value) {
    // Inactive hides without destroying; tab switches must preserve page state.
    const panel = panelForSender(sender, panelId, { create: false });
    return panel ? panel.manager.setInactive(value) : null;
  }

  function browserClose(sender, panelId) {
    const owner = windowForWebContents(sender);
    const panel = panelForSender(sender, panelId, { create: false });
    if (!panel) return null;
    const state = panel.manager.getState();
    if (owner && owner._mcDestroyBrowserPanel) {
      owner._mcDestroyBrowserPanel(panel.id);
    }
    return { ...state, open: false, visible: false };
  }

  function browserGetState(sender, panelId) {
    const panel = panelForSender(sender, panelId, { create: false });
    return panel ? panel.manager.getState() : null;
  }

  // Human-initiated element annotation on the page the user is looking at.
  // Served through executeJavaScript/capturePage; no debugger attachment.
  // Closed op set.
  // Native pointer input seen by the browser view, per WebContents. The
  // annotate focus hand-back keys off THIS (a signal the page cannot forge),
  // never off the page-controlled poll reply alone. WebContents 'input-event'
  // is a documented Electron event, present in the pinned v43 line, whose
  // InputEvent.type covers mouseDown/mouseUp:
  // https://www.electronjs.org/docs/latest/api/web-contents#event-input-event
  const annotateInputArmed = new WeakSet();
  const ANNOTATE_FOCUS_WINDOW_MS = 2000;
  function focusAnnotateSender(panel) {
    try {
      const s = panel.annotateSender;
      if (s && !s.isDestroyed()) s.focus();
    } catch {
      // Focus is a courtesy; the editor still works after a click.
    }
  }
  function armAnnotateInput(panel, wc) {
    if (!wc || annotateInputArmed.has(wc)) return;
    annotateInputArmed.add(wc);
    try {
      wc.on("input-event", (_e, input) => {
        if (!input || (input.type !== "mouseDown" && input.type !== "mouseUp")) return;
        panel.lastNativeInput = Date.now();
        // While picking, the mouse-up that completes a pick hands focus back
        // to the panel RIGHT HERE -- on the native input path, before the
        // ~150 ms poll that reports the pick -- so a note typed immediately
        // after the click lands in the panel's editor, never in the page.
        // Nothing the page can do triggers this: it is real input, and the
        // picking flag is written only from this process's own op results.
        if (input.type === "mouseUp" && panel.annotatePicking) focusAnnotateSender(panel);
      });
    } catch {
      // No native input feed: the hand-back simply never fires.
    }
  }
  async function browserAnnotate(sender, panelId, op, args) {
    const panel = panelForSender(sender, panelId, { create: false });
    if (!panel) return { ok: false, code: "no_view", error: "no native browser panel" };
    const wc = panel.manager.getWebContents();
    if (op === "start") { panel.annotateSender = sender; armAnnotateInput(panel, wc); }
    const res = await runAnnotateOp(wc, op, args);
    // Pick-mode flag for the native input path above -- from this process's
    // own view of the ops (start/stop/teardown) and the sanitized poll reply.
    if (res && res.ok) {
      if (op === "start") panel.annotatePicking = true;
      else if (op === "stop" || op === "teardown") panel.annotatePicking = false;
      else if (op === "poll" && typeof res.picking === "boolean") panel.annotatePicking = res.picking;
    } else if (res && !res.ok && (res.code === "no_overlay" || res.code === "no_view")) {
      panel.annotatePicking = false;
    }
    // The click that picked an element (or a marker) landed in the native
    // view, so keyboard focus is there. The note is typed in the PANEL -- hand
    // focus back to the dashboard renderer so its editor can take it without
    // a second click. Poll-only, one-shot (the flags are cleared on read).
    // The page owns the reply, so it is never enough on its own: the id must
    // name a pick the sanitizer kept AND a real mouse press must have reached
    // the view (Electron's input-event, which page script cannot synthesize)
    // within the last two seconds; that press is then consumed. A hostile
    // page re-reporting `picked` every poll moves focus zero times, while
    // EVERY real pick -- however quick the previous one -- gets focus back,
    // so the next keystrokes land in the panel's editor, never in the page.
    if (op === "poll" && res && res.ok && (res.picked !== undefined || res.edit !== undefined)) {
      const id = res.picked !== undefined ? res.picked : res.edit;
      const known = Array.isArray(res.items) && res.items.some((it) => it && it.id === id);
      const now = Date.now();
      const native = panel.lastNativeInput && now - panel.lastNativeInput <= ANNOTATE_FOCUS_WINDOW_MS;
      if (known && native) {
        panel.lastNativeInput = 0;
        focusAnnotateSender(panel);
      }
    }
    return res;
  }

  function recordMemorySample(sender, payload) {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    if (sender !== mainWindow.webContents) return;
    if (!memoryWatchLog.record(payload)) return;
    // The cheap always-on series arms the expensive authoritative trace only
    // when committed external memory grows enough to justify the cost.
    void cageTrace.considerArming(
      memoryWatchLog.oldestExternalKB(),
      memoryWatchLog.latestExternalKB(),
    );
    if (!profilingEnabled(env)) return;
    const line = memoryWatchLog.lastLine();
    if (line) glog(line);
  }

  function getSummonWindow() {
    return [
      BaseWindow.getFocusedWindow(),
      mainWindow,
      ...BaseWindow.getAllWindows(),
    ].find((win) => win && !win.isDestroyed() && win._mcView) || null;
  }

  return {
    createMainWindow: createWindow,
    createConnectionWindow,
    connectionWindows: {
      rememberOnQuit: relaunchWindows.rememberOnQuit,
      restore: restoreConnectionWindows,
    },
    openNewSessionWindow,
    openNewConnectionWindow,
    promptRemoteHost,
    refreshToken,
    renameCurrentWindow,
    setupWindowContents,
    getMainWindow: () => mainWindow,
    getTray: () => tray,
    closeAction: {
      get: () => getCloseAction(store),
      set: setCloseActionAndLog,
    },
    syncTray,
    refreshTrayMenu: closeHide.refreshTrayMenu, closeHideNavigation: closeHide.navigation,
    trayIcon: {
      get: () => getTrayIcon(store, { isMac: IS_MAC }),
      set: setTrayIconAndLog,
    },
    minimizeToTray: { get: minimizeToTray.get, set: minimizeToTray.set },
    getSummonWindow,
    focusedDashboardWindow,
    focusedDashboardWebContents,
    showMainWindow,
    activateMainWindow,
    windowForWebContents,
    positionTrafficLights,
    persistMainWindowState,
    platform: {
      isMac: IS_MAC,
      isWindows: IS_WINDOWS,
      isLinux: IS_LINUX,
      linuxFrameless: LINUX_FRAMELESS,
      linuxFrameDecision: LINUX_FRAME_DECISION,
    },
    menu: {
      buildApplicationMenu,
      items: menuItems,
      execute: executeMenu,
      setDevMode,
      openSettings: openSettingsPage,
      toggleAlwaysOnTop,
    },
    chrome: {
      setThemeAccent,
      focusMode: handleFocusMode,
      watchFocusCursor: handleWatchFocusCursor,
      windowControl: handleWindowControl,
      setThemeMode,
      setTitlebarMode,
      getZoom,
      setZoom,
      stepZoom,
    },
    browser: {
      open: browserOpen,
      navigate: browserNavigate,
      setBounds: browserSetBounds,
      setOverlay: browserSetOverlay,
      setInactive: browserSetInactive,
      close: browserClose,
      getState: browserGetState,
      annotate: browserAnnotate,
    },
    security: {
      configureSession: configureSessionSecurity,
      micDenied: handleMicDenied,
      isGatewayLocalForWindow,
    },
    diagnostics: {
      memorySample: recordMemorySample,
      stopForQuit: () => cageTrace.stopForQuit(),
    },
  };
}

module.exports = {
  BROWSER_PARTITION,
  HEADER_CSS_PX,
  WINDOWS_TITLEBAR_MENU_IDS,
  createWindowLifecycle,
  dashboardRequestHeaders,
};
