// Who may be granted a screen capture in the Kiro Crew Electron app.
//
// `display-media.js` answers `setDisplayMediaRequestHandler` by picking a
// whole-screen source and granting it — no per-request confirmation UI on the
// `desktopCapturer` fallback path. So the question "who is asking" has to be
// answered before that, and it has to be answered by IDENTITY.
//
// ── Why shape is not enough ──────────────────────────────────────────────────
//
// The obvious test is `request.frame.parent === null`: only a top-level frame
// passes, so an embedded pane's iframe is refused. That test is not sound,
// because `parent === null` means "top-level frame of this webContents", not
// "is a document this app loaded". A page inside a non-sandboxed iframe can
// navigate the top frame (`target="_top"` on a user click), and the promoted
// document is then the main frame of the dashboard's own webContents. It would
// pass a shape test, and a loopback-hostname origin test as well, since the
// pane is served from the same host as the dashboard.
//
// ── What this module tests instead ───────────────────────────────────────────
//
// A request is authorized only when all three hold:
//
//   1. Its webContents is REGISTERED here — one this app created to host its
//      own documents. `registerCaptureSurface` is called at each such creation
//      site, so anything else (a future window, an embedded view) is refused by
//      default rather than by remembering to deny it.
//   2. Its frame IS that webContents' main frame. This is what refuses an
//      embedded pane, a preview iframe, or any other subframe, none of which
//      can be the main frame of a registered surface.
//   3. Its document's origin still EXACTLY matches the origin registered for
//      that webContents — scheme, host AND port. This is what refuses a
//      promoted document: a pane lives on a different loopback port than the
//      dashboard, so replacing the top document changes the origin even though
//      the host is identical.
//
// The port matters here and deliberately differs from `isAppOrigin`, which
// compares hostname only because a remote host reaches a dashboard through an
// SSH forward onto a loopback port. That reasoning is about which port the
// DASHBOARD is served on; it is not licence to accept every loopback port for
// the same webContents, which is exactly what the promoted-pane path abuses.
//
// A WeakMap, so an entry vanishes with the window and this never keeps a
// destroyed webContents alive — the same reason `browser-view.js` keeps its
// untrusted set as a WeakSet. Registration stores the ORIGIN rather than the
// full URL because the app navigates within its own origin freely (SPA routes,
// query tokens) and must keep capture across that.
"use strict";

/**
 * webContents this app created to host its own documents -> `{ origin, once }`.
 * `once` marks a surface that may be granted a single capture (the Mochi crop
 * window): its entry is dropped by the grant itself.
 */
const captureSurfaces = new WeakMap();

/**
 * Note a webContents as one of the app's own capture surfaces.
 *
 * Call this at every creation site whose renderer may call getDisplayMedia:
 * the dashboard view, its same-origin route pop-outs, and the Mochi panel/crop
 * windows. An unregistered
 * webContents is refused, so a NEW surface that forgets this call loses screen
 * capture — a visible, testable failure, rather than a silent grant to
 * something nobody authorized.
 *
 * A URL that will not parse is NOT registered: without a trustworthy origin
 * there is nothing to compare a later request against.
 *
 * `once` is for a surface whose page makes exactly one request right after it
 * opens. The first granted request unregisters it, so a page that stays open
 * (hidden, say) cannot keep taking whole-screen frames after that one.
 *
 * @param {object} wc - the webContents being created
 * @param {string} appUrl - the app URL loaded into it (only its origin is kept)
 * @param {{ once?: boolean }} [opts]
 * @returns {boolean} true when the surface was registered
 */
function registerCaptureSurface(wc, appUrl, { once = false } = {}) {
  if (!wc || typeof wc !== "object") return false;
  if (typeof appUrl !== "string" || !appUrl) return false;
  let origin;
  try {
    origin = new URL(appUrl).origin;
  } catch {
    return false;
  }
  // "null" is what URL reports for an opaque origin (data:, some file: forms).
  // Registering it would make two unrelated opaque documents compare equal.
  if (!origin || origin === "null") return false;
  captureSurfaces.set(wc, { origin, once: once === true });
  return true;
}

/**
 * Same-origin paths that serve a document other than the dashboard shell:
 * agent-written previews and documents (sandboxed by CSP, not by an iframe once
 * they are a window's top frame), app frames and pages, relayed remote panes,
 * and data routes. A child window opened on one of them is not a pop-out of the
 * dashboard, so it must not become a capture surface.
 * shortcut: mirrors the server's SPA_FALLBACK_EXCLUDED_PREFIXES and pane
 * prefixes (dashboard/token_auth_paths.py) by hand; add a prefix here when a
 * new content route lands there.
 */
const NON_DASHBOARD_PREFIXES = [
  "/api/", "/v1/", "/assets/", "/static/", "/sprites/", "/vendor/", "/fonts/",
  "/app-assets/", "/artifact-app/", "/sandbox-doc/", "/feature-videos/",
  "/app-frame/", "/app-frame-fetch/", "/app-windows/",
  "/instance-pane/", "/instance-doc/",
];
// An installed app's own bundle, files and backend (apps/routes.py). Other
// /apps/ paths are dashboard routes.
const APP_SERVED_PATH = /^\/apps\/[^/]+\/(?:ui|art|api)\//;

/**
 * Is `url` a dashboard route of the app served at `appUrl`: http(s), the same
 * origin, and a path the SPA shell answers? Anything unparseable is refused.
 *
 * @param {string} url - the child window's URL
 * @param {string} appUrl - the dashboard URL (its path is the mount, if any)
 * @returns {boolean}
 */
function isDashboardRouteUrl(url, appUrl) {
  let target;
  let app;
  try {
    target = new URL(url);
    app = new URL(appUrl);
  } catch {
    return false;
  }
  if (!/^https?:$/.test(target.protocol) || target.origin !== app.origin) return false;
  const mount = app.pathname.replace(/\/+$/, "");
  let path = target.pathname;
  if (mount) {
    if (path !== mount && !path.startsWith(`${mount}/`)) return false;
    path = path.slice(mount.length) || "/";
  }
  // WHATWG URL has already removed dot segments; the server also decodes %XX,
  // so decode before comparing, or `/%61rtifact-app/` would slip past. A pane
  // prefix anywhere is refused: a relayed pane nests the same paths under it.
  let lower;
  try {
    lower = decodeURIComponent(path).toLowerCase();
  } catch {
    return false;
  }
  if (lower.includes("/instance-pane/") || lower.includes("/instance-doc/")) return false;
  if (NON_DASHBOARD_PREFIXES.some((p) => lower.startsWith(p))) return false;
  return !APP_SERVED_PATH.test(lower);
}

/** Test seam: is this webContents registered, and as which origin? */
function registeredOrigin(wc) {
  if (!wc || typeof wc !== "object") return undefined;
  return captureSurfaces.get(wc)?.origin;
}

/**
 * Build the `isTrustedRequest` predicate `display-media.js` takes.
 *
 * `fromFrame` is injected (it is `webContents.fromFrame` in the app) so the
 * whole decision is unit-testable without a live Electron process, matching how
 * `display-media.js` and `permission-handler.js` take their runtime glue.
 *
 * Every read is guarded: a destroyed WebFrameMain or webContents throws on
 * property access, and a throw here would otherwise escape into Chromium's
 * request handling. Anything unreadable is refused — a request that cannot be
 * attributed is not one to grant.
 *
 * @param {object} deps
 * @param {(frame: object) => object|undefined} deps.fromFrame - webContents.fromFrame
 * @returns {(request: object) => boolean}
 */
function createCaptureTrust(deps) {
  if (!deps || typeof deps.fromFrame !== "function") {
    throw new Error("fromFrame is required");
  }
  const fromFrame = deps.fromFrame;

  return function isAppCaptureRequest(request) {
    if (!request || typeof request !== "object") return false;

    let frame;
    try {
      frame = request.frame;
    } catch {
      return false;
    }
    if (!frame || typeof frame !== "object") return false;

    let wc;
    try {
      wc = fromFrame(frame);
    } catch {
      return false;
    }
    const entry = wc && typeof wc === "object" ? captureSurfaces.get(wc) : undefined;
    if (!entry) return false; // leg 1: not a surface this app registered

    let main;
    try {
      main = wc.mainFrame;
    } catch {
      return false;
    }
    if (!main || main !== frame) return false; // leg 2: a subframe, e.g. a pane

    let url;
    try {
      url = frame.url;
    } catch {
      return false;
    }
    if (typeof url !== "string" || !url) return false;
    let actual;
    try {
      actual = new URL(url).origin;
    } catch {
      return false;
    }
    // leg 3: still the document this surface was registered for, port included
    if (actual !== entry.origin) return false;
    // A one-shot surface has now had its capture. The grant is used here, before
    // display-media.js's OS permission and source checks; harmless, since the crop
    // page closes on any refused capture and never retries.
    if (entry.once) captureSurfaces.delete(wc);
    return true;
  };
}

module.exports = {
  registerCaptureSurface,
  registeredOrigin,
  isDashboardRouteUrl,
  createCaptureTrust,
};
