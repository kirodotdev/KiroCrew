// kirocrew:// deep-link handler: the Electron-side half of deep-link.js.
//
// Owns the things the pure resolver cannot: registering the scheme with the
// OS, listening for the ways a URL arrives (`open-url` on macOS, argv on
// Windows/Linux), and HOLDING a session link until the dashboard document can
// take it. All Electron access goes through injected callbacks so the
// sequencing is testable without a live app (the same shape as hide-to-tray.js
// and global-hotkey.js).
//
// "Can take it" is reported by the dashboard itself. `did-finish-load` is not
// enough: the SPA's entry holds its first render for the language catalog and,
// on a fresh profile, for a UI-prefs fetch (which may reload the page), so the
// `navigate` listener can mount well after the load event and a route sent on
// it reaches nobody. The preload's `onNavigate` sends `navigate-ready` once it
// has registered that listener; a held link is delivered only after that ack,
// and a new main-frame document re-arms the wait.
//
// The Ask app's link goes to the desktop agent instead of the dashboard.
// `kirocrew://ask` shows its panel, and is held until main.js reports that the
// agent has read whether this app runs the gateway (`desktopAgentReady`), so a
// link that launched the app shows the panel rather than the setup page it
// opens when the agent is not offered. A launch FOR `ask` keeps its dashboard
// window hidden (`askLaunch`): the person asked for the panel. That is the link
// the app was launched with, which arrives before `app` emits `ready` (macOS
// delivers it through `open-url` then, and Windows and Linux put it in this
// process's own argv, read at load); a link after `ready` reached an app that
// was already starting for another reason, and it never hides that window. A
// bare `kirocrew://` asks for that window, so after one the launch is no
// longer for `ask`. `kirocrew://ask/quit`, the Ask app's Quit, goes to the
// agent at once (`askAppQuit`), whether or not it is ready: it only ends the
// panel's listening, so it is never held, opens no route and leaves a held
// link as it is.
"use strict";

const { DESKTOP_AGENT_PREVIEW_ROUTE, SCHEME, deepLinkFromArgv, resolveDeepLink } = require("./deep-link");

/**
 * @param {object} deps
 * @param {(route: string) => boolean} deps.deliver raise the dashboard window
 *   and, for a non-empty route, send it there. An empty route only raises.
 *   False when there is no window that can take it (the route is kept).
 * @param {{ ask: (request: { front: Promise<string|null> }) => boolean,
 *   askAppQuit: () => void, previewOff: () => boolean,
 *   reread: () => Promise<unknown> }} [deps.desktopAgent]
 *   the desktop agent's panel: once `reread` has asked the gateway again, `ask`
 *   shows it and answers false when the agent is not offered (the link then opens
 *   its setup page, or its feature preview's switch while `previewOff` answers
 *   true); `askAppQuit` ends its
 *   listening. Without it `ask` opens the setup page and the quit does nothing.
 * @param {() => Promise<string|null>} [deps.frontApp] the app in front, read
 *   when an ask arrives and handed to `ask` with it (front-app.js)
 * @param {(msg: string) => void} [deps.log]
 * @returns {{ handleUrl: (raw: string) => boolean, handleArgv: (argv: ReadonlyArray<string>) => boolean,
 *   flushPending: () => boolean, navigateReady: () => boolean, navigationStarted: () => void,
 *   desktopAgentReady: () => boolean, launchEnded: () => void, askLaunch: () => boolean,
 *   pending: () => (string | null) }}
 */
function createDeepLinkHandler({ deliver, desktopAgent = null, frontApp = async () => null, log = () => {} }) {
  if (typeof deliver !== "function") throw new TypeError("deliver is required");
  // At most ONE link is held: a second arrival replaces the first, because the
  // user's latest click is the one they are waiting on.
  let pendingRoute = null;
  // Whether the CURRENT dashboard document has mounted its `navigate` listener.
  let ready = false;
  // A held `kirocrew://ask`: the route it opens when the agent is not offered
  // and the request `ask` gets, or null. Held apart from `pendingRoute`, since
  // it waits on the agent, not on the dashboard; either one arriving drops the
  // other.
  let heldAsk = null;
  // Whether the agent has read whether it is offered; at once without one.
  let agentReady = desktopAgent === null;
  // Until `ready` (launchEnded), a link is one the app was launched with.
  let launching = true;
  // What the link the app was launched with was: "ask", "route" or null for a
  // launch with none.
  let launchKind = null;

  function apply(route) {
    if (route === "") {
      // A bare link only raises the window, which needs no listener; it also
      // supersedes any session link still waiting.
      pendingRoute = null;
      if (!deliver("")) return false;
      log(applied(route));
      return true;
    }
    if (ready && deliver(route)) {
      pendingRoute = null;
      log(applied(route));
      return true;
    }
    pendingRoute = route;
    log(`deep link: dashboard not ready, holding route kind=${routeKind(route)}`);
    return false;
  }

  /** Show the panel, or open what turns the agent on: its preview's switch, else its setup page. */
  function showPanel(setupRoute, request) {
    heldAsk = null;
    let shown = false;
    let route = setupRoute;
    try {
      shown = desktopAgent !== null && desktopAgent.ask(request) === true;
      if (!shown && desktopAgent !== null && desktopAgent.previewOff() === true) route = DESKTOP_AGENT_PREVIEW_ROUTE;
    } catch (err) {
      log(`deep link: desktop agent ask failed: ${err && err.message}`);
    }
    if (!shown) return apply(route);
    pendingRoute = null;
    log("deep link: applied desktop agent kind=ask");
    return true;
  }

  /** An ask while the app runs: what the gateway answers now decides, since what the
   *  app read before may have changed. A later link takes its place. True: the
   *  link is taken, so no caller raises the dashboard's window for it. */
  function askNow(route, request) {
    const asked = { route, request };
    heldAsk = asked;
    pendingRoute = null;
    const decide = () => { if (heldAsk === asked) showPanel(route, request); };
    void Promise.resolve().then(() => desktopAgent.reread()).then(decide, decide);
    return true;
  }

  /** Handle one URL from the OS. True when it was applied now, or is an ask being read for. */
  function handleUrl(raw) {
    const resolved = resolveDeepLink(raw);
    if (!resolved.ok) {
      // The URL came from another program; name the refusal, never the payload
      // verbatim (it is attacker-chosen text), and do nothing else.
      log(`deep link refused (${resolved.reason}); length=${String(raw || "").length}`);
      return false;
    }
    const kind = resolved.desktopAgent || "route";
    if (launching && launchKind === null) launchKind = kind;
    if (kind === "ask-quit") {
      try {
        if (desktopAgent !== null) desktopAgent.askAppQuit();
      } catch (err) {
        log(`deep link: desktop agent quit failed: ${err && err.message}`);
      }
      log("deep link: applied desktop agent kind=ask-quit");
      return true;
    }
    if (kind === "ask") {
      // Read as it arrives: the panel may show long after, on a cold launch.
      const request = { front: frontApp() };
      if (desktopAgent === null) return showPanel(resolved.route, request);
      if (agentReady) return askNow(resolved.route, request);
      heldAsk = { route: resolved.route, request };
      pendingRoute = null;
      log("deep link: desktop agent not ready, holding kind=ask");
      return false;
    }
    heldAsk = null;
    // A bare link asks for the dashboard window: from here on the launch is
    // not one for the panel, so a window it has not built yet is built shown.
    if (resolved.route === "") launchKind = "route";
    return apply(resolved.route);
  }

  /** Handle a process argv (launch or second-instance). True when a link was applied now. */
  function handleArgv(argv) {
    const raw = deepLinkFromArgv(argv);
    if (!raw) return false;
    return handleUrl(raw);
  }

  /** Deliver a held link if the current document has acked; otherwise keep it. */
  function flushPending() {
    if (pendingRoute === null || !ready) return false;
    return apply(pendingRoute);
  }

  /** The dashboard document has mounted its `navigate` listener. */
  function navigateReady() {
    ready = true;
    return flushPending();
  }

  /** The dashboard's main frame is loading a new document; wait for its ack. */
  function navigationStarted() {
    ready = false;
  }

  /** The desktop agent knows whether it is offered: apply a held `ask`. True when it was applied now. */
  function desktopAgentReady() {
    agentReady = true;
    if (heldAsk === null) return false;
    return showPanel(heldAsk.route, heldAsk.request);
  }

  /** `app` is ready: a link from here on is not the one the app was launched with. */
  function launchEnded() {
    launching = false;
  }

  return {
    handleUrl,
    handleArgv,
    flushPending,
    navigateReady,
    navigationStarted,
    desktopAgentReady,
    launchEnded,
    /** Whether the app was launched with `kirocrew://ask` and no bare link came since. */
    askLaunch: () => launchKind === "ask",
    pending: () => pendingRoute,
  };
}

// Names the route's first segment, a literal the resolver writes ("chat",
// "apps", ...), or "bare": never a session id, a query value or a name.
function applied(route) {
  return `deep link: applied route kind=${routeKind(route)}`;
}

function routeKind(route) {
  return route === "" ? "bare" : route.split("?")[0].split("/")[1];
}

/**
 * Wire the handler into an Electron `app`.
 *
 * - `setAsDefaultProtocolClient` is idempotent and only re-asserts a
 *   registration the installer already made; a failure (the OS refused, for
 *   example because another application holds the scheme) is logged and
 *   degraded, never thrown, because a scheme that cannot be claimed is a missing
 *   convenience, not a startup failure.
 * - A dev run (`process.defaultApp`: the stock electron binary launched with an
 *   app path) does not register at all. With no path argument the call registers
 *   `process.execPath`, which there is the bare electron binary, so on Windows it
 *   would overwrite the installer's per-user handler with one that starts
 *   Electron without this app.
 * - On Windows the registration carries `--` before the link (`"<exe>" "--"
 *   "%1"`). Windows pastes the link text raw into `%1`, so a double quote in a
 *   link a caller did not encode would end the argument and let the rest become
 *   switches; after `--` Chromium reads no switch. macOS and Linux register as
 *   before (macOS routes through `open-url`; on Linux the `.desktop` entry is
 *   the handler and `execPath` inside an AppImage is not the launcher).
 * - `open-url` MUST be registered before `app.whenReady()` resolves on macOS:
 *   a URL that launched the app is delivered during startup and is dropped if
 *   no listener is attached yet. The handler's pending buffer is what makes an
 *   early arrival survive until the dashboard can take it.
 * - `ready` ends the launch for the handler (`launchEnded`): a URL the app was
 *   launched with arrives before it on every platform, so a later one is not
 *   that URL, however long the boot after `ready` takes.
 * - `second-instance` (the Windows/Linux path for a later launch: the OS starts
 *   a second copy with the URL in argv and Electron hands that argv to the
 *   running primary) is deliberately NOT attached here. main.js owns that
 *   registration -- its ordering relative to the GPU policy is pinned by tests --
 *   and calls `handler.handleArgv(argv)` from inside it, falling back to its
 *   existing show-the-window behaviour when the argv carries no link.
 *
 * @param {object} deps
 * @param {import('electron').App} deps.app
 * @param {ReturnType<typeof createDeepLinkHandler>} deps.handler
 * @param {(msg: string) => void} [deps.log]
 * @param {string} [deps.platform]
 * @param {boolean} [deps.defaultApp] whether this is a dev run of the stock
 *   electron binary; defaults to `process.defaultApp`
 * @param {string} [deps.execPath] the binary Windows starts for a link;
 *   defaults to `process.execPath`
 */
function installDeepLinks({
  app,
  handler,
  log = () => {},
  platform = process.platform,
  defaultApp = Boolean(process.defaultApp),
  execPath = process.execPath,
}) {
  let registered = false;
  if (defaultApp) {
    log(`deep link: dev run (process.defaultApp), not registering ${SCHEME}:// so the installed handler is kept`);
  } else {
    try {
      registered =
        platform === "win32"
          ? app.setAsDefaultProtocolClient(SCHEME, execPath, ["--"])
          : app.setAsDefaultProtocolClient(SCHEME);
    } catch (err) {
      log(`deep link: setAsDefaultProtocolClient threw: ${err && err.message}`);
    }
    if (!registered) {
      log(`deep link: could not register ${SCHEME}:// (the OS refused; another application may hold it)`);
    }
  }

  if (platform === "darwin") {
    app.on("open-url", (event, url) => {
      event.preventDefault();
      handler.handleUrl(url);
    });
  }

  if (typeof app.isReady === "function" && app.isReady()) handler.launchEnded();
  else app.once("ready", () => handler.launchEnded());

  return { registered };
}

/**
 * Feed the dashboard's readiness into the handler.
 *
 * - `navigate-ready` (sent by preload.js once `onNavigate` has registered its
 *   listener) counts only from the dashboard view itself; any other renderer
 *   sending it is ignored.
 * - A main-frame, cross-document `did-start-navigation` on that view means the
 *   document that acked is going away, so the handler waits for the next ack.
 *   Same-document navigations (the SPA's own route changes) keep the listener.
 *
 * Identity is checked when each event fires, not when the webContents is
 * created: the dashboard view exists before the window that owns it is
 * recorded as the main window.
 *
 * A page the launch loads ahead of its gateway can still be given up, and a route
 * sent to it would go with it, so its ack counts once that gateway serves it
 * (`whenGatewayServes`: true then, false when the page was given up, nothing for
 * every other page).
 *
 * @param {object} deps
 * @param {import('electron').App} deps.app
 * @param {import('electron').IpcMain} deps.ipcMain
 * @param {ReturnType<typeof createDeepLinkHandler>} deps.handler
 * @param {(contents: object) => boolean} deps.isDashboardContents
 * @param {() => (Promise<boolean> | undefined)} [deps.whenGatewayServes]
 * @returns {(contents: object) => boolean} whether the document that *contents*, any
 *   window's, shows now can take a route: its ack counts. It loses that when another
 *   document commits, so a navigation that becomes a download keeps it.
 */
function installNavigateReady({ app, ipcMain, handler, isDashboardContents, whenGatewayServes = () => undefined }) {
  const acked = new WeakSet();
  // Counts documents: an ack that waited is worth nothing once its own is replaced.
  let document = 0;
  ipcMain.on("navigate-ready", async (event) => {
    const sender = event && event.sender;
    if (!sender) return;
    if (!isDashboardContents(sender)) { acked.add(sender); return; }
    const serves = whenGatewayServes();
    if (serves) {
      const asked = document;
      if (await serves !== true || asked !== document) return;
    }
    acked.add(sender);
    handler.navigateReady();
  });
  app.on("web-contents-created", (_event, contents) => {
    // The main frame's, and never a same-document one.
    contents.on("did-navigate", () => acked.delete(contents));
    contents.on("did-start-navigation", (_navEvent, _url, isInPlace, isMainFrame) => {
      if (isMainFrame !== true || isInPlace) return;
      if (!isDashboardContents(contents)) return;
      document += 1;
      handler.navigationStarted();
    });
  });
  return (contents) => acked.has(contents);
}

module.exports = { createDeepLinkHandler, installDeepLinks, installNavigateReady };
