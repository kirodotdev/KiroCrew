"use strict";

/**
 * app-window-route.js: which dashboard address a hosted app window's page may
 * bring the dashboard to (`openRoute`, app-window-host.js).
 *
 * An address is refused when it picks an act itself, creates something or runs another
 * app's code. What every ordinary visit of a page does is no reason to refuse it: a press
 * on the same link in the main window does that too.
 */

const { isDashboardRoute } = require("./runtime/desktop-agent/open-in-app");

/** Each address a page may name, with the only query parameters it keeps. */
const PAGES = [
  [/^\/settings(?:\/[A-Za-z0-9_-]+){0,2}$/, ["highlight"]],
  [/^\/capabilities$/, ["tab", "server", "template"]],
  [/^\/developer$/, ["tab"]],
  [/^\/apps(?:\/detail\/[a-z0-9-]+)?$/, []],
  [/^\/chat$/, ["sid", "history"]],
  [/^\/artifacts$/, ["chat_folder", "touched_by"]],
  [/^\/artifacts\/(?!deploy$)[a-z0-9-]+$/, []],
  [/^\/crew-board$/, ["conductor"]],
  [/^\/projects$/, ["applied"]],
  [/^\/(?:channels|hooks|logs|notifications|schedule|session-dashboards|sessions|webhooks)$/, []],
];

/**
 * The address to open for *raw*, or null when it is not one a page may name.
 *
 * @param {unknown} raw what the page sent
 * @param {string} base the gateway's URL
 * @returns {string|null}
 */
function appWindowRoute(raw, base) {
  if (!isDashboardRoute(raw, base)) return null;
  // Resolved first, so `/artifacts/../go/x` is judged as the page it lands on.
  const { pathname, searchParams } = new URL(raw, base);
  const page = PAGES.find(([path]) => path.test(pathname));
  if (!page) return null;
  // Any other parameter is left out: it may be one that acts.
  const query = page[1]
    .filter((name) => searchParams.get(name))
    .map((name) => `${name}=${encodeURIComponent(searchParams.get(name))}`)
    .join("&");
  // A bare chat address opens no chat in particular, and creates one when there is none.
  if (pathname === "/chat" && !query) return null;
  return query ? `${pathname}?${query}` : pathname;
}

module.exports = { appWindowRoute };
