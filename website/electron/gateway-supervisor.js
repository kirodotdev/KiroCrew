"use strict";

const defaultFs = require("fs");
const defaultOs = require("os");
const defaultPath = require("path");
const defaultHttp = require("http");
const {
  spawn: defaultSpawn,
  execFile: defaultExecFile,
  execFileSync: defaultExecFileSync,
} = require("child_process");

const {
  buildGatewayEnvironment,
  bundledKasEnvironment,
  gatewayBytecodeEnvironment,
  withoutAppImageMount,
} = require("./gateway-env");
const { readSystemProxyEnvironment } = require("./system-proxy-env");
const {
  launchBlockingBundleParts,
  describeIncompleteBundle,
  INSTALLING_DIALOG_TITLE,
  PRUNED_BACKEND_MESSAGE,
  PRUNED_DIALOG_TITLE,
  shouldReclassifyAsInstalling,
  currentAttemptLog,
  SPAWN_MARKER,
} = require("./bundle-integrity");
const { isPathFallback } = require("./find-bin");
const { classifyAuthBlock, defaultedPort, appImageBundledCliPath } = require("./gateway-auth-hint");
const {
  shouldRetryLocalTokenMint,
  tokenMintRetryDelayMs,
  TOKEN_MINT_MAX_RETRIES,
} = require("./token-acquire");
const {
  askGatewayIdle,
  classifyPortOwner,
  postShutdown,
  probePortBinding,
} = require("./gateway-stop");
const { gatewayFetch } = require("./gateway-socket");
const {
  windowsGatewayExecutablePaths,
  windowsProcessCommand,
  windowsTaskkill,
} = require("./windows-port");
const {
  describeSpawnedGatewayTimeout,
  isLiveSpawnedTimeout,
  gatewayWaitTimeoutMs,
  waitForGateway,
  isConnectionRefused,
  readLogTail,
  rotateLaunchLog,
  isPortInUse,
} = require("./gateway-wait");
const { readBakedEdition } = require("./edition");

// Read once: the edition is part of the build, not of any one launch.
const BAKED_EDITION = readBakedEdition();
const { createLivenessMonitor, createBackendProbe } = require("./gateway-liveness");
const { createStallDeadlineReader } = require("./gateway-stall-deadline");
const {
  chooseRecoveryStrategy,
  revealWindowForConnect,
  gatewayCliInvocation,
  shouldReresolveBackend,
  isStaleBundleSignal,
} = require("./gateway-recovery");
const { capturePySpyDump } = require("./pyspy-dump");
const { getRemoteHostConfig } = require("./host-config");
const { createTunnelKeeper } = require("./tunnel-keeper");
const { dashboardUrlFor, loadDashboardWithToken } = require("./token-retry");
const {
  remoteCrewAction,
  remoteCrewDraft,
  saveRemoteCrewConfig,
} = require("./remote-crew-setup");
const { resolveHome, canonicalHome } = require("./home-dir");
const { takeNoticeEnvironment, returnNoticeEnvironment } = require("./runtime/update/overnight");
const {
  isLocalGatewayEnabled,
  setLocalGatewayEnabled,
  classifyStartFailure,
} = require("./local-gateway");
const { createLaunchPreflight } = require("./runtime/gateway/launch-preflight");
const { createPortHolders } = require("./runtime/gateway/port-holders");
const { createFamilyTakeover } = require("./runtime/gateway/family-takeover");
const { createTokenSources } = require("./runtime/gateway/token-sources");
const { createRemoteCrewPrompt } = require("./runtime/gateway/remote-crew-prompt");
const { createHomeLock } = require("./runtime/gateway/home-lock");
const { createSuccessorHandoff } = require("./runtime/gateway/successor-handoff");
const { createFailureDialog } = require("./runtime/gateway/failure-dialog");
const { createHolderDecision } = require("./runtime/gateway/holder-decision");
const { createShutdown } = require("./runtime/gateway/shutdown");
const { createReconnect } = require("./runtime/gateway/reconnect");
const { createRemoteSwitch } = require("./runtime/gateway/remote-switch");
const { createRespawnOwner, RESPAWN_SUPERSEDED } = require("./runtime/gateway/respawn-owner");

// An LTS gateway's exit after a sign-in on its sign-in screen: start it again.
// Mirrors SIGNED_IN_RESTART_EXIT_CODE in src/kiro_crew/lts_signin_gateway.py.
const SIGNED_IN_RESTART_EXIT_CODE = 79;
// Mirror DESKTOP_RESTART_EXIT_CODE and DESKTOP_RESTARTS_ENV in
// src/kiro_crew/platform_compat_runtime.py.
const RESTART_EXIT_CODE = 80;
const DESKTOP_RESTARTS_ENV = "KIROCREW_DESKTOP_RESTARTS";
// How long a gateway that was started again at once has to serve before its
// next death is answered at once too (see restartsAtOnce).
const RESTART_SETTLED_MS = 60_000;
const { createUserRestart } = require("./runtime/gateway/user-restart");
const { createFallbackPageRestart } = require("./runtime/gateway/fallback-restart");
const { createEarlyPage } = require("./runtime/gateway/early-page");
const { ownsSpawnedGateway } = require("./computer-use-grant");
const {
  createConnectedComputersHost,
  instancesFromStore,
} = require("./runtime/gateway/connected-computers-host");

const DEFAULT_THEME_ACCENT = "#8E48FF";
const THEME_ACCENT_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/;
const INSTALLING_STATUS = "Finishing installation…";
// The splash line behind the pruned-backend dialog: nothing is installing, so
// it must not say so, and it points at the dialog's Quit, the control that
// carries the action.
const PRUNED_STATUS = "Some app files are missing. Use Quit in the dialog, then reopen Kiro Crew.";
// relaunchViaConfirmedSuccessor's splash line defaults to the update wording
// (successor-handoff.js). The handoff also serves a caller that is not
// updating anything, and the splash is the only surface the user is looking at
// while it runs, so the reason is the caller's to name.
const RESTARTING_FOR_LOCAL_GATEWAY_STATUS = "Restarting Kiro Crew to start a local gateway…";
const POLL_INTERVAL_MS = 500;
// The boot poll of the gateway this app spawned: it comes up once, and what the
// poll rounds up is time the person waits. One probe runs at a time, and off
// Windows a refused loopback dial costs well under a millisecond.
const OWN_CHILD_POLL_INTERVAL_MS = 25;
// The systems a connected-computer host runs on, for the preview read and both hosts.
const CONNECTED_COMPUTER_PLATFORMS = Object.freeze(["linux", "darwin", "win32"]);
// The failure dialog's actions that go on to start or reconnect a gateway.
const RETRY_ACTIONS = new Set(["retry", "force-retry", "enable-retry", "configure-remote"]);
// loadFile query that tells loading.html it is being painted by a reconnect
// path rather than a cold boot, so it can offer its exit control at once
// (loading.html reads `reconnect=1`). A query, not an IPC send: the splash
// loads asynchronously and a message sent right after loadFile can be missed.
const SPLASH_RECONNECT_QUERY = Object.freeze({ reconnect: "1" });
// loadFile query that tells loading.html it is painted into the main window:
// the one window whose close hides to tray and keeps the connect loop alive.
// A connection window is destroyed by close, so the page words its close hint
// from this flag (loading.html reads `primary=1`; absent means not primary).
const SPLASH_PRIMARY_QUERY = Object.freeze({ primary: "1" });

/**
 * Own the embedded gateway's complete lifecycle without owning the Electron
 * application's window or quit lifecycle. Electron objects and the few shared
 * window operations are injected so this module remains loadable in node:test.
 *
 * The state below is deliberately private and mutually consistent: callers can
 * start/connect/stop the gateway, but cannot independently mutate its child,
 * ownership classification, start failure, liveness monitor, or update handoff.
 */
function createGatewaySupervisor({
  app,
  store,
  BrowserWindow,
  nativeTheme,
  dialog,
  shell,
  port,
  backendUrl = `http://localhost:${port}`,
  home,
  getMainWindow,
  isQuitting,
  requestQuit,
  cancelPendingTrayHide,
  exitImmersiveModes,
  log,
  warn,
  error,
  logPath,
  predictLocalPort = () => port,
  // Told every time a stale bundle sends the backend back to the candidate
  // list. A backend that comes back says nothing about the shell: the same
  // prune that removed the bundled backend can have removed this app's own
  // files, and only the caller decides what to do about that.
  onStaleBundleRespawn = () => {},
  // Told on every change to the spawned child (the tray quit label).
  onOwnedGatewayChange = () => {},
  // Told each time the main window connects to the gateway on this app's own
  // port. A fresh spawn is announced before it listens, so a check that needs
  // this app's child to hold the port (the desktop agent's shortcut) runs here.
  onOwnGatewayServing = () => {},
  // The active theme pack's splash art as a file: URL, "" for none
  // (themeSplashUrl in theme-splash.js); every loading.html paint carries it.
  currentThemeSplash = () => "",
  // The X-Internal-Secret for a gateway URL, "" for none (main.js readInternalSecret).
  readInternalSecret = () => "",
  fetchFn = globalThis.fetch,
  // Told each time the connected-computers host changes state, so the
  // native menu shows its sharing items only while they can work.
  onConnectedComputersState = () => {},
  // Keeps the open connection windows across a successor handoff and returns
  // its undo (relaunch-windows.js keepForSuccessor); see createSuccessorHandoff.
  keepRelaunchWindows = () => null,
  fsMod = defaultFs,
  osMod = defaultOs,
  pathMod = defaultPath,
  httpMod = defaultHttp,
  spawnFn = defaultSpawn,
  execFileFn = defaultExecFile,
  execFileSyncFn = defaultExecFileSync,
  setTimeoutFn = setTimeout,
  clearTimeoutFn = clearTimeout,
  setIntervalFn = setInterval,
  clearIntervalFn = clearInterval,
  processRef = process,
  dirname = __dirname,
  capturePySpyDumpFn = capturePySpyDump,
} = {}) {
  const fs = fsMod;
  const os = osMod;
  const path = pathMod;
  const http = httpMod;
  const spawn = spawnFn;
  const execFile = execFileFn;
  const execFileSync = execFileSyncFn;
  const processObj = processRef;
  const PORT = port;
  const BACKEND_URL = backendUrl;
  const HEALTH_URL = `${BACKEND_URL}/api/live`;
  const KIROCREW_HOME = home || resolveHome();
  const IS_MAC = processObj.platform === "darwin";
  const IS_WIN = processObj.platform === "win32";

  const glog = typeof log === "function" ? log : (() => {});
  const userWarn = typeof warn === "function" ? warn : glog;
  const userError = typeof error === "function" ? error : userWarn;
  const gatewayLogPath = typeof logPath === "function" ? logPath : (() => "");
  const mainWindow = () => (typeof getMainWindow === "function" ? getMainWindow() : null);
  const quitting = () => (typeof isQuitting === "function" ? isQuitting() : false);
  const quitApp = () => {
    if (typeof requestQuit === "function") requestQuit();
    else app.quit();
  };
  const cancelTrayHide = typeof cancelPendingTrayHide === "function"
    ? cancelPendingTrayHide : (() => {});
  const leaveImmersiveModes = typeof exitImmersiveModes === "function"
    ? exitImmersiveModes : (() => {});

  // Read ONCE at launch. startGateway() is also the recovery path for a gateway
  // that died mid-session, so re-reading the store there would let a setting
  // changed minutes ago refuse to replace the gateway this session still uses.
  // The error dialog's explicit "Start Local Gateway" action is the exception.
  let runLocalGateway = isLocalGatewayEnabled(store);
  // A "Start Local Gateway" re-exec was attempted and the successor never
  // served. Offering the button again would repeat a step this process has
  // shown it cannot finish, so it is offered once.
  let localStartRelaunchFailed = false;
  // The port a local-start refusal found already served, held here rather than
  // only on the failure record: a Retry discards that record and startGateway
  // rebuilds it, so a field written only onto the object is lost and the message
  // falls back to saying this app is set not to start a gateway -- which the
  // click has already made false. 0 means no refusal has named a port.
  let localStartPortBusy = 0;
  // The port whose holder could not be established after a local-start re-exec.
  // Held here for the same reason as the busy port -- a Retry discards the record
  // -- and kept separate from it because the two states have opposite remedies:
  // a busy port is freed and the button clicked again, while an unreadable probe
  // repeats identically, so the route out is quitting and reopening. 0 means no
  // attempt has ended this way.
  let localStartUnverifiable = 0;
  let gatewayProcess = null;
  const notifyOwnedGatewayChange = () => {
    try { onOwnedGatewayChange(); } catch { /* a label refresh never breaks the supervisor */ }
  };
  const setOwnedChild = (child) => {
    gatewayProcess = child;
    notifyOwnedGatewayChange();
  };
  // Exactly one ownership state is authoritative:
  //   none            external/unknown; never kill or respawn
  //   spawned         this app owns the child; recovery may kill and respawn
  //   reused-local    adopted local same-family process; bounded recovery
  //   reused-service  adopted service process; allow a manager rebind grace
  let gatewayOwnership = "none";
  let livenessMonitor = null;
  // Stands for the main window's latest connect (runtime/gateway/connect-flow.js).
  let connectInProgress = null;
  // When the main window last connected to its own gateway, and whether a dead
  // one was started again at once since a gateway last served for a while (see
  // restartsAtOnce).
  let servingSince = 0;
  let restartedAtOnce = false;
  // Terminal exit of the child we spawned. Only primary own-port boot waits
  // consult this record; connection windows must never observe cross-talk.
  let gatewayStartFailure = null;
  // Set before updater shutdown begins. It keeps an intentional stop from being
  // read as a wedge and resurrected while the bundle is being replaced.
  let installingUpdate = false;
  // Bumped when an update install is dispatched. A recovery that waited for the
  // port compares it after the wait: an install dispatched meanwhile makes that
  // recovery stale even after a failed install clears `installingUpdate` and
  // starts a recovery of its own.
  let installEpoch = 0;
  // Set while first-run setup's switch to a remote crew stops the gateway this
  // app started, for the same reason: that exit is intended, not a crash.
  let switchingToRemote = false;
  // Set while Settings' Restart gateway stops the child it is about to respawn
  // (runtime/gateway/user-restart.js): that exit is intended too.
  let restartingGateway = false;
  // Re-resolves spent on the current stale-bundle incident (see
  // shouldReresolveBackend). Reset whenever a fresh gateway is asked for,
  // whenever one reaches handoff, and whenever a monitored backend answers
  // again, so each incident gets its own budget.
  let reresolveAttempts = 0;
  // While the main window's splash loads: the last status line sent meanwhile.
  // One sent to the page being replaced is lost, so it is held until the load
  // ends (paintLoadingScreen). null when no such load is in flight.
  let heldStatus = null;
  // Set when a packaged Windows app refuses the PATH fallback after a
  // stale-bundle incident: the backend tree it ran from was removed, so the
  // dialog says to quit and reopen rather than to wait for an install. Kept
  // across a Retry (which resets reresolveAttempts) and cleared once a launcher
  // resolves to a real backend again.
  let backendPruned = false;
  // Executables the CURRENT child was actually spawned from. findKirocrewBin
  // re-probes on every call, so after a Toolbox `current` junction is repointed
  // at a newer version it names a backend this shell never started; the child
  // still running is the one spawned before the repoint, and it must keep
  // classifying as ours (stop, liveness, port-owner) until it exits.
  let spawnedExecutablePaths = [];

  // The cohesive owners this facade composes. Each receives only what it
  // reads; the lifecycle state above stays in this closure and reaches them
  // through getters, and an owner that changes a slot is handed a setter for
  // that slot alone, so no owner can write any other.
  const {
    canRelaunchThisApp,
    resolveGatewayBin,
    resolveProjectDir,
    probeLaunchBlockingParts,
    warnSandboxProfileNeed,
    recoverLaunchdPath,
  } = createLaunchPreflight({
    fs,
    os,
    path,
    execFileSync,
    processObj,
    dirname,
    isWindows: IS_WIN,
    log: glog,
    warn: userWarn,
  });
  const {
    windowsRealpath,
    isTrustedWindowsGatewayCommand,
    posixDescendantPids,
    winListenPids,
    winListenPidsRetrying,
    lsofListenPids,
    lsofHoldsFile,
    psCommand,
    psPpid,
    psGroup,
    isLaunchdJob,
    snapshotGatewayPortPids,
    mintPortPids,
    unverifiedIncumbent,
    waitForIncumbentExit,
    forceStopGatewayPort,
  } = createPortHolders({
    fs,
    os,
    path,
    execFile,
    processObj,
    dirname,
    isWindows: IS_WIN,
    log: glog,
    getSpawnedExecutablePaths: () => spawnedExecutablePaths,
    sleep: (ms) => new Promise((resolve) => setTimeoutFn(resolve, ms)),
  });
  const {
    holdsHomeGatewayLock,
    drainingLockHolderPid,
    sameHomeGatewayPid,
    runGatewayStop,
    runPortStop,
    probeLockHolderPid,
  } = createHomeLock({
    fs, path, execFile, app, processObj, home: KIROCREW_HOME, port: PORT, isWindows: IS_WIN, log: glog,
    lsofHoldsFile, snapshotGatewayPortPids, resolveGatewayBin,
  });
  // The SSH forward a client-only launch reaches its crew through, when the
  // crew opted in. Its PATH is recovered the same way the gateway's is, because
  // ssh runs the user's ProxyCommand (an SSM helper, typically) by name.
  const tunnelKeeper = createTunnelKeeper({
    store,
    port: PORT,
    spawn,
    resolveBin: resolveGatewayBin,
    // Built per spawn, not here: recovering the launchd PATH shells out, and
    // a launch whose crew never opted in must not pay for it.
    getEnv: sshHelperEnv,
    isWindows: IS_WIN,
    log: glog,
    setTimeoutFn,
    clearTimeoutFn,
  });
  // The desktop app's own local controller for connected computers. Only
  // main.js starts it, and only while the preview is on; constructing it runs
  // nothing. Its environment is the tunnel keeper's: ssh runs by name here too,
  // so the launchd PATH is recovered per spawn.
  // Linux and macOS fence shared work in an OS sandbox; Windows shares with
  // none (the consent dialog says so). Any other system runs no host.
  const connectedComputersSupported = CONNECTED_COMPUTER_PLATFORMS.includes(processObj.platform);

  // The sharing switch of the data home this app hands its gateway: true on,
  // false an authoritative off, null unknown (the query failed or timed out,
  // or the config could not be read). A query that reads off also revokes
  // every active grant in that data home. Asynchronous: a cold Python CLI
  // start must never hold the main thread, so no window waits on it.
  function readConnectedComputersPreview() {
    if (!connectedComputersSupported) return Promise.resolve(false);
    return new Promise((resolve) => {
      try {
        execFile(resolveGatewayBin(), ["connected-computer", "preview"], {
          encoding: "utf8", timeout: 15000, maxBuffer: 65536,
          env: { ...processObj.env, KIROCREW_HOME },
          windowsHide: true,
        }, (error, stdout) => {
          if (error) return resolve(null);
          let reply;
          try {
            reply = JSON.parse(String(stdout));
          } catch { return resolve(null); }
          if (!reply || typeof reply !== "object") return resolve(null);
          // A host starts only on `enabled`, the authority that admits new work
          // (it carries every exclusion, Shared Crew included); `switch` only
          // tells an Off apart from an unknown read.
          if (reply.enabled === true) return resolve(true);
          return resolve(reply.switch === false ? false : null);
        });
      } catch { resolve(null); }
    });
  }

  // The environment of both ssh helpers. ssh runs the user's own programs
  // (ProxyCommand, askpass), so an AppImage's mount entries are dropped.
  function sshHelperEnv() {
    const { KIROCREW_PORT: _unused, ...hostEnv } = withoutAppImageMount(processObj.env);
    const recovered = recoverLaunchdPath(hostEnv.PATH || "");
    return recovered ? { ...hostEnv, PATH: recovered.path } : hostEnv;
  }

  // The connected-computer hosts read the same data folder the app hands its
  // gateway, so a share asked for from that gateway's dashboard finds its
  // Remote Crew connections.
  function connectedComputersHostEnv() {
    return { ...sshHelperEnv(), KIROCREW_HOME };
  }

  const connectedComputersHost = createConnectedComputersHost({
    enabled: readConnectedComputersPreview,
    spawn,
    resolveBin: resolveGatewayBin,
    getEnv: connectedComputersHostEnv,
    getInstances: () => instancesFromStore(store),
    onState: (state) => onConnectedComputersState(state),
    supported: connectedComputersSupported,
    log: glog,
    setTimeoutFn,
    clearTimeoutFn,
  });

  // A fresh consent-only host for one share asked for from the local gateway's
  // dashboard (connected-computers.js). The host reads the switch itself at
  // hello and answers "disabled" when it is off, so no preview query runs here.
  function createConnectedComputersConsentHost() {
    return createConnectedComputersHost({
      enabled: () => true,
      consentOnly: true,
      spawn,
      resolveBin: resolveGatewayBin,
      getEnv: connectedComputersHostEnv,
      getInstances: () => instancesFromStore(store),
      supported: connectedComputersSupported,
      log: glog,
      setTimeoutFn,
      clearTimeoutFn,
    });
  }

  // How long a launch waits for a managed forward to come up before asking the
  // port. ssh's own connect budget is 15s (DEFAULT_CONNECT_TIMEOUT_SECS on the
  // Python side); a little over it lets one full attempt land.
  const TUNNEL_READY_TIMEOUT_MS = 20000;
  const TUNNEL_READY_POLL_MS = 500;

  /**
   * Start the managed forward when this port opted in, and give it one connect
   * budget to answer. Never rejects: a forward that is still down leaves the
   * ordinary "no gateway is answering" path to explain it, and the keeper goes
   * on retrying behind that dialog, so Retry works once the crew is back.
   */
  async function ensureManagedTunnel() {
    if (!tunnelKeeper.start()) {
      // A client-only crew that did not opt in still needs a forward when
      // nothing else carries its port (tunnel-keeper.js startForUnansweredPort).
      if (runLocalGateway || !getRemoteHostConfig(store, PORT)?.host) return;
      try { await checkBackend(); return; }
      catch { /* nothing answers the port */ }
      // No HTTP answer is not a free port: the user's own forward can hold it
      // while its far end is down. Only a port nothing listens on is taken.
      if ((await probeGatewayPortBinding(PORT)) !== "free") return;
      if (!tunnelKeeper.startForUnansweredPort()) return;
      glog(`tunnel: nothing answers :${PORT}; keeping a forward to the crew for this launch`);
    }
    sendStatus("Opening the tunnel to your crew…");
    // Counted in polls rather than read off the clock, so the injected timer
    // fully decides how long this waits.
    for (let waited = 0; waited < TUNNEL_READY_TIMEOUT_MS; waited += TUNNEL_READY_POLL_MS) {
      try { await checkBackend(); return; }
      catch { /* not up yet */ }
      await new Promise((resolve) => setTimeoutFn(resolve, TUNNEL_READY_POLL_MS));
    }
    glog(`tunnel: :${PORT} still not answering after ${TUNNEL_READY_TIMEOUT_MS}ms; keeper keeps retrying`);
  }

  const { resolveFamilyConflict } = createFamilyTakeover({
    dialog,
    execFile,
    processObj,
    port: PORT,
    log: glog,
    sendStatus,
    snapshotGatewayPortPids,
    waitForPortFree,
    waitForIncumbentExit,
  });
  const {
    fetchRemoteToken, mintLocalToken, mintLocalTokenAtBoot, ownsLocalListener, loopbackNameUncovered,
  } = createTokenSources({
    store,
    port: PORT,
    backendUrl: BACKEND_URL,
    execFile,
    fs,
    path,
    http,
    isWindows: IS_WIN,
    log: glog,
    sendStatus,
    mintPortPids,
    getGatewayProcess: () => gatewayProcess,
    psPpid,
    holdsHomeGatewayLock,
    gatewayStarting: async () => (await fetchGatewayReadiness(undefined, { noAnswer: "starting" })) === "starting",
    setTimeoutFn,
  });
  const { promptRemoteCrew } = createRemoteCrewPrompt({ BrowserWindow, nativeTheme, isWindows: IS_WIN });

  // Accessors more than one owner below reads or changes; one that a single
  // owner needs is written at its composition. Each owner gets only the slots
  // it uses.
  const getGatewayOwnership = () => gatewayOwnership;
  const setGatewayOwnership = (ownership) => { gatewayOwnership = ownership; };
  const getRunLocalGateway = () => runLocalGateway;
  const {
    canOfferLocalStart,
    relaunchViaConfirmedSuccessor,
    fetchHealthInfo,
    fetchGatewayReadiness,
  } = createSuccessorHandoff({
    app, http, spawn, processObj, path, dirname, port: PORT, backendUrl: BACKEND_URL, log: glog,
    setTimeoutFn, clearTimeoutFn, quitting, mainWindow, canRelaunchThisApp, probeGatewayPortOwner,
    sendStatus, splashQuery, currentThemeAccent, showLoadingThenConnect,
    getLivenessMonitor: () => livenessMonitor,
    setLivenessMonitor: (monitor) => { livenessMonitor = monitor; },
    keepRelaunchWindows,
  });
  const {
    showGatewayErrorDialog,
    revealForUserDecision,
    showUnrecoverableGatewayError,
  } = createFailureDialog({
    app, BrowserWindow, nativeTheme, shell, fs, isMac: IS_MAC, log: glog, gatewayLogPath,
    setTimeoutFn, setIntervalFn, clearIntervalFn, quitting, quitApp, mainWindow, cancelTrayHide,
    getInstallingUpdate: () => installingUpdate,
  });
  const {
    isCurrentBundleGateway,
    isCurrentBundleGatewayForUpdate,
    resolveUnresponsiveHolder,
    resolveGatewayConflict,
  } = createHolderDecision({
    app, store, dialog, fs, path, processObj, port: PORT, isWindows: IS_WIN, log: glog, setTimeoutFn,
    quitting, mainWindow, sendStatus, checkBackend, waitForPortFree, probeGatewayPortBinding,
    probeGatewayPortOwner, snapshotGatewayPortPids, psCommand, psPpid, psGroup, unverifiedIncumbent,
    waitForIncumbentExit, sameHomeGatewayPid, drainingLockHolderPid, runGatewayStop, runPortStop, probeLockHolderPid,
    fetchHealthInfo, fetchGatewayReadiness, resolveFamilyConflict, getRunLocalGateway, setGatewayOwnership,
    // It sends only the secret the gateway published for the listener
    // BACKEND_URL dials, never the home-wide `.local_secret`.
    askGatewayIdle: (options) => askGatewayIdle({
      backendUrl: BACKEND_URL, kirocrewHome: KIROCREW_HOME,
      httpMod: http, fsMod: fs, pathMod: path, ...options,
    }),
    isLaunchdJob: IS_MAC ? isLaunchdJob : null,
    windowsCommand: IS_WIN ? (pid) => windowsProcessCommand(pid, { execFileFn: execFile }) : null,
    windowsStopPid: IS_WIN
      ? (pid, isTrustedCommand) => windowsTaskkill(pid, { execFileFn: execFile, isTrustedCommand })
      : null,
    requestGatewayShutdown: () => postShutdown({
      backendUrl: BACKEND_URL, kirocrewHome: KIROCREW_HOME, httpMod: http, fsMod: fs, pathMod: path,
    }),
  });
  const {
    stopGatewayGracefully,
    stopGatewayForUpdate,
    killGatewayProcessTree,
  } = createShutdown({
    fs, path, http, processObj, port: PORT, backendUrl: BACKEND_URL, isWindows: IS_WIN, log: glog,
    setTimeoutFn, waitForPortFree, probeGatewayPortBinding, snapshotGatewayPortPids, psCommand,
    posixDescendantPids, isTrustedWindowsGatewayCommand, sameHomeGatewayPid, runGatewayStop,
    isCurrentBundleGateway: isCurrentBundleGatewayForUpdate, getRunLocalGateway, getGatewayOwnership,
    getGatewayProcess: () => gatewayProcess,
    setGatewayProcess: setOwnedChild,
    setSpawnedExecutablePaths: (paths) => { spawnedExecutablePaths = paths; },
  });
  const { respawnGateway } = createRespawnOwner({
    startGateway,
    getInstallEpoch: () => installEpoch,
    isInstallingUpdate: () => installingUpdate,
    log: glog,
  });
  const {
    reconnectExternalGateway,
    reconnectOrRespawnAdoptedGateway,
  } = createReconnect({
    app, path, dirname, port: PORT, backendUrl: BACKEND_URL, healthUrl: HEALTH_URL, log: glog,
    setTimeoutFn, quitting, sendStatus, splashQuery, checkBackend, waitForPortFree,
    probeGatewayPortBinding, probeGatewayPortOwner, snapshotGatewayPortPids, unverifiedIncumbent,
    waitForIncumbentExit, respawnGateway, showLoadingThenConnect, showUnrecoverableGatewayError,
    probeLockHolderPid, fetchHealthInfo, fetchGatewayReadiness, getGatewayOwnership, setGatewayOwnership,
    getInstallEpoch: () => installEpoch,
    setGatewayStartFailure: (failure) => { gatewayStartFailure = failure; },
  });
  const {
    canSwitchToRemoteCrew,
    switchToRemoteCrew,
  } = createRemoteSwitch({
    store, port: PORT, backendUrl: BACKEND_URL, dialog, path, dirname, isWindows: IS_WIN, log: glog,
    mainWindow, quitting, promptRemoteCrew, splashQuery, currentThemeAccent, sendStatus,
    getGatewayProcess: () => gatewayProcess,
    getGatewayOwnership, setGatewayOwnership,
    getLivenessMonitor: () => livenessMonitor,
    setLivenessMonitor: (monitor) => { livenessMonitor = monitor; },
    setSwitchingToRemote: (value) => { switchingToRemote = value; },
    setRunLocalGateway: (value) => { runLocalGateway = value; },
    setGatewayStartFailure: (failure) => { gatewayStartFailure = failure; },
    stopGatewayGracefully, waitForPortFree, startGateway, showLoadingThenConnect,
    applySavedTunnelChoice: () => tunnelKeeper.applySavedChoice(),
  });
  const { canRestartGateway, restartGateway } = createUserRestart({
    backendUrl: BACKEND_URL, log: glog, mainWindow, quitting,
    isInstallingUpdate: () => installingUpdate,
    paintLoadingScreen, sendStatus,
    getGatewayProcess: () => gatewayProcess,
    getGatewayOwnership,
    getLivenessMonitor: () => livenessMonitor,
    setLivenessMonitor: (monitor) => { livenessMonitor = monitor; },
    setRestartingGateway: (value) => { restartingGateway = value; },
    setGatewayStartFailure: (failure) => { gatewayStartFailure = failure; },
    stopGatewayGracefully, respawnGateway, respawnSuperseded: RESPAWN_SUPERSEDED, showLoadingThenConnect,
  });
  const fallbackRestart = createFallbackPageRestart({
    backendUrl: BACKEND_URL, mainWindow, quitting, getGatewayOwnership, canRestartGateway, restartGateway,
    isInstallingUpdate: () => installingUpdate,
    getGatewayProcess: () => gatewayProcess,
    getSecret: () => readInternalSecret(BACKEND_URL),
    // Over TCP a Linux gateway can fail to identify this app and refuse all three asks.
    fetchFn: (url, init) => gatewayFetch(url, init, {
      home: KIROCREW_HOME, fetchFn, httpMod: http, fsMod: fs, pathMod: path, platform: processObj.platform,
    }),
    log: glog,
  });

  function sendStatus(message) {
    if (heldStatus) { heldStatus.line = message; return; }
    // A WebContents can exist and still be destroyed -- that is the state of
    // the main window while its renderer is in a crash loop -- and `send` on
    // it throws. Several callers reach here from async paths with no catch, so
    // without this guard that throw surfaced as an unhandledRejection (#14524).
    const contents = mainWindow()?.webContents;
    if (!contents || contents.isDestroyed()) return;
    contents.send("status", message);
  }

  function currentThemeAccent() {
    const configured = store.get("themeAccent") || "";
    return THEME_ACCENT_RE.test(configured) ? configured : DEFAULT_THEME_ACCENT;
  }

  /**
   * The loadFile query every loading.html painter uses. `primary` is decided
   * here, from the window being painted, so no painter can mark a connection
   * window as the main one (see SPLASH_PRIMARY_QUERY).
   */
  function splashQuery(window, { reconnect = false, accent = "" } = {}) {
    const query = {};
    if (accent) query.accent = accent;
    const splash = currentThemeSplash();
    if (splash) query.splash = splash;
    if (reconnect) Object.assign(query, SPLASH_RECONNECT_QUERY);
    if (window === mainWindow()) Object.assign(query, SPLASH_PRIMARY_QUERY);
    return query;
  }

  // `holders`, when given, receives what a "foreign" verdict found (see
  // classifyPortOwner). The restart hand-over and the host-capability IPC gate
  // refuse an "unknown" owner, so one failed netstat run must not decide it.
  function probeGatewayPortOwner(probePort, { holders = null } = {}) {
    if (IS_WIN) {
      return classifyPortOwner(probePort, {
        getListenPids: winListenPidsRetrying,
        getCommand: (p) => windowsProcessCommand(p, { execFileFn: execFile }),
        isKirocrew: isTrustedWindowsGatewayCommand,
        isOwnChild: (pid) => Boolean(gatewayProcess) && gatewayProcess.exitCode === null
          && gatewayProcess.pid === pid,
        log: glog,
        holders,
      });
    }
    return classifyPortOwner(probePort, {
      getListenPids: lsofListenPids,
      getCommand: psCommand,
      getPpid: psPpid,
      // A PID-1 holder launchd runs no job for is an orphan, not a service.
      isLaunchdJob: IS_MAC ? isLaunchdJob : null,
      log: glog,
      holders,
    });
  }

  // Whether the port is occupied, with no judgement about who occupies it. The
  // waiting paths (waitForPortFree below, and the owners' rebind and drain
  // waits) need exactly this, and asking it here keeps them off the identity
  // predicate: they would otherwise pay for a command-line judgement whose
  // answer they discard, and inherit its trust in what a process claims to be.
  function probeGatewayPortBinding(probePort) {
    return probePortBinding(probePort, {
      getListenPids: IS_WIN ? winListenPids : lsofListenPids,
      log: glog,
    });
  }

  // Host-capability IPC may verify only this launch's primary gateway. Keep the
  // port out of the public call shape so an untrusted renderer cannot turn the
  // supervisor's process inspection into an arbitrary-port probe.
  // A gateway that reports its other loopback family held elsewhere shares
  // `localhost` with that holder, so the port is not ours whatever the pids say.
  async function probePrimaryPortOwner() {
    if (loopbackNameUncovered(BACKEND_URL)) return "foreign";
    const verdict = await probeGatewayPortOwner(PORT);
    // Asked again: a listener can be lost while the pid probe runs.
    return loopbackNameUncovered(BACKEND_URL) ? "foreign" : verdict;
  }

  // The LISTEN socket, not an HTTP answer, is the mutex. A wedged process or
  // dropped SSH tunnel can stop answering while it continues to hold the port.
  async function waitForPortFree(maxWaitMs = 30000) {
    const start = Date.now();
    for (;;) {
      const binding = await probeGatewayPortBinding(PORT);
      if (binding === "free") return true;
      if (binding === "unknown") {
        glog(`port-free: listener probe unavailable on :${PORT} — falling back to an HTTP probe`);
        try { await checkBackend(); } catch { return true; }
      }
      if (Date.now() - start > maxWaitMs) return false;
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
  }

  // `isStale` is the respawn owner's view of whether an update install was
  // dispatched since this launch began; the spawn checks it after the probes.
  // `portWasOurs` says this app's own gateway held the port until a moment ago, so
  // nobody is looked for on it: on Windows alone the first refused connect takes 2s.
  function startGateway({ isStale = () => false, portWasOurs = false } = {}) {
    reresolveAttempts = 0;
    glog(`launch: port=${PORT} home=${KIROCREW_HOME} packaged=${app.isPackaged} resourcesPath=${processObj.resourcesPath || "(none)"} log=${gatewayLogPath()}`);
    sendStatus("Checking if gateway is running…");
    return new Promise((resolve) => {
      // Both the silent-port and takeover branches funnel through this gate, so
      // client-only mode cannot be honored on one path and ignored on another.
      // `foreignHolders` is what the owner probe found on a silent port that no
      // Kiro Crew process holds, or null when it was not asked; a spawn that
      // then exits names them (nameSkippedHolders asks for the null ones).
      const spawnUnlessClientOnly = (foreignHolders = []) => {
        // Selection targets a crew's port on purpose, so that a live tunnel there
        // is found and adopted. Reaching here means nothing answered, and binding
        // it now is the shadowing this whole path exists to prevent: the conflict
        // resolver reads the same `remoteHosts` entry and would classify the
        // gateway this app just started as that crew. Only a process that has not
        // fixed its port can choose another one, so this launch refuses and the
        // dialog's own button re-execs with a crew-free port pinned.
        const crewOnTarget = getRemoteHostConfig(store, PORT)?.host || "";
        if (runLocalGateway && crewOnTarget) {
          glog(`not starting a gateway on :${PORT}: the crew ${crewOnTarget} is configured there and a gateway bound here would shadow it`);
          sendStatus("No gateway is answering…");
          gatewayStartFailure = {
            port: PORT,
            remoteHost: crewOnTarget,
            remotePort: getRemoteHostConfig(store, PORT)?.remotePort || "",
            localStartBlocked: "crew-configured",
            // canOfferLocalStart's first argument asks whether the SETTING is
            // off, and here it is on -- so the question is only whether a
            // relaunch is possible. The button's `enable-retry` still does the
            // half that matters: re-exec with a crew-free port pinned.
            canStartHere: canRelaunchThisApp(),
          };
          resolve(false);
          return;
        }
        if (runLocalGateway) {
          spawnGateway(resolve, { isStale, foreignHolders });
          return;
        }
        glog(`no gateway on :${PORT} and local gateway is off — not starting one`);
        sendStatus("No gateway is answering…");
        // The host is part of the state, not decoration: on a remote crew's port
        // a local gateway would shadow that crew's identity, so the dialog needs
        // to name the target and withhold the start-one-here offer. `remotePort`
        // travels with it because the crew binds THAT port on its own machine
        // (see effectivePort in fetchRemoteToken) while PORT is only the local
        // end of the connection -- naming the local one sends the user to check
        // a port nothing was ever expected to serve over there.
        const remoteConfig = getRemoteHostConfig(store, PORT);
        const remoteHost = remoteConfig?.host || "";
        gatewayStartFailure = {
          disabled: true,
          port: PORT,
          remoteHost,
          remotePort: remoteConfig?.remotePort || "",
          // The dialog decides its own button with this same predicate. Carrying
          // the answer on the record is what keeps the message from describing a
          // button the dialog does not render: the record is rebuilt on every
          // wait, so an attempt that has just failed is reflected in both.
          canStartHere: canOfferLocalStart(true, remoteHost),
          // Not a gate on the button -- only on the wording. One failed handoff
          // does not establish that a second cannot finish: a successor killed at
          // the readiness deadline can be a transient loss, and the remedy the
          // old copy offered ("quit and open Kiro Crew again") re-execs the app
          // exactly as the button does, only by hand. So the attempt is
          // acknowledged and the button is offered again.
          localStartFailed: localStartRelaunchFailed,
          // Same reason, and the same source: a refusal that named a port has to
          // survive the rebuild, or a Retry silently drops the one instruction
          // that state carried.
          localStartPortBusy,
          // And the same again for the state whose remedy is not the button: it
          // must survive a Retry, or the message returns to offering a click that
          // this host has already shown repeats identically.
          localStartUnverifiable,
        };
        resolve(false);
      };

      // A stop this launch ran left `pids` on the port: fail the start, naming
      // them and how to end them by hand.
      const failStop = (what, pids) => {
        const pidHint = pids.length
          ? ` Process ${pids.join(", ")} still holds it. To end it, run this in Terminal, then try again:\nkill -TERM ${pids.join(" ")}`
          : " End the process that holds it, then try again.";
        gatewayStartFailure = { error: `could not stop ${what} on port ${PORT}.${pidHint}` };
        resolve(false);
      };

      // A responder on the port goes through the identity and readiness
      // decision, whether it answered at once or inside the stuck-holder grace.
      const adoptOrSpawn = async () => {
        const outcome = await resolveGatewayConflict();
        if (outcome === "reuse") { resolve(true); return; }
        if (outcome && outcome.stopFailed) {
          failStop("the gateway already running", outcome.stopFailed);
          return;
        }
        if (outcome?.foreignHolder) {
          // No `canStartHere`: the dialog decides the button from
          // canOfferLocalStart, and with no crew on this port that answer is
          // unconditional, so a copy of it here would be state nobody reads.
          gatewayStartFailure = foreignHolderFailure(outcome.foreignHolder);
          resolve(false);
          return;
        }
        // Two producers: the drain path when the lock probe refuses, and the
        // manual takeover (runtime/gateway/family-takeover.js) when it cannot
        // capture the incumbent. Falling through would spawn into a lock that
        // may still be held.
        if (outcome === "probe-failed") {
          gatewayStartFailure = {
            error: `could not verify the previous gateway process on port ${PORT}`,
          };
          resolve(false);
          return;
        }
        if (outcome === "abort") {
          quitApp();
          resolve(false);
          return;
        }
        spawnUnlessClientOnly();
      };

      // Nothing answered. Only a stuck gateway for this data folder changes
      // the answer from spawning; every other holder keeps today's path.
      const recoverOrSpawn = async (probeError) => {
        let outcome = "spawn";
        const foreignHolders = [];
        const refused = isConnectionRefused(probeError);
        try { outcome = await resolveUnresponsiveHolder({ holders: foreignHolders, refused }); }
        catch (error) {
          glog(`stuck gateway: holder check failed (${error && error.message}) — spawning as before`);
        }
        if (outcome === "healthy") { await adoptOrSpawn(); return; }
        if (outcome === "abort") {
          quitApp();
          resolve(false);
          return;
        }
        if (outcome && outcome.stopFailed) {
          failStop("the gateway that is not responding", outcome.stopFailed);
          return;
        }
        spawnUnlessClientOnly(refused && !foreignHolders.length ? null : foreignHolders);
      };

      if (portWasOurs) {
        spawnUnlessClientOnly(null);
        return;
      }
      ensureManagedTunnel()
        .then(() => checkBackend())
        .then(adoptOrSpawn, recoverOrSpawn)
        .catch(() => { spawnUnlessClientOnly(); });
    });
  }

  // Every call probes the candidate list afresh (findKirocrewBin does live
  // access() checks), which is what lets a stale-bundle respawn pick up a
  // backend swapped in at the same path. resourcesPath itself is a launch-time
  // snapshot and so is every other Electron path API; there is nothing newer to
  // read.
  function spawnGateway(resolve, { isStale = () => false, foreignHolders = [] } = {}) {
    // Every spawn passes through here: the first start, the start that follows a
    // takeover, and the stale-bundle respawn. Once the app has begun to quit, a
    // start whose port probes were still in flight must not launch a backend,
    // because the quit's stop has already run and nothing would stop it.
    if (quitting()) {
      glog(`not starting a gateway on :${PORT}: the app is quitting`);
      resolve(false);
      return;
    }
    // The same holds for an update install dispatched while the probes ran: its
    // stop found no child, and a backend started now would run from the bundle
    // being replaced. A failed install starts its own recovery.
    if (installingUpdate || isStale()) {
      glog(`not starting a gateway on :${PORT}: an update install was dispatched while this start was in flight`);
      resolve(false);
      return;
    }
    // The gateway owns its data root. Create it, honoring an explicit
    // KIROCREW_HOME without touching the deprecated legacy directory on a clean
    // install.
    const kirocrewDir = processObj.env.KIROCREW_HOME || canonicalHome();
    try {
      fs.mkdirSync(kirocrewDir, { recursive: true, mode: 0o700 });
    } catch (error) {
      userWarn(`WARN failed to create kirocrew dir ${kirocrewDir}: ${error.message}`);
    }

    const bin = resolveGatewayBin();
    const bundled = bin.includes("backend-dist");
    let execState = "executable";
    try { fs.accessSync(bin, fs.constants.X_OK); }
    catch (error) { execState = `NOT-EXECUTABLE(${error.code})`; }
    glog(`no gateway on :${PORT} — spawning bundled backend: bin=${bin} bundled=${bundled} ${execState} staleRetries=${reresolveAttempts}`);

    // A packaged Windows app with no backend at any probed path does not hand
    // the launch to whatever `kirocrew.exe` comes first on PATH. That is the
    // state an install manager leaves when it prunes the running version's
    // directory: the shell's own executable and app.asar are mapped, so they
    // survive, and the backend tree under them is gone. What PATH names then
    // is not this app's backend -- typically the manager's own command shim --
    // and a child that starts, serves nothing and exits 0 reads as a clean
    // stop, so spawning it only buys a silent respawn loop behind a loading
    // screen that never clears. Refusing here
    // routes it to the "installation still finishing" dialog instead, whose
    // probe re-runs this same resolution and starts the backend the moment one
    // is back at a probed path. Unpackaged (source checkout) launches keep the
    // PATH fallback, which is how a developer's own install is found.
    if (IS_WIN && app.isPackaged && isPathFallback(bin)) {
      if (reresolveAttempts >= 1) backendPruned = true;
      userError(`spawn REFUSED: no bundled backend under ${processObj.resourcesPath || "(no resourcesPath)"} — a packaged app does not fall back to ${bin} on PATH`);
      gatewayStartFailure = {
        error: backendPruned
          ? PRUNED_BACKEND_MESSAGE
          : describeIncompleteBundle([], { autoRetry: true }),
        incompleteBundle: true,
        bundled: true,
        backendPruned,
      };
      sendStatus(backendPruned ? PRUNED_STATUS : INSTALLING_STATUS);
      resolve(false);
      return;
    }
    backendPruned = false;

    // The Windows installer writes backend-dist incrementally. Refusing an
    // incomplete interpreter is preventive but cannot see package siblings that
    // have not landed yet; the current-attempt traceback classifier below is the
    // sound after-the-fact backstop. Neither replaces the other. The same
    // predicate drives the installing dialog's auto-retry probe, so what it
    // refuses here is exactly what that dialog waits for.
    const missingParts = launchBlockingBundleParts(fs, path, bin);
    if (missingParts && missingParts.length) {
      const backendRoot = path.resolve(path.dirname(bin), "..");
      userError(`spawn REFUSED: incomplete bundle at ${backendRoot} — missing: ${missingParts.join(", ")}`);
      gatewayStartFailure = {
        error: describeIncompleteBundle(missingParts, { autoRetry: true }),
        incompleteBundle: true,
        bundled: true,
      };
      sendStatus(INSTALLING_STATUS);
      resolve(false);
      return;
    }

    sendStatus("Starting gateway…");

    warnSandboxProfileNeed(bin);

    // The explicit --port is the single source of truth. Inheriting
    // KIROCREW_PORT would let the child re-derive a port which differs from the
    // shell URL and from the gateway's own frame-ancestor claim.
    const { KIROCREW_PORT: _ignored, ...cleanEnv } = processObj.env;

    // A GUI-launched macOS app appends only the launchd domain's additions.
    const gatewayPath = recoverLaunchdPath(cleanEnv.PATH || "");

    // Built per spawn, not at module load: reading the system proxy shells
    // out (one bounded scutil or reg.exe round-trip), and gateway-env.js
    // skips it entirely whenever the inherited environment already names any
    // standard proxy variable. The gateway — not the short-lived
    // `stop`/`gateway-pid` helpers — is the process whose whole child tree
    // talks to the model backend, so this is the one spawn that discovers it
    // (issue #19821).
    const discoverGatewayProxyEnv = () =>
      readSystemProxyEnvironment({ execFileSync, platform: processObj.platform });

    // Write child stdout/stderr directly to a file descriptor. A JS pipe could
    // backpressure a long-running gateway; the descriptor also preserves Python
    // tracebacks which otherwise disappear on clean recipient machines.
    //
    // Windows is the exception: Node adds CREATE_NO_WINDOW to a windowsHide
    // spawn only when no stdio entry inherits a descriptor, and without it the
    // gateway gets a console of its own that can show and take the focus. There
    // the child gets the log's path instead, and its entry point re-points its
    // own stdout/stderr at that file (kiro_crew/desktop_stdio.py). Until it
    // does, its stderr is a pipe this shell copies into the log: a pipe is not
    // an inherited descriptor, and it carries the tracebacks of an interpreter
    // that dies before the re-point (the incomplete-bundle check reads them).
    // The re-point closes the pipe, so it never carries a running gateway.
    // Bound gateway-launch.log's size before this fresh gateway opens its fd on
    // it. The log only ever appends and has no cap, so a long-lived install
    // grows it without limit; a size-gated one-generation rename keeps the file
    // bounded. This sits in the fresh-spawn path, after resolveGatewayConflict
    // has already returned "reuse" for a surviving gateway: a reused gateway is
    // still writing to this file (off Windows through an inherited descriptor,
    // on Windows through the path), so rotating under it would detach it from
    // the log the dialogs read. Rotating only when we are about to spawn a new
    // writer, before the fd below is opened, means no live writer holds the file.
    rotateLaunchLog(gatewayLogPath(), { fs, log: glog });

    let childOut = "ignore";
    let childErr = "ignore";
    let childLogEnv = {};
    const winLaunchLog = IS_WIN ? gatewayLogPath() : "";
    if (IS_WIN) {
      if (winLaunchLog) {
        childErr = "pipe";
        childLogEnv = { KIROCREW_DESKTOP_STDIO_LOG: winLaunchLog };
      }
    } else {
      try { childOut = fs.openSync(gatewayLogPath(), "a"); }
      catch (error) { userWarn(`WARN could not open child log fd: ${error.message}`); }
    }
    glog(SPAWN_MARKER);
    gatewayStartFailure = null;

    // Node refuses .cmd/.bat without shell:true, so gatewayCliInvocation runs the
    // relocatable bundled Python directly instead of opening the
    // command-injection-prone shell path. Its `-P` mirrors the launcher shim it
    // replaces: it keeps the spawn cwd off sys.path, so a stdlib-named
    // directory there cannot shadow the interpreter's own standard library.
    // The refusal above already required python.exe beside a .cmd shim.
    const { bin: spawnBin, args: spawnArgs } = gatewayCliInvocation(
      bin,
      ["gateway", "--no-open", "--port", String(PORT)],
      path,
    );
    // A version last night's restart did not bring in, for this gateway's
    // one bell entry; only the first gateway after it gets it.
    const overnightNotice = takeNoticeEnvironment(store);

    const child = spawn(spawnBin, spawnArgs, {
      stdio: ["ignore", childOut, IS_WIN ? childErr : childOut],
      detached: false,
      windowsHide: true,
      env: buildGatewayEnvironment({
        ...cleanEnv,
        ...(gatewayPath ? { PATH: gatewayPath.path } : {}),
        KIROCREW_PROJECT_DIR: IS_WIN
          ? resolveProjectDir()
          : path.resolve(dirname, ".."),
        // Tells a signed-out LTS gateway to serve its sign-in screen to this
        // window (no browser, no link in the log) and to exit with
        // SIGNED_IN_RESTART_EXIT_CODE once signed in, so this app starts it
        // again (lts_signin_gateway.DESKTOP_GATEWAY_ENV).
        KIROCREW_DESKTOP_GATEWAY: "1",
        // Windows only: this gateway hands its restarts to this app (RESTART_EXIT_CODE).
        // An exec there starts a process this app does not own and cannot stop at quit.
        ...(IS_WIN ? { [DESKTOP_RESTARTS_ENV]: String(processObj.pid) } : {}),
        // Windows only: where the gateway sends its stdout/stderr (see above).
        ...childLogEnv,
        ...overnightNotice,
        // The KAS engine bundle staged into the app's resources (BUNDLE_KAS):
        // spread only when it shipped. Nothing is run at boot (see
        // gateway-env.js).
        ...bundledKasEnvironment(fs, path, processObj.resourcesPath, {
          log: glog,
        }),
        ...gatewayBytecodeEnvironment(processObj.platform, app.isPackaged),
      }, { bundled, platform: processObj.platform, discoverProxyEnv: discoverGatewayProxyEnv }),
    });
    setOwnedChild(child);
    gatewayOwnership = "spawned";
    if (IS_WIN) {
      spawnedExecutablePaths = windowsGatewayExecutablePaths(spawnBin, {
        realpathSync: windowsRealpath,
      });
    }
    if (typeof childOut === "number") {
      try { fs.closeSync(childOut); } catch { /* ignore */ }
    }
    if (childErr === "pipe" && child.stderr) {
      // Synchronous appends, so the text is on disk by the time the boot poll
      // reads the log after an early exit.
      child.stderr.on("data", (chunk) => {
        try { fs.appendFileSync(winLaunchLog, chunk); } catch { /* best-effort */ }
      });
      child.stderr.on("error", () => { /* the child closed its end */ });
    }

    // Bind handlers to this child, not the mutable slot. Recovery can replace a
    // child before its late error/exit event arrives; stale events must never
    // orphan the replacement or fabricate a start failure for it.
    //
    // Both handlers share one stale-bundle recovery. It returns true when it
    // took the child's fate over (respawned, or a fresh copy of the app is
    // being started), so the caller skips its ordinary failure bookkeeping;
    // `giveUp` is that bookkeeping, for the one case where taking over fails
    // later (the successor never started). `resolve` may already be settled by
    // then; a second call is a no-op, which is what a child that dies hours
    // after boot needs.
    const recoverStaleBackend = ({ exitCode = null, spawnErrorCode = "", giveUp }) => {
      // Probe the relaunch target first: when the bundle was swapped in place
      // the new executable sits at the same path; when it was pruned the path
      // is gone and exiting would leave the user with no app at all.
      const relaunchTargetExists = canRelaunchThisApp();
      const verdict = shouldReresolveBackend({
        isMac: IS_MAC,
        isWindows: IS_WIN,
        bundled,
        exitCode,
        spawnErrorCode,
        attempts: reresolveAttempts,
        quitting: quitting(),
        installingUpdate: installingUpdate || switchingToRemote || restartingGateway,
        relaunchTargetExists,
      });
      const cause = exitCode === null ? `spawn ${spawnErrorCode}` : `exit ${exitCode}`;
      if (verdict === "none") {
        // reresolveAttempts only ever rises on macOS and Windows, so a spent budget plus a
        // stale signal plus a missing executable is exactly the pruned case.
        if (
          reresolveAttempts >= 1 && !relaunchTargetExists
          && isStaleBundleSignal({ exitCode, spawnErrorCode })
        ) {
          glog(`stale bundle persists after re-resolve (${cause} on bin=${bin}) but this app's executable is gone (${processObj.execPath || "?"}) — cannot relaunch; surfacing the failure instead`);
        }
        return false;
      }
      if (verdict === "reresolve") {
        reresolveAttempts += 1;
        glog(`stale bundle (${cause} on bin=${bin}) — re-resolving the backend and respawning (attempt ${reresolveAttempts})`);
        setOwnedChild(null);
        spawnedExecutablePaths = [];
        gatewayStartFailure = null;
        spawnGateway(resolve, { foreignHolders });
        try { onStaleBundleRespawn(); }
        catch (error) { glog(`stale bundle: respawn hook threw: ${error && error.message}`); }
        return true;
      }
      glog(`stale bundle persists after re-resolve (${cause} on bin=${bin}) — starting a fresh copy of the app from ${processObj.execPath}`);
      void relaunchViaConfirmedSuccessor(giveUp);
      return true;    };

    child.on("error", (error) => {
      userError(`spawn ERROR code=${error.code || "?"} msg=${error.message}`);
      if (gatewayProcess !== child) return;
      spawnedExecutablePaths = [];
      const giveUp = () => {
        gatewayStartFailure = { error: error.message, bundled };
        // A spawn that never ran emits no `exit`, so nothing else clears the slot,
        // and a kept dead child makes every Retry read the gateway as running.
        setOwnedChild(null);
        sendStatus(`Gateway failed: ${error.message}`);
        resolve(false);
      };
      if (recoverStaleBackend({ spawnErrorCode: error.code || "", giveUp })) return;
      // A spawn that never ran posted nothing, so the dialog's Retry carries the entry.
      returnNoticeEnvironment(store, overnightNotice);
      giveUp();
    });
    child.on("exit", (code, signal) => {
      // A signal kill leaves exitCode null; giveUp below clears it and re-announces.
      notifyOwnedGatewayChange();
      const exitMessage = `gateway child exited code=${code} signal=${signal}`;
      const currentChild = gatewayProcess === child;
      const expectedExit = !currentChild || endsGatewayOnPurpose();
      if (currentChild && !expectedExit && code === SIGNED_IN_RESTART_EXIT_CODE) {
        // An LTS sign-in screen that got its sign-in: start the gateway again.
        glog(`${exitMessage} — signed in on the sign-in screen; starting the gateway again`);
        spawnedExecutablePaths = [];
        setOwnedChild(null);
        // The sign-in screen starts no coordinator, so its bell entry goes to the gateway started next.
        returnNoticeEnvironment(store, overnightNotice);
        // The person is looking at this window, having just signed in, so the
        // reconnect raises it as a cold start does.
        void restartExitedGateway({ reconnect: false })
          .catch((error) => glog(`signed in: restart failed: ${error && error.message}`));
        return;
      }
      if (currentChild && !expectedExit && code === RESTART_EXIT_CODE) {
        // The dashboard's own restart, which on macOS and Linux keeps the process: the
        // page is left alone, waits for the gateway itself and reloads. The liveness
        // monitor stays armed and takes over if the new gateway does not answer.
        glog(`${exitMessage} — the gateway restarts; starting it again`);
        spawnedExecutablePaths = [];
        setOwnedChild(null);
        void respawnGateway({ portWasOurs: true })
          .catch((error) => glog(`gateway restart: starting it again failed: ${error && error.message}`));
        return;
      }
      if (expectedExit) glog(exitMessage);
      else userError(exitMessage);
      // Node's Windows kill maps both signal names to TerminateProcess. The
      // Gatekeeper hint is meaningful only on macOS, never on normal teardown.
      if (signal === "SIGKILL" && IS_MAC && !expectedExit) {
        userWarn("HINT: SIGKILL on a freshly-spawned bundled binary almost always means macOS Gatekeeper blocked an unsigned/quarantined nested executable. On the recipient's Mac run: xattr -cr <path to KiroCrew.app>");
      }
      if (!currentChild) return;
      spawnedExecutablePaths = [];
      const giveUp = () => {
        // The gateway refuses a port held by anything but Kiro Crew and exits, so
        // the dialog names the holder, as it does for one that answers. A signal
        // never came from that refusal, so it keeps its own diagnosis.
        if (!gatewayStartFailure) {
          gatewayStartFailure = foreignHolders?.length && !signal
            ? foreignHolderFailure(foreignHolders)
            : { code, signal, bundled, ...(!foreignHolders && !signal ? { holdersSkipped: true } : {}) };
        }
        setOwnedChild(null);
      };
      if (recoverStaleBackend({ exitCode: code, giveUp })) return;
      giveUp();
      if (!expectedExit && restartsAtOnce(code, signal)) {
        restartedAtOnce = true;
        glog("the gateway died while the dashboard was open; starting a new one now");
        void restartExitedGateway({ reconnect: true })
          .catch((error) => glog(`restart after exit failed: ${error && error.message}`));
      }
    });
    resolve(true);
  }

  // userStop: true only for a Quit the user chose; restart: the app relaunches next.
  // Resolves once this app may end. On Windows the gateway ends with it, in the middle
  // of its own stop (Node puts a child in a job that dies with the parent), and what that
  // stop had not saved yet is lost: so not before the gateway is gone.
  // Elsewhere it outlives the app, and one that accepted the stop finishes it alone.
  function stopGatewayOnQuit({ userStop = false, restart = false } = {}) {
    tunnelKeeper.stop();
    return new Promise((resolve) => {
      stopGatewayGracefully({ userStop, restart, ...(IS_WIN ? {} : { onAccepted: resolve }) })
        .catch((error) => console.error("Gateway stop failed:", error?.message))
        .finally(resolve);
    });
  }

  // How long the BOOT poll waits for one answer. The poll runs again right
  // after, so a slow answer here only means "poll again". That is unlike the
  // post-handoff liveness probe, whose run of misses force-kills the gateway
  // and which therefore carries its own, wider LIVENESS_PROBE_TIMEOUT_MS.
  const BOOT_PROBE_TIMEOUT_MS = 2000;

  function checkBackend(healthUrl = HEALTH_URL) {
    // Same request shape as the liveness probe, built by the same factory so
    // the two never drift; only the budget differs.
    return createBackendProbe({ httpMod: http, url: healthUrl, timeoutMs: BOOT_PROBE_TIMEOUT_MS })();
  }

  // The record of a port another program holds. `isWindows` picks the command
  // the message gives for ending a holder.
  function foreignHolderFailure(holders) {
    return { port: PORT, localStartBlocked: "foreign-holder", holders, isWindows: IS_WIN };
  }

  // A start after a refused health check does not look for a port holder first,
  // and a program on another address of this machine refuses that check too. So
  // when that gateway has exited, look once, and name the program in the record.
  async function nameSkippedHolders(failure) {
    if (!failure.holdersSkipped) return failure;
    const holders = [];
    await probeGatewayPortOwner(PORT, { holders });
    if (!holders.length) return failure;
    const named = foreignHolderFailure(holders);
    if (gatewayStartFailure === failure) gatewayStartFailure = named;
    return named;
  }

  /** Whether this app is ending its own gateway: its exit is then no failure. */
  function endsGatewayOnPurpose() {
    return quitting() || installingUpdate || switchingToRemote || restartingGateway;
  }

  // `overrides` are waitForGateway's own options, for a wait with the page up.
  function waitForBackend(targetWindow, healthUrl = HEALTH_URL, { watchSpawn = false, ...overrides } = {}) {
    const ownChild = watchSpawn && gatewayOwnership === "spawned";
    return waitForGateway({
      checkBackend: () => checkBackend(healthUrl),
      // Only primary own-port boot watches the child. A connection window points
      // at a process this supervisor never spawned and must not see shared state.
      getFailure: watchSpawn ? (() => gatewayStartFailure) : (() => null),
      completeFailure: nameSkippedHolders,
      isWindowAlive: () => !targetWindow?.isDestroyed(),
      onStatus: (message) => {
        try { targetWindow?.webContents?.send("status", message); }
        catch { /* window gone */ }
      },
      maxWaitMs: gatewayWaitTimeoutMs({
        watchSpawn: ownChild,
        edition: BAKED_EDITION,
      }),
      pollIntervalMs: ownChild ? OWN_CHILD_POLL_INTERVAL_MS : POLL_INTERVAL_MS,
      ...overrides,
    });
  }

  function dashboardEntryUrl(targetBackendUrl, initialPath = "") {
    return dashboardUrlFor(targetBackendUrl, initialPath);
  }

  /** Tell the splash its wait is over. Nobody waits for the fade: the dashboard loads under it. */
  function fadeLoadingScreen(webContents) {
    try { webContents.send("boot-ready"); }
    catch { /* the page died; the load below replaces it */ }
  }

  /** Start or replace the primary own-port post-handoff liveness monitor. */
  function startLivenessMonitor(window) {
    // A gateway that reached handoff is healthy; a stale-bundle incident that
    // hits it later starts with a fresh re-resolve budget.
    reresolveAttempts = 0;
    if (livenessMonitor) {
      livenessMonitor.stop();
      livenessMonitor = null;
    }
    livenessMonitor = createLivenessMonitor({
      // Not checkBackend(): that is the boot poll's 2s probe. The post-handoff
      // probe has its own, wider budget — see LIVENESS_PROBE_TIMEOUT_MS.
      probe: createBackendProbe({ httpMod: http, url: HEALTH_URL }),
      gatewayHasTime: createStallDeadlineReader({ fs, path, home: KIROCREW_HOME, log: (message) => glog(`liveness: ${message}`),
        childPid: () => (gatewayOwnership === "spawned" && gatewayProcess ? gatewayProcess.pid : null) }),
      isWindowAlive: () => !!window && !window.isDestroyed(),
      onUnresponsive: () => {
        if (livenessMonitor) {
          livenessMonitor.stop();
          livenessMonitor = null;
        }
        if (quitting() || installingUpdate) return;
        // First-run setup's switch to a remote crew stops this gateway on
        // purpose (runtime/gateway/remote-switch.js).
        if (switchingToRemote) return;
        recoverWedgedGateway(window)
          .catch((error) => glog(`liveness recovery failed: ${error && error.message}`));
      },
      onRecovered: () => {
        // A re-resolved backend answering again closes its incident; the next
        // stale signal is a new one and gets the cheaper in-place re-resolve.
        reresolveAttempts = 0;
        glog("liveness: backend responsive again (transient blip)");
      },
      log: (message) => glog(`liveness: ${message}`),
      setIntervalFn,
      clearIntervalFn,
    });
    livenessMonitor.start();
    servingSince = Date.now();
    // A dashboard load that got the gateway's fallback page instead (#46885).
    fallbackRestart.watch(window);
    try { onOwnGatewayServing(); } catch { /* a listener's re-check never breaks the connect */ }
  }

  /**
   * Whether the exit of the gateway this app spawned is answered with a new one
   * at once. An armed liveness monitor means the dashboard was open and no
   * connect, recovery or restart is under way.
   *
   * A clean exit, SIGTERM or SIGINT is a stop somebody asked for. The liveness
   * monitor decides those, as it does a gateway that dies again within a minute
   * of the restart, so one that keeps dying is not restarted in a tight loop.
   */
  function restartsAtOnce(code, signal) {
    if (code === 0 || signal === "SIGTERM" || signal === "SIGINT") return false;
    const window = mainWindow();
    if (!livenessMonitor || !window || window.isDestroyed()) return false;
    if (Date.now() - servingSince >= RESTART_SETTLED_MS) restartedAtOnce = false;
    return !restartedAtOnce;
  }

  /**
   * The gateway this app spawned has exited: start it again and reconnect the
   * main window, as Settings' restart does. Nothing is left to kill, so the
   * liveness monitor is stopped and the exit's start failure dropped first.
   * With `reconnect` the window is not raised: nobody asked for this one.
   */
  async function restartExitedGateway({ reconnect }) {
    if (livenessMonitor) {
      livenessMonitor.stop();
      livenessMonitor = null;
    }
    gatewayStartFailure = null;
    if (quitting()) return;
    if ((await respawnGateway()) === RESPAWN_SUPERSEDED) return;
    const window = mainWindow();
    if (!window || window.isDestroyed() || quitting()) return;
    await showLoadingThenConnect(window, BACKEND_URL, { reconnect });
  }

  /**
   * Recover a gateway that is alive but unresponsive. Ownership is the sole
   * authority: external/tunnel holders are never killed, adopted local holders
   * get a bounded wait, and only a spawned child takes the kill/respawn path.
   */
  async function recoverWedgedGateway(window, { userInitiated = false } = {}) {
    // Read before the first await: the dump, the kill and the port wait all
    // yield, and an install dispatched during any of them owns the gateway. A
    // failed install starts its own recovery, so a stale one must stop before it
    // kills, clears or spawns anything.
    const epoch = installEpoch;
    const stale = () => epoch !== installEpoch;
    const strategy = chooseRecoveryStrategy({ gatewayOwnership });
    if (strategy === "reconnect") {
      glog("liveness: backend unresponsive on a gateway we did not spawn (remote tunnel / external gateway) — waiting for it to recover instead of killing the port");
      if (!window || window.isDestroyed() || quitting()) return;
      return reconnectExternalGateway(window);
    }
    if (strategy === "reconnect-bounded") {
      glog("liveness: backend unresponsive on an adopted local Kiro Crew gateway — bounded wait, then respawn");
      if (!window || window.isDestroyed() || quitting()) return;
      return reconnectOrRespawnAdoptedGateway(window);
    }

    glog("liveness: backend unresponsive — force-killing wedged gateway and restarting");
    // Capture frozen Python stacks from outside the starved event loop before
    // killing it. This is best-effort and bounded by capturePySpyDump itself.
    if (gatewayProcess && gatewayProcess.pid) {
      await capturePySpyDumpFn({
        pid: gatewayProcess.pid,
        dumpDir: path.dirname(gatewayLogPath()),
        log: (message) => glog(`liveness: ${message}`),
      }).catch((error) => glog(`liveness: py-spy capture threw: ${error && error.message}`));
    }
    if (stale()) return;
    // The frozen loop cannot service /api/shutdown. On Windows, await the tree
    // sweep before probing the port or descendants escape and retain locks.
    await killGatewayProcessTree(gatewayProcess, "SIGKILL");
    if (stale()) return;
    setOwnedChild(null);
    spawnedExecutablePaths = [];
    let freed = true;
    let foreignHolder = false;
    let probeFailed = false;
    let ownerUnknown = false;
    try {
      ({ freed, foreignHolder, probeFailed = false, ownerUnknown = false } = await forceStopGatewayPort(PORT, {
        onBindWait: () => paintLoadingScreen(window, { reconnect: !userInitiated }),
        isAborted: stale,
      }));
    } catch (error) {
      // A probe that cannot run is answered as probeFailed, not thrown, so
      // this is an unexpected force-stop error; record it and respawn.
      glog(`liveness: force-stop failed unexpectedly (${error && error.message}); attempting respawn`);
    }
    // The force-stop can wait up to two minutes for the port. An update install
    // dispatched meanwhile owns the gateway from then on: it must not race a
    // respawn for its files, and if it fails, its own recovery takes over.
    if (!window || window.isDestroyed() || quitting() || stale()) return;
    if (!freed) {
      const reason = probeFailed
        ? "probe failed"
        : ownerUnknown
          ? "held by an unlisted owner"
          : (foreignHolder ? "foreign holder" : "unkillable wedge");
      glog(`liveness: port not confirmed free after force-stop (${reason}); surfacing restart-required`);
      return showUnrecoverableGatewayError(window, PORT, { probeFailed: probeFailed || ownerUnknown });
    }
    gatewayStartFailure = null;
    // Through the owner: a dialog Retry may already be starting a gateway.
    if ((await respawnGateway()) === RESPAWN_SUPERSEDED) return;
    if (window.isDestroyed() || quitting()) return;
    // An update-install failure is user initiated and may raise. Autonomous
    // liveness recovery remains silent and never steals focus.
    return showLoadingThenConnect(window, BACKEND_URL, {
      reconnect: !userInitiated,
    });
  }

  /** The splash page and its query, for whoever paints it into a view. */
  function splashPage(window, { reconnect = false } = {}) {
    return {
      file: path.join(dirname, "loading.html"),
      query: splashQuery(window, { reconnect, accent: currentThemeAccent() }),
    };
  }

  /** The dashboard page that starts beside the gateway (early-page.js); the launch starts it. */
  const earlyPageFor = (host) => createEarlyPage({
    ...host, app, store, backendUrl: BACKEND_URL, splashPage, paintLoadingScreen, log: glog, mainWindow,
    ownGatewayServes: () => ownsSpawnedGateway(getGatewayOwnership, ownsLocalListener),
  });

  // The splash whose default line reads "Starting gateway…". The app's launch
  // paints it before it starts the gateway and hands the paint to the connect;
  // recovery paints it while it waits for a port to free, then
  // showLoadingThenConnect paints it again for the connect itself. Settles once
  // the page has loaded, or once a later navigation, a closed window or a dead
  // page ended the load.
  async function paintLoadingScreen(window, { reconnect = false } = {}) {
    if (!window || window.isDestroyed()) return;
    const held = { line: "" };
    if (window === mainWindow()) heldStatus = held;
    try {
      const { file, query } = splashPage(window, { reconnect });
      await window.webContents.loadFile(file, { query });
    } catch { /* replaced by a later navigation, or the window or its page is gone */ }
    if (heldStatus !== held) return;
    heldStatus = null;
    if (held.line) sendStatus(held.line);
  }

  async function showLoadingThenConnect(
    window,
    targetBackendUrl = BACKEND_URL,
    { reconnect = false, hidden = false, initialPath = "", beforeNavigate, splash, early } = {},
  ) {
    return require("./runtime/gateway/connect-flow").showLoadingThenConnect({
      get appImageBundledCliPath() { return appImageBundledCliPath; },
      get BACKEND_URL() { return BACKEND_URL; },
      get canOfferLocalStart() { return canOfferLocalStart; },
      get classifyAuthBlock() { return classifyAuthBlock; },
      get classifyStartFailure() { return classifyStartFailure; },
      get connectInProgress() { return connectInProgress; }, set connectInProgress(value) { connectInProgress = value; },
      get currentAttemptLog() { return currentAttemptLog; },
      get dashboardEntryUrl() { return dashboardEntryUrl; },
      get defaultedPort() { return defaultedPort; },
      get describeIncompleteBundle() { return describeIncompleteBundle; },
      get describeSpawnedGatewayTimeout() { return describeSpawnedGatewayTimeout; },
      get dialog() { return dialog; },
      get dirname() { return dirname; },
      get endsGatewayOnPurpose() { return endsGatewayOnPurpose; },
      get fadeLoadingScreen() { return fadeLoadingScreen; },
      get fetchGatewayReadiness() { return fetchGatewayReadiness; },
      get fetchRemoteToken() { return fetchRemoteToken; },
      get forceStopGatewayPort() { return forceStopGatewayPort; },
      get fs() { return fs; },
      get gatewayLogPath() { return gatewayLogPath; },
      get gatewayOwnership() { return gatewayOwnership; }, set gatewayOwnership(value) { gatewayOwnership = value; },
      get gatewayProcess() { return gatewayProcess; }, set gatewayProcess(value) { gatewayProcess = value; },
      get gatewayStartFailure() { return gatewayStartFailure; }, set gatewayStartFailure(value) { gatewayStartFailure = value; },
      get getRemoteHostConfig() { return getRemoteHostConfig; },
      get glog() { return glog; },
      get http() { return http; },
      get installEpoch() { return installEpoch; }, set installEpoch(value) { installEpoch = value; },
      get INSTALLING_DIALOG_TITLE() { return INSTALLING_DIALOG_TITLE; },
      get installingUpdate() { return installingUpdate; }, set installingUpdate(value) { installingUpdate = value; },
      get IS_WIN() { return IS_WIN; },
      get isLiveSpawnedTimeout() { return isLiveSpawnedTimeout; },
      get isPortInUse() { return isPortInUse; },
      get leaveImmersiveModes() { return leaveImmersiveModes; },
      get loadDashboardWithToken() { return loadDashboardWithToken; },
      get localStartPortBusy() { return localStartPortBusy; }, set localStartPortBusy(value) { localStartPortBusy = value; },
      get localStartRelaunchFailed() { return localStartRelaunchFailed; }, set localStartRelaunchFailed(value) { localStartRelaunchFailed = value; },
      get localStartWaitMs() { return gatewayWaitTimeoutMs({ watchSpawn: true, edition: BAKED_EDITION }); },
      get localStartUnverifiable() { return localStartUnverifiable; }, set localStartUnverifiable(value) { localStartUnverifiable = value; },
      get mainWindow() { return mainWindow; },
      get mintLocalTokenAtBoot() { return mintLocalTokenAtBoot; },
      get paintLoadingScreen() { return paintLoadingScreen; },
      get path() { return path; },
      get PORT() { return PORT; },
      get predictLocalPort() { return predictLocalPort; },
      get probeGatewayPortOwner() { return probeGatewayPortOwner; },
      get probeLaunchBlockingParts() { return probeLaunchBlockingParts; },
      get processObj() { return processObj; },
      get promptRemoteCrew() { return promptRemoteCrew; },
      get PRUNED_DIALOG_TITLE() { return PRUNED_DIALOG_TITLE; },
      get quitApp() { return quitApp; },
      get readLogTail() { return readLogTail; },
      get relaunchViaConfirmedSuccessor() { return relaunchViaConfirmedSuccessor; },
      get remoteCrewAction() { return remoteCrewAction; },
      get remoteCrewDraft() { return remoteCrewDraft; },
      get resolveGatewayBin() { return resolveGatewayBin; },
      get RESPAWN_SUPERSEDED() { return RESPAWN_SUPERSEDED; },
      get respawnGateway() { return respawnGateway; },
      get RESTARTING_FOR_LOCAL_GATEWAY_STATUS() { return RESTARTING_FOR_LOCAL_GATEWAY_STATUS; },
      get RETRY_ACTIONS() { return RETRY_ACTIONS; },
      get revealForUserDecision() { return revealForUserDecision; },
      get revealWindowForConnect() { return revealWindowForConnect; },
      get runLocalGateway() { return runLocalGateway; }, set runLocalGateway(value) { runLocalGateway = value; },
      get saveRemoteCrewConfig() { return saveRemoteCrewConfig; },
      get setLocalGatewayEnabled() { return setLocalGatewayEnabled; },
      get shell() { return shell; },
      get shouldReclassifyAsInstalling() { return shouldReclassifyAsInstalling; },
      get shouldRetryLocalTokenMint() { return shouldRetryLocalTokenMint; },
      get showGatewayErrorDialog() { return showGatewayErrorDialog; },
      get showLoadingThenConnect() { return showLoadingThenConnect; },
      get showUnrecoverableGatewayError() { return showUnrecoverableGatewayError; },
      get startLivenessMonitor() { return startLivenessMonitor; },
      get store() { return store; },
      get TOKEN_MINT_MAX_RETRIES() { return TOKEN_MINT_MAX_RETRIES; },
      get tokenMintRetryDelayMs() { return tokenMintRetryDelayMs; },
      get tunnelKeeper() { return tunnelKeeper; },
      get waitForBackend() { return waitForBackend; },
    }, ...arguments);
  }

  function onInstallDispatched() {
    // The flag closes the interval between dispatch and stop; stopping the
    // monitor ensures nothing probes while bundle replacement is in flight.
    installingUpdate = true;
    installEpoch += 1;
    if (livenessMonitor) {
      livenessMonitor.stop();
      livenessMonitor = null;
    }
    glog("update install dispatched — liveness recovery disarmed");
  }

  function onInstallFailed(window = mainWindow()) {
    // The deferred-quit path is already quitting and never sets this live flag.
    if (!installingUpdate) return;
    installingUpdate = false;
    glog("update install failed — restoring gateway and liveness recovery");
    // stopGatewayGracefully deliberately preserved spawned ownership. Recovery
    // therefore takes the respawn path instead of waiting forever as external.
    recoverWedgedGateway(window, { userInitiated: true })
      .catch((error) => glog(`post-install-failure recovery failed: ${error && error.message}`));
  }

  return Object.freeze({
    start: startGateway,
    connect: showLoadingThenConnect,
    paintLoadingScreen,
    earlyPageFor,
    mintLocalToken,
    ownsLocalListener, getGatewayOwnership, loopbackNameUncovered,
    fetchRemoteToken,
    entryUrl: dashboardEntryUrl,
    probePrimaryPortOwner,
    // Whether anything listens on the launch port, whoever it is: "bound", "free"
    // or "unknown". The start-time apply defers on anything but "free".
    probePrimaryPortBinding: () => probeGatewayPortBinding(PORT),
    // Who holds the home gateway.lock, whatever the listener is doing: a booting or
    // draining gateway holds it with the port free. Verdict "released" means nobody.
    probePrimaryLockHolder: () => probeLockHolderPid(),
    isCurrentBundleGateway,
    stopForUpdate: stopGatewayForUpdate,
    stopOnQuit: stopGatewayOnQuit,
    stopsGatewayOnQuit: () => gatewayProcess !== null && gatewayProcess.exitCode === null,
    // After sleep the old forward can look alive while carrying nothing, so a
    // wake rebuilds it at once instead of waiting out ssh's keepalive.
    reopenTunnel: () => tunnelKeeper.restart(),
    // A remote-crew edit re-applies the launch port's tunnel choice at once:
    // start, replace (new host or port) or stop the forward to match it. The
    // save states the choice again, so it also ends a launch-time fallback.
    syncTunnel: () => tunnelKeeper.applySavedChoice(),
    // The Remote Crew panes a window on the launch port shows, carried by the
    // same managed forward (tunnel-keeper.js), and their release when it closes.
    forwardPanePorts: (owner, ports) => tunnelKeeper.forwardPanePorts(owner, ports),
    releasePaneForwards: (owner) => tunnelKeeper.releasePaneForwards(owner),
    // First-run setup's "only crews on other machines" exit (remote-switch.js).
    canSwitchToRemoteCrew,
    switchToRemoteCrew,
    // Settings → About's Restart gateway (runtime/gateway/user-restart.js).
    canRestartGateway,
    restartGateway,
    onInstallDispatched,
    onInstallFailed,
    // Read-only view of the update handoff, for watchers that must stay quiet
    // while the updater owns the bundle.
    isInstallingUpdate: () => installingUpdate,
    // This computer's local controller for connected computers, run only when
    // no local gateway does (issue 29949; main.js decides when to start it).
    connectedComputers: () => connectedComputersHost,
    connectedComputersPreview: readConnectedComputersPreview,
    connectedComputersConsentHost: createConnectedComputersConsentHost,
    // The AppImage's bundled launcher, so recovery text names a command that runs.
    connectedComputersCli: () => appImageBundledCliPath(processObj.env, resolveGatewayBin),
  });
}

module.exports = { createGatewaySupervisor, CONNECTED_COMPUTER_PLATFORMS };
