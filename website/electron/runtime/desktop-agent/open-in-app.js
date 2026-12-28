"use strict";

// The desktop agent's `open_in_app`: bring the main window up on a session or a
// dashboard page, at the panel's request (ipc.js `desktop-agent:open-in-app`).
//
// The gateway names a route: a page of the dashboard's location index, or a session the
// owner's sidebar lists (`/chat?sid=<key>`). The panel passes it on. The gateway says
// again that it may show when its turn comes (run-stop.js `mayOpen`), and the shell checks
// the route here and opens it (dashboard-session.js), so nothing new is drawn: the window
// comes forward on a screen it already has. It sends nothing to a session and changes no
// setting.

const ROUTE_MAX_CHARS = 512;

/**
 * Whether *route* is a path inside the dashboard at *base*: absolute, never
 * "//host", no backslash, fragment or control character, not an API path, and
 * still on the dashboard's origin once resolved against it.
 */
function isDashboardRoute(route, base) {
  if (typeof route !== "string" || route.length > ROUTE_MAX_CHARS) return false;
  if (!route.startsWith("/") || route.startsWith("//")) return false;
  for (const ch of route) {
    const code = ch.codePointAt(0);
    if (ch === "\\" || ch === "#" || code < 0x20 || code === 0x7f) return false;
  }
  if (route === "/api" || route.startsWith("/api/") || route.startsWith("/api?")) return false;
  try {
    const origin = new URL(base).origin;
    return new URL(route, base).origin === origin;
  } catch {
    return false;
  }
}

/**
 * The shell's open for the panel: answers true once the window came forward on the
 * route, false for a route it refused, a request past its end (the gateway has
 * already told the agent that nothing answered) or a window that could not take it.
 *
 * @param {object} deps
 * @param {() => object|null} deps.getWindow the dashboard window to raise
 * @param {string} deps.base the backend URL
 * @param {Function} deps.openRoute dashboard-session.js `openDashboardRoute`
 * @param {{ showApp?: () => void, focusApp?: () => void }} [deps.surface]
 * @param {() => number} [deps.now] epoch milliseconds, the clock of `request.expiresAt`
 * @returns {(request: unknown) => boolean}
 */
function createOpenInApp({ getWindow, base, openRoute, surface = {}, now = Date.now }) {
  return (request) => {
    const { route, expiresAt } = request && typeof request === "object" ? request : {};
    if (!isDashboardRoute(route, base) || !(expiresAt > now())) return false;
    return openRoute(getWindow(), base, route, surface) === true;
  };
}

module.exports = { createOpenInApp, isDashboardRoute };
