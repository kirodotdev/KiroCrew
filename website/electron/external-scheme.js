// External-scheme hand-off for the KiroCrew Electron app.
//
// Why this exists: Settings -> Computer Use offers "Open System Settings"
// shortcuts that target macOS System Settings deep links
// (`x-apple.systempreferences:…`). In the packaged desktop app those buttons
// were dead clicks, for two compounding reasons:
//
//  1. The dashboard renders as a FRAME (InstancesViewport mounts each instance's
//     dashboard in an <iframe>). A frame navigation is governed by the CSP
//     `frame-src` directive, which the dashboard declares explicitly as
//     `frame-src 'self' blob: https://*.cloudfront.net …` (server_response_headers.py `_BASE_CSP`)
//     — a loopback/cloudfront allowlist that names no custom scheme. So
//     assigning `window.location.href = 'x-apple…'` inside the pane is refused
//     with ERR_BLOCKED_BY_CSP before it ever reaches the OS. (The same
//     assignment works from a TOP-LEVEL page, which is why this survived
//     browser-tab testing.)
//  2. Routing it through `window.open()` instead makes it a new top-level
//     request, which DOES reach `setWindowOpenHandler` — but that handler allowed
//     any SAME-ORIGIN URL in-app, forwarded cross-origin `http:`/`https:` to the
//     browser, and silently denied every other scheme, so the deep link died
//     there too.
//
// This module owns the scheme decision so it is unit-testable without a live
// Electron process, mirroring display-media.js. The renderer half of the fix
// (window.open instead of location.href) lives in pages/settings/computerUseSetup.ts.
"use strict";

const { HOSTNAME_RE } = require("./validation");

// Non-web URLs handed to the OS. Deliberately an EXACT-MATCH allowlist of whole
// URLs, not a scheme allowlist: the string comes from the renderer and reaches
// shell.openExternal, which launches an external application.
//
// Whole-URL matching, because the product needs exactly these two targets and a
// scheme-granular rule would admit unbounded attacker-chosen payloads into
// LaunchServices. That is reachable, not theoretical: LLM-authored widget and
// artifact content renders in `sandbox="allow-scripts"` iframes (WidgetFrame,
// ArtifactBody, RemoteArtifactDetailPage) whose links the dashboard opens
// through its link bridge with `window.open` (useFrameLinkBridge, which passes
// only http(s); other frames, such as the browser preview, still grant
// `allow-popups`), no CSP directive constrains a `window.open` target's scheme,
// and remote-instance dashboard frames share this same handler. A scheme-only
// rule would let model-generated JS pop ANY System Settings pane — e.g. Sharing
// -> Remote Login, or Configuration Profiles — next to agent-authored text
// telling the user to enable it.
//
// Matching the raw string also removes a parser-differential class: the verdict
// is computed from `new URL(...)` (WHATWG: lowercases the scheme, strips tabs and
// newlines inside it, resolves `..`) while the RAW string is what gets forwarded
// and re-parsed by NSURL/CFURL. Requiring raw equality means validated and
// forwarded values cannot diverge.
//
// `file:` is absent by construction — handing an arbitrary local path to the OS
// is a local-file disclosure/execution vector, not a navigation. Web schemes are
// handled separately (see classifyNavigation) because they may also be
// same-origin, which stays in-app.
//
// MUST stay byte-identical to the panel's pane URLs (`PANE_URL` in
// pages/settings/computerUseSetup.ts), the only sender. A drift here is a dead
// button, not a security hole; this module's own test pins the pair. The
// dashboard window's handler below and the desktop agent panel's
// (runtime/desktop-agent/panel-window.js) both read this one list.
const EXTERNAL_URLS = Object.freeze([
  "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
  "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
]);

// Editor deep links that open a file, locally or over SSH, after the user
// confirms. Any other `vscode:` or `kiro:` URL (an extension URI handler) stays
// blocked. Matched on the raw string, for the same reason as EXTERNAL_URLS.
const EDITOR_LINK_RE =
  /^(vscode|vscode-insiders|kiro):\/\/(?:file(\/[A-Za-z]:)?|vscode-remote\/ssh-remote\+([^/]+))(\/[A-Za-z0-9._~@+%/-]*)(?:(?::\d{1,7}){0,2}|\?windowId=_blank)$/;

/**
 * The editor and machine an editor link opens a file on, or null when `url` is
 * not an editor link that names a file path.
 *
 * Accepts `vscode://file/<path>` and
 * `vscode://vscode-remote/ssh-remote+<host>/<path>`, each with an optional
 * `:line[:col]` or the exact query `?windowId=_blank` (which opens a folder in a
 * new window; no other query is accepted), and the same for `vscode-insiders://` and `kiro://` (Kiro is a
 * VS Code build and reads the same authorities). A local file may start
 * with a Windows drive letter (`vscode://file/C:/<path>`). The host must be a DNS
 * name or SSH alias, and the decoded path must have no `..` segment. A local
 * path that starts with `//` and no drive letter names a share on another
 * machine (`vscode://file//<host>/<share>/<path>`), so it comes back as `share`.
 *
 * @param {string} url the raw requested target
 * @returns {{scheme: string, host: string|null, share: string|null}|null} host is
 *   null for a local file; share is the decoded path of a share link, else null
 */
function editorLinkTarget(url) {
  if (typeof url !== "string") return null;
  const match = EDITOR_LINK_RE.exec(url);
  if (!match) return null;
  const [, scheme, drive, host, rawPath] = match;
  if (host !== undefined && !HOSTNAME_RE.test(host)) return null;
  let path;
  try {
    path = decodeURIComponent(rawPath);
  } catch {
    return null;
  }
  if (path.split("/").includes("..") || /[\u0000-\u001f\\]/.test(path)) return null;
  const share = drive === undefined && host === undefined && path.startsWith("//");
  return {
    scheme,
    host: host === undefined ? null : host.toLowerCase(),
    share: share ? path : null,
  };
}

function isEditorLink(url) {
  return editorLinkTarget(url) !== null;
}

// A share link is remembered by its own path, so a choice made for local files,
// an SSH host or another share never opens it without asking.
function editorTargetKey(url) {
  const target = editorLinkTarget(url);
  return target === null ? null : `${target.scheme} ${target.share || target.host || ""}`;
}

// Web schemes the dashboard itself may navigate to.
const WEB_SCHEMES = Object.freeze(["http:", "https:"]);

// Schemes that INHERIT the creating page's origin, so a same-origin check is
// meaningful for them. `blob:` is the load-bearing case: WidgetFrame's "Open in
// new tab" builds a wrapper document with URL.createObjectURL and opens it, and
// `new URL('blob:http://host/uuid').origin` is `http://host` — the inner origin.
// Such a URL must stay IN-APP (it is the dashboard's own content and needs a real
// window object); it must never be handed to the OS, which is why these are
// checked for same-origin only and never appear in EXTERNAL_SCHEMES.
const ORIGIN_INHERITING_SCHEMES = Object.freeze(["blob:"]);

/**
 * Classify a URL the renderer asked to open.
 *
 * Returns one of:
 *  - "allow"    — same-origin: let the WebContents handle it in-app.
 *  - "external" — hand to the OS / default browser.
 *  - "confirm"  — an editor link: hand to the OS only if the user confirms.
 *  - "block"    — deny, and do nothing (unknown or unsafe scheme).
 *
 * SAME-ORIGIN IS CHECKED FIRST, deliberately. The handler this replaced tested
 * origin before protocol, and `blob:` inherits the creating page's origin — so a
 * protocol-first ordering would demote the dashboard's own blob popouts
 * (WidgetFrame "Open in new tab") from `allow` to `block` and make that button a
 * dead click in the packaged app. Only schemes that genuinely carry an inner
 * origin participate; a same-origin verdict can only ever be `allow`, so this
 * never widens what reaches `shell.openExternal`.
 *
 * Fails closed: an unparseable URL is "block".
 *
 * @param {string} url the requested target
 * @param {string} appOrigin the dashboard's own origin (e.g. http://127.0.0.1:6777)
 * @returns {"allow"|"external"|"confirm"|"block"}
 */
function classifyNavigation(url, appOrigin) {
  let target;
  try {
    target = new URL(url);
  } catch {
    return "block";
  }
  const isWeb = WEB_SCHEMES.includes(target.protocol);
  if (isWeb || ORIGIN_INHERITING_SCHEMES.includes(target.protocol)) {
    let sameOrigin = false;
    try {
      const appOriginValue = new URL(appOrigin).origin;
      // Reject OPAQUE origins before comparing. `new URL()` succeeds for any
      // non-special scheme (`file:`, `data:`, `blob:null/…`) and yields the
      // literal string "null", which compares EQUAL to an opaque target origin —
      // so the catch below never fires and a foreign document would be treated
      // as same-origin. Not reachable today (getAppOrigin is always
      // `http://localhost:<port>`), but the invariant must hold for any caller.
      sameOrigin = appOriginValue !== "null" && target.origin === appOriginValue;
    } catch {
      // An unusable appOrigin must never PROMOTE a cross-origin URL to
      // same-origin (that would open it in-app); treat it as external instead.
      sameOrigin = false;
    }
    if (sameOrigin) return "allow";
    // Cross-origin web URLs open in the real browser. A cross-origin
    // origin-inheriting URL (a blob from some other origin) is NOT ours and is
    // not an OS hand-off either — block it.
    return isWeb ? "external" : "block";
  }
  // Non-web: exact whole-URL match only. Compared against the RAW string, so the
  // value validated here is byte-identical to the one forwarded to the OS.
  if (EXTERNAL_URLS.includes(url)) return "external";
  return isEditorLink(url) ? "confirm" : "block";
}

/**
 * Hand a URL to the OS, swallowing both failure shapes.
 *
 * `shell.openExternal` returns a Promise that REJECTS when the OS has no
 * handler for the scheme, so a bare call would surface as an unhandledRejection
 * rather than being caught by a synchronous try/catch. A failed hand-off is a
 * cosmetic problem — never a reason to disturb the main process.
 *
 * @param {(url: string) => Promise<void>|void} openExternal shell.openExternal
 * @param {string} url the target
 * @param {(msg: string) => void} log diagnostic sink
 * @param {(url: string) => void} [onFailed] told when the OS refused the URL,
 *   so the page can say so instead of leaving a press that opened nothing
 */
function openExternalSafely(openExternal, url, log, onFailed) {
  // A throwing sink must not become the failure. In the async branch below it
  // would otherwise surface as an unhandledRejection — the very thing this
  // helper exists to prevent.
  const note = (msg) => {
    try {
      if (log) log(msg);
    } catch {
      /* a diagnostic must never be load-bearing */
    }
  };
  const failed = () => {
    try {
      if (onFailed) onFailed(url);
    } catch {
      /* telling the page is best effort, like the log line */
    }
  };
  try {
    const pending = openExternal(url);
    if (pending && typeof pending.catch === "function") {
      pending.catch((err) => {
        note(`openExternal rejected: ${err && err.message ? err.message : err}`);
        failed();
      });
    }
  } catch (err) {
    note(`openExternal threw: ${err && err.message ? err.message : err}`);
    failed();
  }
}

/**
 * Tell a window's page that the OS refused a link it asked to open, so the page
 * shows the link itself instead of leaving a press that opened nothing.
 *
 * @param {{isDestroyed: () => boolean, send: (channel: string, url: string) => void}} contents
 * @param {string} url the refused http(s) or editor URL
 */
function sendOpenFailed(contents, url) {
  if (contents && !contents.isDestroyed()) contents.send("external-open-failed", url);
}

/**
 * Build the `setWindowOpenHandler` callback.
 *
 * Same-origin targets open in-app; allowlisted external schemes and
 * cross-origin web URLs are handed to the OS and the in-app window is denied
 * (so no blank popup is left behind); everything else is denied outright.
 *
 * @param {object} deps
 * @param {(url: string) => Promise<void>|void} deps.openExternal shell.openExternal (REQUIRED)
 * @param {() => string} deps.getAppOrigin resolves the dashboard origin (REQUIRED)
 * @param {(url: string, target: {scheme: string, host: string|null, share: string|null}) => Promise<{open: boolean, remember?: boolean}>} [deps.confirmOpen]
 *   asks the user before a "confirm" verdict is handed to the OS; without it
 *   those are denied. `target` is what `editorLinkTarget` reads from the link,
 *   so the prompt can say when it names a share. `remember` skips the prompt
 *   for later links to the same editor and machine (for a share link, the same
 *   path).
 * @param {Set<string>} [deps.rememberedEditorTargets] the editor and machine (or
 *   share path) keys the user chose not to be asked about again; share one
 *   across windows
 * @param {(msg: string) => void} [deps.log] diagnostic sink
 * @param {(url: string, source?: object) => void} [deps.onOpenFailed] told when the
 *   OS refused a cross-origin web URL or an editor link this handler handed it,
 *   with the contents that asked (the second argument the caller passed the handler)
 * @returns {(details: {url: string}, source?: object) => {action: "allow"|"deny"}}
 */
function createWindowOpenHandler(deps) {
  if (!deps || typeof deps.openExternal !== "function") {
    throw new Error("openExternal is required");
  }
  if (typeof deps.getAppOrigin !== "function") {
    throw new Error("getAppOrigin is required");
  }
  const log = deps.log || (() => {});
  const remembered = deps.rememberedEditorTargets || new Set();
  let prompting = false;
  // The page that asked hears about a refused hand-off, so a press that opened
  // nothing (no editor installed, no handler for the scheme) says so.
  const reportFailure = (source) => (deps.onOpenFailed ? (u) => deps.onOpenFailed(u, source) : undefined);

  // The WHOLE body is guarded, not just the classification: a throwing `log`
  // sink (a closed stdout / EPIPE) or a hostile `url` getter would otherwise
  // escape into Electron's setWindowOpenHandler. Fail closed to `deny`.
  return function handleWindowOpen(details, source) {
    try {
      const url = details && details.url;
      const verdict = classifyNavigation(url, deps.getAppOrigin());
      if (verdict === "allow") return { action: "allow" };
      if (verdict === "external") {
        // Only a web URL is reported back: the page shows it as a link.
        const web = WEB_SCHEMES.includes(new URL(url).protocol);
        const onFailed = web ? reportFailure(source) : undefined;
        openExternalSafely(deps.openExternal, url, log, onFailed);
      } else if (verdict === "confirm" && remembered.has(editorTargetKey(url))) {
        openExternalSafely(deps.openExternal, url, log, reportFailure(source));
      } else if (verdict === "confirm" && typeof deps.confirmOpen === "function" && !prompting) {
        // One prompt at a time, so a page that calls window.open in a loop
        // cannot stack dialogs.
        prompting = true;
        const key = editorTargetKey(url);
        Promise.resolve()
          .then(() => deps.confirmOpen(url, editorLinkTarget(url)))
          .then((answer) => {
            if (!answer || answer.open !== true) return;
            if (answer.remember === true) remembered.add(key);
            openExternalSafely(deps.openExternal, url, log, reportFailure(source));
          })
          .catch(() => {
            /* a failed prompt opens nothing */
          })
          .finally(() => {
            prompting = false;
          });
      } else {
        log(`denied window.open for unsupported target: ${String(url).slice(0, 60)}`);
      }
    } catch {
      /* fall through to deny */
    }
    return { action: "deny" };
  };
}

/**
 * Build the `will-navigate` listener for a dashboard WebContents.
 *
 * A renderer-started top-level navigation is allowed only to an http(s) URL on
 * the dashboard's own origin (scheme, host and port). Anything else is refused
 * and nothing is opened: an iframe pane can top-navigate its parent, and the
 * promoted document would otherwise inherit every default-session grant the
 * dashboard holds. Main-process `loadURL`/`loadFile` calls do not emit this
 * event, so boot, reconnect and token-retry loads are unaffected.
 *
 * `allowOwnBlob` also admits a `blob:` the app origin minted; only a window
 * opened on a blob gets it (computer-use.md).
 *
 * Deny-only by design: it never opens the target elsewhere, so it adds no new
 * way for a page to reach the OS. Fails closed on any error.
 *
 * @param {object} deps
 * @param {() => string} deps.getAppOrigin resolves the dashboard origin (REQUIRED)
 * @param {boolean} [deps.allowOwnBlob] also allow a `blob:` URL of the app origin
 * @param {(msg: string) => void} [deps.log] diagnostic sink
 * @returns {(event: {preventDefault: () => void}, url: string) => void}
 */
function createNavigationGuard(deps) {
  if (!deps || typeof deps.getAppOrigin !== "function") {
    throw new Error("getAppOrigin is required");
  }
  const log = deps.log || (() => {});
  return function guardNavigation(event, url) {
    let allowed = false;
    try {
      const target = new URL(url);
      allowed = (WEB_SCHEMES.includes(target.protocol)
          || (deps.allowOwnBlob === true && ORIGIN_INHERITING_SCHEMES.includes(target.protocol)))
        && classifyNavigation(url, deps.getAppOrigin()) === "allow";
    } catch {
      allowed = false;
    }
    if (allowed) return;
    event.preventDefault();
    try {
      let origin = "unparseable";
      try { origin = new URL(url).origin; } catch { /* keep placeholder */ }
      log(`denied top-level navigation away from the app origin: ${String(origin).slice(0, 80)}`);
    } catch {
      /* a failing log sink must not undo the refusal */
    }
  };
}

// Turns a `will-navigate`-shaped `(event, url)` listener into a `will-redirect`
// listener that rules on main-frame redirects only. Iframe redirects are left
// alone, since an iframe's own load is not the window's document; an unknown
// frame counts as main.
function mainFrameRedirect(listener) {
  return function onRedirect(details) {
    if (details && details.isMainFrame === false) return;
    listener(details, details && details.url);
  };
}

// The `will-redirect` listener: the same exact-origin refusal for a main-frame
// server redirect, including main-process loads (which `will-navigate` never
// sees).
function createRedirectGuard(deps) {
  return mainFrameRedirect(createNavigationGuard(deps));
}

module.exports = {
  EXTERNAL_URLS,
  ORIGIN_INHERITING_SCHEMES,
  WEB_SCHEMES,
  classifyNavigation,
  createNavigationGuard,
  createRedirectGuard,
  createWindowOpenHandler,
  mainFrameRedirect,
  sendOpenFailed,
  isEditorLink,
  openExternalSafely,
};
