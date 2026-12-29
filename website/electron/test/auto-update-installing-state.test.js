// The "installing" lifecycle state contract.
//
// Dispatching an install stops the bundled Python gateway ON PURPOSE, and the
// window can stay open for a long stretch while the gateway winds down and the
// platform installer stages the bundle. Without a state that says an install
// is underway, the renderer reads that silence as an outage (offline pill,
// failed requests) and a successful install looks like a failure.
//
// These tests pin two things: the emit ORDER — "installing" must reach the
// renderer BEFORE stopGateway is awaited, so the overlay is up before the
// surfaces beneath it go dark — and that a refused install (nothing staged)
// never claims to be installing.
const { test } = require("node:test");
const assert = require("node:assert");

const { initAutoUpdate } = require("../auto-update");
const { noteInstall, forgetSettled, failedTarget, waitsForQuit } = require("../runtime/update/install-retry");

function installHarness(opts = {}) {
  // One interleaved timeline of renderer emits and gateway calls, in the
  // exact order the module produced them — the order IS the assertion.
  const timeline = [];
  const payloads = [];
  const handlers = {};
  let quitHook = null;
  const deps = {
    app: {
      isPackaged: true,
      getVersion: () => "1.0.0",
      once: (ev, fn) => { if (ev === "before-quit") quitHook = fn; },
      removeListener: () => {},
      exit: () => {},
    },
    autoUpdater: {
      setFeedURL: () => {},
      checkForUpdates: async () => {},
      downloadUpdate: async () => {},
      quitAndInstall: () => { timeline.push("quitAndInstall"); },
      on: (ev, fn) => { handlers[ev] = fn; },
    },
    dialog: { showMessageBox: async () => ({ response: 1 }) },
    Notification: function () { return { show: () => {} }; },
    getFlavor: () => "stable",
    stopGateway: async () => { timeline.push("stopGateway"); },
    osPlatform: "darwin",
    preparer: null, // Squirrel does it all at the quit (see auto-update-test-helpers.js)
    feedBase: "https://cdn.example.dev/feed",
    nativeAutoUpdater: { once: () => {} },
    onUpdateState: (p) => { timeline.push(`state:${p.state}`); payloads.push(p); },
    log: { info: () => {}, warn: () => {}, error: () => {} },
    ...opts,
  };
  return {
    updater: initAutoUpdate(deps),
    timeline,
    payloads,
    fire: (ev, p) => handlers[ev] && handlers[ev](p),
    quit: () => quitHook && quitHook({ preventDefault: () => { timeline.push("preventDefault"); } }),
  };
}



test("install() with nothing staged does NOT emit 'installing'", async () => {
  const h = installHarness();
  await h.updater.install();

  assert.ok(
    !h.timeline.includes("state:installing"),
    `a refused install must not claim to be installing (got ${h.timeline.join(" -> ")})`,
  );
  assert.ok(!h.timeline.includes("stopGateway"), "a refused install must not stop the gateway");
});

test("the deferred install on quit emits 'installing' before the gateway stops", async () => {
  const h = installHarness();
  h.fire("update-downloaded", { version: "1.1.0" });
  h.quit();
  // The quit handler's body is async; give it a tick to run through the
  // awaited gateway stop.
  await new Promise((resolve) => setImmediate(resolve));

  const installingAt = h.timeline.indexOf("state:installing");
  const stopAt = h.timeline.indexOf("stopGateway");
  assert.notStrictEqual(installingAt, -1, "'installing' must be emitted on the quit path too");
  assert.ok(
    installingAt < stopAt,
    `'installing' must precede the gateway stop on the quit path (got ${h.timeline.join(" -> ")})`,
  );
});

// ---------------------------------------------------------------------------
// The opt-out has to govern the update it was flipped BECAUSE OF.
//
// Raised independently by the UX and First-Principles lanes on 0eec60d77: the
// nudge says "downloading and will install the next time you quit", the user
// follows it to the toggle and switches it off, and the staged build lands
// anyway. Two reviewers converging is why this is a behaviour change rather
// than a copy change -- explaining the surprise would have been the wrong fix.
// ---------------------------------------------------------------------------

/** Drive a full AUTOMATIC discovery -> download -> stage, then quit. */
function autoStagedHarness(prefSeq) {
  let i = 0;
  const h = installHarness({
    // Read per call, so the test can flip the preference BETWEEN staging and
    // quitting -- which is the whole scenario.
    getAutoDownloadPreference: () => {
      const v = prefSeq[Math.min(i, prefSeq.length - 1)];
      i += 1;
      return v;
    },
  });
  h.fire("update-available", { version: "1.1.0" });
  h.fire("update-downloaded", { version: "1.1.0" });
  return h;
}

test("an AUTOMATIC stage does NOT install on quit once auto-download is turned off", () => {
  // true at discovery (so the stage is automatic), false by quit time.
  const h = autoStagedHarness([true, false]);
  h.quit();
  assert.ok(
    !h.timeline.includes("quitAndInstall"),
    `the declined update must not install on quit, got ${JSON.stringify(h.timeline)}`,
  );
  // The quit must proceed normally: no preventDefault, so the app actually
  // quits instead of hanging on an install that was never going to run.
  assert.ok(!h.timeline.includes("preventDefault"), "the quit must not be intercepted");
});

test("an AUTOMATIC stage still installs on quit while auto-download stays on", () => {
  const h = autoStagedHarness([true, true, true]);
  h.quit();
  assert.ok(h.timeline.includes("preventDefault"), "the quit must be intercepted to install");
});

test("a USER-REQUESTED stage installs on quit even with auto-download off", async () => {
  // The preference is off throughout, so discovery does not download; the user
  // does. That stage is not the preference's to cancel.
  const h = installHarness({ getAutoDownloadPreference: () => false });
  h.fire("update-available", { version: "1.1.0" });
  await h.updater.download();
  h.fire("update-downloaded", { version: "1.1.0" });
  h.quit();
  assert.ok(
    h.timeline.includes("preventDefault"),
    `a stage the user asked for must stay armed, got ${JSON.stringify(h.timeline)}`,
  );
});

test("an unreadable preference leaves an automatic stage un-installed rather than guessing", () => {
  let calls = 0;
  const h = installHarness({
    getAutoDownloadPreference: () => {
      calls += 1;
      // On at discovery, then unreadable at quit time.
      if (calls === 1) return true;
      throw new Error("store unreadable");
    },
  });
  h.fire("update-available", { version: "1.1.0" });
  h.fire("update-downloaded", { version: "1.1.0" });
  h.quit();
  // Failing toward "do not install" is the direction that cannot surprise
  // anyone here: the app quits as asked and the stage survives for later.
  assert.ok(!h.timeline.includes("quitAndInstall"), "must not install on an unreadable preference");
});

// ---------------------------------------------------------------------------
// The stages of the quit-time install, and the record the next start reads.
//
// The update card stays on screen through `installing` and names each stage, so
// every stage must reach the renderer in the order it runs, and say whether the
// app comes back by itself. On macOS the lane also records the install before
// Squirrel gets it (install-retry.js), so a start on the old version can tell
// the install did not land.
// ---------------------------------------------------------------------------

async function untilQuitAndInstall(h) {
  for (let i = 0; i < 50 && !h.timeline.includes("quitAndInstall"); i += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

function stagedQuitHarness(opts = {}) {
  let quitForUpdate = null;
  const records = [];
  const windowsShown = [];
  const h = installHarness({
    nativeAutoUpdater: { once: (ev, fn) => { if (ev === "before-quit-for-update") quitForUpdate = fn; } },
    onInstallStarting: (r) => { h_timeline().push("record"); records.push(r); },
    showInstallWindow: (v) => { windowsShown.push(v); },
    ...opts,
  });
  function h_timeline() { return h.timeline; }
  h.fire("update-downloaded", { version: "1.1.0", downloadedFile: "/cache/pending/KiroCrew-1.1.0.zip" });
  return { h, records, windowsShown, quitForUpdate: () => quitForUpdate && quitForUpdate() };
}

test("the quit-time install names each stage in order, and says the app reopens on macOS", async () => {
  const { h, quitForUpdate } = stagedQuitHarness();
  h.quit();
  await untilQuitAndInstall(h);
  quitForUpdate();
  const stages = h.payloads.filter((p) => p.state === "installing").map((p) => p.stage);
  assert.deepStrictEqual(stages, ["checking", "stopping", "preparing", "closing"]);
  for (const p of h.payloads.filter((x) => x.state === "installing")) {
    assert.strictEqual(p.version, "1.1.0");
    assert.strictEqual(p.reopens, true, "Squirrel relaunches the app after every macOS install");
  }
  const at = (s) => h.timeline.indexOf(s);
  assert.ok(at("stopGateway") < at("quitAndInstall"));
});

test("macOS records the install before Squirrel gets it, and opens the install window", async () => {
  const { h, records, windowsShown } = stagedQuitHarness();
  h.quit();
  await untilQuitAndInstall(h);
  assert.deepStrictEqual(records, [{ from: "1.0.0", to: "1.1.0", file: "/cache/pending/KiroCrew-1.1.0.zip", asked: true }]);
  assert.ok(h.timeline.indexOf("record") < h.timeline.indexOf("quitAndInstall"), "the record must exist before the app can quit");
  assert.deepStrictEqual(windowsShown, ["1.1.0"]);
});

/** A staged macOS lane whose app.quit() runs the registered before-quit hook. */
function restartHarness() {
  let quitHook = null;
  const windowsShown = [];
  const records = [];
  const h = installHarness({
    app: {
      isPackaged: true,
      getVersion: () => "1.0.0",
      once: (ev, fn) => { if (ev === "before-quit") quitHook = fn; },
      removeListener: () => {},
      exit: () => {},
      relaunch: () => {},
      quit: () => { const fn = quitHook; quitHook = null; if (fn) fn({ preventDefault: () => {} }); },
    },
    onInstallStarting: (r) => records.push(r),
    showInstallWindow: (v) => windowsShown.push(v),
  });
  h.fire("update-downloaded", { version: "1.1.0", downloadedFile: "/cache/pending/KiroCrew-1.1.0.zip" });
  return { h, windowsShown, records };
}

test("the overnight restart (unattended) installs with no install window; Restart now shows it", async (t) => {
  t.after(() => require("../relaunch-intent").resetForTests());
  const night = restartHarness();
  await night.h.updater.install();
  night.h.updater.relaunch({ unattended: true });
  await untilQuitAndInstall(night.h);
  assert.ok(night.h.timeline.includes("quitAndInstall"));
  assert.deepStrictEqual(night.windowsShown, [], "docs/decisions/2026-12-08: no update window opens by itself");
  // The overnight restart only asks install-retry.noteInstall to drop an older
  // record, and writes none (install-retry.test.js pins that side).
  assert.deepStrictEqual(night.records, [{ unattended: true }], "a night install is not recorded for the start-time retry");

  const click = restartHarness();
  await click.h.updater.install();
  click.h.updater.relaunch();
  await untilQuitAndInstall(click.h);
  assert.deepStrictEqual(click.windowsShown, ["1.1.0"]);
  assert.deepStrictEqual(click.records, [{ from: "1.0.0", to: "1.1.0", file: "/cache/pending/KiroCrew-1.1.0.zip", asked: true }], "a person's Restart now is recorded for the start-time retry");
});

test("an overnight restart that installs nothing still drops an older start-time record", async (t) => {
  t.after(() => require("../relaunch-intent").resetForTests());
  // Nothing armed: the restart ends in a plain relaunch, before any dispatch.
  const night = restartHarness();
  night.h.updater.relaunch({ unattended: true });
  assert.ok(!night.h.timeline.includes("quitAndInstall"));
  assert.deepStrictEqual(night.records, [{ unattended: true }]);
});

test("a quit-time install whose stage never hands off ends as a failed install and comes back", async (t) => {
  t.after(() => require("../relaunch-intent").resetForTests());
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let quitHook = null;
  const calls = [];
  const h = installHarness({
    app: {
      isPackaged: true,
      getVersion: () => "1.0.0",
      once: (ev, fn) => { if (ev === "before-quit") quitHook = fn; },
      removeListener: () => {},
      exit: () => {},
      relaunch: () => calls.push("relaunch"),
      quit: () => { calls.push("quit"); const fn = quitHook; quitHook = null; if (fn) fn({ preventDefault: () => {} }); },
    },
    // Squirrel never emits before-quit-for-update: the stage stalls.
    nativeAutoUpdater: { once: () => {} },
  });
  h.fire("update-downloaded", { version: "1.1.0", downloadedFile: "/cache/pending/KiroCrew-1.1.0.zip" });
  await h.updater.install();
  h.updater.relaunch();
  await untilQuitAndInstall(h);
  assert.ok(h.timeline.includes("quitAndInstall"));
  calls.length = 0;
  t.mock.timers.tick(10 * 60 * 1000);
  assert.ok(h.payloads.some((p) => p.state === "error"), "the stall is reported, not silent");
  assert.deepStrictEqual(calls.slice(0, 2), ["relaunch", "quit"], "the waiting Restart now quits and comes back on this version");
  assert.strictEqual(h.timeline.filter((e) => e === "quitAndInstall").length, 1, "the failed install is not dispatched again");
});

test("on Windows a plain quit's install is recorded, opens no window of ours and says the app stays closed", async () => {
  const { h, records, windowsShown } = stagedQuitHarness({ osPlatform: "win32" });
  h.quit();
  await untilQuitAndInstall(h);
  // About reads the record on the next start (install-retry.js failedTarget).
  assert.deepStrictEqual(records, [{ from: "1.0.0", to: "1.1.0", file: "/cache/pending/KiroCrew-1.1.0.zip", asked: true }]);
  assert.deepStrictEqual(windowsShown, []);
  const installing = h.payloads.filter((p) => p.state === "installing");
  assert.ok(installing.length > 0);
  for (const p of installing) assert.strictEqual(p.reopens, false, "a Windows install on a plain quit does not relaunch");
});

test("on Windows an update the person chose goes in at their next quit after they opened the app too early", async () => {
  // docs/decisions/2026-12-23-a-windows-update-is-prepared-beside-the-running-app-and-switched-at-the-quit.md:
  // the installer leaves alone an app that is opened while it unpacks. The overnight update
  // is off, so nothing but the person's earlier choice stages the update again.
  const data = {};
  const store = { get: (key, fallback) => data[key] ?? fallback, set: (key, value) => { data[key] = value; } };
  const session = (overnightOn = false) => installHarness({
    osPlatform: "win32",
    onInstallStarting: (install) => noteInstall(store, install),
    getAutoDownloadPreference: (version) => overnightOn || waitsForQuit(store, "1.0.0", version),
  });
  const quits = async (h) => { h.quit(); await untilQuitAndInstall(h); return h.timeline.includes("quitAndInstall"); };
  const openedTooEarly = () => forgetSettled(store, "1.0.0", { osPlatform: "win32", argv: ["KiroCrew.exe"] });

  const first = session();
  first.fire("update-available", { version: "1.1.0" });
  assert.ok(!first.payloads.some((p) => p.state === "downloading"), "it waits for the person's yes");
  await first.updater.download();
  first.fire("update-downloaded", { version: "1.1.0" });
  assert.ok(await quits(first));

  // Twice, because the second quit's installer can meet the same.
  for (const again of ["again", "once more"]) {
    openedTooEarly();
    assert.equal(failedTarget(store, "1.0.0", "win32"), "", "nothing failed");
    const h = session();
    h.fire("update-available", { version: "1.1.0" });
    assert.ok(h.payloads.some((p) => p.state === "downloading"), `it is staged ${again} without a click`);
    h.fire("update-downloaded", { version: "1.1.0" });
    assert.ok(await quits(h), again);
  }

  // A newer version is another question.
  openedTooEarly();
  const newer = session();
  newer.fire("update-available", { version: "1.2.0" });
  assert.ok(!newer.payloads.some((p) => p.state === "downloading"));
});

test("on Windows an update that only the overnight switch fetched does not outlive that switch", async () => {
  const data = {};
  const store = { get: (key, fallback) => data[key] ?? fallback, set: (key, value) => { data[key] = value; } };
  const h = installHarness({ osPlatform: "win32", onInstallStarting: (install) => noteInstall(store, install), getAutoDownloadPreference: () => true });
  h.fire("update-available", { version: "1.1.0" });
  h.fire("update-downloaded", { version: "1.1.0" });
  h.quit();
  await untilQuitAndInstall(h);
  forgetSettled(store, "1.0.0", { osPlatform: "win32", argv: ["KiroCrew.exe"] });
  assert.equal(waitsForQuit(store, "1.0.0", "1.1.0"), false);
});

test("on Linux a quit-time install records nothing", async () => {
  const { h, records } = stagedQuitHarness({ osPlatform: "linux" });
  h.quit();
  await untilQuitAndInstall(h);
  assert.deepStrictEqual(records, []);
});
