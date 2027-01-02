const { readFileSync: readSource } = require("./source-with-owners");
const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { EventEmitter } = require("node:events");
const { DESKTOP_AGENT_PREVIEW_ROUTE } = require("../deep-link");
const { createDeepLinkHandler, installDeepLinks, installNavigateReady } = require("../deep-link-handler");

function fakeDeliver(accepts = { value: true }) {
  const calls = [];
  const fn = (route) => {
    calls.push(route);
    return accepts.value;
  };
  return { fn, calls };
}

describe("createDeepLinkHandler", () => {
  it("applies a session link at once when the current document has acked", () => {
    const { fn, calls } = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: fn });
    h.navigateReady();
    assert.equal(h.handleUrl("kirocrew://chat?sid=cos-quick-chat"), true);
    assert.deepEqual(calls, ["/chat?sid=cos-quick-chat"]);
    assert.equal(h.pending(), null);
  });

  it("a link flushed before the ack stays pending and is not delivered", () => {
    const { fn, calls } = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: fn });
    assert.equal(h.handleUrl("kirocrew://chat?sid=a"), false);
    assert.equal(h.pending(), "/chat?sid=a");
    // A flush with no ack (what `did-finish-load` would have done) keeps it.
    assert.equal(h.flushPending(), false);
    assert.equal(h.pending(), "/chat?sid=a");
    assert.deepEqual(calls, [], "nothing is sent before the listener exists");
  });

  it("the ack flushes a held link exactly once", () => {
    const { fn, calls } = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: fn });
    h.handleUrl("kirocrew://chat?sid=a");
    assert.equal(h.navigateReady(), true);
    assert.equal(h.pending(), null);
    assert.equal(h.flushPending(), false);
    assert.equal(h.navigateReady(), false, "a repeated ack has nothing left to send");
    assert.deepEqual(calls, ["/chat?sid=a"]);
  });

  it("a new main-frame navigation re-arms the wait", () => {
    const { fn, calls } = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: fn });
    h.navigateReady();
    h.navigationStarted();
    assert.equal(h.handleUrl("kirocrew://chat?sid=b"), false);
    assert.equal(h.flushPending(), false);
    assert.deepEqual(calls, []);
    assert.equal(h.navigateReady(), true);
    assert.deepEqual(calls, ["/chat?sid=b"]);
  });

  it("an app detail link is held and flushed exactly like a session link", () => {
    const { fn, calls } = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: fn });
    assert.equal(h.handleUrl("kirocrew://apps/detail/keeb-crew"), false);
    assert.equal(h.pending(), "/apps/detail/keeb-crew");
    assert.equal(h.navigateReady(), true);
    assert.deepEqual(calls, ["/apps/detail/keeb-crew"]);
    assert.equal(h.pending(), null);
  });

  it("a Bots page link is held and flushed exactly like a session link", () => {
    const { fn, calls } = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: fn });
    assert.equal(h.handleUrl("kirocrew://members?member=Code%20Reviewer"), false);
    assert.equal(h.pending(), "/members?member=Code%20Reviewer");
    assert.equal(h.navigateReady(), true);
    assert.deepEqual(calls, ["/members?member=Code%20Reviewer"]);
    assert.equal(h.pending(), null);
  });

  it("an acked document that cannot take the route keeps the link held", () => {
    // e.g. the ack came from a page that is not the dashboard origin.
    const accepts = { value: false };
    const { fn, calls } = fakeDeliver(accepts);
    const h = createDeepLinkHandler({ deliver: fn });
    h.navigateReady();
    assert.equal(h.handleUrl("kirocrew://chat?sid=c"), false);
    assert.equal(h.pending(), "/chat?sid=c");
    accepts.value = true;
    h.navigationStarted();
    assert.equal(h.navigateReady(), true);
    assert.deepEqual(calls, ["/chat?sid=c", "/chat?sid=c"]);
    assert.equal(h.pending(), null);
  });

  it("a later link replaces a held one", () => {
    const { fn } = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: fn });
    h.handleUrl("kirocrew://chat?sid=first");
    h.handleUrl("kirocrew://chat?sid=second");
    assert.equal(h.pending(), "/chat?sid=second");
  });

  it("a bare kirocrew:// raises at once, before any ack, and supersedes a held link", () => {
    const { fn, calls } = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: fn });
    h.handleUrl("kirocrew://chat?sid=held");
    assert.equal(h.handleUrl("kirocrew://"), true);
    assert.deepEqual(calls, [""]);
    assert.equal(h.pending(), null);
  });

  it("a refused URL opens nothing and holds nothing, and the log names the reason not the payload", () => {
    const { fn, calls } = fakeDeliver();
    const logs = [];
    const h = createDeepLinkHandler({ deliver: fn, log: (m) => logs.push(m) });
    h.navigateReady();
    const payload = "kirocrew://chat?sid=x&token=SECRETVALUE";
    assert.equal(h.handleUrl(payload), false);
    assert.deepEqual(calls, []);
    assert.equal(h.pending(), null);
    assert.equal(logs.length, 1);
    assert.match(logs[0], /unknown query parameter/);
    assert.ok(!logs[0].includes("SECRETVALUE"));
  });

  it("an applied link logs its route kind and nothing the link carried", () => {
    const links = [
      ["kirocrew://", "bare"],
      ["kirocrew://chat?sid=cos-quick-chat", "chat"],
      ["kirocrew://chat?crew=lab-box&sid=chat-3-1785870239", "chat"],
      ["kirocrew://apps/detail/keeb-crew", "apps"],
      ["kirocrew://remote-crew/add?host=devbox&user=pat&port=5480&name=Lab", "settings"],
      ["kirocrew://members?member=Code%20Reviewer", "members"],
      ["kirocrew://connect/demo?n=NONCEVALUE123456", "connect"],
    ];
    for (const [url, kind] of links) {
      const logs = [];
      const h = createDeepLinkHandler({ deliver: fakeDeliver().fn, log: (m) => logs.push(m) });
      h.navigateReady();
      assert.equal(h.handleUrl(url), true, url);
      assert.deepEqual(logs, [`deep link: applied route kind=${kind}`], url);
    }
  });

  it("a held link logs the hold, then the applied line once the dashboard acks", () => {
    const logs = [];
    const h = createDeepLinkHandler({ deliver: fakeDeliver().fn, log: (m) => logs.push(m) });
    h.handleUrl("kirocrew://chat?sid=held");
    assert.deepEqual(logs, ["deep link: dashboard not ready, holding route kind=chat"]);
    h.navigateReady();
    assert.deepEqual(logs.slice(1), ["deep link: applied route kind=chat"]);
  });

  it("a held link's log line carries no value the link carried", () => {
    const logs = [];
    const h = createDeepLinkHandler({ deliver: fakeDeliver().fn, log: (m) => logs.push(m) });
    h.handleUrl("kirocrew://connect/demo?n=NONCEVALUE123456");
    assert.deepEqual(logs, ["deep link: dashboard not ready, holding route kind=connect"]);
    assert.ok(!logs.join("\n").includes("NONCEVALUE123456"));
  });

  it("a link no window took writes no applied line", () => {
    const logs = [];
    const h = createDeepLinkHandler({ deliver: fakeDeliver({ value: false }).fn, log: (m) => logs.push(m) });
    h.navigateReady();
    assert.equal(h.handleUrl("kirocrew://"), false);
    assert.deepEqual(logs, []);
    h.handleUrl("kirocrew://chat?sid=c");
    assert.equal(logs.length, 1);
    assert.match(logs[0], /holding route/);
  });

  it("handleArgv ignores an argv without a link", () => {
    const { fn, calls } = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: fn });
    h.navigateReady();
    assert.equal(h.handleArgv(["bin", "--flag"]), false);
    assert.equal(h.handleArgv(["bin", "kirocrew://chat?sid=warm"]), true);
    assert.deepEqual(calls, ["/chat?sid=warm"]);
  });

  it("a cold-start argv link is held until the dashboard acks", () => {
    // Windows/Linux: the URL that launched the first instance is in its own
    // process.argv, read before any window exists.
    const { fn, calls } = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: fn });
    assert.equal(h.handleArgv(["C:\\Program Files\\KiroCrew\\KiroCrew.exe", "kirocrew://chat?sid=cold"]), false);
    assert.equal(h.pending(), "/chat?sid=cold");
    assert.deepEqual(calls, []);
    h.navigateReady();
    assert.deepEqual(calls, ["/chat?sid=cold"]);
    assert.equal(h.pending(), null);
  });
});

describe("createDeepLinkHandler: the Ask app's link", () => {
  /** A desktop agent whose `ask` answers *shows* (or throws it, when it is an Error),
   *  and whose `askAppQuit` throws *quitThrows* when it is an Error. */
  function fakeAgent(shows = true, quitThrows = null) {
    const calls = [];
    return {
      calls,
      ask: () => {
        calls.push("ask");
        if (shows instanceof Error) throw shows;
        return shows;
      },
      askAppQuit: () => {
        calls.push("quit");
        if (quitThrows instanceof Error) throw quitThrows;
      },
      previewOff: () => false,
      reread: async () => { calls.push("reread"); },
    };
  }
  /** Lets the read an ask waits for answer. */
  const settled = () => new Promise((resolve) => setImmediate(resolve));

  it("holds ask until the agent is ready, then shows the panel and raises no window", () => {
    const { fn, calls } = fakeDeliver();
    const agent = fakeAgent();
    const logs = [];
    const h = createDeepLinkHandler({ deliver: fn, desktopAgent: agent, log: (m) => logs.push(m) });
    h.navigateReady();
    assert.equal(h.handleUrl("kirocrew://ask"), false);
    assert.deepEqual(agent.calls, [], "the agent has not read whether it is offered yet");
    assert.equal(h.desktopAgentReady(), true);
    assert.deepEqual(agent.calls, ["ask"]);
    assert.equal(h.desktopAgentReady(), false, "applied once");
    assert.deepEqual(agent.calls, ["ask"]);
    assert.deepEqual(calls, [], "no dashboard window is raised or navigated");
    assert.deepEqual(logs, ["deep link: desktop agent not ready, holding kind=ask", "deep link: applied desktop agent kind=ask"]);
  });

  it("hands ask the app in front as the link arrived, read once, also for a held ask", async () => {
    const reads = [];
    const agent = { requests: [], ask: (request) => (agent.requests.push(request), true), reread: async () => {} };
    const frontApp = () => {
      reads.push(reads.length);
      return Promise.resolve(`ASN:0x0-0x${reads.length}:`);
    };
    const held = createDeepLinkHandler({ deliver: fakeDeliver().fn, desktopAgent: agent, frontApp });
    assert.equal(held.handleUrl("kirocrew://ask"), false);
    assert.equal(reads.length, 1, "read as the link arrives, before the agent is ready");
    assert.equal(held.desktopAgentReady(), true);
    assert.equal(reads.length, 1, "not read again when the held ask shows");
    assert.equal(await agent.requests[0].front, "ASN:0x0-0x1:");

    const ready = createDeepLinkHandler({ deliver: fakeDeliver().fn, desktopAgent: agent, frontApp });
    ready.desktopAgentReady();
    ready.handleUrl("kirocrew://ask");
    await settled();
    assert.equal(await agent.requests[1].front, "ASN:0x0-0x2:");
    assert.equal(reads.length, 2);

    ready.handleUrl("kirocrew://chat?sid=s-1");
    assert.equal(reads.length, 2, "a session link reads no front app");
  });

  it("once the agent is ready, ask has the gateway asked again and shows the panel", async () => {
    const { fn, calls } = fakeDeliver();
    const agent = fakeAgent();
    const h = createDeepLinkHandler({ deliver: fn, desktopAgent: agent });
    h.desktopAgentReady();
    assert.equal(h.handleUrl("kirocrew://ask"), true, "taken: the dashboard is not raised for it");
    await settled();
    assert.deepEqual(agent.calls, ["reread", "ask"]);
    assert.deepEqual(calls, []);
  });

  it("ask opens the agent's setup page when the agent is not offered", async () => {
    for (const shows of [false, null, "yes", new Error("panel gone")]) {
      const { fn, calls } = fakeDeliver();
      const h = createDeepLinkHandler({ deliver: fn, desktopAgent: fakeAgent(shows) });
      h.desktopAgentReady();
      assert.equal(h.handleUrl("kirocrew://ask"), true, String(shows));
      await settled();
      assert.equal(h.pending(), "/settings/computer-use", "held for the dashboard like any route");
      assert.equal(h.navigateReady(), true);
      assert.deepEqual(calls, ["/settings/computer-use"]);
    }
  });

  it("an ask has the gateway asked again first, and what it answers now decides, whatever was read before", async () => {
    for (const [now, route] of [["off", DESKTOP_AGENT_PREVIEW_ROUTE], ["on", null], [new Error("gateway away"), "/settings/computer-use"]]) {
      const { fn, calls } = fakeDeliver();
      let answer = now instanceof Error ? "" : now === "off" ? "on" : "off";
      const agent = {
        ...fakeAgent(),
        ask: () => answer === "on",
        previewOff: () => answer === "off",
        reread: async () => { if (now instanceof Error) throw now; answer = now; },
      };
      const h = createDeepLinkHandler({ deliver: fn, desktopAgent: agent });
      h.navigateReady();
      h.desktopAgentReady();
      h.handleUrl("kirocrew://ask");
      assert.deepEqual(calls, [], "nothing opens before the answer");
      await settled();
      assert.deepEqual(calls, route === null ? [] : [route], String(now));
    }
  });

  it("a session link that comes while an ask waits for that answer takes its place", async () => {
    const { fn, calls } = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: fn, desktopAgent: fakeAgent(false) });
    h.navigateReady();
    h.desktopAgentReady();
    h.handleUrl("kirocrew://ask");
    h.handleUrl("kirocrew://chat?sid=s-1");
    const opened = [...calls];
    await settled();
    assert.equal(opened.length, 1);
    assert.deepEqual(calls, opened);
  });

  it("ask opens the feature preview's switch while that is off, held or not", async () => {
    for (const held of [true, false]) {
      const { fn, calls } = fakeDeliver();
      const agent = { ...fakeAgent(false), previewOff: () => true };
      const h = createDeepLinkHandler({ deliver: fn, desktopAgent: agent });
      h.navigateReady();
      if (!held) h.desktopAgentReady();
      h.handleUrl("kirocrew://ask");
      if (held) h.desktopAgentReady();
      await settled();
      assert.deepEqual(calls, [DESKTOP_AGENT_PREVIEW_ROUTE], String(held));
    }
    assert.equal(DESKTOP_AGENT_PREVIEW_ROUTE, "/settings/developer/feature-previews?highlight=developer.ask-kiro-crew");
  });

  it("without a desktop agent, ask opens the setup page", () => {
    const { fn, calls } = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: fn });
    h.navigateReady();
    assert.equal(h.handleUrl("kirocrew://ask"), true);
    assert.deepEqual(calls, ["/settings/computer-use"]);
  });

  it("ask/close is refused: it reaches neither the agent nor the dashboard, and keeps a held ask", () => {
    const { fn, calls } = fakeDeliver();
    const agent = fakeAgent();
    const logs = [];
    const h = createDeepLinkHandler({ deliver: fn, desktopAgent: agent, log: (m) => logs.push(m) });
    h.navigateReady();
    h.handleUrl("kirocrew://ask");
    assert.equal(h.handleUrl("kirocrew://ask/close"), false);
    assert.ok(logs.includes("deep link refused (unknown route); length=20"), logs.join("\n"));
    assert.deepEqual(agent.calls, []);
    assert.equal(h.desktopAgentReady(), true, "the held ask still shows the panel");
    assert.deepEqual(agent.calls, ["ask"]);
    assert.deepEqual(calls, []);
  });

  it("ask/quit goes to the agent at once, ready or not, opens no route and keeps a held ask and route", () => {
    const { fn, calls } = fakeDeliver();
    const agent = fakeAgent();
    const logs = [];
    const h = createDeepLinkHandler({ deliver: fn, desktopAgent: agent, log: (m) => logs.push(m) });
    h.handleUrl("kirocrew://ask");
    assert.equal(h.handleUrl("kirocrew://ask/quit"), true, "applied before the agent is ready");
    assert.deepEqual(agent.calls, ["quit"]);
    assert.ok(logs.includes("deep link: applied desktop agent kind=ask-quit"), logs.join("\n"));
    assert.equal(h.desktopAgentReady(), true, "the held ask is left as it is");
    assert.deepEqual(agent.calls, ["quit", "ask"]);
    assert.equal(h.handleUrl("kirocrew://ask/quit"), true);
    assert.deepEqual(agent.calls, ["quit", "ask", "quit"]);

    h.handleUrl("kirocrew://chat?sid=s-1");
    h.handleUrl("kirocrew://ask/quit");
    assert.equal(h.pending(), "/chat?sid=s-1", "a held route is left as it is");
    assert.equal(h.navigateReady(), true);
    assert.deepEqual(calls, ["/chat?sid=s-1"], "the quit raised and navigated no window");
  });

  it("ask/quit with no agent, or an agent that throws, opens nothing and logs no payload", () => {
    for (const desktopAgent of [undefined, fakeAgent(true, new Error("panel gone"))]) {
      const { fn, calls } = fakeDeliver();
      const logs = [];
      const h = createDeepLinkHandler({ deliver: fn, desktopAgent, log: (m) => logs.push(m) });
      h.navigateReady();
      assert.equal(h.handleUrl("kirocrew://ask/quit"), true);
      assert.deepEqual(calls, []);
      assert.equal(h.pending(), null);
      if (desktopAgent) assert.ok(logs.includes("deep link: desktop agent quit failed: panel gone"), logs.join("\n"));
    }
  });

  it("the latest link wins between a held route and a held ask", () => {
    const agent = fakeAgent();
    const routes = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: routes.fn, desktopAgent: agent });
    h.handleUrl("kirocrew://chat?sid=first");
    h.handleUrl("kirocrew://ask");
    assert.equal(h.pending(), null, "the ask replaced the held session link");
    h.desktopAgentReady();
    h.navigateReady();
    assert.deepEqual(routes.calls, []);
    assert.deepEqual(agent.calls, ["ask"]);

    const later = fakeAgent();
    const h2 = createDeepLinkHandler({ deliver: fakeDeliver().fn, desktopAgent: later });
    h2.handleUrl("kirocrew://ask");
    h2.handleUrl("kirocrew://chat?sid=second");
    assert.equal(h2.desktopAgentReady(), false, "the session link replaced the held ask");
    assert.deepEqual(later.calls, []);
    assert.equal(h2.pending(), "/chat?sid=second");
  });

  it("askLaunch is true only when the link the app was launched with was ask", () => {
    // [links before `ready`, links after it, askLaunch]
    const cases = [
      [["kirocrew://ask"], [], true],
      [["kirocrew://ask?x=1", "kirocrew://ask"], [], true],
      [["kirocrew://ask", "kirocrew://chat?sid=k"], [], true],
      [["kirocrew://ask"], ["kirocrew://chat?sid=k"], true],
      [["kirocrew://chat?sid=k", "kirocrew://ask"], [], false],
      [["kirocrew://"], [], false],
      [[], [], false],
      // A launch with no link that then waits (a start-time update apply, the
      // move-to-Applications offer) while the person clicks the Ask app: that
      // ask reached an app already starting to show its window.
      [[], ["kirocrew://ask"], false],
      [["kirocrew://"], ["kirocrew://ask"], false],
      // A bare link asks for the dashboard window, before or after `ready`:
      // a window this launch has not built yet is built shown, and a later ask
      // does not hide it again.
      [["kirocrew://ask", "kirocrew://"], [], false],
      [["kirocrew://ask"], ["kirocrew://"], false],
      [["kirocrew://ask", "kirocrew://", "kirocrew://ask"], [], false],
      // The Ask app's Quit is no ask: a launch it started builds its window shown.
      [["kirocrew://ask/quit"], [], false],
      [["kirocrew://ask/quit", "kirocrew://ask"], [], false],
      [["kirocrew://ask", "kirocrew://ask/quit"], [], true],
    ];
    for (const [before, after, expected] of cases) {
      const h = createDeepLinkHandler({ deliver: fakeDeliver().fn, desktopAgent: fakeAgent() });
      for (const link of before) h.handleUrl(link);
      h.launchEnded();
      for (const link of after) h.handleUrl(link);
      assert.equal(h.askLaunch(), expected, `${before.join(" then ")} | ready | ${after.join(" then ")}`);
    }
  });
});

describe("installNavigateReady", () => {
  function harness() {
    const app = new EventEmitter();
    const ipcMain = new EventEmitter();
    const dashboard = new EventEmitter();
    const other = new EventEmitter();
    const { fn, calls } = fakeDeliver();
    const handler = createDeepLinkHandler({ deliver: fn });
    const takesRoute = installNavigateReady({ app, ipcMain, handler, isDashboardContents: (c) => c === dashboard });
    app.emit("web-contents-created", {}, dashboard);
    app.emit("web-contents-created", {}, other);
    return { ipcMain, dashboard, other, handler, calls, takesRoute };
  }

  it("answers for any window's document from its ack until another one commits", () => {
    const { ipcMain, dashboard, other, takesRoute } = harness();
    assert.equal(takesRoute(other), false);
    ipcMain.emit("navigate-ready", { sender: other });
    // A download starts a navigation and commits none.
    other.emit("did-start-navigation", {}, "http://localhost:5476/file", false, true);
    assert.deepEqual([takesRoute(other), takesRoute(dashboard)], [true, false]);
    other.emit("did-navigate", {}, "http://localhost:5476/");
    assert.equal(takesRoute(other), false);
  });

  it("counts navigate-ready only from the dashboard view", () => {
    const { ipcMain, dashboard, other, handler, calls } = harness();
    handler.handleUrl("kirocrew://chat?sid=k");
    ipcMain.emit("navigate-ready", { sender: other });
    assert.deepEqual(calls, [], "another renderer's ack is ignored");
    ipcMain.emit("navigate-ready", { sender: dashboard });
    assert.deepEqual(calls, ["/chat?sid=k"]);
  });

  it("a main-frame cross-document navigation on the dashboard re-arms the wait", () => {
    const { ipcMain, dashboard, other, handler, calls } = harness();
    ipcMain.emit("navigate-ready", { sender: dashboard });
    // (event, url, isInPlace, isMainFrame)
    dashboard.emit("did-start-navigation", {}, "http://localhost:5476/chat", true, true);
    dashboard.emit("did-start-navigation", {}, "http://localhost:5476/pane", false, false);
    other.emit("did-start-navigation", {}, "http://localhost:5476/", false, true);
    assert.equal(handler.handleUrl("kirocrew://chat?sid=a"), true, "same-document, subframe and other views keep the ack");
    dashboard.emit("did-start-navigation", {}, "http://localhost:5476/?token=t", false, true);
    assert.equal(handler.handleUrl("kirocrew://chat?sid=b"), false, "a new document must ack again");
    ipcMain.emit("navigate-ready", { sender: dashboard });
    assert.deepEqual(calls, ["/chat?sid=a", "/chat?sid=b"]);
  });
});

describe("installNavigateReady for a page that is ahead of its gateway", () => {
  /** A page whose gateway serves it once `settle(true)`, and is given up with `settle(false)`. */
  function early() {
    let settle;
    let waiting = new Promise((resolve) => {
      settle = async (served) => { waiting = undefined; resolve(served); await new Promise(setImmediate); };
    });
    const app = new EventEmitter();
    const ipcMain = new EventEmitter();
    const dashboard = new EventEmitter();
    const { fn, calls } = fakeDeliver();
    const handler = createDeepLinkHandler({ deliver: fn });
    installNavigateReady({
      app, ipcMain, handler, isDashboardContents: (c) => c === dashboard, whenGatewayServes: () => waiting,
    });
    app.emit("web-contents-created", {}, dashboard);
    handler.handleUrl("kirocrew://members");
    return {
      handler,
      calls,
      settle,
      ack: () => ipcMain.emit("navigate-ready", { sender: dashboard }),
      navigates: () => dashboard.emit("did-start-navigation", {}, "http://localhost:5476/", false, true),
    };
  }

  it("gives it a held link once its gateway serves", async () => {
    const page = early();
    page.ack();
    await new Promise(setImmediate);
    assert.deepEqual(page.calls, []);
    await page.settle(true);
    assert.deepEqual(page.calls, ["/members"]);
  });

  it("keeps the link for the next page when this one is given up", async () => {
    const page = early();
    page.ack();
    await page.settle(false);
    assert.deepEqual([page.calls, page.handler.pending()], [[], "/members"]);
    page.navigates();
    page.ack();
    await new Promise(setImmediate);
    assert.deepEqual(page.calls, ["/members"]);
  });

  it("does not count the ack of a document that was replaced while it waited", async () => {
    const page = early();
    page.ack();
    page.navigates();
    await page.settle(true);
    assert.deepEqual(page.calls, []);
    page.ack();
    await new Promise(setImmediate);
    assert.deepEqual(page.calls, ["/members"]);
  });
});

describe("installDeepLinks", () => {
  function fakeApp({ registerResult = true, throws = false } = {}) {
    const app = new EventEmitter();
    app.registeredSchemes = [];
    app.registerCalls = [];
    app.setAsDefaultProtocolClient = (...args) => {
      if (throws) throw new Error("boom");
      app.registeredSchemes.push(args[0]);
      app.registerCalls.push(args);
      return registerResult;
    };
    return app;
  }

  it("registers the scheme and routes open-url on macOS", () => {
    const app = fakeApp();
    const { fn, calls } = fakeDeliver();
    const handler = createDeepLinkHandler({ deliver: fn });
    handler.navigateReady();
    const { registered } = installDeepLinks({ app, handler, platform: "darwin", defaultApp: false });
    assert.equal(registered, true);
    assert.deepEqual(app.registeredSchemes, ["kirocrew"]);
    let prevented = false;
    app.emit("open-url", { preventDefault: () => (prevented = true) }, "kirocrew://chat?sid=k");
    assert.equal(prevented, true);
    assert.deepEqual(calls, ["/chat?sid=k"]);
  });

  it("does not listen for open-url off macOS, and never attaches second-instance (main.js owns it)", () => {
    const app = fakeApp();
    const handler = createDeepLinkHandler({ deliver: () => true });
    installDeepLinks({ app, handler, platform: "win32" });
    assert.equal(app.listenerCount("open-url"), 0);
    assert.equal(app.listenerCount("second-instance"), 0);
    installDeepLinks({ app, handler, platform: "darwin" });
    assert.equal(app.listenerCount("second-instance"), 0);
  });

  it("a failed or throwing registration is logged and degraded, never thrown", () => {
    const logs = [];
    const handler = createDeepLinkHandler({ deliver: () => true });
    const r1 = installDeepLinks({ app: fakeApp({ registerResult: false }), handler, log: (m) => logs.push(m), platform: "linux", defaultApp: false });
    assert.equal(r1.registered, false);
    const r2 = installDeepLinks({ app: fakeApp({ throws: true }), handler, log: (m) => logs.push(m), platform: "linux", defaultApp: false });
    assert.equal(r2.registered, false);
    assert.equal(logs.length, 3);
  });

  it("registers the scheme when this is not a dev run", () => {
    const app = fakeApp();
    const logs = [];
    const handler = createDeepLinkHandler({ deliver: () => true });
    const { registered } = installDeepLinks({ app, handler, log: (m) => logs.push(m), platform: "win32", defaultApp: false });
    assert.equal(registered, true);
    assert.deepEqual(app.registeredSchemes, ["kirocrew"]);
    assert.deepEqual(logs, []);
  });

  it("ends the launch at ready: only an open-url before it is the link the app was launched with", () => {
    const launched = fakeApp();
    const h = createDeepLinkHandler({ deliver: () => true, desktopAgent: { ask: () => true } });
    installDeepLinks({ app: launched, handler: h, platform: "darwin", defaultApp: false });
    launched.emit("open-url", { preventDefault() {} }, "kirocrew://ask");
    launched.emit("ready");
    assert.equal(h.askLaunch(), true);

    const started = fakeApp();
    const later = createDeepLinkHandler({ deliver: () => true, desktopAgent: { ask: () => true } });
    installDeepLinks({ app: started, handler: later, platform: "darwin", defaultApp: false });
    started.emit("ready");
    started.emit("open-url", { preventDefault() {} }, "kirocrew://ask");
    assert.equal(later.askLaunch(), false, "an ask after ready reached a launch that was already under way");

    const ready = fakeApp();
    ready.isReady = () => true;
    const late = createDeepLinkHandler({ deliver: () => true, desktopAgent: { ask: () => true } });
    installDeepLinks({ app: ready, handler: late, platform: "darwin", defaultApp: false });
    ready.emit("open-url", { preventDefault() {} }, "kirocrew://ask");
    assert.equal(late.askLaunch(), false, "installed after ready, no link is a launch link");
  });

  it("on Windows registers the binary with -- before the link, so link text after it is no switch", () => {
    const app = fakeApp();
    const handler = createDeepLinkHandler({ deliver: () => true });
    const execPath = "C:\\Program Files\\KiroCrew\\KiroCrew.exe";
    const { registered } = installDeepLinks({ app, handler, platform: "win32", defaultApp: false, execPath });
    assert.equal(registered, true);
    assert.deepEqual(app.registerCalls, [["kirocrew", execPath, ["--"]]]);
  });

  it("macOS and Linux keep the one-argument registration call", () => {
    for (const platform of ["darwin", "linux"]) {
      const app = fakeApp();
      const handler = createDeepLinkHandler({ deliver: () => true });
      installDeepLinks({ app, handler, platform, defaultApp: false, execPath: "/opt/KiroCrew/kirocrew" });
      assert.deepEqual(app.registerCalls, [["kirocrew"]], platform);
    }
  });

  it("a Windows dev run still registers nothing", () => {
    const app = fakeApp();
    const handler = createDeepLinkHandler({ deliver: () => true });
    installDeepLinks({ app, handler, platform: "win32", defaultApp: true, execPath: "C:\\electron.exe" });
    assert.deepEqual(app.registerCalls, []);
  });

  it("a link after the -- still opens: the launch and second-instance argv read the last kirocrew: entry", () => {
    const { fn, calls } = fakeDeliver();
    const h = createDeepLinkHandler({ deliver: fn });
    h.navigateReady();
    const exe = "C:\\Program Files\\KiroCrew\\KiroCrew.exe";
    assert.equal(h.handleArgv([exe, "--", "kirocrew://chat?sid=abc"]), true);
    assert.equal(h.handleArgv([exe, "--", "kirocrew://chat?sid=old", "kirocrew://chat?sid=cos-quick-chat"]), true);
    assert.deepEqual(calls, ["/chat?sid=abc", "/chat?sid=cos-quick-chat"]);
  });

  it("a dev run (process.defaultApp) skips registration, logs one line, and still routes open-url", () => {
    // Without a path argument Electron registers process.execPath, which in a
    // dev run is the bare electron binary.
    const app = fakeApp({ throws: true });
    const logs = [];
    const { fn, calls } = fakeDeliver();
    const handler = createDeepLinkHandler({ deliver: fn });
    handler.navigateReady();
    const { registered } = installDeepLinks({ app, handler, log: (m) => logs.push(m), platform: "darwin", defaultApp: true });
    assert.equal(registered, false);
    assert.deepEqual(app.registeredSchemes, []);
    assert.equal(logs.length, 1);
    assert.match(logs[0], /process\.defaultApp/);
    app.emit("open-url", { preventDefault: () => {} }, "kirocrew://chat?sid=dev");
    assert.deepEqual(calls, ["/chat?sid=dev"]);
  });
});

describe("main.js wiring", () => {
  // LF whatever the checkout's core.autocrlf: the "\n}\n" needle below would miss on CRLF.
  const main = readSource(path.join(__dirname, "..", "main.js"), "utf8").replace(/\r\n/g, "\n");

  it("routes a second-instance argv through the handler and keeps the show-window fallback", () => {
    // The registration lives in main.js so the GPU-policy ordering tests keep
    // their pin; this checks the shape those tests cannot: the argv reaches the
    // handler first and the old behaviour is the fallback, not replaced.
    assert.match(
      main,
      /app\.on\("second-instance", \(_event, argv\) => \{[\s\S]*?deepLinks\.handleArgv\(argv\)\) return;[\s\S]*?windows\?\.showMainWindow\(\{ focus: true \}\)/,
    );
  });

  it("holds an early page's ack and its desktop calls until its gateway serves it", () => {
    const order = ["installNavigateReady({\n", "whenGatewayServes: () => earlyPage?.whenSettled(),", "createIpcRegistrar({\n"]
      .map((needle) => main.indexOf(needle));
    order.push(main.indexOf("whenGatewayServes: () => earlyPage?.whenSettled(),", order[2]));
    assert.ok(order[0] > -1);
    assert.deepEqual([...order].sort((a, b) => a - b), order);
  });

  it("reads the launching argv once, right after installing the handler and the ack wiring", () => {
    const install = main.indexOf("installDeepLinks({ app, handler: deepLinks");
    const ack = main.indexOf("installNavigateReady({", install);
    const argv = main.indexOf("deepLinks.handleArgv(process.argv);", ack);
    const secondInstance = main.indexOf('app.on("second-instance"', argv);
    assert.ok(install >= 0, "installDeepLinks is called");
    assert.ok(ack > install, "the navigate-ready wiring follows it");
    assert.ok(argv > ack, "the cold-start argv is read after both");
    assert.ok(secondInstance > argv, "and before second-instance is registered");
    assert.equal(main.split("deepLinks.handleArgv(process.argv)").length - 1, 1, "read exactly once");
  });

  it("delivers through the app windows' origin check, with no predicate of its own", () => {
    const start = main.indexOf("function deliverDeepLink(");
    const end = main.indexOf("\n}\n", start);
    assert.ok(start >= 0 && end > start, "deliverDeepLink is defined");
    const body = main.slice(start, end);
    assert.match(body, /hostsDashboard\(wc, BACKEND_URL\)/);
    assert.doesNotMatch(body, /https\?/, "no second URL-shape readiness test");
    assert.doesNotMatch(main, /did-finish-load[\s\S]{0,200}flushPending/, "the ack, not did-finish-load, releases a held link");
    const lifecycle = readSource(path.join(__dirname, "..", "window-lifecycle.js"), "utf8");
    assert.doesNotMatch(lifecycle, /openDashboardRoute/);
  });
});
