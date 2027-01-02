"use strict";

// The desktop agent's open_in_app in the shell (runtime/desktop-agent/open-in-app.js)
// and the route open it shares with an app window's "Open session"
// (dashboard-session.js `openDashboardRoute`): a route is checked again here, and nothing
// moves for a route or a window that cannot take it.

const { describe, it } = require("node:test");
const assert = require("node:assert/strict");

const { readFileSync } = require("node:fs");
const path = require("node:path");

const { dashboardWindowFor, openDashboardRoute } = require("../dashboard-session");
const { createOpenInApp, isDashboardRoute } = require("../runtime/desktop-agent/open-in-app");

const BASE = "http://127.0.0.1:7777";
const NOW = 1000;
const LIVE = "/chat?sid=chat-7";
const SESSION = { route: LIVE, expiresAt: NOW + 1 };
const PAGE = { route: "/settings", expiresAt: NOW + 1 };

function dashboardWindow({ url = `${BASE}/chat?token=t`, destroyed = false, minimized = false, loading = false } = {}) {
  const calls = [];
  const wc = {
    isDestroyed: () => false,
    getURL: () => url,
    isLoadingMainFrame: () => loading,
    send: (channel, route) => calls.push(["send", channel, route]),
  };
  return {
    calls,
    _mcView: { webContents: wc },
    isDestroyed: () => destroyed,
    isMinimized: () => minimized,
    restore: () => calls.push(["restore"]),
    show: () => calls.push(["show"]),
    focus: () => calls.push(["focus"]),
    once: () => {},
    off: () => {},
  };
}

describe("the route check", () => {
  it("takes a path inside the dashboard, a session's own included", () => {
    for (const route of [LIVE, "/chat?sid=a%3Ab", "/settings/agent?highlight=key%3Ax"]) {
      assert.equal(isDashboardRoute(route, BASE), true, route);
    }
  });

  it("refuses anything else", () => {
    for (const route of [
      undefined, 7, "", "chat", "//elsewhere/x",
      // Same host and port, but a network-path reference, never a dashboard path.
      "//127.0.0.1:7777/chat",
      "/a\\b", "/chat#x", "/chat\nx", "/api/sessions", "/api", "/api?x", "/" + "a".repeat(600),
    ]) {
      assert.equal(isDashboardRoute(route, BASE), false, String(route));
    }
    assert.equal(isDashboardRoute("/chat", "not a url"), false);
  });
});

describe("the open", () => {
  it("opens a session and a page as a route of the dashboard", () => {
    const seen = [];
    const win = {};
    const open = createOpenInApp({
      getWindow: () => win,
      base: BASE,
      openRoute: (...args) => seen.push(args) && true,
      surface: { tag: "surface" },
      now: () => NOW,
    });
    assert.equal(open(SESSION), true);
    assert.equal(open({ ...PAGE, route: "/capabilities?tab=crews" }), true);
    for (const bad of [{ ...PAGE, route: "//x" }, null, LIVE]) assert.equal(open(bad), false);
    assert.deepEqual(seen, [
      [win, BASE, LIVE, { tag: "surface" }],
      [win, BASE, "/capabilities?tab=crews", { tag: "surface" }],
    ]);
  });

  it("answers false when the window could not take it", () => {
    const open = createOpenInApp({
      getWindow: () => null,
      base: BASE,
      openRoute: openDashboardRoute,
      now: () => NOW,
    });
    assert.equal(open(SESSION), false);
    assert.equal(open(PAGE), false);
  });

  it("raises the real window on the session's chat route", () => {
    const win = dashboardWindow();
    const open = createOpenInApp({
      getWindow: () => win,
      base: BASE,
      openRoute: openDashboardRoute,
      now: () => NOW,
    });
    assert.equal(open(SESSION), true);
    assert.deepEqual(win.calls, [["show"], ["focus"], ["send", "navigate", LIVE]]);
  });
});

describe("the window an open goes to", () => {
  const OTHER = "http://127.0.0.1:8888/chat?token=t";
  const opener = (focused, main) => createOpenInApp({
    getWindow: () => dashboardWindowFor(
      // As window-lifecycle.js answers: the main window when none of ours is in front.
      { focusedDashboardWindow: () => focused || (main && !main.isDestroyed() ? main : undefined), getMainWindow: () => main },
      BASE,
    ),
    base: BASE,
    openRoute: openDashboardRoute,
    now: () => NOW,
  });
  const shown = (route) => [["show"], ["focus"], ["send", "navigate", route]];

  it("is the focused one while it shows this gateway's dashboard", () => {
    const [focused, main] = [dashboardWindow(), dashboardWindow()];
    assert.equal(opener(focused, main)(SESSION), true);
    assert.deepEqual(focused.calls, shown(LIVE));
    assert.deepEqual(main.calls, []);
  });

  it("is the main one when the window in front shows another gateway, or still loads", () => {
    for (const url of [OTHER, "file:///loading.html", ""]) {
      for (const [request, route] of [[SESSION, LIVE], [PAGE, "/settings"]]) {
        const [focused, main] = [dashboardWindow({ url }), dashboardWindow()];
        assert.equal(opener(focused, main)(request), true, url);
        assert.deepEqual(main.calls, shown(route));
        assert.deepEqual(focused.calls, []);
      }
    }
  });

  it("restores a minimised main window, and shows a hidden one or one on another Space where it is", () => {
    const minimized = dashboardWindow({ minimized: true });
    assert.equal(opener(null, minimized)(SESSION), true);
    assert.deepEqual(minimized.calls, [["restore"], ...shown(LIVE)]);
    // The close button hides it, and one on another Space is just not in view: `show` and
    // `focus` bring both back. The fake throws on any call that would move the window.
    const away = dashboardWindow();
    assert.equal(opener(dashboardWindow({ url: OTHER }), away)(SESSION), true);
    assert.deepEqual(away.calls, shown(LIVE));
  });

  it("moves nothing and answers false while the main window loads, shows another origin or is gone", () => {
    for (const main of [
      dashboardWindow({ url: "file:///loading.html" }),
      dashboardWindow({ loading: true }),
      dashboardWindow({ url: OTHER }),
      dashboardWindow({ destroyed: true }),
      null,
    ]) {
      for (const request of [SESSION, PAGE]) {
        const focused = dashboardWindow({ url: OTHER });
        assert.equal(opener(focused, main)(request), false);
        assert.deepEqual([...focused.calls, ...(main ? main.calls : [])], []);
      }
    }
  });

  it("is chosen by that one rule for the panel and the app windows", () => {
    const main = readFileSync(path.join(__dirname, "..", "main.js"), "utf8");
    assert.match(main, /createOpenInApp\(\{\s*getWindow: \(\) => dashboardWindowFor\(windows, BACKEND_URL\),/);
    assert.match(main, /openDashboardSession\(\s*dashboardWindowFor\(windows, BACKEND_URL\), BACKEND_URL,/);
    assert.match(
      main,
      /openDashboardRoute\(\s*dashboardWindowFor\(windows, BACKEND_URL\), BACKEND_URL, route, \{ \.\.\.SURFACE_APP, takesRoute \},/,
    );
  });
});

describe("a request past its end", () => {
  it("opens nothing, and neither does one without an end", () => {
    const win = dashboardWindow();
    const open = createOpenInApp({
      getWindow: () => win, base: BASE, openRoute: openDashboardRoute, now: () => NOW,
    });
    for (const expiresAt of [NOW, NOW - 1, undefined, "soon", NaN]) {
      assert.equal(open({ ...SESSION, expiresAt }), false, String(expiresAt));
      assert.equal(open({ ...PAGE, expiresAt }), false, String(expiresAt));
    }
    assert.deepEqual(win.calls, []);
  });
});

describe("the route open", () => {
  it("raises the dashboard and routes it", () => {
    const order = [];
    const win = dashboardWindow();
    const hooks = { showApp: () => order.push("showApp"), focusApp: () => order.push("focusApp") };
    assert.equal(openDashboardRoute(win, BASE, "/settings/about", hooks), true);
    assert.deepEqual(win.calls, [["show"], ["focus"], ["send", "navigate", "/settings/about"]]);
    assert.deepEqual(order, ["showApp", "focusApp"]);
  });

  it("moves nothing for a window that is not showing the dashboard", () => {
    for (const win of [
      dashboardWindow({ url: "https://example.com/" }),
      dashboardWindow({ url: "file:///loading.html" }),
      dashboardWindow({ destroyed: true }),
      { isDestroyed: () => false, _mcView: null },
      null,
    ]) {
      assert.equal(openDashboardRoute(win, BASE, "/settings"), false);
      if (win && win.calls) assert.deepEqual(win.calls, []);
    }
  });

  it("moves nothing until the page can take a route", () => {
    const win = dashboardWindow();
    const asked = [];
    let mounted = false;
    const hooks = { takesRoute: (contents) => { asked.push(contents); return mounted; } };
    assert.equal(openDashboardRoute(win, BASE, "/settings", hooks), false);
    assert.deepEqual(win.calls, []);
    mounted = true;
    assert.equal(openDashboardRoute(win, BASE, "/settings", hooks), true);
    assert.deepEqual(asked, [win._mcView.webContents, win._mcView.webContents]);
    const main = readFileSync(path.join(__dirname, "..", "main.js"), "utf8");
    assert.match(main, /takesRoute = installNavigateReady\(\{/);
    assert.match(main, /createOpenInApp\(\{[^}]*surface: \{ \.\.\.SURFACE_APP, takesRoute \}/);
  });

  it("refuses a route that is not an in-app path", () => {
    const win = dashboardWindow();
    for (const route of ["", "settings", "//host/x", 3, null]) {
      assert.equal(openDashboardRoute(win, BASE, route), false, String(route));
    }
    assert.deepEqual(win.calls, []);
  });
});
