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
// compares hostname only for `localhost` (a remote crew's `127.0.0.1` window is
// held to its exact registered origin there) because a remote host reaches a
// dashboard through an SSH forward onto a loopback port. That reasoning is about which port the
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
 * webContents this app created to host its own documents ->
 * `{ origin, once, popoutOf }`. `once` marks a surface that may be granted a
 * single capture (the Mochi crop window): its entry is dropped by the grant
 * itself. `popoutOf` (the dashboard URL) marks a pop-out window: it is granted
 * only while its document is still a pop-out page.
 */
const captureSurfaces = new WeakMap();

/**
 * webContents -> the last switch `suspendCaptureSurfaceWhile` kept for it.
 * Not part of the entry above: a switch can be given before the webContents
 * registers, and the one-shot grant that deletes the entry leaves the switch.
 */
const captureSwitches = new WeakMap();

/** A request -> the registered webContents `isAppCaptureRequest` last found for it. */
const foundFor = new WeakMap();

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
 * `popout` is for a window the dashboard opened on one of its `/popout/` pages.
 * Same-origin navigation is allowed in it, so each request also checks that
 * the requesting document is still a pop-out page (`isPopoutUrl`): one that
 * navigated to an agent-written or app document is refused.
 *
 * @param {object} wc - the webContents being created
 * @param {string} appUrl - the app URL loaded into it (only its origin is kept)
 * @param {{ once?: boolean, popout?: boolean }} [opts]
 * @returns {boolean} true when the surface was registered
 */
function registerCaptureSurface(wc, appUrl, { once = false, popout = false } = {}) {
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
  captureSurfaces.set(wc, { origin, once: once === true, popoutOf: popout === true ? appUrl : undefined });
  return true;
}

/**
 * Give a webContents a switch its owner holds. When `isAppCaptureRequest`
 * finds that webContents registered for a request, it refuses the request if
 * `isSuspendedNow` is true for the webContents, before legs 2 and 3.
 *
 * The switch is kept for a webContents that is not registered too, so a
 * caller can give it before it calls `registerCaptureSurface`.
 *
 * @param {object} wc - a webContents
 * @param {() => boolean} isSuspended - the owner's switch
 * @returns {boolean} true when the switch was kept: `wc` is truthy,
 *          `typeof wc` is "object" and `typeof isSuspended` is "function"
 */
function suspendCaptureSurfaceWhile(wc, isSuspended) {
  if (!wc || typeof wc !== "object" || typeof isSuspended !== "function") return false;
  captureSwitches.set(wc, isSuspended);
  return true;
}

/**
 * True when `captureSwitches` has a switch for this webContents and a call of
 * that switch throws or returns a value `!== false`.
 */
function isSuspendedNow(wc) {
  const isSuspended = captureSwitches.get(wc);
  if (!isSuspended) return false;
  try {
    return isSuspended() !== false;
  } catch {
    return true;
  }
}

/**
 * `isSuspendedNow` for the registered webContents `isAppCaptureRequest` last
 * found for this request. False when it found none for it.
 *
 * session-security.js passes this to `createDisplayMediaHandler` as
 * `isSuspendedRequest`. It does not read `request.frame`.
 *
 * @param {object} request - a request `isAppCaptureRequest` was given
 * @returns {boolean}
 */
function isSuspendedCaptureRequest(request) {
  const wc = request && typeof request === "object" ? foundFor.get(request) : undefined;
  return wc ? isSuspendedNow(wc) : false;
}

// Every window the dashboard pops out is a route under this prefix
// (chatPopout.ts, artifactPopout.ts, appPopoutRoute.ts, terminalPopout.ts,
// filePopout.ts, desktopWindowTarget.ts, crewPopout.ts). An allow-list, so a
// new same-origin content route the server adds is refused until it is one.
const POPOUT_PREFIX = "/popout/";

/**
 * Is `url` one of the dashboard's own pop-out pages for the app served at
 * `appUrl`: http(s), the same origin, and a path under `/popout/` (after the
 * mount, if any)? Anything unparseable is refused.
 *
 * WHATWG URL has already removed dot segments, `%2e%2e` included. An encoded
 * slash, backslash or dot is refused as well: the server decodes the path, so
 * `/popout/x%2f..%2fartifact-app/` could reach a document that is not a pop-out.
 *
 * @param {string} url - the window's URL
 * @param {string} appUrl - the dashboard URL (its path is the mount, if any)
 * @returns {boolean}
 */
function isPopoutUrl(url, appUrl) {
  let target;
  let app;
  try {
    target = new URL(url);
    app = new URL(appUrl);
  } catch {
    return false;
  }
  if (!/^https?:$/.test(target.protocol) || target.origin !== app.origin) return false;
  const path = target.pathname;
  if (/%(?:2f|5c|2e)|\\/i.test(path)) return false;
  const mount = app.pathname.replace(/\/+$/, "");
  return path.startsWith(`${mount}${POPOUT_PREFIX}`);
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
    foundFor.set(request, wc);
    if (isSuspendedNow(wc)) return false; // its owner's switch does not answer false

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
    // A pop-out window: only while it still shows a pop-out page.
    if (entry.popoutOf !== undefined && !isPopoutUrl(url, entry.popoutOf)) return false;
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
  suspendCaptureSurfaceWhile,
  isSuspendedCaptureRequest,
  isPopoutUrl,
  createCaptureTrust,
};
