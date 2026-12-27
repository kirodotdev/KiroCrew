"use strict";

/**
 * app-window-route.js: which dashboard address a hosted app window's page may
 * bring the dashboard to (`openRoute`, app-window-host.js).
 *
 * An address is refused when it picks an act itself, creates something or runs another
 * app's code. What every ordinary visit of a page does is no reason to refuse it: a press
 * on the same link in the main window does that too. A parameter this file does not know
 * refuses the whole address, so a forgotten one is a dead link and a log line, never the
 * wrong page.
 */

const { isDashboardRoute } = require("./runtime/desktop-agent/open-in-app");

/**
 * Each address a page may name, with the only query parameters it keeps, and those of
 * which it needs one. A parameter here only picks what the page shows.
 */
const PAGES = [
  [/^\/settings\/memory$/, ["highlight", "focus", "lesson", "store"]],
  [/^\/settings\/developer\/system$/, ["highlight", "plane"]],
  [/^\/settings(?:\/[A-Za-z0-9_-]+){0,3}$/, ["highlight", "tab", "sub", "section", "channel"]],
  [/^\/capabilities$/, ["tab", "server", "template", "crew", "pane"]],
  [/^\/mcp$/, ["view"]],
  [/^\/developer$/, ["tab"]],
  [/^\/apps(?:\/library|\/detail\/[a-z0-9-]+)?$/, []],
  // A bare chat address opens no chat in particular, and creates one when there is none.
  [/^\/chat$/, ["sid", "slot", "live", "msg", "mid", "history"], ["sid", "slot", "history"]],
  [/^\/chat\/[a-z0-9-]+$/, ["sid", "live", "msg", "mid"], ["sid"]],
  [/^\/artifacts$/, ["folder", "chat_folder", "touched_by"]],
  [/^\/artifacts\/(?!deploy$)[a-z0-9-]+$/, []],
  [/^\/crew-board$/, ["conductor"]],
  [/^\/projects$/, ["applied"]],
  [/^\/schedule$/, ["job", "tab"]],
  [/^\/notifications$/, ["note_key"]],
  [/^\/(?:channels|hooks|logs|session-dashboards|sessions|webhooks)$/, []],
];

/**
 * Parameters that act or fill in a form. The page is right without them, so they are left
 * out. `crew` and `crewSid` are not here: they name another crew's session, and a chat
 * address without them would open this computer's.
 */
const ACTS = new Set([
  "autoRun", "autoSend", "host", "name", "new", "newSession", "port", "prefill", "setup", "token",
]);

/** A section of a page: one plain name. */
const FRAGMENT_RE = /^#[A-Za-z0-9_-]{1,64}$/;
const LOGGED_NAME_RE = /^[A-Za-z0-9_-]{1,40}$/;

/**
 * The address to open for *raw*, or why it is not one a page may name.
 *
 * @param {unknown} raw what the page sent
 * @param {string} base the gateway's URL
 * @returns {{route: string} | {refused: string}} `refused` is for the log: it names a
 *   parameter, never a value.
 */
function appWindowRoute(raw, base) {
  const cut = typeof raw === "string" ? raw.indexOf("#") : -1;
  const address = cut < 0 ? raw : raw.slice(0, cut);
  const fragment = cut < 0 ? "" : raw.slice(cut);
  if (!isDashboardRoute(address, base)) return { refused: "not a dashboard address" };
  if (fragment && !FRAGMENT_RE.test(fragment)) return { refused: "its fragment is not a plain name" };
  // Resolved first, so `/artifacts/../go/x` is judged as the page it lands on.
  const { pathname, searchParams } = new URL(address, base);
  const page = PAGES.find(([path]) => path.test(pathname));
  if (!page) return { refused: "not a listed page" };
  const [, params, needed] = page;
  const unknown = [...searchParams.keys()].find((name) => !params.includes(name) && !ACTS.has(name));
  if (unknown !== undefined) {
    return { refused: `unknown parameter ${LOGGED_NAME_RE.test(unknown) ? unknown : "(not a plain name)"}` };
  }
  if (needed && !needed.some((name) => searchParams.get(name))) return { refused: `needs ${needed.join(" or ")}` };
  const query = params
    .filter((name) => searchParams.get(name))
    .map((name) => `${name}=${encodeURIComponent(searchParams.get(name))}`)
    .join("&");
  return { route: `${pathname}${query && `?${query}`}${fragment}` };
}

module.exports = { appWindowRoute };
