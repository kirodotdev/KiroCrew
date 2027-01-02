const electron = require("electron");
const {
  app,
  BrowserWindow,
  nativeTheme,
  dialog,
  shell,
  ipcMain,
  session,
  crashReporter,
} = electron;
const Store = require("electron-store");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { createLaunchLog } = require("./launch-log");

// First, so the stdio 'error' listeners are attached before anything writes to
// the console: a write to a dead tty must not become an uncaughtException that
// the safety net mirrors back to the same tty (#15950).
const launchLog = createLaunchLog({
  append: (entry) => fs.appendFileSync(gatewayLogPath(), entry),
});

const { findConfiguredDashboardPort } = require("./data-home");
const { onQuitForUpdate } = require("./close-action");
const { createUnsavedEdits, createUnsavedQuit } = require("./unsaved-edits");
const { defaultedPort } = require("./gateway-auth-hint");
const {
  appBundlePath,
  classifyBundleLocation,
  containingDirForBundle,
  shouldOfferRelocation,
  describeLocation,
} = require("./bundle-location");
const { readTranslocationSource, isInApplications, openAfterThis } = require("./translocated-start");
const { DEFAULT_REMOTE_BIN } = require("./remote-token");
const { themeSplashUrl } = require("./theme-splash");
const {
  fallbackLocalPort,
  isSelectablePort,
  legacyMigrationPort,
  migrateRemoteHostConfig,
  selectLaunchPort,
} = require("./host-config");
const { isLocalGatewayEnabled } = require("./local-gateway");
const {
  createDesktopSharing,
  menuVisibility,
  sharingSwitchOn,
} = require("./connected-computers-desktop");
const { seedRenamedStore } = require("./store-rename");
const { STORE_FILE_MODE, tightenStoreFileMode } = require("./store-file-mode");
const { resolveHome } = require("./home-dir");
const { gatewayFetch } = require("./gateway-socket");
const { internalSecretFor } = require("./local-token");
const { classifyFirstLoadReadiness, identityFamily } = require("./instance-guard");
const { EDITION_LTS, readBakedEdition } = require("./edition");
const { describeLostLock } = require("./singleton-lock");
const { startLinuxDesktopIntegration } = require("./linux-desktop-integration");
const { describeChromiumSandboxOff, showChromiumSandboxNotice } = require("./chromium-sandbox-notice");
const { findKirocrewBin } = require("./find-bin");
const { resolveLinuxInstall, readExternallyManaged, runStartupApply } = require("./auto-update");
const { createStartupGatewayProbe } = require("./runtime/update/gateway-probe");
const { createInstallSplash } = require("./runtime/update/install-splash");
const installRetry = require("./runtime/update/install-retry");
const { readPolicyGovernance } = require("./runtime/update/policy-source");
const { reregisterBundleIfManaged } = require("./mac-launch-services");
const { initNativeLogging } = require("./native-logging");
const { watchSessionLock } = require("./session-lock");
const { createSessionEndStop } = require("./session-end-stop");
const { watchDisplayJournal } = require("./display-journal");
const { armCrashCollector, collectCrashReports } = require("./crash-collector");
const { initGpuPolicy } = require("./disable-gpu");
const { applyAuthServerAllowlist } = require("./auth-allowlist");
const { initGpuCrashFallback } = require("./gpu-crash-fallback");
const { isRelaunching, restartKind, comesBack, watchRelaunch, relaunchAsChild } = require("./relaunch-intent");
const { opensBehind, takeOpenedBehind } = require("./opened-behind");
const { createQuitHold } = require("./quit-hold");
const { cancelPendingTrayHide } = require("./hide-to-tray");
const { exitImmersiveModes } = require("./blocking-prompt");
const { createMetricsRecorder } = require("./perf-metrics");
const { initMochi, shutdownMochi, setMochiContentProtection } = require("./mochi/index");
const {
  borrowSessionToken, sessionCookieHeader, sessionPortShared, setSharedPortCheck,
} = require("./gateway-session-token");
const { sessionFetch } = require("./gateway-request");
const { createAppWindowHost } = require("./app-window-host");
const { clearCacheOnUpgrade } = require("./upgrade-cache");
const { waitWhileGatewayStarts } = require("./gateway-wait");
const {
  dashboardWindowFor, hostsDashboard, openDashboardRoute, openDashboardSession,
} = require("./dashboard-session");
// A session opened from an app's window is a user-intent show: unhide the app a
// fullscreen tray-close hid, then bring it in front, as the summon hotkey does.
const SURFACE_APP = {
  showApp: () => {
    if (process.platform === "darwin" && typeof app.show === "function") app.show();
  },
  focusApp: () => {
    if (process.platform === "darwin") app.focus({ steal: true });
  },
};
const { openExternalSafely } = require("./external-scheme");
const { createDeepLinkHandler, installDeepLinks, installNavigateReady } = require("./deep-link-handler");

// An update install stops the gateway and quits the app. Close the windows apps declare
// through the desktop window host at dispatch, so none floats orphaned over the vanished
// dashboard during the quit handoff, and reopen them if the install fails and the
// gateway is restored. Both are best-effort: they must never block an update or its
// recovery.
function closeAppWindowsForUpdate() {
  try { appWindowHost?.suspend(); } catch { /* best effort */ }
}
function reopenAppWindowsAfterUpdate() {
  try { appWindowHost?.resume(); } catch { /* best effort */ }
}
/** The desktop windows and shortcuts apps declare in their manifest; see app-window-host.js. */
let appWindowHost = null;
const { createGatewaySupervisor } = require("./gateway-supervisor");
const {
  createShellBundleWatch,
  promptRestartForPrunedBundle,
} = require("./shell-bundle-watch");
const { createWindowLifecycle } = require("./window-lifecycle");
const { createIpcRegistrar } = require("./ipc-registrar");
const { createPetContentProtection } = require("./pet-content-protection");
const { registerSignInAgain } = require("./sign-in-again");
const { createGrantReadings, registerComputerUseGrant, watchRealInput } = require("./computer-use-grant");
const { init: initDesktopAgent } = require("./runtime/desktop-agent/index");
const { createOpenInApp } = require("./runtime/desktop-agent/open-in-app");
const { createTrayFace } = require("./runtime/desktop-agent/tray-face");
const { init: initPermissionGuide } = require("./runtime/permission-guide/index");
const { createAskAppOpener } = require("./runtime/desktop-agent/ask-app");
const { readFrontApp } = require("./runtime/desktop-agent/front-app");
const { parseRecordedHotkey } = require("./global-hotkey");
const { shellShortcutReservations } = require("./shell-shortcut-reservations");
const { createDownloadExpectations } = require("./download-expectations");
const { installEarlyBootGuard } = require("./early-boot-guard");

// Everything from here to `app.whenReady()` runs synchronously at module load,
// before Chromium is ready and before any window, tray, or crash reporter
// exists. The guard turns a throw anywhere in that span into a log entry, a
// native error box, and exit(1) instead of a silent process death. `glog` and
// `gatewayLogPath` are function declarations further down; they hoist, so the
// guard can call them when it fires. The ready handler releases it once the
// post-ready safety net below can take over.
const releaseEarlyBootGuard = installEarlyBootGuard({
  app,
  dialog,
  glog,
  logPath: gatewayLogPath,
});

// Carry settings across the npm name rename before electron-store opens the
// destination. Construction writes defaults, after which the seed could no
// longer distinguish a first launch from an existing store.
//
// Capture whether this install already existed BEFORE either the rename-seed or
// construction can create the file: a FRESH install gets the summon hotkey
// opted OUT (globalHotkey "") just below, while an upgrading user keeps their
// existing null (the auto-bound platform default) untouched. The seed carrying
// legacy settings also counts as "not fresh".
const storeConfigFile = path.join(app.getPath("userData"), "config.json");
const storeFileExistedBeforeBoot = fs.existsSync(storeConfigFile);
const renameSeedCarriedSettings = seedRenamedStore(app.getPath("userData"), {
  log: (message) => glog("store migration: " + message),
});
const isFreshInstall = !storeFileExistedBeforeBoot && !renameSeedCarriedSettings;

const store = new Store({
  // Owner-only on every save; see store-file-mode.js.
  configFileMode: STORE_FILE_MODE,
  defaults: {
    remoteHost: "",
    kirocrewBinPath: DEFAULT_REMOTE_BIN,
    remoteHosts: {},
    sshTimeoutMs: 20000,
    windowState: null,
    globalHotkey: null, // system-wide summon accelerator: null = platform default, "" = disabled, string = custom (see global-hotkey.js). A fresh install is seeded "" below so the default hotkey is opt-in; an upgrading user keeps null.
    lastNudgedVersion: "",
    themeAccent: "",
    updateChannel: "",
    // No autoDownloadUpdates default: the app's auto-download follows the
    // gateway's overnight_update switch (runtime/update/overnight.js), and an
    // old stored false is never read.
    runLocalGateway: true,
    // "background" or "quit". See close-action.js.
    closeAction: "background",
    // Only false hides it, and only while the close button quits. See tray-icon.js.
    showTrayIcon: true,
    // Only true hides a minimized window, and only while a tray icon can bring
    // it back. See minimize-to-tray.js.
    minimizeToTray: false,
    // Only false lets screen capture see the desktop pets. See pet-content-protection.js.
    petContentProtection: true,
    linuxFrameless: null,
    // Written by gpu-crash-fallback.js when the GPU process dies at startup;
    // read before Chromium initializes on the next launch.
    gpuSoftwareFallback: null,
    // Off, with no shortcut, until setup turns it on (runtime/desktop-agent/).
    desktopAgent: { enabled: false, hotkey: "" },
  },
});
tightenStoreFileMode(store.path, { log: (message) => glog("store mode: " + message) });

// Opt the summon hotkey OUT for FRESH installs only. Before this, a null/unset
// globalHotkey auto-bound the platform default (Cmd+Shift+K on macOS, which is
// Slack's "compose a new message" chord) — a global accelerator is exclusive, so
// the app swallowed it for every other program out of the box. New installs now
// start with it disabled ("") and opt in deliberately. An UPGRADING user is left
// at null and keeps the hotkey they already had, so nothing is yanked from under
// them. Written once, at store creation; a later launch finds the file and skips.
// The fresh-vs-upgrade decision is the pure planFreshInstallHotkeySeed() helper,
// unit-tested in global-hotkey.test.js.
const { planFreshInstallHotkeySeed } = require("./global-hotkey");
const hotkeySeed = planFreshInstallHotkeySeed(store.get("globalHotkey"), isFreshInstall);
if (hotkeySeed !== null) {
  store.set("globalHotkey", hotkeySeed);
}

const KIROCREW_HOME = resolveHome();

// dashboard.url in the resolved data home is the backend source of truth.
const CONFIGURED_PORT = findConfiguredDashboardPort(fs, path, [KIROCREW_HOME]);

// Resolved above the migration because both readers need it: an explicit
// override is the port this launch binds, so it is also the port a legacy crew
// has to be keyed under. 0 means absent or unusable.
const ENV_PORT = (() => {
  const raw = process.env.KIROCREW_PORT;
  if (!raw) return 0;
  const parsed = parseInt(raw, 10);
  // isSelectablePort, not just a range check: an override short-circuits
  // selection, so a port selection would REFUSE reaches the launch through here
  // untouched. Port 80 is refused because the shell's own URL loses it --
  // `new URL("http://localhost:80").port` is "" -- so every per-port lookup
  // misses, `isGatewayLocalForWindow` reads a tunnelled crew as local, and the
  // idle heartbeat sends `X-Internal-Secret` to it. Guarding only the selection
  // path left this route open: `legacyMigrationPort` then keyed a `remoteHosts`
  // entry under 80 as well, which is the miss that makes the crew read as local.
  if (isSelectablePort(parsed)) return parsed;
  // An unusable value counts as absent rather than as a request for the product
  // default, so every launch with no usable port of its own takes the same
  // decision through selection. The warning stays, because the value was given
  // and ignored.
  console.warn('Invalid KIROCREW_PORT="' + raw + '", choosing a port as if it were unset');
  return 0;
})();

// Ahead of port selection, because selection is the reader that has to see the
// crew. A legacy `remoteHost` carries no port of its own, so until it is folded
// into `remoteHosts` there is no configured crew for selection to weigh, and the
// launch decides as though the machine had none -- which is the shadowing this
// whole path exists to prevent.
if (migrateRemoteHostConfig(store, legacyMigrationPort({
  envPort: ENV_PORT,
  configuredPort: CONFIGURED_PORT,
}))) {
  glog("Migrated legacy remoteHost into remoteHosts before selecting a port");
}

function resolvePort() {
  if (ENV_PORT) return ENV_PORT;
  return selectLaunchPort({
    store,
    configuredPort: CONFIGURED_PORT,
    localGatewayEnabled: isLocalGatewayEnabled(store),
    log: glog,
  });
}

// How long the main window may wait for the gateway to be looked for and spawned.
// That takes 64 to 80 ms on an M2 Mac, and more on a slower computer. One that is not
// spawned by then has to wait until the window is built, and the first chat comes 0.3 s later.
const SPAWN_BEFORE_WINDOW_MS = 250;

const PORT = resolvePort();
const BACKEND_URL = "http://localhost:" + PORT;

// The LTS edition is a side-by-side app like nightly (packaging/build-desktop.sh
// "KiroCrew LTS"), so its own name and app ID keep it apart from production. // brand-ok
const IS_LTS_BUILD = readBakedEdition() === EDITION_LTS;
app.name = identityFamily(app.getVersion()) === "nightly"
  ? "Kiro Crew Nightly"
  : IS_LTS_BUILD ? "Kiro Crew LTS" : "Kiro Crew";

// Windows groups and pins the live window by this ID. Nightly and LTS must
// remain side-by-side with stable, matching the packaged app IDs.
if (process.platform === "win32") {
  const appUserModelId = identityFamily(app.getVersion()) === "nightly"
    ? "com.amazon.kiro.crew.nightly"
    : "com.amazon.kiro.crew";
  // LTS: the production ID plus ".lts", the packaged win.appId build-desktop.sh
  // derives from package.json build.appId (electron-builder strips `build` from
  // the packaged package.json, so it cannot be read here).
  app.setAppUserModelId(IS_LTS_BUILD ? `${appUserModelId}.lts` : appUserModelId);
}

function gatewayLogPath() {
  let directory;
  try {
    directory = app.getPath("logs");
  } catch {
    directory = os.tmpdir();
  }
  try {
    fs.mkdirSync(directory, { recursive: true });
  } catch {
    // Logging is diagnostic and must never block launch.
  }
  return path.join(directory, "gateway-launch.log");
}

// The console mirror stops once stdio is dead; see launch-log.js.
function glog(line) {
  launchLog.glog(line);
}

function gwarn(line) {
  launchLog.gwarn(line);
}

function gerror(line) {
  launchLog.gerror(line);
}

/**
 * The X-Internal-Secret to send to `gatewayUrl`, or "" to send none.
 *
 * Only the entry the gateway published for the dialed listener counts
 * (`internalSecretFor`), so the secret can authenticate only against the
 * listener it is sent to. The home-wide `.local_secret` is never read here: it
 * is a last-writer-wins slot, and a loopback port can be a tunnel's local end
 * or another gateway, so sending it there could hand over a credential minted
 * elsewhere.
 *
 * Re-read on every call. The gateway rotates this secret across restarts, so
 * caching turns a successful recovery into a stream of spurious 403s.
 *
 * @param {string} gatewayUrl the URL the request is about to dial
 * @returns {string}
 */
function readInternalSecret(gatewayUrl) {
  return internalSecretFor({ gatewayUrl, home: resolveHome(), path, fs });
}

let isQuitting = false;
// Why this quit happens, for the gateway: only a quit the user chose ends the YOLO
// and chat trust it keeps across every other exit. An update's quit and the OS
// ending the session are not one. On macOS and Linux powerMonitor's `shutdown` says
// the OS is ending it (watched once the app is ready); on Windows `before-quit` is
// not emitted for a shutdown, restart or log off at all, and the main window's
// `session-end` says it instead (sessionEndStop below). The managed update lane
// reads `osSessionEnding` too: a session end's quit runs no update command.
let quittingForUpdate = false;
let osSessionEnding = false;
// First, so that the relaunch noted below is this one.
if (process.platform === "linux" && resolveLinuxInstall().kind === "package") relaunchAsChild(app);
// A relaunch (GPU fallback, update Restart now, the dashboard relaunch, a managed
// apply) is a restart, not a user stop: every `app.relaunch()` is noted.
watchRelaunch(app);
// This start is the return after a plain quit that had an update: nothing of it comes in front.
const openedBehind = takeOpenedBehind({ app });
let desktopMetricsRecorder = null;
let windows = null;
// The desktop agent's shortcut, panel and tray items (runtime/desktop-agent/).
let desktopAgent = null;
// The guide an Allow shows under System Settings (runtime/permission-guide/).
let permissionGuide = null;
// The kirocrew:// deep-link handler (armed by the single-instance winner below).
let deepLinks = null;
/** Whether a window's page has mounted its `navigate` listener (`installNavigateReady`). */
let takesRoute = () => false;
// The window a start-time update apply shows while its command runs.
const installSplash = createInstallSplash({
  BrowserWindow,
  page: path.join(__dirname, "loading.html"),
  log: glog,
  isQuitting: () => isQuitting,
});

/** The main window's dashboard view webContents, or null while there is none. */
function mainDashboardContents() {
  const win = windows && windows.getMainWindow();
  if (!win || win.isDestroyed() || !win._mcView) return null;
  const wc = win._mcView.webContents;
  return wc && !wc.isDestroyed() ? wc : null;
}

/**
 * Deliver a resolved kirocrew:// route to the main window, the one connected
 * to this machine's gateway, which is where a slot key names a session. An
 * empty route only raises it. A session route is sent only while the view
 * serves the gateway's origin -- an app window's own routing check -- and
 * the window is raised only then, so an undeliverable link moves nothing and
 * stays held.
 */
function deliverDeepLink(route) {
  if (!windows) return false;
  if (!route) return windows.showMainWindow({ focus: true });
  const wc = mainDashboardContents();
  if (!wc || !hostsDashboard(wc, BACKEND_URL)) return false;
  windows.showMainWindow({ focus: true });
  wc.send("navigate", route);
  return true;
}

// Whether a dashboard document has finished loading in this run, owned by the
// GPU-crash fallback (the single-instance winner arms it below). The dead-
// renderer dialog reads it to tell a renderer that never started from one
// that crashed later.
let dashboardLoaded = () => false;

// The native-logging result, kept because its `tightenLiveLog` can only run once
// Chromium has opened `--log-file` — which is after `app.whenReady`, in a
// different scope from the pre-ready arming call. Null when this process is not
// the lock winner and so never armed logging at all.
let nativeLogging = null;

let crashScan = null;
// Separate from `crashScan` so a scan that failed is not retried on every call:
// the failure is a broken path or a missing directory, not a transient.
let crashScanDone = false;

/**
 * Scan for crash artifacts once per app session, on first demand.
 *
 * LAZY on purpose, unlike `initNativeLogging` above. Native logging has to be
 * armed before Chromium initializes, but this only READS what a previous run
 * left behind — and it reads files, on the launch immediately after a crash,
 * which is the launch a user is already watching impatiently. Nothing needs the
 * answer until the dashboard's crash notice asks for it, so it costs nothing
 * until then and nothing at all on a run where the dashboard never opens.
 */
function scanCrashArtifacts() {
  if (crashScanDone) return crashScan;
  crashScanDone = true;
  try {
    crashScan = collectCrashReports({
      logsDir: path.dirname(gatewayLogPath()),
      crashDumpsDir: app.getPath("crashDumps"),
      // macOS only. `.ips` reports are the ONLY channel that captures a
      // main-process abort the Crashpad handler did not survive to write, so
      // they are worth a second directory here. Linux and Windows have no
      // equivalent user-readable per-app report directory, and passing "" makes
      // the collector skip the scan rather than guess at a path.
      diagnosticReportsDir: process.platform === "darwin"
        ? path.join(app.getPath("home"), "Library", "Logs", "DiagnosticReports")
        : "",
      appName: app.getName(),
      // BOTH names, because they are different strings and neither derives from
      // the other: `electron/package.json` sets `executableName` to
      // `kirocrew-desktop` (and the nightly channel overrides it again), while
      // `getName()` is `Kiro Crew`. Off darwin a minidump is our only crash
      // channel, so recognising the executable name is what makes Linux work.
      execName: path.basename(process.execPath),
      fs,
      log: glog,
    });
  } catch (e) {
    // A diagnostic that breaks the launch it exists to explain is worse than no
    // diagnostic. `getPath`/`getName` are the only calls here that can throw.
    glog("crash scan unavailable: " + (e && e.message));
    crashScan = null;
  }
  return crashScan;
}

const requestQuit = () => {
  // Window close handlers consult this synchronously. Set it before app.quit()
  // so a real quit can never be misread as a hide-to-tray request.
  isQuitting = true;
  app.quit();
};

// A Quit a person starts asks first when a window holds an unsaved edit
// (#59548, unsaved-edits.js). It takes the quit it would run otherwise, so
// with nothing unsaved each road quits exactly as before.
const unsavedEdits = createUnsavedEdits({ ipcMain, webContents: electron.webContents });
const quitAsking = createUnsavedQuit({
  dialog,
  countUnsaved: () => unsavedEdits.count(),
  isQuitting: () => isQuitting,
  log: (msg) => glog(msg),
});

// An update install closes every window BEFORE it emits before-quit, so the
// flag has to be set here as well or the main window hides to tray instead of
// closing and the install never reaches ShipIt (#29449, see close-action.js).
onQuitForUpdate(electron.autoUpdater, () => {
  if (!isQuitting) glog("update: installer is quitting the app; window closes no longer hide to tray");
  isQuitting = true;
  quittingForUpdate = true;
});

// Only the lock winner may arm native logging. A rejected second instance must
// not rotate chromium.log out from under the primary process.
if (!app.requestSingleInstanceLock()) {
  glog(describeLostLock({ userDataDir: app.getPath("userData") }));
  app.exit(0);
} else {
  // Record the moment this build became able to collect crashes, BEFORE the
  // crash reporter can produce one. The scan below is lazy — it runs when the
  // dashboard first asks — and the first scan has to distinguish artifacts that
  // predate this feature (which are history, and are marked seen without being
  // read) from ones this build produced. Deciding that at scan time answers the
  // wrong question: an app that crashes before the dashboard ever opens would
  // have its dump written off as pre-existing on the next launch, which is
  // exactly the crash worth reporting. This writes only the cutoff, does not
  // read any artifact, and is idempotent — a second launch keeps the first
  // stamp — so it is cheap enough to sit on the boot path.
  //
  // THE ORDER OF THESE TWO CALLS IS LOAD-BEARING. This must precede
  // `initNativeLogging`, because that is what calls `crashReporter.start()` and
  // so what makes Crashpad able to write a dump at all. Stamping afterwards
  // leaves a window — short, but covering precisely the startup crashes this
  // feature is most needed for — in which a dump exists with no cutoff on
  // record. The next launch then stamps a cutoff LATER than that dump's mtime,
  // the first scan reads it as history, and it is marked seen without ever being
  // surfaced: the crash is silently lost, which is the one outcome this whole
  // feature exists to prevent. Do not reorder for tidiness. Arming first is also
  // free: `armCrashCollector` uses nothing `initNativeLogging` sets up, neither
  // call creates `logsDir`, and the state write fails soft (logs and returns
  // null) rather than throwing.
  armCrashCollector({
    logsDir: path.dirname(gatewayLogPath()),
    fs,
    log: glog,
  });

  nativeLogging = initNativeLogging({
    logsDir: path.dirname(gatewayLogPath()),
    appendSwitch: (name, value) => app.commandLine.appendSwitch(name, value),
    startCrashReporter: (options) => crashReporter.start(options),
    fs,
    log: glog,
  });

  // Chromium reads GPU switches during initialization, so the GPU policy (opt-in
  // via KIROCREW_DISABLE_GPU / --disable-gpu, auto on a Windows RDP session,
  // forced on by KIROCREW_DISABLE_GPU=0 / --enable-gpu)
  // must run inside the lock-winner branch and before app ready. Reading the
  // winning process's env/argv also avoids pretending a second-instance argv
  // handoff can repair the renderer that already launched.
  initGpuPolicy({
    appendSwitch: (name) => app.commandLine.appendSwitch(name),
    env: process.env,
    argv: process.argv,
    log: glog,
  });

  // Chromium reads the integrated-auth allowlist at network-service start, so
  // an edition's baked allowlist must reach the command line before app ready.
  // The public build bakes none and this appends nothing; Windows then follows
  // its security-zone policy (see auth-allowlist.js).
  applyAuthServerAllowlist({
    appendSwitch: (name, value) => app.commandLine.appendSwitch(name, value),
    log: glog,
  });

  // Keep the profile's network files (the cookie store among them) in
  // `<userData>/Network` on Linux and macOS, as Chromium already does on Windows.
  // Chromium reads its feature list before app ready. At launch it moves an
  // existing profile's files there, so the sign-in is kept, and removes what is
  // left at the old place.
  app.commandLine.appendSwitch("enable-features", [
    app.commandLine.getSwitchValue("enable-features"), "TriggerNetworkDataMigration",
  ].filter(Boolean).join(","));

  // Same timing constraint as the GPU policy above: a persisted software-rendering
  // decision has to reach Chromium before it initializes. Also arms the
  // `child-process-gone` listener that makes that decision, so a GPU process
  // that dies before the dashboard loads relaunches the app once in software
  // mode instead of letting Chromium abort it with no window and no log.
  const gpuFallback = initGpuCrashFallback({
    app,
    store,
    backendUrl: BACKEND_URL,
    isQuitting: () => isQuitting,
    requestQuit,
    log: glog,
  });
  dashboardLoaded = gpuFallback.dashboardLoaded;

  // kirocrew:// deep links: bare `kirocrew://` raises the window and
  // `kirocrew://chat?sid=<slot>` opens that session. A session link is held
  // until the dashboard document reports `navigate-ready` (its `navigate`
  // listener is mounted), so a link that LAUNCHED the app is applied once the
  // SPA can take it. Registered here, before `whenReady`, because macOS
  // delivers a launching URL through `open-url` during startup and drops it
  // when no listener is attached. The Ask app's `kirocrew://ask` and its
  // Quit's `kirocrew://ask/quit` go to the desktop agent, composed later, so
  // it is read when each link arrives.
  deepLinks = createDeepLinkHandler({
    deliver: deliverDeepLink,
    desktopAgent: {
      ask: (request) => desktopAgent?.ask(request) === true,
      askAppQuit: () => desktopAgent?.askAppQuit(),
      // An LTS build shows no Feature Previews switch to open.
      previewOff: () => !IS_LTS_BUILD && desktopAgent?.previewOff() === true,
      reread: async () => desktopAgent?.refresh(),
    },
    frontApp: () => readFrontApp(),
    log: glog,
  });
  installDeepLinks({ app, handler: deepLinks, log: glog });
  // The close notice's click waits for the same ack (close-hide-notice.js).
  takesRoute = installNavigateReady({
    app,
    ipcMain,
    handler: {
      navigateReady: () => { deepLinks.navigateReady(); windows?.closeHideNavigation.navigateReady(); },
      navigationStarted: () => { deepLinks.navigationStarted(); windows?.closeHideNavigation.navigationStarted(); },
    },
    whenGatewayServes: () => earlyPage?.whenSettled(),
    isDashboardContents: (contents) => Boolean(contents) && contents === mainDashboardContents(),
  });
  // On Windows and Linux the URL that launched THIS instance is in its own
  // argv; `second-instance` fires only for later launches. macOS argv carries
  // no URL, so this finds nothing there.
  deepLinks.handleArgv(process.argv);

  app.on("second-instance", (_event, argv) => {
    // During a start-time update apply the install window is the only one, so
    // it is what a relaunch brings forward. On Windows and Linux a kirocrew://
    // link launches a second copy with the URL in argv; route to it. Otherwise
    // a relaunch is explicit intent to see the existing window. The window owner
    // cancels a pending fullscreen/tray hide before restore/show/focus.
    // Before the main window exists the show reaches nothing, so the window
    // owner notes it and builds that window shown (an Ask launch included).
    installSplash.raise();
    if (quitHold.reopen(argv)) return;
    // The Windows installer opens the app after an update, and the person has already done so.
    if (opensBehind(argv)) return;
    if (deepLinks && deepLinks.handleArgv(argv)) return;
    windows?.noteShowRequest();
    windows?.showMainWindow({ focus: true });
  });
  // macOS reopens a running app (Dock, Finder) through `activate`, not
  // `second-instance`, and the boot's own activate handler exists only after
  // the apply. A reopen before the main window exists is a show request the
  // window owner keeps for that window; once it exists this does nothing.
  app.on("activate", () => installSplash.raise());
  app.on("activate", () => windows?.noteShowRequest());
  app.on("activate", () => quitHold.reopen());
}

// Factories are created at module load, before any renderer can change settings.
// In particular, the supervisor snapshots runLocalGateway once for this launch.
// The shell-bundle watch is declared first because the supervisor reports
// stale-bundle respawns to it, and it reads the supervisor's update handoff.
const shellBundleWatch = createShellBundleWatch({
  // Electron's unpatched fs: the patched one can answer for a deleted app.asar
  // from its archive cache.
  fs: require("original-fs"),
  path,
  processObj: process,
  isPackaged: app.isPackaged,
  isQuitting: () => isQuitting,
  isUpdating: () => gateway.isInstallingUpdate(),
  log: glog,
  onPruned: () => promptRestartForPrunedBundle({ dialog, requestQuit, log: glog }),
});
const gateway = createGatewaySupervisor({
  app,
  store,
  BrowserWindow,
  nativeTheme,
  dialog,
  shell,
  port: PORT,
  backendUrl: BACKEND_URL,
  home: KIROCREW_HOME,
  getMainWindow: () => windows?.getMainWindow() || null,
  isQuitting: () => isQuitting,
  requestQuit,
  cancelPendingTrayHide,
  exitImmersiveModes,
  log: glog,
  warn: gwarn,
  error: gerror,
  logPath: gatewayLogPath,
  // The port a successor re-exec'd from the error dialog will select. That
  // successor starts with the local-gateway setting on, which is why the
  // setting is named here rather than read: the store write that turns it on
  // and this prediction describe the same next process. Running the same pure
  // function that successor will run is what keeps the two answers identical.
  // The port the successor will BIND, which is a different question from the
  // port this launch targets: selection names a crew's port so a live tunnel
  // there is adopted, and a new gateway must not bind that same port. This
  // process pins the answer into the successor's environment, so the port it
  // watches is the port the successor takes.
  predictLocalPort: () => fallbackLocalPort(store, glog),
  // The respawned backend can be healthy while this app's own bundle is gone.
  onStaleBundleRespawn: () => shellBundleWatch.checkNow(),
  // The tray's quit label depends on a gateway this app started: re-read it on
  // every spawn, exit, stop or switch to a remote gateway.
  onOwnedGatewayChange: () => { windows?.refreshTrayMenu(); void desktopAgent?.refresh(); },
  // The desktop agent is offered only while this app's child holds the port,
  // which a spawn does not yet when it is announced: re-check once it serves,
  // at boot and after every respawn.
  onOwnGatewayServing: () => { void desktopAgent?.refresh(); },
  currentThemeSplash: () => themeSplashUrl(app.getPath("userData")),
  readInternalSecret,
  onConnectedComputersState: (state) => {
    windows?.menu.setSharingMenu(menuVisibility(state));
  },
  // A successor handoff exits with app.exit, which skips `before-quit`.
  keepRelaunchWindows: () => windows?.connectionWindows.keepForSuccessor() ?? null,
});
// No borrowed session cookie goes to a `localhost` port the gateway reports as shared.
setSharedPortCheck((url) => gateway.loopbackNameUncovered(url));

// The last part of a quit: this process, without a window, until the gateway it started
// has its stop. The tray icon goes when that wait starts: nothing behind it works then.
const quitHold = createQuitHold({
  app,
  comesBack,
  osEnding: () => osSessionEnding,
  onHold: () => windows?.getTray()?.destroy(),
  log: glog,
});

// Windows shutdown, restart and sign-out emit `session-end` on the main window
// and never `before-quit`, so the quit's stop below would never reach the
// gateway: start the same graceful stop there, once, without holding the
// session end. Every main window is watched, a recreated one too (the window
// lifecycle's onMainWindowCreated), and whichever of the session end and the
// quit stops the gateway first owns the stop. The session is ending for good
// (Electron emits the event only once Windows has decided), so the app counts as
// quitting from here: the supervisor reads the gateway's exit as expected and
// starts no new one, and a window close no longer hides to the tray.
const sessionEndStop = createSessionEndStop({
  stop: (options) => gateway.stopOnQuit(options),
  onSessionEnd: () => {
    osSessionEnding = true;
    isQuitting = true;
  },
  log: glog,
});

// Connected computers (issue 29949), Linux only and only without a local
// gateway (a window on a Remote Crew only): this app supervises the local
// controller itself and offers it from the native menu; no page can reach it.
// The preview switch is read by the host before it starts, off the main
// thread; the menu items stay hidden unless the host runs, so with the preview
// off nothing is shown and no host runs.
// The dashboard's share bridge (preload `connectedComputersAPI`): Linux with a
// local gateway, the case the native menu does not serve. Every share starts a
// consent-only desktop host, which reads the switch at its hello and refuses
// when the preview is off.
const CONNECTED_COMPUTERS_BRIDGE = process.platform === "linux" && isLocalGatewayEnabled(store);

const desktopSharing = process.platform !== "linux" || isLocalGatewayEnabled(store)
  ? null
  : createDesktopSharing({
    dialog,
    host: gateway.connectedComputers(),
    getWindow: () => windows?.focusedDashboardWindow() || windows?.getMainWindow() || null,
    getTargetPort: () => sharingTargetPort(),
    getBundledCli: () => gateway.connectedComputersCli(),
    log: glog,
  });

/** The local port of the focused dashboard's crew: its own forward, never a page value. */
function sharingTargetPort() {
  const win = windows?.focusedDashboardWindow();
  const wc = win && win._mcView && win._mcView.webContents;
  if (wc && !wc.isDestroyed()) {
    const port = Number.parseInt(defaultedPort(wc.getURL()), 10);
    if (Number.isInteger(port) && port > 0) return port;
  }
  return PORT;
}

/** A remote-crew edit: re-send the connections, or start the host for the first one. */
function syncConnectedComputers() {
  if (!desktopSharing || isQuitting) return;
  const host = gateway.connectedComputers();
  if (host.state() === "running") void host.syncInstances();
  else host.start();
}

// Shared single-use registry of downloads the renderer explicitly asked for.
// The ipc bridge registers an expectation when the export path announces a
// download; the will-download handler consumes it, so only announced downloads
// auto-save to Downloads (everything else keeps Chromium's default handling).
const downloadExpectations = createDownloadExpectations();

windows = createWindowLifecycle({
  electron,
  store,
  backendUrl: BACKEND_URL,
  port: PORT,
  glog,
  logPath: gatewayLogPath,
  dashboardLoaded: () => dashboardLoaded(),
  readInternalSecret,
  mintLocalToken: (...args) => gateway.mintLocalToken(...args),
  fetchRemoteToken: (...args) => gateway.fetchRemoteToken(...args),
  isQuitting: () => isQuitting,
  requestQuit,
  quitAsking,
  stopsGatewayOnQuit: () => gateway.stopsGatewayOnQuit(),
  connectWindow: (...args) => gateway.connect(...args),
  syncTunnel: () => gateway.syncTunnel(),
  // Every saved or cleared connection, any window's: the sharing host lists them all.
  onConnectionEdited: syncConnectedComputers,
  downloadExpectations,
  desktopSharing,
  trayExtraItems: () => desktopAgent?.trayItems() || [],
  // A run whose panel is hidden may have had its only Stop there.
  onTrayRemoved: () => { void desktopAgent?.refresh(); },
  // The panel starts listening on a global shortcut, not a click on its page,
  // so it never raises the mic prompt; its setup step asks instead.
  mayAskForMic: (wc) => desktopAgent?.isPanelContents(wc) !== true,
  onMainWindowCreated: (win) => sessionEndStop.watch(win),
  connectedComputersBridge: CONNECTED_COMPUTERS_BRIDGE,
});

// Read before any pet overlay opens, so the first ones already follow the setting.
const petContentProtection = createPetContentProtection({
  store,
  apply: (on) => {
    setMochiContentProtection(on);
    appWindowHost?.setOverlayContentProtection(on);
  },
  log: glog,
});

// The dashboard page of an everyday launch, started beside the gateway. macOS only,
// where its odd launches were tried; docs/build/desktop-app.md says what it is worth.
let earlyPage = null;

const ipcRegistrar = createIpcRegistrar({
  electron,
  store,
  backendUrl: BACKEND_URL,
  port: PORT,
  windows,
  gateway,
  glog,
  closeAppWindowsForUpdate,
  reopenAppWindowsAfterUpdate,
  crashScan: scanCrashArtifacts,
  nativeLoggingStatus: () => nativeLogging,
  downloadExpectations,
  readInternalSecret,
  gatewayFetchFn: (url, init) => gatewayFetch(url, init, { home: resolveHome() }),
  fetchGatewayAuth: () => resolveGatewayAuth(BACKEND_URL),
  cookieHeader: sessionCookieHeader,
  petContentProtection,
  isOsSessionEnding: () => osSessionEnding,
  // A page that started beside the gateway asks before that gateway holds its port.
  whenGatewayServes: () => earlyPage?.whenSettled(),
  installSplash,
  connectedComputersEnabled: CONNECTED_COMPUTERS_BRIDGE,
  openConnectedComputersConsentHost: () => gateway.connectedComputersConsentHost(),
});

/**
 * Install again, at start, a macOS update the last quit did not bring in.
 * Resolves "relaunching" when the install's quit is under way; anything else
 * lets the boot go on, on the version that is installed. Never rejects.
 */
async function retryInstallAtStart(probeGateway) {
  if (process.platform !== "darwin" || !app.isPackaged) return "none";
  try {
    // Most starts have no install to repeat: probe nothing and read no policy for them.
    if (!installRetry.missed(store, app.getVersion())) return "none";
    if (openedBehind) {
      installRetry.leaveForNextQuit(store, { info: glog });
      return "deferred";
    }
    // The renderer has reported no policy verdict yet, so the policy file is
    // read here; a file that cannot be read counts as governed.
    let governance = "unknown";
    try { governance = readPolicyGovernance(); } catch { governance = "unknown"; }
    // The start-time apply's own "is a gateway still up" probe; no answer counts as up.
    let gatewayRunning = true;
    try { gatewayRunning = (await probeGateway()).running === true; } catch { gatewayRunning = true; }
    const plan = installRetry.planAtStart({
      store,
      currentVersion: app.getVersion(),
      fileExists: (file) => fs.existsSync(file),
      governance,
      gatewayRunning,
      log: { info: glog, error: glog },
    });
    if (plan.action !== "retry") return plan.action;
    installSplash.show(plan.to);
    const outcome = await installRetry.retryAtStart({
      lane: ipcRegistrar.registerUpdater(),
      store,
      to: plan.to,
      log: { info: glog, error: glog },
    });
    // The main window replaces the install window on the "failed" path.
    return outcome;
  } catch (e) {
    glog(`[update] start-time retry threw: ${(e && e.message) || e}`);
    return "failed";
  }
}

/**
 * Warn when the running bundle cannot be replaced in place and offer the
 * supported macOS relocation. Never rejects: an updater diagnostic cannot
 * strand boot before the app has a window, tray, or gateway.
 */
async function offerRelocationIfUnupdatable() {
  const location = classifyBundleLocation(process.resourcesPath);
  const directory = containingDirForBundle(process.resourcesPath);
  let bundleWritable = true;
  if (directory) {
    try {
      fs.accessSync(directory, fs.constants.W_OK);
    } catch {
      bundleWritable = false;
    }
  }
  glog(
    "bundle location: " + location + " writable=" + bundleWritable
      + " (resourcesPath=" + (process.resourcesPath || "(none)") + ")",
  );
  if (!app.isPackaged || !shouldOfferRelocation(location, { bundleWritable })) {
    return location;
  }

  // The bundle a translocated copy shows. One that is in Applications already must not
  // be moved there: see translocated-start.js.
  const source = location === "translocated" ? readTranslocationSource(process.resourcesPath) : "";
  const installed = source !== "" && isInApplications(source);
  if (location === "translocated") glog("bundle location: the hidden copy shows " + (source || "(unknown)"));

  let response = 1;
  try {
    ({ response } = await dialog.showMessageBox({
      type: "warning",
      title: installed ? "Restart Kiro Crew from Applications?" : "Move Kiro Crew to Applications?",
      message: describeLocation(location, { bundleWritable }),
      detail: (installed ? "Restart it from your Applications folder to receive updates. "
        : "Move it to your Applications folder to receive updates. ")
        + "You can keep using it from here for now, but it will not update itself.",
      buttons: [installed ? "Restart from Applications" : "Move to Applications", "Continue Anyway"],
      defaultId: 0,
      cancelId: 1,
    }));
  } catch (error) {
    glog("bundle location: relocation prompt failed: " + (error && error.message));
    return location;
  }

  if (response !== 0) {
    glog("bundle location: user declined relocation from " + location);
    return location;
  }

  if (installed) {
    try {
      openAfterThis(source);
      glog("bundle location: opening " + source + " in place of the hidden copy");
      app.exit(0);
      return "leaving";
    } catch (error) {
      glog("bundle location: could not open the app from Applications: " + (error && error.message));
    }
    await showRelocationFailure({
      message: "Could not restart Kiro Crew from Applications.",
      detail: "In Finder, drag Kiro Crew out of your Applications folder and back into it, then open it from there.",
    });
    return location;
  }

  // A hidden copy whose source is unknown may be the app in Applications, which a move
  // would put into the Trash, so that one is left to the person.
  // moveToApplicationsFolder returns false (rather than throwing) when the
  // authorization prompt is cancelled. False and throw are both non-success.
  let moved = false;
  try {
    moved = (location !== "translocated" || source !== "") && app.moveToApplicationsFolder() !== false;
  } catch (error) {
    glog("bundle location: move to /Applications threw: " + (error && error.message));
  }
  if (moved) return location;

  glog("bundle location: move to /Applications did not complete");
  await showRelocationFailure({
    message: "Could not move Kiro Crew automatically.",
    detail: "Drag Kiro Crew into your Applications folder, then reopen it from there.",
  });
  return location;
}

async function showRelocationFailure({ message, detail }) {
  try {
    await dialog.showMessageBox({ type: "error", message, detail, buttons: ["OK"] });
  } catch {
    // Boot continues even when the failure dialog itself is unavailable.
  }
}

async function resolveGatewayAuth(backendUrl = BACKEND_URL) {
  // Keep the dashboard established credential order: local secret, explicit
  // SSH host, then a token borrowed from the already-authenticated session.
  // Every credential here is delivered to `backendUrl` as written, which is what
  // keeps the shell on one origin and its renderer on one storage bucket. What
  // makes that address safe for a locally minted token is the mint's own refusal:
  // `localhost` names both loopback families, so mintLocalToken() produces
  // nothing unless this gateway holds every family that host resolves to.
  const localValue = await gateway.mintLocalToken(backendUrl);
  if (localValue) return { value: localValue, viaCookie: false };
  const { token: remoteValue } = await gateway.fetchRemoteToken(defaultedPort(backendUrl));
  if (remoteValue) {
    return { value: remoteValue, viaCookie: false };
  }
  const borrowed = await borrowSessionToken({
    electronSession: session.defaultSession,
    backendUrl,
  });
  return borrowed ? { value: borrowed, viaCookie: true } : { value: "" };
}

// Last-resort safety net: preserve evidence and keep the process alive so the
// bounded renderer/gateway recovery paths can still run.
process.on("uncaughtException", (error) => {
  try {
    gerror("uncaughtException: " + (error && error.stack ? error.stack : error));
  } catch {
    // Logging must never throw from the safety net.
  }
});
process.on("unhandledRejection", (reason) => {
  try {
    gerror("unhandledRejection: " + (reason && reason.stack ? reason.stack : reason));
  } catch {
    // Same last-resort rule as uncaughtException.
  }
});

app.whenReady().then(async () => {
  // The crash reporter and the keep-alive safety net above are armed; from
  // here on an exception is recovered, not fatal.
  releaseEarlyBootGuard();

  // A managed SSH forward does not survive sleep; reopen it on wake. A no-op
  // unless this launch is keeping one.
  try {
    electron.powerMonitor.on("resume", () => {
      glog("power: resumed from sleep");
      gateway.reopenTunnel();
    });
  } catch (error) {
    glog("power: could not watch for resume: " + (error && error.message));
  }
  try {
    electron.powerMonitor.on("shutdown", () => { osSessionEnding = true; });
  } catch (error) {
    glog("power: could not watch for shutdown: " + (error && error.message));
  }

  // A dictation left running when the person locks the screen keeps the
  // microphone open in an empty room; the dashboard stops it on this message.
  try {
    watchSessionLock(electron.powerMonitor, () => electron.BaseWindow.getAllWindows(), glog);
  } catch (error) {
    glog("power: could not watch for screen lock: " + (error && error.message));
  }

  // Which displays existed and where the main window was at each sleep, wake,
  // lock and display change: without it a window left blank by a wake on
  // other displays leaves nothing in the log to read.
  try {
    watchDisplayJournal({
      platform: process.platform,
      powerMonitor: electron.powerMonitor,
      screen: electron.screen,
      getMainWindow: () => windows.getMainWindow(),
      log: glog,
    });
  } catch (error) {
    glog("display: could not watch power and display events: " + (error && error.message));
  }

  // Chromium has opened `--log-file` by now, so this is the moment the live log's
  // mode can be asserted rather than assumed. The pre-create in
  // `initNativeLogging` only holds if Chromium opened the inode it created; if it
  // unlinked and recreated the path instead, the file is sitting at the process
  // umask (0644) with the dashboard session token in it. Idempotent and
  // fail-soft — it logs and returns false rather than throwing — so it is cheap
  // enough to run unconditionally on every boot.
  try {
    nativeLogging?.tightenLiveLog();
  } catch (error) {
    glog("native log post-open chmod failed: " + (error && error.message));
  }

  const frameDecision = windows.platform.linuxFrameDecision;
  if (frameDecision) {
    glog(
      "linux frame decision: frameless=" + frameDecision.frameless
        + " reason=" + frameDecision.reason,
    );
  }

  // Debug-only and bounded. A diagnostic aid must never take the app down.
  try {
    desktopMetricsRecorder = createMetricsRecorder({
      dir: path.dirname(gatewayLogPath()),
      getAppMetrics: () => app.getAppMetrics(),
      log: (message) => glog("perf: " + message),
      meta: { electron: process.versions && process.versions.electron },
    });
    desktopMetricsRecorder.start();
  } catch (error) {
    try {
      glog("perf: metrics recorder failed to start: " + (error && error.message));
    } catch {
      // Ignore a failure in the failure logger.
    }
  }

  // An update the user armed whose quit-time apply was interrupted or failed is
  // finished HERE: before the gateway spawns and before the main window opens, so
  // the gateway and the app are never on different versions. While its command
  // runs, the install window says so. On success the app relaunches once into
  // the new bundle and this launch ends; on failure the installed version starts
  // and the updater shows the error.
  // A gateway from this bundle that outlived the quit holds the arm back, and
  // holds the macOS install retry back too (retryInstallAtStart below).
  const startupGatewayProbe = createStartupGatewayProbe({
    isCurrentBundleGateway: () => gateway.isCurrentBundleGateway(),
    probePortBinding: () => gateway.probePrimaryPortBinding(),
    probeLockHolder: () => gateway.probePrimaryLockHolder(),
    stopCommand: `kirocrew stop --port ${PORT}`,
  });
  const startupApply = await runStartupApply({
    app,
    store,
    resourcesPath: process.resourcesPath,
    log: { info: glog, error: (m, e) => glog(m + (e ? " " + ((e && e.stack) || e) : "")) },
    probeGateway: startupGatewayProbe,
    showApplying: (version) => installSplash.show(version),
  });
  if (startupApply.outcome === "relaunching") return;

  if (await offerRelocationIfUnupdatable() === "leaving") return;

  // Security and every non-update bridge are installed before the first
  // dashboard or untrusted browser WebContents can be created.
  ipcRegistrar.registerShell();
  // Behind the registrar's own local-dashboard gate; see sign-in-again.js.
  registerSignInAgain({
    ipcMain: electron.ipcMain,
    assertLocalDashboard: ipcRegistrar.assertLocalDashboard,
    backendUrl: BACKEND_URL,
    mintLocalToken: (url) => gateway.mintLocalToken(url),
  });
  // Behind the same gate, and before the first dashboard window so its first
  // click is seen; see computer-use-grant.js. One real-input watch serves both
  // asks that need a setup click. This app's own grant readings serve the
  // grant channels and the permission guide, which shows after an Allow.
  const realInput = watchRealInput({ app });
  const grantReadings = createGrantReadings({ systemPreferences: electron.systemPreferences, platform: process.platform });
  permissionGuide = initPermissionGuide({
    electron,
    app,
    platform: process.platform,
    backendUrl: BACKEND_URL,
    preloadPath: path.join(__dirname, "preload.js"),
    mintLocalToken: (url) => gateway.mintLocalToken(url),
    admitLocalSurface: ipcRegistrar.admitLocalSurface,
    isLocalSurface: (win) => windows.security.isGatewayLocalForWindow(win),
    readState: () => grantReadings.state(),
    // The guide's "Ask the agent" lands in the main window's chat, as a deep link does.
    mainContents: () => mainDashboardContents(),
    showMainWindow: () => windows?.showMainWindow({ focus: true }),
    log: glog,
  });
  registerComputerUseGrant({
    ipcMain: electron.ipcMain,
    app,
    assertLocalDashboard: ipcRegistrar.assertLocalDashboard,
    getGatewayOwnership: () => gateway.getGatewayOwnership(),
    ownsLocalListener: () => gateway.ownsLocalListener(),
    systemPreferences: electron.systemPreferences,
    desktopCapturer: electron.desktopCapturer,
    platform: process.platform,
    readings: grantReadings,
    openPane: (url) => openExternalSafely(shell.openExternal, url, glog),
    showGuide: (grant, asker) => permissionGuide.show(grant, asker),
    log: glog,
    inputWatch: realInput,
  });
  // Registers nothing until setup turns it on, and only for a gateway this app
  // spawned (the same ownership test). Re-checked on every spawn, exit or
  // switch the supervisor announces, and each time the main window connects to
  // that gateway (onOwnGatewayServing above).
  const askApp = createAskAppOpener({
    appBundle: () => appBundlePath(process.resourcesPath),
    readdir: (dir) => fs.readdirSync(dir),
    openPath: (target) => shell.openPath(target),
    log: glog,
  });
  desktopAgent = initDesktopAgent({
    electron,
    store,
    platform: process.platform,
    backendUrl: BACKEND_URL,
    preloadPath: path.join(__dirname, "preload.js"),
    mintLocalToken: (url) => gateway.mintLocalToken(url),
    holdsListener: (url) => readInternalSecret(url) !== "",
    assertLocalDashboard: ipcRegistrar.assertLocalDashboard,
    admitLocalSurface: ipcRegistrar.admitLocalSurface,
    isLocalSurface: (win) => windows.security.isGatewayLocalForWindow(win),
    getGatewayOwnership: () => gateway.getGatewayOwnership(),
    ownsLocalListener: () => gateway.ownsLocalListener(),
    inputWatch: realInput,
    frontApp: () => readFrontApp(),
    openPath: (target) => shell.openPath(target),
    parseRecordedHotkey,
    reservations: shellShortcutReservations,
    refreshTrayMenu: () => windows.refreshTrayMenu(),
    // The menu bar item's face: its images sit beside this file.
    trayFace: createTrayFace({
      getTray: () => windows.getTray(),
      nativeImage: electron.nativeImage,
      dir: __dirname,
      platform: process.platform,
      appName: app.name,
      log: glog,
    }),
    hasTray: () => Boolean(windows.getTray()),
    openInApp: createOpenInApp({
      getWindow: () => dashboardWindowFor(windows, BACKEND_URL),
      base: BACKEND_URL,
      openRoute: openDashboardRoute,
      surface: { ...SURFACE_APP, takesRoute },
    }),
    openExternal: (url) => openExternalSafely(shell.openExternal, url, glog),
    openAskApp: askApp.open,
    hasAskApp: askApp.present,
    log: glog,
  });
  // A macOS update that did not land (the app was opened before the bundle was
  // swapped) is installed again here, behind the install window, before the
  // gateway or the main window start. See runtime/update/install-retry.js.
  if (await retryInstallAtStart(startupGatewayProbe) === "relaunching") return;

  if (process.platform === "darwin") {
    earlyPage = gateway.earlyPageFor({
      WebContentsView: electron.WebContentsView,
      session: session.defaultSession,
      ipcMain,
      version: app.isPackaged ? app.getVersion() : "",
    });
  }

  // The gateway is looked for and spawned before the window is built, because
  // building it holds this process for longer than both take. The wait is capped:
  // a gateway that is already there can end in a dialog, which needs the window.
  const gatewayStart = gateway.start();
  await Promise.race([gatewayStart, new Promise((resolve) => setTimeout(resolve, SPAWN_BEFORE_WINDOW_MS))]);

  windows.syncTray();
  // A launch for the Ask app's `kirocrew://ask` builds the dashboard window
  // hidden and connects it without a reveal: the person asked for the panel,
  // not the window, which stays hidden until they open it. Read once, here:
  // a link that arrives later never hides a window this launch showed. A Dock
  // click or a relaunch during the waits above already asked for the window,
  // so the window owner builds it shown then (noteShowRequest).
  const askLaunch = deepLinks?.askLaunch() === true;
  const mainWindow = windows.createMainWindow({ show: !askLaunch, behind: openedBehind });
  // The splash loads while the gateway starts, so the window is not blank
  // meanwhile. Neither waits for the other; the connect below does. When this
  // app starts the gateway, the page itself starts beside it, under the splash.
  const early = earlyPage?.start(mainWindow, { spawned: !askLaunch && gateway.getGatewayOwnership() === "spawned" })
    ? earlyPage : undefined;
  const splash = early ? Promise.resolve() : gateway.paintLoadingScreen(mainWindow);
  // Opening it is a Dock click or a reopen, so on this launch that shows it
  // from here on, during the boot below too; every other launch's window is
  // already showing, and its handler keeps the late spot at the end.
  if (askLaunch) app.on("activate", () => windows.activateMainWindow());
  // Only now: destroying the hidden install window while it is the last one
  // fires window-all-closed, which quits the app on Windows and Linux.
  installSplash.close();

  // An AppImage whose AppRun added --no-sandbox says why and how to fix it.
  // Shown before the gateway boot, not awaited, so a gateway that never
  // answers still leaves the explanation on screen.
  try {
    showChromiumSandboxNotice({
      notice: describeChromiumSandboxOff({
        platform: process.platform,
        env: process.env,
        argv: process.argv,
        readSysctl: (file) => fs.readFileSync(file, "utf8"),
        cliBin: findKirocrewBin(fs, os, path, process.resourcesPath, __dirname),
      }),
      dialog,
      clipboard: electron.clipboard,
      openExternal: (url) => shell.openExternal(url),
      store,
      window: mainWindow,
    }).catch((e) => glog(`chromium-sandbox-notice: failed: ${e && e.message}`));
  } catch (e) {
    glog(`chromium-sandbox-notice: skipped: ${e && e.message}`);
  }

  // Linux AppImage desktop integration. It creates the first launcher and then
  // reconciles only files whose hashes still match bytes Kiro Crew wrote. The
  // reconciliation itself (synchronous filesystem work plus one packaged
  // helper process per fingerprint, publish, and cleanup step) runs on a worker
  // thread; the main thread only evaluates the plan and receives the result,
  // and no thread is started on a non-AppImage install. The promise never
  // rejects by contract; the catch below is the last fence for a defect in it.
  try {
    startLinuxDesktopIntegration({
      env: process.env,
      installKind: resolveLinuxInstall({
        env: process.env,
        resourcesPath: process.resourcesPath,
      }).kind,
      version: app.getVersion(),
      stateDir: app.getPath("userData"),
      uid: typeof process.geteuid === "function" ? process.geteuid() : null,
      resourcesPath: process.resourcesPath,
      log: (m) => { try { glog(`desktop-integration: ${m}`); } catch { /* ignore */ } },
    }).catch((e) => {
      try { glog(`desktop-integration: failed: ${e && e.message}`); } catch { /* ignore */ }
    });
  } catch (e) {
    try { glog(`desktop-integration: skipped: ${e && e.message}`); } catch { /* ignore */ }
  }

  // macOS Toolbox (side-by-side) integration (#33896): the running bundle is the
  // newest version, so register it with LaunchServices now, making the next cold
  // launch from the Dock/Spotlight/Finder open THIS version instead of an old
  // bundle the previous update left on disk. Best-effort and fail-soft: a no-op
  // off macOS and for a self-updating / Applications install, and never blocks.
  try {
    const managed = !!readExternallyManaged({ resourcesPath: process.resourcesPath });
    reregisterBundleIfManaged({
      managed,
      resourcesPath: process.resourcesPath,
      log: (m) => { try { glog(`launch-services: ${m}`); } catch { /* ignore */ } },
    });
  } catch (e) {
    try { glog(`launch-services: skipped: ${e && e.message}`); } catch { /* ignore */ }
  }

  // The global accelerator needs an existing main window. The updater needs
  // that same window for notifications, but MUST be fully registered before
  // either awaited gateway boot step: preload exposes updateAPI immediately.
  ipcRegistrar.bindGlobalHotkey();
  ipcRegistrar.registerUpdater();

  await gatewayStart;
  // After an upgrade, drop the old build's cached copies once the gateway
  // answers and before the dashboard first loads, so it loads once. A clear
  // marks a first or upgraded launch, whose gateway can answer before a page can
  // sign in, so that one load also waits until a page can show the saved chats.
  await gateway.connect(mainWindow, BACKEND_URL, {
    hidden: askLaunch || openedBehind,
    splash,
    early,
    beforeNavigate: async () => {
      const cleared = await clearCacheOnUpgrade({
        session: session.defaultSession,
        store,
        appVersion: app.getVersion(),
        probe: () => fetch(BACKEND_URL + "/api/health", { signal: AbortSignal.timeout(2000) })
          .then((response) => (response.ok ? response.json() : null)).catch(() => null),
        log: glog,
      });
      if (!cleared) return;
      early?.abandon("the page's caches were cleared");
      const { readiness, waitedMs } = await waitWhileGatewayStarts({
        readiness: () => fetch(BACKEND_URL + "/api/ready", { signal: AbortSignal.timeout(2000) })
          .then(async (response) => classifyFirstLoadReadiness(response.status, await response.json().catch(() => null)))
          .catch(() => "unknown"),
      });
      glog(`first load: gateway ${readiness} after ${waitedMs} ms`);
    },
  });
  // Whether the desktop agent is offered is known once this app's gateway
  // serves: only then does a held `kirocrew://ask` show the panel, or open
  // the agent's setup page or its preview's switch.
  await desktopAgent.refresh();
  deepLinks?.desktopAgentReady();
  // After the window's crew answers, so the host's first SSH use never races
  // the launch's own tunnel. Never with the preview off (no desktopSharing);
  // false (nothing started) off Linux or with no Remote Crew configured; the
  // menu stays hidden then.
  if (!desktopSharing || !gateway.connectedComputers().start()) {
    // No host reads the switch this launch: read it here, off the main thread.
    // A read that finds it off records the Off in the data home itself (every
    // active grant is revoked there); an unknown read changes nothing.
    void sharingSwitchOn({ readPreview: gateway.connectedComputersPreview });
  }
  // Armed for every launch mode, including a service-managed or adopted
  // gateway, whose backend never reports a stale bundle to this process.
  shellBundleWatch.start();
  // After the cache clear, so a restored window does not load from the cache it drops.
  windows.connectionWindows.restore();

  // Each app's shortcut bindings, apart from the shell's own settings. A store that
  // cannot open leaves the host on an in-memory one.
  let appWindowPrefsStore;
  try {
    appWindowPrefsStore = new Store({ name: "app-window-prefs", configFileMode: STORE_FILE_MODE });
    tightenStoreFileMode(appWindowPrefsStore.path, { log: (message) => glog("app-window-prefs mode: " + message) });
  } catch (error) {
    glog("app-window-prefs: store unavailable — " + (error && error.message));
  }
  // The desktop windows of apps start only after the primary gateway handoff. They
  // are best-effort and must never block an otherwise usable dashboard.
  initMochi({
    backendUrl: BACKEND_URL,
    fetchGatewayAuth: resolveGatewayAuth,
    glog,
    getMainWindow: () => windows.getMainWindow(),
    openedBehind,
    // Seeded from Mochi's own store before the host below reads them.
    hostStores: { gatewayStore: store, prefsStore: appWindowPrefsStore },
  });
  const appWindowDisplays = path.join(app.getPath("userData"), "app-window-displays.json");
  // The app-list poller keeps every 5 s tick while a shell window is focused, so an
  // app turned on from the dashboard shows at once, and slows down otherwise.
  const shellWindowFocused = () => electron.BaseWindow.getFocusedWindow() !== null;
  try {
    appWindowHost = createAppWindowHost({
      electron,
      backendUrl: BACKEND_URL,
      fetchGatewayAuth: () => resolveGatewayAuth(BACKEND_URL),
      cookieHeader: sessionCookieHeader,
      cookieFetchImpl: sessionFetch(electron.net),
      portShared: sessionPortShared,
      preloadPath: path.join(__dirname, "app-window-preload.js"),
      log: glog,
      displayMemoryPath: appWindowDisplays,
      showDashboardSession: (slotKey, crewId) => openDashboardSession(
        dashboardWindowFor(windows, BACKEND_URL), BACKEND_URL, slotKey, SURFACE_APP, crewId,
      ),
      openDashboardRoute: (route) => openDashboardRoute(
        dashboardWindowFor(windows, BACKEND_URL), BACKEND_URL, route, { ...SURFACE_APP, takesRoute },
      ),
      openExternal: (url) => openExternalSafely(shell.openExternal, url, glog),
      // Which crew each app's windows show is this computer's choice, kept by the shell.
      gatewayStore: store,
      prefsStore: appWindowPrefsStore,
      userActive: shellWindowFocused,
      overlayContentProtection: petContentProtection.get(),
    });
    appWindowHost.start();
  } catch (error) {
    glog("app-window-host: init failed — " + (error && error.message));
  }

  // Preserve the historical registration point: the main window's activation
  // starts being handled only after boot and the app windows' initialization
  // finish. An Ask launch registered its handler when it built the window.
  if (!askLaunch) {
    app.on("activate", () => {
      windows.activateMainWindow();
    });
  }
});

app.on("before-quit", () => {
  isQuitting = true;
  shellBundleWatch.stop();
  // Flush the final metrics window before gateway teardown begins.
  try {
    desktopMetricsRecorder?.stop();
  } catch {
    // Best effort during quit.
  }
  // contentTracing writes only when recording is stopped. Do not await or
  // prevent quit for diagnostics, but give an armed capture its chance to land.
  void windows.diagnostics.stopForQuit();
  shutdownMochi();
  try {
    appWindowHost?.stop();
  } catch {
    // Best effort during quit.
  }
  // Every window is still open here on a relaunch's quit, so the connection
  // windows are kept for the next launch to reopen; a user's Quit forgets them.
  try {
    windows.connectionWindows.rememberOnQuit(isRelaunching());
  } catch {
    // Best effort during quit.
  }
  // Ends the host's stdin lifeline: its connectors stop, every grant is kept.
  // Only a launch that started the host has one to stop.
  if (desktopSharing) gateway.connectedComputers().stop();
  // A relaunch tells the gateway too, so the chats its stop cuts resume at the
  // next start even when the app comes back on the same build. A Windows session
  // end that already stopped the gateway owns that stop: no second one here.
  if (sessionEndStop.claimQuitStop()) {
    quitHold.until(gateway.stopOnQuit({
      userStop: !quittingForUpdate && !osSessionEnding && !isRelaunching(),
      restart: restartKind(),
    }));
  }
});

// Release only the shell's own accelerators: the summon hotkey and the desktop
// agent's. Mochi owns and removes its own shortcuts on the before-quit path above.
app.on("will-quit", (event) => {
  ipcRegistrar.unregisterGlobalHotkey();
  desktopAgent?.dispose();
  permissionGuide?.dispose();
  quitHold.onWillQuit(event);
});

app.on("window-all-closed", () => {
  // macOS keeps the menu-bar/tray process alive without windows.
  if (process.platform !== "darwin") app.quit();
});
