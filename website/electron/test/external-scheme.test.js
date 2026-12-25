const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const {
  EXTERNAL_URLS,
  classifyNavigation,
  createNavigationGuard,
  createWindowOpenHandler,
  openExternalSafely,
  sendOpenFailed,
} = require("../external-scheme");

const ORIGIN = "http://127.0.0.1:6777";
const PANE_ACCESSIBILITY =
  "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility";
const PANE_SCREEN =
  "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture";

/* The allowlist is exact-match on whole URLs, so it is only correct while it
 * stays byte-identical to the pane URLs the panel sends. A drift in either
 * direction makes the grant buttons dead clicks, so pin it against the real
 * source rather than a restated copy. */
describe("pane constants agree across the panel and this allowlist", () => {
  const fs = require("node:fs");
  const path = require("node:path");
  const repoRoot = path.resolve(__dirname, "..", "..", "..");
  const PANE_RE = /x-apple\.systempreferences:com\.apple\.[^'"`\s]+/g;

  function panesIn(relPath) {
    const text = fs.readFileSync(path.join(repoRoot, relPath), "utf8");
    return [...new Set(text.match(PANE_RE) || [])].sort();
  }

  it("matches website/src/pages/settings/computerUseSetup.ts", () => {
    assert.deepEqual(
      panesIn("website/src/pages/settings/computerUseSetup.ts"),
      [...EXTERNAL_URLS].sort(),
    );
  });
});

describe("classifyNavigation", () => {
  it("keeps same-origin web URLs in-app", () => {
    assert.equal(classifyNavigation(`${ORIGIN}/settings`, ORIGIN), "allow");
    assert.equal(classifyNavigation(`${ORIGIN}/`, `${ORIGIN}/some/path`), "allow");
  });

  it("sends cross-origin web URLs to the OS browser", () => {
    assert.equal(classifyNavigation("https://example.com/docs", ORIGIN), "external");
    // A different loopback PORT is a different origin.
    assert.equal(classifyNavigation("http://127.0.0.1:6778/", ORIGIN), "external");
  });

  it("sends the System Settings deep links to the OS", () => {
    assert.equal(classifyNavigation(PANE_ACCESSIBILITY, ORIGIN), "external");
    assert.equal(classifyNavigation(PANE_SCREEN, ORIGIN), "external");
  });

  it("blocks file: — handing a local path to the OS is a disclosure vector", () => {
    assert.equal(classifyNavigation("file:///etc/passwd", ORIGIN), "block");
    assert.equal(classifyNavigation("file:///Users/me/.ssh/id_rsa", ORIGIN), "block");
  });

  it("asks before opening editor links that name a file", () => {
    for (const url of [
      "vscode://file/Users/me/repo/a.ts",
      "vscode://file/Users/me/repo/a.ts:10:2",
      "vscode://file/Users/me/My%20Repo/a.ts:3",
      "vscode-insiders://file/etc/hosts",
      "vscode://vscode-remote/ssh-remote+dev-box.example.com/home/me/a.ts:10",
      "vscode://vscode-remote/ssh-remote+clouddesk/home/me",
      "vscode://vscode-remote/ssh-remote+my_host/home/me/a.ts:1",
      "vscode://file/C:/Users/me/repo/a.ts",
      "vscode://file/c:/Users/me/repo/a.ts:10",
      "vscode://file/D:/work/x.py:3:2",
      "vscode-insiders://file/C:/Users/me/a.ts",
      "kiro://vscode-remote/ssh-remote+dev-box/home/me/a.ts:1",
      "kiro://vscode-remote/ssh-remote+dev-box/home/me/proj?windowId=_blank",
      "vscode://vscode-remote/ssh-remote+dev-box/home/me/proj?windowId=_blank",
      "kiro://file/Users/me/repo/a.ts",
    ]) {
      assert.equal(classifyNavigation(url, ORIGIN), "confirm", url);
    }
  });

  it("blocks editor links that are not a plain file path", () => {
    for (const url of [
      "kiro://some.extension/run",
      "kiro://vscode-remote/ssh-remote+-oProxyCommand=x/a.ts",
      "vscode://ms-vscode.some-extension/run",
      "vscode://vscode-remote/wsl+Ubuntu/home/me/a.ts",
      "vscode://vscode-remote/ssh-remote+-oProxyCommand=x/a.ts",
      "vscode://vscode-remote/ssh-remote+me@dev-box/a.ts",
      "vscode://vscode-remote/ssh-remote+dev-box",
      "vscode://file/Users/me/../../etc/passwd",
      "vscode://file/Users/me/%2e%2e/etc/passwd",
      "vscode://file/Users/me/a.ts%00",
      "vscode://file/Users/me/%E0%A4%A",
      "vscode://file/Users/me/a.ts?x=1",
      "kiro://vscode-remote/ssh-remote+dev-box/home/me/proj?windowId=1",
      "kiro://vscode-remote/ssh-remote+dev-box/home/me/proj?windowId=_blank&x=1",
      "kiro://vscode-remote/ssh-remote+dev-box/home/me/a.ts:1?windowId=_blank",
      "kiro://some.extension/run?windowId=_blank",
      "vscode://file/Users/me/a.ts#x",
      "vscode://file/Users/me/a b.ts",
      "VSCODE://file/Users/me/a.ts",
      " vscode://file/Users/me/a.ts",
      "vscode://file/Users/me/a.ts\n",
      "vscode://file/C:/Users/../../etc/x",
      "vscode://file/C:/Users/%2e%2e/x",
      "vscode://file/C:%5CUsers/a.ts",
      "vscode://file/C:/Users%5Ca.ts",
      "vscode://file/CC:/a.ts",
      "vscode://file/C:",
      "vscode://vscode-remote/ssh-remote+dev-box/C:/a.ts",
    ]) {
      assert.equal(classifyNavigation(url, ORIGIN), "block", url);
    }
  });

  it("blocks other non-web schemes rather than defaulting them open", () => {
    for (const url of [
      "javascript:alert(1)",
      "data:text/html,<script>alert(1)</script>",
      "vscode://ms-vscode.some-extension/run?cmd=x",
      "smb://attacker/share",
      "ftp://example.com/x",
      "chrome://settings",
      "about:blank",
    ]) {
      assert.equal(classifyNavigation(url, ORIGIN), "block", url);
    }
  });

  // Regression guard: `blob:` INHERITS the creating page's origin, and the
  // handler this replaced checked origin BEFORE protocol. WidgetFrame's "Open in
  // new tab" builds a wrapper document with URL.createObjectURL and opens it, so
  // classifying same-origin blobs as anything but `allow` turns that button into
  // a dead click in the packaged app (it needs a real window object).
  it("keeps a same-origin blob: in-app — WidgetFrame's popout depends on it", () => {
    assert.equal(classifyNavigation(`blob:${ORIGIN}/0388b437-dead-beef`, ORIGIN), "allow");
  });

  it("blocks a cross-origin blob: — not ours, and never an OS hand-off", () => {
    assert.equal(classifyNavigation("blob:https://evil.example/abc", ORIGIN), "block");
  });

  it("never hands an origin-inheriting scheme to the OS", () => {
    // A same-origin verdict can only be "allow", so blob: must never be able to
    // reach shell.openExternal by any path.
    for (const origin of [ORIGIN, "http://localhost:3000", "not-an-origin", ""]) {
      assert.notEqual(classifyNavigation(`blob:${ORIGIN}/x`, origin), "external");
    }
  });

  it("fails closed on an unparseable URL", () => {
    assert.equal(classifyNavigation("not a url", ORIGIN), "block");
    assert.equal(classifyNavigation("", ORIGIN), "block");
    assert.equal(classifyNavigation(undefined, ORIGIN), "block");
    assert.equal(classifyNavigation(null, ORIGIN), "block");
  });

  it("never promotes a cross-origin URL to same-origin when appOrigin is unusable", () => {
    // A broken appOrigin must not make an arbitrary URL open IN-APP.
    assert.equal(classifyNavigation("https://evil.example/", "not-an-origin"), "external");
    assert.equal(classifyNavigation("https://evil.example/", ""), "external");
  });

  it("allowlists exactly the two panes the product needs", () => {
    assert.deepEqual(EXTERNAL_URLS, [PANE_ACCESSIBILITY, PANE_SCREEN]);
  });

  /* The allowlist is whole-URL, not scheme-granular. This is reachable, not
   * theoretical: the dashboard opens links from LLM-authored widget/artifact
   * content with window.open, other frames still grant `allow-popups`, and no
   * CSP directive constrains a window.open target's scheme — so a scheme-only
   * rule would let model-generated JS pop ANY System Settings pane next to text
   * telling the user to enable it. */
  it("blocks every other pane in the permitted scheme", () => {
    for (const url of [
      "x-apple.systempreferences:com.apple.preferences.sharing?Services_RemoteLogin",
      "x-apple.systempreferences:com.apple.preferences.configurationprofiles",
      "x-apple.systempreferences:com.apple.preference.security?FDE",
      "x-apple.systempreferences:/Users/victim/Downloads/evil.prefPane",
      "x-apple.systempreferences:anything-at-all",
      "x-apple.systempreferences:",
    ]) {
      assert.equal(classifyNavigation(url, ORIGIN), "block", url);
    }
  });

  // The verdict is computed from `new URL(...)` but the RAW string is what gets
  // forwarded and re-parsed by NSURL/CFURL. Exact raw matching is what stops the
  // validated and forwarded values from diverging.
  it("rejects near-miss variants of an allowlisted pane", () => {
    for (const url of [
      `${PANE_ACCESSIBILITY}&extra=1`,
      `${PANE_ACCESSIBILITY}#frag`,
      ` ${PANE_ACCESSIBILITY}`,
      `\t${PANE_ACCESSIBILITY}`,
      "X-Apple.SystemPreferences:com.apple.preference.security?Privacy_Accessibility",
      "x-apple.systempreferences:com.apple.preference.security?privacy_accessibility",
    ]) {
      assert.equal(classifyNavigation(url, ORIGIN), "block", JSON.stringify(url));
    }
  });

  /* `new URL()` SUCCEEDS for any non-special scheme and reports the literal
   * origin "null", which compares equal to an opaque target origin — so the
   * catch never fires and a foreign document would read as same-origin. */
  it("treats an opaque appOrigin as never-same-origin", () => {
    for (const appOrigin of ["file:///x", "data:text/plain,x", "blob:null/y", "mailto:a@b"]) {
      assert.notEqual(classifyNavigation("blob:null/attacker", appOrigin), "allow");
    }
  });
});

/* Parity with the inline handler this module replaced.
 *
 * That handler governed EVERY window.open() in the dashboard — popouts, widget
 * blob popouts, external links — so the only intended behaviour change is that
 * an allowlisted non-web scheme now reaches the OS. Anything else that differs
 * is a regression in a feature this change was not about, which is exactly how
 * the blob: popout broke once already. */
describe("parity with the previous inline handler", () => {
  // Verbatim transcription of the pre-change handler (main.js, before the fix).
  function legacyVerdict(url, appOrigin) {
    try {
      const u = new URL(url);
      if (u.origin === new URL(appOrigin).origin) return "allow";
      if (u.protocol === "http:" || u.protocol === "https:") return "external";
    } catch {
      /* fall through */
    }
    return "deny";
  }

  // Every URL shape the dashboard's window.open call sites actually produce.
  const SHAPES = [
    `${ORIGIN}/popout/chat/x?sid=slot1`, // chatPopout
    `${ORIGIN}/popout/artifact/slug`, // artifactPopout
    `${ORIGIN}/popout/app/thing`, // appPopout
    `${ORIGIN}/apps/detail/thing`, // AppsPage cmd-click
    `${ORIGIN}/api/file-raw?path=/tmp/a.pdf`, // FileRenderers
    `blob:${ORIGIN}/0388b437`, // WidgetFrame popout
    "https://kiro.dev/", // footer link
    "https://github.com/owner/repo", // RegistryManager
    "https://d123.cloudfront.net/index.html", // deployed artifact
    "http://localhost:3000/", // another loopback port
    "http://mypod.localhost:6777/app", // tunnel URL
    "about:blank", // useRelayViewerCrews / WrappedHost blank tab
    "blob:https://evil.example/x",
    "data:text/html,<b>x</b>",
    "file:///etc/passwd",
    "javascript:alert(1)",
    "not a url",
  ];

  it("matches the legacy verdict for every pre-existing URL shape", () => {
    for (const url of SHAPES) {
      const legacy = legacyVerdict(url, ORIGIN);
      const now = classifyNavigation(url, ORIGIN);
      // "deny" and "block" are the same outcome under different names: the
      // handler denies the popup and shells out to nothing.
      const normalized = now === "block" ? "deny" : now;
      assert.equal(normalized, legacy, `${url} — legacy ${legacy}, now ${now}`);
    }
  });

  it("changes exactly one verdict: the System Settings deep link", () => {
    assert.equal(legacyVerdict(PANE_ACCESSIBILITY, ORIGIN), "deny");
    assert.equal(classifyNavigation(PANE_ACCESSIBILITY, ORIGIN), "external");
  });

  it("moves editor file links from deny to confirm", () => {
    const link = "vscode://file/Users/me/a.ts";
    assert.equal(legacyVerdict(link, ORIGIN), "deny");
    assert.equal(classifyNavigation(link, ORIGIN), "confirm");
  });
});

describe("createWindowOpenHandler", () => {
  function harness(overrides = {}) {
    const opened = [];
    const logged = [];
    const handler = createWindowOpenHandler({
      openExternal: (url) => {
        opened.push(url);
      },
      getAppOrigin: () => ORIGIN,
      log: (m) => logged.push(m),
      ...overrides,
    });
    return { handler, opened, logged };
  }

  it("requires its Electron glue", () => {
    assert.throws(() => createWindowOpenHandler(), /openExternal is required/);
    assert.throws(() => createWindowOpenHandler({}), /openExternal is required/);
    assert.throws(
      () => createWindowOpenHandler({ openExternal: () => {} }),
      /getAppOrigin is required/,
    );
  });

  it("allows a same-origin popup without shelling out", () => {
    const { handler, opened } = harness();
    assert.deepEqual(handler({ url: `${ORIGIN}/artifacts/1` }), { action: "allow" });
    assert.deepEqual(opened, []);
  });

  describe("a hand-off the OS refused", () => {
    const settle = () => new Promise((resolve) => setImmediate(resolve));
    const WEB = "https://portal.example.com/start/#/device?user_code=ABCD-EFGH";

    it("tells the page about a rejected web URL, once", async () => {
      const failed = [];
      const { handler } = harness({
        openExternal: () => Promise.reject(new Error("no handler")),
        onOpenFailed: (url) => failed.push(url),
      });
      assert.deepEqual(handler({ url: WEB }), { action: "deny" });
      await settle();
      assert.deepEqual(failed, [WEB]);
    });

    it("tells the page about a web URL whose hand-off threw", () => {
      const failed = [];
      const { handler } = harness({
        openExternal: () => {
          throw new Error("boom");
        },
        onOpenFailed: (url) => failed.push(url),
      });
      handler({ url: WEB });
      assert.deepEqual(failed, [WEB]);
    });

    it("names the contents that asked, so a pop-out hears about its own link", async () => {
      const failed = [];
      const { handler } = harness({
        openExternal: () => Promise.reject(new Error("no handler")),
        onOpenFailed: (url, source) => failed.push([url, source]),
      });
      const popout = { id: 7 };
      handler({ url: WEB }, popout);
      await settle();
      assert.deepEqual(failed, [[WEB, popout]]);
    });

    it("says nothing when the hand-off worked", async () => {
      const failed = [];
      const { handler } = harness({ openExternal: () => Promise.resolve(), onOpenFailed: (u) => failed.push(u) });
      handler({ url: WEB });
      await settle();
      assert.deepEqual(failed, []);
    });

    it("never reports a non-web target to the page", async () => {
      const failed = [];
      const { handler } = harness({
        openExternal: () => Promise.reject(new Error("no handler")),
        onOpenFailed: (url) => failed.push(url),
      });
      handler({ url: PANE_ACCESSIBILITY });
      await settle();
      assert.deepEqual(failed, []);
    });

    it("sendOpenFailed skips a destroyed page", () => {
      const sent = [];
      const live = { isDestroyed: () => false, send: (c, u) => sent.push([c, u]) };
      const gone = { isDestroyed: () => true, send: () => sent.push("gone") };
      sendOpenFailed(live, WEB);
      sendOpenFailed(gone, WEB);
      assert.deepEqual(sent, [["external-open-failed", WEB]]);
    });
  });

  it("hands a System Settings deep link to the OS and denies the popup", () => {
    // The regression under test: this used to fall through to a bare deny, so
    // the grant shortcut was a dead click in the packaged app.
    const { handler, opened } = harness();
    assert.deepEqual(handler({ url: PANE_ACCESSIBILITY }), { action: "deny" });
    assert.deepEqual(opened, [PANE_ACCESSIBILITY]);
  });

  describe("editor links", () => {
    const LINK = "vscode://file/Users/me/a.ts:10";
    const settle = () => new Promise((resolve) => setImmediate(resolve));

    it("opens the link only after the user confirms", async () => {
      const asked = [];
      const { handler, opened } = harness({
        confirmOpen: async (url) => {
          asked.push(url);
          return { open: true };
        },
      });
      assert.deepEqual(handler({ url: LINK }), { action: "deny" });
      await settle();
      assert.deepEqual(asked, [LINK]);
      assert.deepEqual(opened, [LINK]);
      handler({ url: LINK });
      await settle();
      assert.equal(asked.length, 2, "without remember, the next link asks again");
    });

    it("tells the page when the OS has no editor to hand the confirmed link to", async () => {
      const failed = [];
      const popout = { id: 3 };
      const { handler } = harness({
        confirmOpen: async () => ({ open: true }),
        openExternal: () => Promise.reject(new Error("no handler")),
        onOpenFailed: (url, source) => failed.push([url, source]),
      });
      handler({ url: LINK }, popout);
      await settle();
      assert.deepEqual(failed, [[LINK, popout]]);
    });

    it("tells the page about a refused remembered editor link, and stays silent on a cancel", async () => {
      const failed = [];
      const remembered = new Set();
      let answer = { open: true, remember: true };
      const { handler } = harness({
        confirmOpen: async () => answer,
        rememberedEditorTargets: remembered,
        openExternal: () => Promise.reject(new Error("no handler")),
        onOpenFailed: (url) => failed.push(url),
      });
      handler({ url: LINK });
      await settle();
      handler({ url: "vscode://file/Users/me/b.ts:2" });
      await settle();
      assert.equal(failed.length, 2, "the first confirmed link and the remembered one both report");

      failed.length = 0;
      remembered.clear();
      answer = { open: false };
      handler({ url: LINK });
      await settle();
      assert.deepEqual(failed, [], "a cancelled prompt opens nothing and says nothing");
    });

    it("skips the prompt for the same editor and host after 'Don't ask again'", async () => {
      const asked = [];
      const remembered = new Set();
      const { handler, opened } = harness({
        confirmOpen: async (url) => {
          asked.push(url);
          return { open: true, remember: true };
        },
        rememberedEditorTargets: remembered,
      });
      const remote = (path) => `vscode://vscode-remote/ssh-remote+Dev-Box${path}`;
      handler({ url: remote("/a.ts") });
      await settle();
      handler({ url: remote("/b.ts:4") });
      handler({ url: "vscode://vscode-remote/ssh-remote+dev-box/c.ts" });
      await settle();
      assert.equal(asked.length, 1);
      assert.equal(opened.length, 3);
      // A different host, a local file, or the other editor still asks.
      for (const url of [
        "vscode://vscode-remote/ssh-remote+other-box/a.ts",
        "vscode://file/Users/me/a.ts",
        "vscode-insiders://vscode-remote/ssh-remote+dev-box/a.ts",
      ]) {
        handler({ url });
        await settle();
      }
      assert.equal(asked.length, 4);
    });

    it("lets a remembered local-file choice cover a later drive-letter link", async () => {
      const asked = [];
      const { handler, opened } = harness({
        confirmOpen: async (url) => {
          asked.push(url);
          return { open: true, remember: true };
        },
        rememberedEditorTargets: new Set(),
      });
      handler({ url: "vscode://file/Users/me/a.ts" });
      await settle();
      handler({ url: "vscode://file/C:/Users/me/b.ts:4" });
      await settle();
      assert.equal(asked.length, 1);
      assert.deepEqual(opened, ["vscode://file/Users/me/a.ts", "vscode://file/C:/Users/me/b.ts:4"]);
    });

    it("asks for a link to another machine's share, even after a remembered local choice", async () => {
      const asked = [];
      const { handler, opened } = harness({
        confirmOpen: async (url) => {
          asked.push(url);
          return { open: true, remember: true };
        },
        rememberedEditorTargets: new Set(),
      });
      const links = [
        "vscode://file/C:/Users/me/a.ts",
        // A drive letter keeps a doubled slash local, so the local choice covers it.
        "vscode://file/C://files.example.test/share/a.ts",
        "vscode://file//files.example.test/share/a.ts",
        "vscode://file//files.example.test/share/a.ts:4",
        // Decoded, this is another path on the same share, so it asks again.
        "vscode://file/%2Ffiles.example.test/share/b.ts",
      ];
      for (const url of links) {
        handler({ url });
        await settle();
      }
      assert.deepEqual(asked, [links[0], links[2], links[4]]);
      assert.deepEqual(opened, links);
    });

    it("hands the prompt the link's target, so it can say when the file is on a share", async () => {
      const seen = [];
      const { handler } = harness({
        confirmOpen: async (url, target) => {
          seen.push(target);
          return { open: false };
        },
      });
      for (const url of [
        LINK,
        "vscode://file/C:/Users/me/a.ts",
        "kiro://vscode-remote/ssh-remote+Dev-Box/a.ts",
        "vscode://file//files.example.test/share/a.ts:4",
        "vscode://file/%2Ffiles.example.test/share/a.ts",
      ]) {
        handler({ url });
        await settle();
      }
      assert.deepEqual(seen, [
        { scheme: "vscode", host: null, share: null },
        { scheme: "vscode", host: null, share: null },
        { scheme: "kiro", host: "dev-box", share: null },
        { scheme: "vscode", host: null, share: "//files.example.test/share/a.ts" },
        { scheme: "vscode", host: null, share: "//files.example.test/share/a.ts" },
      ]);
    });

    it("does not remember a Cancel, even with the box checked", async () => {
      const remembered = new Set();
      const { handler, opened } = harness({
        confirmOpen: async () => ({ open: false, remember: true }),
        rememberedEditorTargets: remembered,
      });
      handler({ url: LINK });
      await settle();
      assert.equal(remembered.size, 0);
      assert.deepEqual(opened, []);
    });

    it("opens nothing when the user cancels or the prompt fails", async () => {
      for (const confirmOpen of [
        async () => ({ open: false }),
        async () => true,
        async () => { throw new Error("x"); },
      ]) {
        const { handler, opened } = harness({ confirmOpen });
        handler({ url: LINK });
        await settle();
        assert.deepEqual(opened, []);
      }
    });

    it("denies without a prompt when no confirmOpen is wired", async () => {
      const { handler, opened } = harness();
      assert.deepEqual(handler({ url: LINK }), { action: "deny" });
      await settle();
      assert.deepEqual(opened, []);
    });

    it("shows one prompt at a time", async () => {
      let release;
      const asked = [];
      const { handler } = harness({
        confirmOpen: (url) => {
          asked.push(url);
          return new Promise((resolve) => { release = resolve; });
        },
      });
      handler({ url: LINK });
      handler({ url: LINK });
      await settle();
      assert.equal(asked.length, 1);
      release({ open: false });
      await settle();
      handler({ url: LINK });
      await settle();
      assert.equal(asked.length, 2);
    });
  });

  it("hands a cross-origin web URL to the OS and denies the popup", () => {
    const { handler, opened } = harness();
    assert.deepEqual(handler({ url: "https://example.com" }), { action: "deny" });
    assert.deepEqual(opened, ["https://example.com"]);
  });

  it("denies a blocked scheme without shelling out, and says why", () => {
    const { handler, opened, logged } = harness();
    assert.deepEqual(handler({ url: "file:///etc/passwd" }), { action: "deny" });
    assert.deepEqual(opened, []);
    assert.match(logged.join("\n"), /unsupported target/);
  });

  it("denies (and never throws) when the URL is missing or malformed", () => {
    const { handler, opened } = harness();
    assert.deepEqual(handler({}), { action: "deny" });
    assert.deepEqual(handler({ url: "://" }), { action: "deny" });
    assert.deepEqual(handler(undefined), { action: "deny" });
    assert.deepEqual(opened, []);
  });

  it("denies rather than escaping when the log sink throws", () => {
    // A throwing sink (closed stdout / EPIPE) must not propagate out of the
    // handler into Electron's setWindowOpenHandler.
    const { handler } = harness({
      log: () => {
        throw new Error("EPIPE");
      },
    });
    assert.deepEqual(handler({ url: "file:///etc/passwd" }), { action: "deny" });
  });

  it("denies rather than escaping when reading details.url throws", () => {
    const { handler } = harness();
    const hostile = {
      get url() {
        throw new Error("hostile getter");
      },
    };
    assert.deepEqual(handler(hostile), { action: "deny" });
  });

  it("denies when resolving the app origin throws", () => {
    const { handler, opened } = harness({
      getAppOrigin: () => {
        throw new Error("no window");
      },
    });
    assert.deepEqual(handler({ url: PANE_ACCESSIBILITY }), { action: "deny" });
    assert.deepEqual(opened, []);
  });

  it("survives a throwing openExternal", () => {
    const { handler, logged } = harness({
      openExternal: () => {
        throw new Error("LaunchServices unavailable");
      },
    });
    assert.deepEqual(handler({ url: PANE_ACCESSIBILITY }), { action: "deny" });
    assert.match(logged.join("\n"), /openExternal threw: LaunchServices unavailable/);
  });

  it("survives a REJECTING openExternal without an unhandled rejection", async () => {
    // shell.openExternal returns a Promise that rejects when the OS has no
    // handler for the scheme; unhandled, that would crash the main process.
    const logged = [];
    const handler = createWindowOpenHandler({
      openExternal: () => Promise.reject(new Error("no handler")),
      getAppOrigin: () => ORIGIN,
      log: (m) => logged.push(m),
    });
    assert.deepEqual(handler({ url: PANE_ACCESSIBILITY }), { action: "deny" });
    await new Promise((r) => setImmediate(r));
    assert.match(logged.join("\n"), /openExternal rejected: no handler/);
  });
});

describe("openExternalSafely", () => {
  it("tolerates a void-returning openExternal (no .catch on the result)", () => {
    let seen = "";
    assert.doesNotThrow(() =>
      openExternalSafely((url) => {
        seen = url;
      }, PANE_SCREEN, () => {}),
    );
    assert.equal(seen, PANE_SCREEN);
  });

  it("tolerates a missing log sink", () => {
    assert.doesNotThrow(() =>
      openExternalSafely(() => {
        throw new Error("boom");
      }, PANE_SCREEN),
    );
  });

  it("tolerates a THROWING log sink on the sync path", () => {
    assert.doesNotThrow(() =>
      openExternalSafely(
        () => {
          throw new Error("boom");
        },
        PANE_SCREEN,
        () => {
          throw new Error("EPIPE");
        },
      ),
    );
  });

  it("tolerates a THROWING log sink on the async path", async () => {
    // Without the guard this surfaces as an unhandledRejection — the exact
    // failure this helper exists to prevent.
    assert.doesNotThrow(() =>
      openExternalSafely(() => Promise.reject(new Error("no handler")), PANE_SCREEN, () => {
        throw new Error("EPIPE");
      }),
    );
    await new Promise((r) => setImmediate(r));
  });
});

// The guard must compare whole WHATWG origins, never string prefixes: each URL
// below starts with the app origin's text yet belongs to a different origin.
describe("createNavigationGuard pins the exact-origin compare", () => {
  const APP = "http://localhost:5476";
  const navigate = (url, appOrigin = APP) => {
    let prevented = false;
    createNavigationGuard({ getAppOrigin: () => appOrigin, log: () => {} })(
      { preventDefault: () => { prevented = true; } },
      url,
    );
    return prevented;
  };

  it("refuses a host that only extends the app host", () => {
    // A remote gateway on a default port has no ":port" to end the host text.
    assert.equal(navigate("https://crew.example.evil.test/", "https://crew.example"), true);
  });

  it("refuses userinfo that spells the app origin before another host", () => {
    assert.equal(navigate("http://localhost:5476@evil.example/"), true);
  });

  it("refuses a longer port that starts with the app port", () => {
    assert.equal(navigate("http://localhost:54760/"), true);
  });

  it("refuses a match on an opaque app origin", () => {
    // A file: app origin is the opaque "null". The target starts with its text,
    // yet the guard only lets http(s) through, so nothing can match it.
    assert.equal(navigate("file:///app/index.html", "file:///app/"), true);
  });

  it("still allows the app's own origin", () => {
    assert.equal(navigate("http://localhost:5476/chat?x=1"), false);
  });

  it("refuses a blob: the app origin minted unless the window was opened on one", () => {
    assert.equal(navigate("blob:http://localhost:5476/0388b437-dead-beef"), true);
  });
});

// A pop-out the open handler allowed loads its target through this guard, so
// the two must agree on the dashboard's own blob: document.
describe("createNavigationGuard with allowOwnBlob", () => {
  const APP = "http://localhost:5476";
  const navigate = (url, appOrigin = APP) => {
    let prevented = false;
    createNavigationGuard({ getAppOrigin: () => appOrigin, allowOwnBlob: true, log: () => {} })(
      { preventDefault: () => { prevented = true; } },
      url,
    );
    return prevented;
  };

  it("allows a blob: the app origin minted", () => {
    assert.equal(navigate("blob:http://localhost:5476/0388b437-dead-beef"), false);
  });

  it("refuses a blob: another origin minted", () => {
    assert.equal(navigate("blob:http://localhost:7780/0388b437-dead-beef"), true);
    assert.equal(navigate("blob:https://evil.example/abc"), true);
  });

  it("refuses an opaque blob: even on an opaque app origin", () => {
    assert.equal(navigate("blob:null/attacker", "blob:null/y"), true);
    assert.equal(navigate("blob:null/attacker", "file:///app/"), true);
  });

  it("still refuses another origin and still allows the app's own", () => {
    assert.equal(navigate("http://localhost:5477/"), true);
    assert.equal(navigate("http://localhost:5476/chat?x=1"), false);
  });
});

// The dialog itself lives in runtime/window/contents.js, so these drive a wired
// dashboard window and read what it hands dialog.showMessageBox.
describe("the editor-link dialog of a dashboard window", () => {
  const { wireDashboardWindow } = require("./_window-harness");
  const LOCAL_MESSAGE = "Open this link in your editor?";
  const LOCAL_LABEL = "Don't ask again for this machine until Kiro Crew quits";
  const SHARE_LABEL = "Don't ask again for this path until Kiro Crew quits";
  const UNNAMED_SHARE =
    "Open a file on a network share in your editor? On Windows, opening it signs in to the share's host.";
  const namedShare = (host, share) =>
    `Open a file on the network share \\\\${host}\\${share} in your editor? On Windows, opening it signs in to that host.`;

  // One dialog per link, in order; every answer is Cancel, so nothing is remembered.
  async function dialogsFor(t, urls) {
    const { viewContents, prompts, openedExternally } = await wireDashboardWindow(t, { platform: "darwin" });
    for (const url of urls) {
      viewContents.windowOpenHandler({ url });
      await new Promise((resolve) => setImmediate(resolve));
    }
    assert.deepEqual(openedExternally, []);
    assert.deepEqual(prompts.map((p) => p.options.detail), urls, "one dialog per link, with the full link");
    return prompts.map((p) => p.options);
  }
  const expected = (url, message, checkboxLabel) => ({
    type: "question",
    buttons: ["Open", "Cancel"],
    defaultId: 0,
    cancelId: 1,
    message,
    detail: url,
    checkboxLabel,
  });

  it("keeps the plain wording for a local, drive-letter or SSH link", async (t) => {
    const urls = [
      "vscode://file/Users/me/a.ts:3",
      "vscode://file/C:/Users/me/a.ts",
      "vscode://file/C://files.example.test/share/a.ts",
      "kiro://vscode-remote/ssh-remote+dev-box/a.ts",
    ];
    assert.deepEqual(await dialogsFor(t, urls), urls.map((url) => expected(url, LOCAL_MESSAGE, LOCAL_LABEL)));
  });

  it("names the host and the share of a share link, and what the box remembers", async (t) => {
    const cases = [
      ["vscode://file//files.example.test/share/a.ts:4", "files.example.test", "share"],
      ["kiro://file//192.0.2.10/c%24/src?windowId=_blank", "192.0.2.10", "c$"],
      // Decoded before it is shown, so an encoded name reads as the name it is.
      ["vscode://file/%2F%66iles.example.test/Team_Docs-2", "files.example.test", "Team_Docs-2"],
    ];
    assert.deepEqual(
      await dialogsFor(t, cases.map(([url]) => url)),
      cases.map(([url, host, share]) => expected(url, namedShare(host, share), SHARE_LABEL)),
    );
  });

  it("warns without a name when a share's host or name is not a plain one", async (t) => {
    const urls = [
      // A device prefix: the host Windows reaches is the third segment.
      "vscode://file//./UNC/files.example.test/share/a.ts",
      "vscode://file//%3F/UNC/files.example.test/share/a.ts",
      // An empty segment before the host or the share.
      "vscode://file///files.example.test/share/a.ts",
      "vscode://file//files.example.test//share/a.ts",
      // No share name.
      "vscode://file//",
      "vscode://file//files.example.test",
      "vscode://file//files.example.test/",
      // A space would put free words into the question.
      "vscode://file//files.example.test%20on%20this%20computer/share/a.ts",
      "vscode://file//files.example.test/share%20on%20this%20computer/a.ts",
      // Right-to-left override, a line separator, a next-line character, a look-alike letter.
      "vscode://file//files.example.test%E2%80%AEtset.elpmaxe/share/a.ts",
      "vscode://file//files.example.test%E2%80%A8other/share/a.ts",
      "vscode://file//files.example.test%C2%85other/share/a.ts",
      "vscode://file//fil%D0%B5s.example.test/share/a.ts",
      // A port or other suffix on the host, and other punctuation.
      "vscode://file//files.example.test@SSL@443/DavWWWRoot/a.ts",
      "vscode://file//files.example.test/sh%26are/a.ts",
      "vscode://file//files.example.test%25/share/a.ts",
      // Too long to read as one name.
      `vscode://file//${"a".repeat(81)}/share/a.ts`,
      `vscode://file//files.example.test/${"s".repeat(81)}/a.ts`,
    ];
    assert.deepEqual(await dialogsFor(t, urls), urls.map((url) => expected(url, UNNAMED_SHARE, SHARE_LABEL)));
  });

  it("names a host and a share of exactly 80 characters", async (t) => {
    const [host, share] = ["a".repeat(80), "s".repeat(80)];
    const url = `vscode://file//${host}/${share}/a.ts`;
    assert.deepEqual(await dialogsFor(t, [url]), [expected(url, namedShare(host, share), SHARE_LABEL)]);
  });
});
