const { contextBridge, ipcRenderer, webUtils } = require("electron");

// Live `watchCursorAway` subscriptions in this renderer; see that method.
let cursorAwaySubscribers = 0;
// Whether this document has sent `navigate-ready`; see `onNavigate`.
let navigateReadySent = false;
// Set for a window whose gateway is not this machine's: the bridges whose
// channels `assertLocalDashboard` refuses are then withheld, not exposed.
// Asked of the shell on every load; only an explicit `false` exposes them.
const REMOTE_GATEWAY = ipcRenderer.sendSync("dashboard:is-remote-gateway") !== false;
// macOS Natural scrolling as main last reported it (scroll-touch.js): true,
// false, or null until it says. Cached here so the page can read it
// synchronously on the first wheel of a swipe.
let naturalScrolling = null;
ipcRenderer.on("scroll-direction", (_e, value) => {
  if (typeof value === "boolean") naturalScrolling = value;
});

contextBridge.exposeInMainWorld("kirocrew", {
  platform: process.platform,
  isElectron: true,
  // True when this window is a frameless Linux window (a runtime decision --
  // desktop environment + operator override -- made in main.js). The SPA
  // reserves header space for the injected caption controls only when this is
  // set. Asked of the window's own WebContents, not read from the renderer's
  // command line: a renderer process can serve this view without the view's
  // webPreferences.additionalArguments on it. Every window that loads this
  // preload answers the ask, since an unanswered sendSync blocks the renderer.
  linuxFrameless: ipcRenderer.sendSync("dashboard:linux-frameless") === true,
  // This shell serves the in-app application menu on a frameless Linux window:
  // `menuItems` and `executeMenu` in window-lifecycle.js answer for that
  // surface, not Windows alone. The SPA and the shell install separately, so an
  // older shell can serve a newer SPA; `linuxFrameless` cannot tell them apart,
  // because a frameless window is what that shell always was. Without this
  // flag the SPA would mount the trigger there and every popup would open
  // empty, the old guard returning [] with nothing on screen saying why. A
  // literal, not a runtime probe: the flag ships in the same bundle as the two
  // functions it promises, so an older shell omits it by not having this line.
  linuxAppMenu: true,
  // Absolute filesystem path for a File the OS handed the renderer (drag-drop,
  // file input). Browsers deliberately hide real paths, and Electron removed
  // File.path, so webUtils in the preload is the only remaining bridge. Returns
  // "" when no path can be resolved (synthetic File) so callers can treat any
  // falsy result as "no path available" and keep their browser fallback.
  getPathForFile: (file) => {
    try {
      return webUtils.getPathForFile(file) || "";
    } catch {
      return "";
    }
  },
  // Caption controls for the frameless Linux window. macOS keeps its traffic
  // lights and Windows its titleBarOverlay when frameless; Linux gets neither,
  // so main.js injects header buttons that round-trip through this channel.
  // The splash (loading.html) also sends `close` through it on every
  // platform, since it can be painted into a window whose native close
  // control is hidden. The action vocabulary and the per-platform admission
  // are validated in the main process (handleWindowControl /
  // applyWindowControl).
  windowControl: (action) => ipcRenderer.send("window-control", String(action || "")),
  // Announce a download the app is about to start, so the Electron shell's
  // will-download handler auto-saves ONLY downloads the app explicitly asked
  // for (the export path). Without a matching announcement a same-origin or
  // blob download gets the normal Save dialog instead of a silent save. The
  // main process keys the expectation by THIS frame's own origin; `filename`
  // is the leaf name the download will carry. No-op (absent) in a plain
  // browser, where downloadBlob falls back to the browser's own handling.
  expectDownload: (filename) => ipcRenderer.send("download:expect", String(filename || "")),
});

contextBridge.exposeInMainWorld("electronAPI", {
  // Evict the HTTP cache of one remote-crew pane origin (a loopback tunnel
  // port) before reloading it. Used when the pane's module graph reports a
  // load error: a hashed chunk the gateway once answered 404+immutable is
  // replayed from cache forever, and only eviction gets the pane past Loading.
  // Resolves to whether a purge ran; the caller reloads regardless.
  ...(REMOTE_GATEWAY ? {} : {
    clearPaneHttpCache: (origin) =>
      ipcRenderer.invoke("pane:clear-http-cache", String(origin || "")),
    // A remote-crew pane failed to load a document; `cb` gets its URL.
    onPaneLoadFailed: (cb) => {
      const handler = (_e, url) => { if (typeof url === "string") cb(url); };
      ipcRenderer.on("pane:load-failed", handler);
      return () => ipcRenderer.removeListener("pane:load-failed", handler);
    },
    // Memory and CPU of the remote Crews loaded in this window (Settings -> Remote Crew).
    remoteCrewUsage: (origins) =>
      ipcRenderer.invoke("remote-crew:usage", Array.isArray(origins) ? origins.map(String) : []),
  }),
  // Copy the image drawn at a main-frame point (CSS pixels) to the OS clipboard.
  copyImageAt: (x, y) => ipcRenderer.invoke("image:copy-at", Number(x), Number(y)),
  onStatus: (cb) => {
    const handler = (_e, msg) => cb(msg);
    ipcRenderer.on("status", handler);
    return () => ipcRenderer.removeListener("status", handler);
  },
  // The gateway is up and the dashboard is about to load: loading.html fades.
  onBootReady: (cb) => {
    const handler = () => cb();
    ipcRenderer.on("boot-ready", handler);
    return () => ipcRenderer.removeListener("boot-ready", handler);
  },
  // The page has drawn its sessions: the splash above it can go (early-page.js).
  pageDrawn: () => ipcRenderer.send("page-drawn"),
  // Persist the user's resolved theme accent (a hex string) so the next launch's
  // boot splash (loading.html) can paint in the user's chosen colour. Read back
  // by main.js and injected as a query param — see showLoadingThenConnect.
  setThemeAccent: (hex) => ipcRenderer.send("theme-accent-changed", String(hex || "")),
  // Hand over the active theme pack's splash art ({ type, bytes }), or null
  // when it ships none, for the next boot splash (see theme-splash.js).
  setThemeSplash: (image) => ipcRenderer.send("theme-splash-changed", image || null),
  // Report the user's dark/light mode PREFERENCE ("system" | "dark" | "light")
  // so main.js can set `nativeTheme.themeSource` to match. Must be the
  // preference, not the resolved mode: pinning themeSource to dark/light also
  // pins `prefers-color-scheme`, which is what Auto resolves through. Scheduled
  // has no themeSource, so it sends the resolved mode (themes.md, *Mode preference*).
  setThemeMode: (pref) => ipcRenderer.send("theme-mode-changed", String(pref || "")),
  // Report the RESOLVED dark/light mode ("dark" | "light") so main.js can sync
  // the Windows titleBarOverlay colors. Separate from setThemeMode because that
  // carries the preference (system/dark/light) while this carries the outcome.
  setTitleBarOverlayTheme: (mode) => ipcRenderer.send("titlebar-overlay-theme", String(mode || "")),
  // Focus mode: report whether the dashboard header is on screen so the native
  // macOS traffic lights can follow it. They are AppKit views painted at a window
  // coordinate, so the renderer cannot hide or move them itself — with the header
  // collapsed they would sit over the reclaimed content.
  setFocusModeChrome: (visible) => ipcRenderer.send("focus-mode-chrome", !!visible),
  // Focus mode: how far the cursor has travelled OUTSIDE this window, reduced to
  // the single transition the reveal overlays care about. Call it once the
  // pointer has left the window with an overlay open; the callback fires exactly
  // once, with `true` when the cursor is far enough away that the overlay should
  // be dismissed and `false` when it came back inside instead. Returns an
  // unsubscribe that also disarms the main-process poll, so nothing polls while
  // no overlay is waiting on an answer.
  //
  // This cannot be done in the page: the renderer gets no mouse events past a
  // window edge, which is why the reveal's own dismissal has to round-trip
  // through the main process at all. A plain browser has no bridge here.
  //
  // The main process keeps ONE watch per window, but several callers in this
  // renderer can be waiting at once (the top bar, the rail, a pane relayed
  // through this frame). So subscriptions are counted here: every subscribe
  // (re-)arms the watch, and only the last unsubscribe disarms it -- one caller
  // letting go must not cancel the answer another is still waiting for.
  watchCursorAway: (cb) => {
    const handler = (_e, away) => cb(!!away);
    ipcRenderer.on("focus-mode:cursor-away", handler);
    cursorAwaySubscribers += 1;
    ipcRenderer.send("focus-mode-watch-cursor", true);
    let live = true;
    return () => {
      if (!live) return;
      live = false;
      ipcRenderer.removeListener("focus-mode:cursor-away", handler);
      cursorAwaySubscribers -= 1;
      if (cursorAwaySubscribers === 0) ipcRenderer.send("focus-mode-watch-cursor", false);
    };
  },
  // Renderer signals main process to show/hide the DevTools menu item.
  setDevMode: (enabled) => ipcRenderer.send("dev-mode-changed", !!enabled),
  // Windows custom titlebar: menu surfaces render in the dashboard so hover
  // can switch between them; command execution stays in the main process.
  getAppMenuItems: (id) => ipcRenderer.invoke("app-menu:items", id),
  // Answers whether the click DISPATCHED. `invoke`, not `send`, because the
  // renderer acts on a refusal: a row can be painted enabled and still be
  // refused by the per-action gate, and the refusal is the only moment the
  // renderer can learn its rows are stale. It refetches on `false`, which
  // greys the gated rows and renders the footer naming the reason.
  executeAppMenuItem: (id, index) => ipcRenderer.invoke("app-menu:execute", id, index),
  // App-menu navigation: main.js sends an in-app path ("/settings",
  // "/settings/about") when the user picks Settings…/About from the
  // native application menu; the SPA routes to it (see App.tsx).
  onNavigate: (cb) => {
    const handler = (_e, path) => cb(path);
    ipcRenderer.on("navigate", handler);
    // Tell the main process this document now has a `navigate` listener, so a
    // kirocrew:// link it is holding goes to a listener instead of to nobody.
    // Once per document: the SPA re-subscribes whenever its router callbacks
    // change identity, and only the first subscription is news.
    if (!navigateReadySent) {
      navigateReadySent = true;
      ipcRenderer.send("navigate-ready");
    }
    return () => ipcRenderer.removeListener("navigate", handler);
  },
  // View > Toggle Focus Mode: main.js asks the dashboard to flip focus mode,
  // whose own toggle is hidden while it is on.
  onToggleFocusMode: (cb) => {
    const handler = () => cb();
    ipcRenderer.on("focus-mode:toggle", handler);
    return () => ipcRenderer.removeListener("focus-mode:toggle", handler);
  },
  // The OS refused to open a link (external-scheme.js, openExternalSafely).
  // Only an http(s) address or an editor link reaches the page.
  onExternalOpenFailed: (cb) => {
    const handler = (_e, url) => {
      if (typeof url === "string" && /^(?:https?|vscode|vscode-insiders|kiro):\/\//i.test(url)) cb(url);
    };
    ipcRenderer.on("external-open-failed", handler);
    return () => ipcRenderer.removeListener("external-open-failed", handler);
  },
  // The OS session locked (macOS and Windows; see session-lock.js). The page
  // stops a dictation that is still recording.
  onSessionLocked: (cb) => {
    const handler = () => cb();
    ipcRenderer.on("os-session-locked", handler);
    return () => ipcRenderer.removeListener("os-session-locked", handler);
  },
  // A macOS swipe main.js relays as one route-history step: -1 Back, 1 Forward
  // (see swipe-history.js). The SPA takes it through its guarded history step.
  onHistoryStep: (cb) => {
    const handler = (_e, delta) => cb(delta);
    ipcRenderer.on("history:step", handler);
    return () => ipcRenderer.removeListener("history:step", handler);
  },
  // The trackpad's real finger-down ("begin") and finger-up ("end"), which
  // main.js reads off Chromium's gesture-scroll events (see scroll-touch.js).
  // macOS only; the page's swipe reader uses it to release a drag on the real
  // lift-off. Anything but the two words is dropped here.
  onScrollTouch: (cb) => {
    const handler = (_e, phase) => {
      if (phase === "begin" || phase === "end") cb(phase);
    };
    ipcRenderer.on("scroll-touch", handler);
    return () => ipcRenderer.removeListener("scroll-touch", handler);
  },
  // macOS Natural scrolling: true on, false off, null not known yet. A wheel's
  // deltaX flips sign with it, so the swipe reader needs it to follow the
  // fingers (see scroll-touch.js).
  getNaturalScrolling: () => naturalScrolling,
  // Second argument: whether the macOS menu bar can slide over the window.
  // Only an explicit `menuBarOverlap: false` from main turns it off, so a
  // missing or malformed payload keeps the renderer's menu-bar band.
  // Third argument: true only when a page's video raised this fullscreen.
  onFullScreenChanged: (callback) => {
    const handler = (_event, isFullScreen, info) =>
      callback(
        !!isFullScreen,
        !(info && info.menuBarOverlap === false),
        !!(info && info.pageRaised === true),
      );
    ipcRenderer.on("fullscreen-changed", handler);
    return () => ipcRenderer.removeListener("fullscreen-changed", handler);
  },
  // Dock/taskbar badge (RFC notification bus Phase 4): the renderer pushes
  // its unread (critical+default) count; main.js applies app.setBadgeCount.
  // No-op on platforms without badge support (Windows) -- Electron handles it.
  setBadgeCount: (count) => ipcRenderer.send("badge:set", count),
  // Mic-denial recovery. The renderer only ever sees getUserMedia's
  // NotAllowedError — it cannot tell "the OS refused" from "Electron refused",
  // and it cannot open System Settings itself. So when a mic capture is denied
  // it pings the main process, which checks the real OS status and shows the
  // Privacy-pane dialog only if macOS is actually the one saying no. Without
  // this the toast is a dead end: macOS never re-prompts after a denial.
  reportMicDenied: () => ipcRenderer.send("mic:denied"),
  // Renderer memory trajectory (see src/lib/memoryWatch.ts). Fields are coerced
  // here because preload is the trust boundary: the main process writes them into
  // a log line, so a renderer bug must not be able to put an object or an
  // unbounded string there. Fire-and-forget — the renderer never waits on a
  // diagnostic.
  //
  // A null metric is forwarded as null, NOT as 0 or -1. "this channel does not
  // exist in this realm" and "this channel read zero" lead to opposite
  // conclusions, and the instrument this replaces collapsed a genuine 0 into a
  // sentinel with `Number(x) || -1`.
  reportMemorySample: (s) =>
    ipcRenderer.send("memory-sample", {
      realm: String((s && s.realm) || "?").slice(0, 60),
      usedHeapKB: Number.isFinite(s && s.usedHeapKB) ? s.usedHeapKB : null,
      limitHeapKB: Number.isFinite(s && s.limitHeapKB) ? s.limitHeapKB : null,
      externalKB: Number.isFinite(s && s.externalKB) ? s.externalKB : null,
    }),
  // The object-heap half of the external-memory subtraction. The main world has
  // no `process` under contextIsolation, but the preload shares the renderer's
  // v8::Isolate, so `usedHeapSize` here describes the same heap that
  // `performance.memory` reports in the page — which is what makes
  // `usedJSHeapSize - usedHeapSize` a valid read of V8 external memory rather
  // than a comparison of two different heaps. Returns null when Electron does not
  // expose the API, so the caller reports the channel as unavailable instead of
  // inventing a figure.
  heapStatisticsKB: () => {
    try {
      if (typeof process.getHeapStatistics !== "function") return null;
      const stats = process.getHeapStatistics();
      const used = stats && stats.usedHeapSize;
      return { usedHeapKB: Number.isFinite(used) ? used : null };
    } catch {
      return null;
    }
  },
  // The system-wide summon hotkey as ACTUALLY bound by main.js (registration
  // can degrade to the default or to nothing when a key is taken), so the
  // shortcuts UI advertises what really works. Resolves
  // { accelerator, default } — accelerator is "" when nothing is bound.
  getGlobalHotkey: () => ipcRenderer.invoke("global-hotkey:get"),
  // Store and bind a summon hotkey recorded in Settings ("" turns it off);
  // resolves the same shape as getGlobalHotkey, read after the bind. Withheld
  // from a window on a remote gateway, where the config file is the way to
  // change it: the hotkey is grabbed on this machine, not on that host.
  ...(REMOTE_GATEWAY ? {} : {
    setGlobalHotkey: (accelerator) =>
      ipcRenderer.invoke("global-hotkey:set", String(accelerator)),
  }),
});

// Local-gateway switch for the Settings > Developer toggle. The choice lives in
// the app's own config, which page JS cannot read or write, so the renderer
// round-trips through main.js. Both calls resolve with the stored value.
// Absent in plain browsers and in the PWA — the renderer hides the toggle when
// the bridge is missing, since a browser tab has no local gateway to manage.
contextBridge.exposeInMainWorld("localGatewayAPI", {
  get: () => ipcRenderer.invoke("local-gateway:get"),
  set: (enabled) => ipcRenderer.invoke("local-gateway:set", !!enabled),
});

// First-run setup's "connect to a crew on another machine" exit. `available`
// resolves true only where `start` can work; `start` opens the remote-crew form
// and resolves "switching", "cancelled" or "unavailable". Neither takes an
// argument: the main process decides everything from the sender. Absent in
// plain browsers, where setup has no local gateway to replace.
if (!REMOTE_GATEWAY) contextBridge.exposeInMainWorld("remoteCrewSetupAPI", {
  available: () => ipcRenderer.invoke("first-run:can-use-remote-crew"),
  start: () => ipcRenderer.invoke("first-run:use-remote-crew"),
});

// Settings → About's Restart gateway, for the gateway this app runs.
// `available` resolves true only where `restart` can work; `restart` resolves
// "restarting" (the app then replaces this page with its splash and reconnects)
// or "unavailable". Neither takes an argument: the main process decides from
// the sender. Absent in plain browsers and in windows on another machine's
// gateway, which this app does not run.
if (!REMOTE_GATEWAY) contextBridge.exposeInMainWorld("gatewayRestartAPI", {
  available: () => ipcRenderer.invoke("gateway:can-restart"),
  restart: () => ipcRenderer.invoke("gateway:restart"),
});

// Signs the dashboard back in before the session banner shows, for the gateway
// this app runs. One call, no argument: the main process mints a token and
// exchanges it in this window's own session (sign-in-again.js), and resolves
// only { tokenAccepted, ownerOk }. The token never reaches the page. Absent in
// plain browsers and in windows on another machine's gateway.
if (!REMOTE_GATEWAY) contextBridge.exposeInMainWorld("desktopSignInAPI", {
  signInAgain: () => ipcRenderer.invoke("dashboard:sign-in-again"),
});

// Asks macOS for one of Computer Use's two grants, from a setup click, for
// the gateway this app runs. One word in, one word back from a closed set: the
// main process decides from the sender, the window's last real input and who
// started the gateway (computer-use-grant.js). `state` reads this app's own
// readings of both grants and takes no argument. `onChanged` hears that those
// readings changed while a permission guide this document's Allow showed is
// open, with no payload, and returns its unsubscribe. macOS only; absent in
// plain browsers and in windows on another machine's gateway.
if (!REMOTE_GATEWAY && process.platform === "darwin") contextBridge.exposeInMainWorld("computerUseGrantAPI", {
  ask: (grant) => ipcRenderer.invoke("computer-use:ask-grant", grant),
  state: () => ipcRenderer.invoke("computer-use:grant-state"),
  onChanged: (cb) => {
    const handler = () => cb();
    ipcRenderer.on("computer-use:grant-changed", handler);
    return () => ipcRenderer.removeListener("computer-use:grant-changed", handler);
  },
});

// The permission guide's page under System Settings (runtime/permission-guide/):
// the tile's name and icon, the tile's drag and the close button, which take no
// argument, and `handoff`, which takes the prompts the guide's "Ask the agent"
// staged and resolves whether the main window staged them. Main answers only
// the guide's own window. `onHandoff` is the main window's side: it hears those
// prompts, which main sends only to the main window while it shows the
// dashboard, answers (or resolves) true once it staged them, and returns its
// unsubscribe. This document takes each request up with main first, and calls
// its listeners only once main granted it, so main checks the request's time
// and any newer hand-off there, once, before the page is asked to be left. It
// answers main once its listener answered, and false with no listener, so main
// closes the guide only on a yes; a request main did not grant gets no answer,
// since main no longer waits on it. macOS only; absent in plain browsers and in
// windows on another machine's gateway.
if (!REMOTE_GATEWAY && process.platform === "darwin") {
  const handoffListeners = new Set();
  const stageHandoff = async (prompts) => {
    for (const cb of [...handoffListeners]) {
      try {
        if ((await cb(prompts)) === true) return true;
      } catch {
        /* a listener that threw staged nothing */
      }
    }
    return false;
  };
  const answerHandoff = (id, staged) => ipcRenderer.send("permission-guide:handoff-answer", id, staged);
  ipcRenderer.on("permission-guide:stage-handoff", (_event, request) => {
    const asked = request !== null && typeof request === "object" ? request : {};
    if (!handoffListeners.size) return answerHandoff(asked.id, false);
    void ipcRenderer.invoke("permission-guide:handoff-take", asked.id).then(
      (taken) => (taken === true ? stageHandoff(asked.prompts).then((staged) => answerHandoff(asked.id, staged)) : undefined),
      () => {
        /* not taken up: main no longer waits on it */
      },
    );
  });
  contextBridge.exposeInMainWorld("permissionGuideAPI", {
    tile: () => ipcRenderer.invoke("permission-guide:tile"),
    drag: () => ipcRenderer.send("permission-guide:drag"),
    close: () => ipcRenderer.send("permission-guide:close"),
    handoff: (prompts) => ipcRenderer.invoke("permission-guide:handoff", prompts),
    onHandoff: (cb) => {
      handoffListeners.add(cb);
      return () => {
        handoffListeners.delete(cb);
      };
    },
  });
}

// The desktop agent (runtime/desktop-agent/): its settings, opening the Ask
// app, the panel's shortcut, Ask app summon, tray Stop and hidden window, the
// panel's state, mic claim and size, and the stop every other dashboard
// document hears when the panel starts listening. The main process decides
// from the sender and the gateway's owner; `offered` in `getConfig()` is false
// where it cannot work. A shortcut press or summon that lands before the page
// subscribes is kept, once, for its first subscriber; a kept press is dropped
// when the panel's window hides or the screen locks first. macOS only; absent
// in plain browsers and in windows on another machine's gateway.
if (!REMOTE_GATEWAY && process.platform === "darwin") {
  const subscribe = (channel, cb) => {
    const handler = () => cb();
    ipcRenderer.on(channel, handler);
    return () => ipcRenderer.removeListener(channel, handler);
  };
  /** A subscribe for *channel* that keeps one arrival with no subscriber for
   *  the first one, until *dropOn* arrives. */
  const keptForFirstSubscriber = (channel, dropOn) => {
    const listeners = new Set();
    let pending = false;
    ipcRenderer.on(channel, () => {
      if (listeners.size === 0) {
        pending = true;
        return;
      }
      for (const cb of [...listeners]) cb();
    });
    if (dropOn) {
      ipcRenderer.on(dropOn, () => {
        pending = false;
      });
    }
    return (cb) => {
      const listener = () => cb();
      listeners.add(listener);
      if (pending) {
        pending = false;
        queueMicrotask(listener);
      }
      return () => listeners.delete(listener);
    };
  };
  const onShortcut = keptForFirstSubscriber("desktop-agent:shortcut", "desktop-agent:panel-hidden");
  const onSummon = keptForFirstSubscriber("desktop-agent:summon");
  contextBridge.exposeInMainWorld("desktopAgentAPI", {
    // This shell keeps the panel window's top-left corner when the page asks
    // for a new size (panel-window.js `panelBounds`), so the page pins its
    // orb there and grows right and down. An older shell keeps the window's
    // top edge and center instead, and the page there grows from the center
    // as it did. A literal, not a runtime probe: the flag ships in the same
    // bundle as the placement it promises, so an older shell omits it by not
    // having this line.
    pinsPanelOrigin: true,
    // A run nobody at the panel started: this shell shows a hidden panel with the report of it
    // (`show`) and says whether it is there. An older one would drop `show` and still answer yes.
    bringsUpRuns: true,
    // The size the person gave the panel's icon, and the ones they can choose between: at
    // once, since the page asks before it draws. Null where this is not the panel.
    iconSize: () => ipcRenderer.sendSync("desktop-agent:icon-size"),
    keepIconSize: (size) => ipcRenderer.send("desktop-agent:keep-icon-size", size),
    getConfig: () => ipcRenderer.invoke("desktop-agent:get-config"),
    setConfig: (cfg) => {
      const request = {};
      if (cfg && typeof cfg === "object") {
        if ("enabled" in cfg) request.enabled = cfg.enabled;
        if ("hotkey" in cfg) request.hotkey = cfg.hotkey;
      }
      return ipcRenderer.invoke("desktop-agent:set-config", cfg && typeof cfg === "object" ? request : null);
    },
    // Starts the Ask app nested in this app; answers whether it opened.
    openAskApp: () => ipcRenderer.invoke("desktop-agent:open-ask-app"),
    onShortcut: (cb) => onShortcut(cb),
    onSummon: (cb) => onSummon(cb),
    // The shortcut was pressed while the panel's report said `askFirst`.
    onOpenField: (cb) => subscribe("desktop-agent:open-field", cb),
    // What the panel is doing and the menu bar item's face when it names one;
    // the main process answers true once it has applied it. The panel asks
    // for a run only after that answer.
    reportState: (s) => {
      const state = { live: s?.live === true, listening: s?.listening === true };
      if (typeof s?.tray === "string") state.tray = s.tray;
      if (s?.askFirst === true) state.askFirst = true;
      if (s?.show === true) state.show = true;
      return ipcRenderer.invoke("desktop-agent:state", state);
    },
    hidePanel: (toDashboard) => ipcRenderer.send("desktop-agent:hide", toDashboard === true),
    // Nothing in the panel is to be typed in: the keys go back to where the person was.
    giveKeys: () => ipcRenderer.send("desktop-agent:give-keys"),
    // The click that activated the panel (`onFirstClick`) is to do what any click does.
    // Resolves whether it does.
    pressAgain: () => ipcRenderer.invoke("desktop-agent:press-again"),
    // Where the pointer is, in CSS pixels from the page's corner, also outside the window; or null.
    pointerAt: () => ipcRenderer.invoke("desktop-agent:pointer-at"),
    // The pointer is over a clear corner of the panel's window (true), or not.
    passClicks: (on) => ipcRenderer.send("desktop-agent:pass-clicks", on === true),
    getMicStatus: () => ipcRenderer.invoke("desktop-agent:mic-status"),
    askMic: () => ipcRenderer.invoke("desktop-agent:ask-mic"),
    onShellStop: (cb) => subscribe("desktop-agent:shell-stop", cb),
    // The panel's window hid, whatever hid it: the panel ends its listening.
    onPanelHidden: (cb) => subscribe("desktop-agent:panel-hidden", cb),
    // The panel is in view again: its window shows, and no lock covers it.
    onPanelShown: (cb) => subscribe("desktop-agent:panel-shown", cb),
    // Whether it is in view now, for a page that comes: this app also loads it hidden.
    isPanelShown: () => ipcRenderer.invoke("desktop-agent:is-panel-shown"),
    // Where the click that activated the panel's window went down (`down`) and
    // came up, in CSS pixels, and when. The page got no event of the press.
    onFirstClick: (cb) => {
      const heard = (_event, at) => cb({ down: at?.down === true, x: Number(at?.x), y: Number(at?.y), when: Number(at?.when) });
      ipcRenderer.on("desktop-agent:first-click", heard);
      return () => ipcRenderer.removeListener("desktop-agent:first-click", heard);
    },
    onStopOtherVoice: (cb) => subscribe("desktop-agent:stop-other-voice", cb),
    claimMic: () => ipcRenderer.send("desktop-agent:claim-mic"),
    // The panel page's measured size, and how large it draws the icon in it; the main
    // process clamps them and answers once the window has taken the size.
    setPanelSize: (size) => {
      if (!size || typeof size !== "object") return Promise.resolve(false);
      const { width, height, icon } = size;
      if (!Number.isFinite(width) || !Number.isFinite(height)) return Promise.resolve(false);
      return ipcRenderer.invoke("desktop-agent:panel-size", Number.isFinite(icon) ? { width, height, icon } : { width, height });
    },
    // The agent's open_in_app: the main window comes up on a session or a
    // dashboard page. Answers whether it showed it, null where this is not the panel.
    openInApp: (request) => {
      const { id, route, expiresAt } = request && typeof request === "object" ? request : {};
      if (typeof id !== "string" || typeof route !== "string" || !Number.isFinite(expiresAt)) return Promise.resolve(false);
      return ipcRenderer.invoke("desktop-agent:open-in-app", { id, route, expiresAt });
    },
  });
}

// Remote Crew panes reached through the app's managed SSH forward. Each pane
// loads a port the crew's gateway opened on its own machine, so in client-only
// mode the app's keeper must carry that port too. `forwardPorts` names the
// pane ports this window shows and resolves {port: "up" | "down"} once each
// has been tried, or null where the app keeps no forward. Exposed to a remote
// gateway's window too, which is the one that needs it; the main process
// admits only the launch port's dashboard. Absent in plain browsers.
contextBridge.exposeInMainWorld("remoteCrewPaneAPI", {
  forwardPorts: (ports) => ipcRenderer.invoke(
    "remote-crew:forward-pane-ports",
    Array.isArray(ports) ? ports.slice(0, 64).map(Number) : [],
  ),
});

// Crash-artifact notice for the dashboard banner (CrashReportNotice).
//
// The app already captures a minidump and, on macOS, the OS writes an .ips
// report — and until now nothing ever mentioned that either exists, which is how
// a main-process crash reaches us as "it closed by itself" with the evidence
// still unread on the reporter's disk. This bridge is what closes that loop.
//
// `get` resolves the count of new crashes and the newest one's time
// ({ newCount, lastCrashAt }); no path, file name, module name, exception code
// or logs directory crosses. `reveal` takes no argument — main.js knows
// where the log is from the scan it performed, so this cannot be turned into a
// request to open an arbitrary file. Absent in plain browsers and in the PWA,
// where there is no local disk to reveal; the banner hides itself.
if (!REMOTE_GATEWAY) contextBridge.exposeInMainWorld("crashReportsAPI", {
  get: () => ipcRenderer.invoke("crash-reports:get"),
  reveal: () => ipcRenderer.invoke("crash-reports:reveal"),
});

// Read-only WSL2 host-runtime readout for the Host runtime card on System >
// Services (HostRuntimeCard). Detection only — no config writes, no
// persistence. The main-process handler rejects every sender whose gateway is
// not genuinely local, so a connection window pointed at a remote gateway
// gets a rejection here rather than the host's distro inventory. Absent in
// plain browsers — the card treats a missing bridge as "not an Electron
// shell" and renders nothing.
if (!REMOTE_GATEWAY) contextBridge.exposeInMainWorld("wslAPI", {
  detect: () => ipcRenderer.invoke("wsl:detect"),
});

// Whether this window holds an unsaved edit, so a Quit asks first (#59548,
// unsaved-edits.js). One setter, a boolean in, nothing out; the same and only
// name a pop-out's preload exposes (popout-preload.js). Absent in plain browsers.
contextBridge.exposeInMainWorld("unsavedEditAPI", {
  set: (unsaved) => {
    if (typeof unsaved === "boolean") ipcRenderer.send("unsaved-edit:set", unsaved);
  },
});

// What the main window's close button does: "background" or "quit". The main
// process returns the stored value only to the main window's own dashboard.
// Absent in plain browsers and in the PWA.
contextBridge.exposeInMainWorld("closeActionAPI", {
  get: () => ipcRenderer.invoke("close-action:get"),
  set: (action) => ipcRenderer.invoke("close-action:set", String(action || "")),
});

// Whether the app shows its tray icon, as {show, canHide}. Answered only to the
// main window's own dashboard, like closeActionAPI.
contextBridge.exposeInMainWorld("trayIconAPI", {
  get: () => ipcRenderer.invoke("tray-icon:get"),
  set: (show) => ipcRenderer.invoke("tray-icon:set", !!show),
});

// Whether minimizing the main window hides it to the tray, as
// {on, offered, canEnable}. Answered only to the main window's own dashboard,
// like closeActionAPI.
contextBridge.exposeInMainWorld("minimizeToTrayAPI", {
  get: () => ipcRenderer.invoke("minimize-to-tray:get"),
  set: (on) => ipcRenderer.invoke("minimize-to-tray:set", on === true),
});

// Whether the desktop pets are hidden from screen capture, as a boolean.
// Answered only to the main window's own dashboard, like closeActionAPI.
contextBridge.exposeInMainWorld("petContentProtectionAPI", {
  get: () => ipcRenderer.invoke("pet-content-protection:get"),
  set: (on) => ipcRenderer.invoke("pet-content-protection:set", on !== false),
});

// File-open bridge for the chat path chip's "Open in editor" affordance. Hands
// a filesystem PATH — never a URL scheme — to the main process, which validates
// it and calls shell.openPath so the file opens in the OS default handler on the
// user's own machine. Resolves { ok, error? }. Absent in a plain browser and in
// the PWA — the renderer treats a missing bridge as "cannot open externally" and
// hides the control, keeping the built-in viewer as the only path there.
if (!REMOTE_GATEWAY) contextBridge.exposeInMainWorld("fileOpenAPI", {
  open: (filePath) => ipcRenderer.invoke("dashboard:open-file", String(filePath || "")),
});

// Relay viewer: open one remote Crew reached through the Kiro relay, in its own
// window. Takes the endpoint ID ONLY. Main asks the local gateway for the
// access token and the Crew URL, so neither crosses this bridge, and no token
// is ever returned. Resolves { ok: true } or { ok: false, error: "<code>" }.
// Absent in plain browsers and in the PWA; the dashboard hides the relay list
// when the bridge is missing. `closeAll()` takes nothing and can only close
// every relay Crew window, after this dashboard's Sign out or Switch account.
// The pane calls show a Crew in this window instead, below the local top bar:
// they carry the endpoint ID, the pane's rect with this page's viewport size,
// or whether a local overlay covers the pane or another tab is in front of it.
// `openPane` and `prewarmPane` also carry `ownHeader`, true only from a
// dashboard that keeps to its tab strip above a pane whose page drew its own
// header: the Crew's page is asked to draw one for such a dashboard alone.
// `onPaneEvent(cb)` hears a pane's switch chord, whether its theme is dark,
// whether its page drew its own header, or its close, as
// `{ type, endpointId, index, dark, header }` and nothing more, and returns its
// unsubscribe. `header` is true only for a `header` event that said so.
// `inbox` reads and answers what waits on the person on an open pane's Crew, and
// `setPaneDnd` tells its page this dashboard's Do Not Disturb. An
// `openPane` from another dashboard window is handed to the main window's
// dashboard, which hears it through `onOpenRequest(cb)` (the endpoint ID only)
// while it is subscribed; one subscriber at a time, the newest.
let openRequestHandler = null;
let openRequestSeq = 0;
if (!REMOTE_GATEWAY) contextBridge.exposeInMainWorld("relayCrewAPI", {
  open: (endpointId) => ipcRenderer.invoke("relay-crew:open", String(endpointId || "")),
  closeAll: () => ipcRenderer.invoke("relay-crew:close-all"),
  openPane: (endpointId, rect, viewport, ownHeader) => ipcRenderer.invoke("relay-crew:open-pane", String(endpointId || ""), rect, viewport, ownHeader === true),
  prewarmPane: (endpointId, rect, viewport, ownHeader) => ipcRenderer.invoke("relay-crew:prewarm-pane", String(endpointId || ""), rect, viewport, ownHeader === true),
  setPaneBounds: (endpointId, rect, viewport) => ipcRenderer.invoke("relay-crew:pane-bounds", String(endpointId || ""), rect, viewport),
  setPaneOverlay: (endpointId, active) => ipcRenderer.invoke("relay-crew:pane-overlay", String(endpointId || ""), !!active),
  setPaneInactive: (endpointId, inactive) => ipcRenderer.invoke("relay-crew:pane-inactive", String(endpointId || ""), !!inactive),
  closePane: (endpointId) => ipcRenderer.invoke("relay-crew:pane-close", String(endpointId || "")),
  // What waits on the person on an open pane's Crew, for the bell: one request from a
  // closed list main checks. Resolves { status, body }, never a token or an address.
  inbox: (endpointId, method, path, body) => ipcRenderer.invoke("relay-crew:inbox", String(endpointId || ""), String(method || ""), String(path || ""), body),
  setPaneDnd: (endpointId, until, manual) => ipcRenderer.invoke("relay-crew:pane-dnd", String(endpointId || ""), until, manual === true),
  // This shell sends a pane's `loaded` event, so the dashboard may wait for it.
  paneLoadEvents: true,
  onPaneEvent: (cb) => {
    const handler = (_e, m) => cb({
      type: String(m?.type || ""),
      endpointId: String(m?.endpointId || ""),
      index: Number.isInteger(m?.index) ? m.index : -1,
      dark: typeof m?.dark === "boolean" ? m.dark : null,
      header: m?.type === "header" && m?.header === true,
    });
    ipcRenderer.on("relay-crew:pane-event", handler);
    return () => ipcRenderer.removeListener("relay-crew:pane-event", handler);
  },
  onOpenRequest: (cb) => {
    const handler = (_e, endpointId) => { if (typeof endpointId === "string") cb(endpointId); };
    if (openRequestHandler) ipcRenderer.removeListener("relay-crew:open-request", openRequestHandler);
    openRequestHandler = handler;
    ipcRenderer.on("relay-crew:open-request", handler);
    void ipcRenderer.invoke("relay-crew:open-requests", true, ++openRequestSeq).catch(() => {});
    return () => {
      if (openRequestHandler !== handler) return;
      openRequestHandler = null;
      ipcRenderer.removeListener("relay-crew:open-request", handler);
      void ipcRenderer.invoke("relay-crew:open-requests", false, ++openRequestSeq).catch(() => {});
    };
  },
});

// Native folder chooser for the project picker's "Open system folder picker"
// button. The dialog's options are fixed in the main process. `available()`
// passes nothing and resolves whether this window's gateway runs on this
// machine (the main process answers false for a connection window pointed at a
// remote gateway).
// `pick(startFolder)` invokes `dashboard:pick-folder` with one string at most:
// the folder the dialog should start in, which the main process checks and
// replaces with the home folder unless it is an existing local directory. It
// runs the same checks as `available()` and opens the dialog; it resolves the
// chosen absolute folder, or null when the user cancels, and rejects when the
// shell refuses or no dialog could be shown.
// Absent in a plain browser and in the PWA -- the picker hides the button there
// and keeps its in-app browser as the only path.
if (!REMOTE_GATEWAY) contextBridge.exposeInMainWorld("folderPickAPI", {
  available: () => ipcRenderer.invoke("dashboard:can-pick-folder"),
  pick: (startFolder) => ipcRenderer.invoke(
    "dashboard:pick-folder",
    typeof startFolder === "string" ? startFolder : undefined,
  ),
});

// Connect with WakaTime from the desktop: `openInBrowser()` asks the main
// process to open this dashboard's WakaTime panel in the system browser, where
// the sign-in can finish. It passes nothing; resolves true when the OS took the
// hand-off, false when it failed, and rejects when the shell refuses the window.
if (!REMOTE_GATEWAY) contextBridge.exposeInMainWorld("wakatimeConnectAPI", {
  openInBrowser: () => ipcRenderer.invoke("wakatime:open-in-browser"),
});

// External terminal bridge for the Files tab's "Open in external terminal" row
// and its Settings picker. `detect` resolves { apps: [{id, label}], capable },
// the allowlisted terminal apps installed on this machine; for a window whose
// gateway is not this machine's, and on Windows (no allowlisted app), it
// resolves { apps: [], capable: false }, so the row and the picker stay hidden
// there. `open` hands the main process the
// opaque grant the gateway answered POST /api/terminal/external with, and
// resolves { ok, app?, error? }; the main process redeems the grant at the
// gateway and starts nothing without it, so no app name, path or argument
// crosses this bridge. `open` rejects for a window whose gateway is not this
// machine's. Absent in a plain browser and the PWA, where the row is hidden.
if (!REMOTE_GATEWAY) contextBridge.exposeInMainWorld("externalTerminalAPI", {
  detect: () => ipcRenderer.invoke("external-terminal:detect"),
  open: (grant) => ipcRenderer.invoke("external-terminal:open", String(grant || "")),
});

// Connected computers (29949). `share` names one of this gateway's Remote Crew
// connections and resolves { ok, grant?, error? } after the main process ran
// the native confirm, folder picker and per-tool ticks and its own desktop
// host wrote the grant. Nothing else crosses: no folder, crew name or tool
// list. Rejects for a window whose gateway is not this machine's. Exposed only
// on Linux with a local gateway (the window answers the ask) and
// never to a remote gateway's window; with the preview off the host refuses.
if (!REMOTE_GATEWAY && ipcRenderer.sendSync("dashboard:connected-computers-bridge") === true) contextBridge.exposeInMainWorld("connectedComputersAPI", {
  share: (instanceId) => ipcRenderer.invoke("connected-computers:share", String(instanceId || "")),
});

// Native zoom bridge for the Settings > Display > Appearance "Zoom Level" stepper.
// Chromium's per-origin zoom (the thing Cmd/Ctrl +/- changes) is not
// reachable from page JS, so the renderer round-trips through main.js.
// All three calls resolve with the applied zoom factor. Absent in plain
// browsers — the renderer treats a missing bridge as "zoom not controllable"
// and shows a shortcut hint instead of the stepper.
contextBridge.exposeInMainWorld("zoomAPI", {
  get: () => ipcRenderer.invoke("zoom:get"),
  set: (factor) => ipcRenderer.invoke("zoom:set", factor),
  step: (dir) => ipcRenderer.invoke("zoom:step", dir),
});

// Native browser panel bridge. The Browser side panel is a real embedded
// Chromium view owned by the main process, composited over the panel rect —
// not an iframe and not in the React tree. So the renderer has to (a) report
// the rectangle it laid out, and (b) report when one of its own overlays covers
// that rectangle, since the native layer paints above the SPA and would occlude
// it. Every call resolves with the view's state ({open, visible, bounds, url}).
//
// Every call takes a `panelId` — the dashboard renders one Browser panel per
// chat session, and each gets its own view, control plane and agent-act
// authorization. A single per-window slot let two sessions clobber each other.
//
// Absent in a plain browser — the renderer treats a missing bridge as "no native
// panel available" and falls back to the streamed-frame transport.
contextBridge.exposeInMainWorld("browserAPI", {
  open: (panelId, url) => ipcRenderer.invoke("browser:open", panelId, url),
  navigate: (panelId, url) => ipcRenderer.invoke("browser:navigate", panelId, url),
  setBounds: (panelId, rect, viewport) =>
    ipcRenderer.invoke("browser:set-bounds", panelId, rect, viewport),
  setOverlayActive: (panelId, active) =>
    ipcRenderer.invoke("browser:set-overlay", panelId, !!active),
  // Hides the view without destroying the page — for a panel whose tab is not
  // currently visible. `close` is the destructive one.
  setInactive: (panelId, value) =>
    ipcRenderer.invoke("browser:set-inactive", panelId, !!value),
  close: (panelId) => ipcRenderer.invoke("browser:close", panelId),
  getState: (panelId) => ipcRenderer.invoke("browser:get-state", panelId),
  // Human-initiated element annotation on the page in the native view:
  // start/stop pick mode, poll the notes the user typed in the in-page
  // overlay, remove/edit/clear, capture a screenshot with the markers. Read
  // through executeJavaScript + capturePage.
  annotate: (panelId, op, args) => ipcRenderer.invoke("browser:annotate", panelId, op, args),
  // Events carry their own panelId so a listener can ignore other panels'.
  onDidNavigate: (cb) => {
    const handler = (_e, payload) => cb(payload);
    ipcRenderer.on("browser:did-navigate", handler);
    return () => ipcRenderer.removeListener("browser:did-navigate", handler);
  },
  onTitleUpdated: (cb) => {
    const handler = (_e, payload) => cb(payload);
    ipcRenderer.on("browser:title-updated", handler);
    return () => ipcRenderer.removeListener("browser:title-updated", handler);
  },
});

// Desktop auto-update bridge. Drives the in-app UpdateModal + Settings > About.
// onState pushes update lifecycle events ({state, version, notes, channel});
// check/install/getInfo are promise-based round-trips to the main process.
contextBridge.exposeInMainWorld("updateAPI", {
  onState: (cb) => {
    const handler = (_e, payload) => cb(payload);
    ipcRenderer.on("update-state", handler);
    return () => ipcRenderer.removeListener("update-state", handler);
  },
  check: () => ipcRenderer.invoke("update:check"),
  download: () => ipcRenderer.invoke("update:download"),
  // This shell's install ARMS the update. An older shell's install applies it at
  // once, so the dashboard offers "Install when I quit" only when this is true.
  armsOnQuit: true,
  // ARMS the update: it installs when the user quits, never while the app runs.
  install: () => ipcRenderer.invoke("update:install"),
  // A plain quit and relaunch with no update command of its own. An armed
  // update is applied by the quit it triggers.
  relaunch: () => ipcRenderer.invoke("update:relaunch"),
  // Whether this window's relaunch would be accepted; false on a window the
  // relaunch gate refuses, so the dashboard does not offer Restart now there.
  canRelaunch: () => ipcRenderer.invoke("update:can-relaunch"),
  getInfo: () => ipcRenderer.invoke("update:get-info"),
  // Channel switcher (Settings > About): "" follows the build stamp,
  // "insider"|"stable" opts the production app onto that lane.
  setChannel: (channel) => ipcRenderer.invoke("update:set-channel", channel),
  // Tell the app the gateway's overnight_update switch changed (Settings >
  // About writes it on the gateway); the app re-reads it from there.
  setAutoDownload: (enabled) => ipcRenderer.invoke("update:set-auto-download", enabled),
  // Notify the main process that a security policy provider now governs (or no
  // longer governs) this install's updates. Called from useUpdateSubscription
  // whenever update_bundled_by_app and update_managed_by align. Fire-and-forget.
  ...(REMOTE_GATEWAY ? {} : {
    notifyPolicyGoverned: (governed) => ipcRenderer.send("update:notify-policy-governed", governed),
  }),
});
