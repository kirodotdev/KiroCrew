// Every downloaded update is installed only after the gateway has stopped: see
// the configureUpdater note in auto-update.js for why electron-updater's own
// install-on-quit stays off on every platform.
const {
  GATEWAY_STILL_RUNNING,
  isGatewayStillRunning: gatewayStillRunning,
} = require("../../gateway-stop");
// The check lifecycle (claim, settle, abandon) and the pre-install verdict live in
// the sibling module; this lane composes one gate and reads the check flags
// through it.
const {
  FRESHNESS_CHECK_TIMEOUT_MS,
  withinFreshnessBound,
  createFreshnessGate,
} = require("./freshness-gate");
const { isRelaunching, noteRelaunch, noteReturn, cannotBecomeRoot } = require("../../relaunch-intent");
const { returnsAfterUpdate, returnsWithoutUpdate, openBehindAfterThis } = require("../../opened-behind");
const { verifyLinuxUpdate: defaultVerifyLinuxUpdate } = require("./linux-manifest");
const { createStagingHold, awaitDarwinHandoff } = require("./staging-hold");
const { shellQuote } = require("../../sandbox-profile");

const FORCE_EXIT_AFTER_MS = 5 * 1000; // failsafe: guarantee exit after quitAndInstall

// The command that installs a staged Linux package by hand, by package format. For the
// rpm it is dnf: our file has no signature of its own, and rpm 6 (Fedora) refuses such a
// file in `rpm -U`.
const MANUAL_INSTALL_COMMANDS = { deb: "sudo dpkg -i", rpm: "sudo dnf install" };

// Updates are silent: this lane raises no OS notification and no dialog. What a
// person needs to know reaches the dashboard through `emit` (the badge and
// Settings > About), and the reason an install did not happen goes to the log.

/**
 * The electron-updater feed lane: discovery against the per-channel feed,
 * the consent and automatic download paths, the staged-update state, and the
 * install handoff that stops the gateway before the platform installer swaps
 * the bundle (manually, or deferred to the natural quit).
 *
 * Created only once every gate in initAutoUpdate has passed and
 * configureUpdater has applied the update policy; it registers the six
 * electron-updater events, points the feed, and arms the launch check and the
 * poll, in that order.
 *
 * @returns {{check: Function, download: Function, install: Function, relaunch: Function, getInfo: Function, isReady: Function, flags: Function}}
 */
function createFeedLane({
  app,
  autoUpdater,
  getAutoDownloadPreference,
  // The policy channel ("lts" on an LTS build), "" when none. Read fresh.
  getRequiredChannel = () => "",
  stopGateway,
  onInstallDispatched,
  onInstallFailed,
  osPlatform,
  osArch = process.arch,
  linux,
  macDistArch,
  // Linux only: whether downloaded bytes match the signed manifest. Injected so
  // the lane tests can drive both verdicts without a signed fixture.
  verifyLinuxUpdate = defaultVerifyLinuxUpdate,
  appImageDisk = require("./appimage-disk"),
  nativeAutoUpdater,
  getAllWindows = () => [],
  feedBase,
  log,
  reporter: { currentChannel, emit, getInfo, policyRefusal = () => "", recordLaneVersion },
  buildFeedBase,
  classifyError,
  shouldAutoOffer,
  resolveChannel,
  channelForVersion,
  launchCheckDelayMs,
  checkIntervalMs,
  // Called before every discovery. When true the gateway's security policy
  // owns updates on this install and the Electron feed lane stands down: no
  // check, no download, no notification. The renderer notifies the main
  // process via update:notify-policy-governed (ipc-registrar.js) when the
  // gateway status reports a policy provider governs a bundled install.
  isPolicyGoverned = () => false,
  // darwin and win32: told {from, to, file} just before the installer gets the
  // update, so the next start can tell one that did not land (install-retry.js).
  onInstallStarting = () => {},
  // darwin: show the install window while Squirrel stages the update, for a
  // person who has no dashboard window in front of them. Optional.
  showInstallWindow = () => {},
  preparer = null, // unpacks the downloaded update beside the install (win-prepare.js, mac-prepare.js)
  // Whether the OS is ending the session (main.js).
  isOsSessionEnding = () => false,
  // Open the app again, behind the others, once it has ended. False when it will not.
  openBehind = openBehindAfterThis,
  // Whether a version is the one that the person chose before and that waits for their quit
  // (install-retry.js).
  waitsForQuit = () => false,
  rootBarred = cannotBecomeRoot,
}) {
  let updateReady = false;
  let downloading = false;
  let stagedVersion = null; // version electron-updater has downloaded + staged
  // The channel whose feed served the staged build. The freshness gate refuses a
  // stage from a channel the install no longer follows, so it has to know where
  // the bytes came from, not just where the latest check was sent.
  let stagedChannel = null;
  let stagedNotes = "";
  // The downloaded file, which a failed Linux package install names to the user.
  let stagedFile = null;
  // Was the staged build fetched by the auto-download policy rather than asked
  // for? It decides whether turning the preference OFF also disarms the
  // install-on-quit: a stage the user never requested must not land on a user
  // who has just declined auto-updates, while a stage they explicitly
  // downloaded stays armed because the preference is not what put it there.
  let stagedWasAutomatic = false;
  // The app opens again after every quit that puts in an update.
  const returns = returnsAfterUpdate(osPlatform);
  // The user clicked Install on the staged build: it installs on their quit.
  let stagedArmed = false;
  // It lies unpacked beside the install. Null while that goes on, a part of the download.
  let stagePrepared = false;
  // A user-asked Restart now is in flight, so the quit-time install relaunches.
  let relaunchAfterInstall = false;
  // That restart is the overnight one: the quit-time install opens no window.
  let unattendedInstall = false;
  // Set when startDownload() is entered from the discovery handler, and read by
  // the update-downloaded handler -- the event carries no provenance of its own.
  let downloadWasAutomatic = false;
  let foundVersion = null; // last version surfaced to the user, awaiting consent
  let foundChannel = null; // the channel whose feed offered foundVersion
  let installing = false;
  // The install claiming `installing` was dispatched from the quit handler, not
  // from a click. Read only on the failure path, where the two want opposite
  // things: a click's install can be recovered from in place (bring the gateway
  // back, leave the app running, let the user retry), but this one has a quit
  // waiting behind it that already stopped the gateway and already got its
  // preventDefault. Recovery here would leave the app alive with a dead
  // dashboard — see reportUpdaterFailure.
  let deferredInstalling = false;
  let quitHandled = false;
  // The quit path's own freshness gate is in flight. The quit itself is already
  // being handled, so a second Cmd+Q during the wait is held rather than obeyed.
  let quitPathVerifying = false;

  //: A quit that arrived while the MANUAL path owned the install, prevented rather
  //: than obeyed. That path has multi-second awaits (the freshness verify, then
  //: stopGateway) before it reaches quitAndInstall, and simply standing down inside
  //: them lets Electron exit first -- the user asked to install and restart and gets
  //: a plain quit with the stage uninstalled. So the quit is held and replayed by
  //: `honorDeferredQuit` once the path either installs (which quits anyway) or aborts.
  let quitDeferredForInstall = false;
  // Holds quits while Squirrel.Mac stages the update inside quitAndInstall().
  const stagingHold = createStagingHold({
    app,
    osPlatform,
    log,
    isOsSessionEnding: () => sessionEnds(),
    onSessionEnd: () => keepForNextQuit(),
    onStuck: (limitMs) => {
      // A quit-time install (Restart now, or the start-time retry behind the
      // install window) is waiting on a quit it prevented, with the gateway
      // stopped. End it as a failed install: the quit goes on, and the app
      // comes back on this version instead of leaving the window up.
      if (deferredInstalling) reportUpdaterFailure(new Error(`the installer did not take over within ${limitMs}ms`), "install");
      else if (stagingHold.release()) app.quit();
    },
  });
  // The OS waits for this app's quit, and an app that comes back would stand in its way.
  const sessionEnds = () => returns && isOsSessionEnding();
  // The channel the LAST configureFeed() pointed the updater at. Captured at
  // check time because the update-available handler's direction gate must
  // compare the candidate against the channel its FEED was configured for, not
  // against a live currentChannel() read: the preference can flip mid-flight
  // (an in-flight stable check, then the user picks insider), and re-reading it
  // in the handler would treat a stable-feed downgrade as a deliberate insider
  // switch and stage it. Null until the first configureFeed().
  let feedChannel = null;
  // The check lifecycle and the pre-install freshness verdict (see
  // freshness-gate.js). The flags it carries -- `checking`, `checkInFlight`,
  // `verifyingStage`, `preparingDownload`, `verifyQuiet`, `abandonedCheck`,
  // `abandonedError`, `inFlightCheckError` -- are this lane's check state, read
  // and written through `gate`; the stage and the feed channel stay here and are
  // handed to it as readers. `configureFeed`, `safeCheck` and `offerVerdict` are
  // hoisted declarations below, so they can be passed before their definition.
  const gate = createFreshnessGate({
    autoUpdater,
    log,
    currentChannel,
    feedChannel: () => feedChannel,
    stage: () => ({ ready: updateReady, version: stagedVersion, channel: stagedChannel }),
    configureFeed,
    safeCheck,
    offerVerdict,
    emit,
  });

  /**
   * Version of the update currently being fetched/held -- NOT the running
   * app's version. Every state the UI renders a version for must pass this
   * explicitly: emit() defaults `version` to app.getVersion() so the
   * check/not-available/error states report the running build, and a
   * "downloading" event that omitted it made the update card claim the app
   * was downloading the version already installed (fixed in #709; preserved
   * here through the electron-updater migration).
   */
  /**
   * Emit a failure WITH ITS PHASE. Without the phase the renderer cannot tell a
   * discovery failure from a download failure, so it labelled every error
   * "Couldn't check for updates" and unmounted the update card -- a user who
   * clicked Download saw a complaint about checking and lost the version they
   * had just consented to (#735).
   *
   * A download-phase failure also carries the pending version, so the card can
   * stay on screen and offer a retry instead of vanishing.
   *
   * @param {"check"|"download"|"install"} phase
   * @param {unknown} err
   */
  function emitError(phase, err) {
    const { code, detail, httpStatus } = classifyError(err);
    log.error(`[update] ${phase} failed (${code})`, err);
    emit("error", {
      phase,
      code,
      message: detail,
      ...(httpStatus === undefined ? {} : { httpStatus }),
      ...(phase === "download" ? { version: pendingVersion() } : {}),
    });
  }

  function pendingVersion() {
    return foundVersion || stagedVersion || app.getVersion();
  }

  /** A download without a percentage. `stage: "preparing"` once the bytes are here and
   *  they are unpacked, so the card does not go back to "downloading". */
  function emitDownloading() {
    emit("downloading", updateReady && stagePrepared === null
      ? { version: stagedVersion, stage: "preparing" }
      : { version: pendingVersion() });
  }

  /** The waiting update is gone: nothing installs on the quit any more. */
  function dropStage() {
    if (updateReady && preparer) void preparer.sweep();
    updateReady = false;
    stagedVersion = null;
    stagedNotes = "";
    app.removeListener("before-quit", deferredInstallOnQuit);
  }

  /**
   * One stage of the quit-time install, in the order it runs: `checking` (the
   * freshness gate), `stopping` (the gateway), `preparing` (the platform
   * installer has the update; Squirrel takes about 40s to stage it), `closing` (the
   * installer is quitting the app). `reopens` is whether the app comes back by itself:
   * for a Restart now, and on some systems always (opened-behind.js).
   */
  function emitInstalling(stage) {
    emit("installing", { version: stagedVersion, stage, reopens: returns || relaunchAfterInstall });
  }

  function configureFeed() {
    // The policy now requires a channel this build cannot follow: no feed at all,
    // rather than the display fallback currentChannel() would point it at.
    const refusal = policyRefusal();
    if (refusal) throw new Error(refusal);
    const channel = currentChannel();
    // Record the channel this check's feed is configured for, so the
    // update-available handler compares the candidate against THIS lane rather
    // than a currentChannel() that may have changed since (see feedChannel).
    feedChannel = channel;
    // A package install reads its channel file from a per-format subdirectory,
    // so the two Linux formats never overwrite each other's metadata; a
    // mac install reads its own per-arch subdirectory for the same reason
    // (the variant is "" only when the arch cannot be resolved).
    const variant = osPlatform === "darwin" ? macDistArch : linux.format;
    const url = buildFeedBase({ base: feedBase, channel, variant });
    autoUpdater.setFeedURL({ provider: "generic", url });
    log.info(`[update] feed: ${url}`);
    return url;
  }

  /**
   * DISCOVERY ONLY. With autoDownload=false, checkForUpdates() fetches the
   * channel file, compares versions (difference-based via allowDowngrade) and
   * emits update-available / update-not-available WITHOUT downloading. The
   * download requires the explicit download() consent call below.
   */
  async function safeCheck() {
    if (gate.checking) return;
    if (installing || quitHandled) {
      // Install activity: the gateway is stopped on purpose and the process
      // is handing off to the platform installer. The poll timer already
      // skips this window (see pollTimer below); the renderer-driven path
      // must refuse for the same reasons — a check outcome here either races
      // the handoff or, because `installing` outranks `checking` in the error
      // handler's phase derivation, a feed failure would fire the host's
      // gateway recovery in the middle of the bundle swap.
      log.info("[update] check requested during install activity — skipping");
      return;
    }
    // A security policy provider owns updates on this install. Checked after
    // the installing/quitHandled guard so a governance signal arriving mid-
    // handoff cannot emit not-available over an in-progress install or quit.
    if (isPolicyGoverned()) {
      log.info("[update] policy provider governs this install — feed lane stands down");
      // Disarm any staged build. Without this a build already downloaded
      // before governance was detected installs on quit while the provider
      // also applies — violating the exclusive-owner goal. Mirrors the
      // cleanup the update-not-available handler performs.
      downloading = false;
      foundVersion = null;
      if (updateReady) {
        log.info(`[update] policy stand-down: discarding staged ${stagedVersion}`);
      }
      dropStage();
      emit("not-available", {});
      return;
    }
    if (downloading) {
      // A download is in flight. Re-entering the check would restart the
      // updater's flow underneath the running download; report progress
      // instead. update-downloaded/error clears the flag.
      log.info("[update] check requested while download in flight — reporting progress");
      emitDownloading();
      return;
    }
    if (updateReady && stagedVersion) {
      // NOTE: deliberately NOT a short-circuit. A check must ALWAYS consult
      // the feed, even with a version already staged, because a NEWER version
      // can ship mid-session — returning early here would pin the user to the
      // stale stage until they installed or restarted. The update-available
      // handler distinguishes "the staged one is still latest" (re-surface the
      // install prompt) from "the stage is superseded" (drop it and re-find).
      log.info(`[update] ${stagedVersion} staged — checking whether it is still latest`);
    }
    gate.claimCheck();
    try {
      configureFeed(); // re-read flavor/channel each check
      // Not for a freshness gate's own re-check: `checking` is what the renderer
      // renders as "the user asked whether there is an update", and it UNMOUNTS
      // the update card while it is true (showUpdateCard in AboutPanel). Emitted
      // from inside a Download click, the user's own click makes the offer and
      // its button vanish for a feed round trip and then come back — read as "my
      // click dismissed the update". The log line still records every check.
      if (!gate.preparingDownload) emit("checking");
      await autoUpdater.checkForUpdates();
    } catch (err) {
      // Claim this failure as THIS check's before reporting it. electron-updater
      // emits `error` and then rejects with the same object
      // (`AppUpdater.checkForUpdates`: `this.emit("error", e, …); throw e`), so the
      // shared event handler has already seen it and deferred its decision by one
      // macrotask precisely so this line can run first. The claim is what lets that
      // handler tell a check's own feed failure from the installer's.
      gate.inFlightCheckError = err;
      // A check the freshness gate joined and then abandoned: its own failure
      // must be recognisable to the `error` handler, as an own abandoned check's
      // is through its rejection continuation.
      // Not reported to the renderer either, exactly as an own abandoned check's
      // failure is not: the install it was abandoned for is running with the
      // gateway stopped, and an `error` state would replace the installing overlay
      // with a dead dashboard mid-swap.
      if (gate.abandonedCheck) {
        gate.abandonedError = err;
        log.info("[update] abandoned check failed after the install was dispatched — not reporting", err);
      } else if (!gate.ownsCheck()) {
        // A gate's check failure is internal (see the `error` handler).
        emitError("check", err);
      }
    } finally {
      gate.checkSettled();
    }
  }

  /**
   * Download the version last surfaced by safeCheck.
   *
   * Reached two ways: the user's explicit Download action, and — when
   * getAutoDownloadPreference() is on — automatically from the
   * "update-available" handler. Both enter here rather than through
   * electron-updater's own autoDownload flag, which stays false: routing every
   * download through one guarded function is what keeps the decision
   * inspectable, cancellable by preference, and identical on all platforms.
   *
   * Every early return below is load-bearing for the automatic caller, which
   * fires on a 4-hourly timer and can therefore re-enter: an in-flight download
   * is not restarted, an already-staged version is not re-fetched, and a call
   * with nothing discovered discovers instead of blind-downloading.
   *
   * A CLICK also re-checks first (see the freshness gate below), so the bytes
   * that get spent are the newest ones. The automatic caller does not: it is
   * invoked from inside a check, so its discovery is already current.
   */
  async function startDownload({ automatic = false } = {}) {
    if (installing || quitHandled) {
      // An install dispatch is underway: the gateway is being stopped on
      // purpose and the process is handing off to the platform installer. A
      // download must not start in this window. The dangerous caller is the
      // AUTOMATIC path: a feed check already in flight when the user clicks
      // Install can return a NEWER build and fire startDownload({automatic})
      // from the update-available handler mid-dispatch. Letting it set
      // `downloading = true` would corrupt the error handler's phase
      // derivation (`downloading ? "download" : installing ? "install"`), so a
      // failure landing while the gateway is stopped would be misattributed to
      // the download phase and skip the install-phase abort that restores the
      // stopped gateway -- leaving the app with a dead dashboard. Refuse here,
      // the same way safeCheck() already refuses during install activity.
      log.info("[update] download requested during install activity — skipping");
      return;
    }
    if (downloading) { emitDownloading(); return; }
    // A click's own re-check is still in flight (below). Standing down loses
    // nothing — that call downloads whatever the check surfaces — and covers
    // both re-entrant callers: a second click, and the automatic caller the
    // check's own update-available handler fires, which would otherwise fetch
    // the version the click is in the middle of replacing.
    if (gate.preparingDownload) return;
    if (updateReady && stagedVersion) {
      emit("downloaded", downloadedPayload());
      return;
    }
    if (!foundVersion) {
      // Nothing discovered yet (e.g. UI raced the first check). Discover
      // first; the user can consent once "found" is surfaced.
      log.info("[update] download requested with nothing found — checking first");
      await safeCheck();
      return;
    }
    // FRESHNESS GATE — never spend a ~350MB transfer on a build the feed has
    // already moved past. With auto-download OFF the "found" card waits for a
    // click that can come hours later; downloading what it says would fetch the
    // stale build, and the pre-install gate would then correctly refuse it and
    // fetch the newer one — two transfers to land one update, which is the waste
    // this gate exists to prevent. EVERY manual click re-confirms: one bounded
    // round trip is cheap beside the transfer it guards, and skipping it on a
    // recent check would trust an answer that a channel switch may have
    // invalidated in the meantime.
    if (!automatic) {
      const asked = foundVersion;
      log.info(`[update] confirming ${asked} is still the newest before downloading`);
      gate.preparingDownload = true;
      // The click is answered at once, before the round trip: `update:download`
      // resolves without awaiting this call, and the gate's own `checking` and
      // `found` are suppressed (see the handlers), so without this emit the
      // card would sit on an enabled Download button for up to the bound. Every
      // return below is followed by a state the check or this call emits, so
      // this interim one never stands as the last word.
      emit("downloading", { version: asked });
      // The check this gate waits on (set below). Another check owning the feed
      // after the wait is one this gate did not ask.
      let ownCheck = null;
      try {
        // A check already in flight is WAITED FOR, not re-issued. safeCheck
        // refuses to re-enter one (`if (checking) return`), so calling it here
        // would be a silent no-op and the gate would then re-read state the
        // running check is in the middle of replacing — concluding "still the
        // newest" from the very verdict it was sent to re-confirm and spending the
        // transfer on the stale build. Its answer is the one this gate needs, so
        // this waits for it.
        //
        // BOUNDED like the install gate, and fail-open the same way: a hung feed
        // must not hold the click. Past the bound the check is abandoned (its late
        // answer is inert, and its failure cannot be misread as this download's)
        // and the build the card offered downloads. A later gate that joins the
        // same check lifts the abandonment, this one included.
        if (gate.checkInFlight) {
          log.info("[update] a check is already in flight — waiting for its answer");
          // A check an earlier click abandoned (a Retry after that click's
          // download failed): this gate reads its verdict from what the check's
          // handlers do, so the answer must reach them, or a retraction landing
          // inside this bound is ignored and the build the card offered downloads
          // anyway. Its failure must not stay recorded as an abandoned one either:
          // the `error` handler swallows a gate's check failure before the
          // identity match could spend it. Kept while an install runs (reachable
          // only with a versionless stage, which the return above lets through):
          // that install proceeded on the promise the abandonment keeps.
          if (!installing) gate.liftAbandonment();
        }
        // safeCheck() claims its check before its first await, so either way
        // `checkInFlight` is now the one this gate is waiting on.
        const waitedOn = gate.checkInFlight || safeCheck();
        ownCheck = gate.checkInFlight;
        const waited = await withinFreshnessBound(waitedOn);
        if (waited === "timeout" && gate.checking) {
          gate.abandonCheck();
          log.info(`[update] the feed did not answer in ${FRESHNESS_CHECK_TIMEOUT_MS}ms — downloading ${asked}`);
        }
      } finally {
        gate.preparingDownload = false;
      }
      // The check may have moved everything underneath this call. Each return
      // below still leaves the renderer on a state that replaces the interim
      // `downloading`: an automatic download reports its own progress, a newer
      // check owning the feed and the channel re-check emit `checking`, a stage
      // emits `downloaded` here, and a retraction or suppressed downgrade has
      // already emitted `not-available`.
      if (downloading) return; // an automatic download won the race
      if (gate.checking && gate.checkInFlight !== ownCheck) {
        // A NEWER check now owns the feed: the new-lane re-check an earlier
        // click queued behind the check this one joined, or one the user
        // started. `foundVersion` still holds the old check's answer, and
        // electron-updater would download that check's build. Its handlers
        // report what it finds; `checking` replaces the interim `downloading`,
        // since the gate kept that check's own `checking` off the renderer.
        log.info("[update] a newer check owns the feed — letting it answer instead of downloading");
        if (!gate.ownsCheck()) emit("checking");
        return;
      }
      // The offer came from a channel this install no longer follows, or the
      // check that judged it was sent to one (a switch before the click or during
      // the wait, whose new-lane check failed or has not answered): ask the new
      // lane instead of spending the transfer on the old one's build. The guard
      // emits `checking` while it waits, so the interim `downloading` does not
      // stand.
      if (gate.refuseFromChangedChannel(foundVersion ? foundChannel : null)) return;
      if (updateReady && stagedVersion) {
        emit("downloaded", downloadedPayload());
        return;
      }
      if (!foundVersion) {
        log.info(`[update] ${asked} is no longer offered — nothing to download`);
        return;
      }
      if (foundVersion !== asked) {
        log.info(`[update] ${asked} was superseded by ${foundVersion} — downloading the newer build`);
      }
    }
    log.info(`[update] downloading ${foundVersion}`);
    // Re-check governance after the async freshness wait: the IPC-triggered
    // safeCheck() exits early when gate.checking is set, so governance arriving
    // during the wait does not clear foundVersion. Block the download here instead
    // of wasting bandwidth then discarding the stage at the install guard.
    if (isPolicyGoverned()) {
      log.info("[update] policy governed (pre-download): suppressing download");
      emit("not-available");
      return;
    }
    downloading = true;
    downloadWasAutomatic = automatic;
    emit("downloading", { version: pendingVersion() });
    try {
      await autoUpdater.downloadUpdate();
    } catch (err) {
      downloading = false;
      emitError("download", err);
    }
  }

  // The pre-install freshness verdict is `gate.verifyStageIsLatest()` (see
  // freshness-gate.js): it reads the feed without a check and judges the offer
  // with `offerVerdict`, as the `update-available` handler below does.

  // Force-exit failsafe — ONLY safe once the platform's installer has actually
  // taken over.
  //
  // Why this is event-gated and not a plain timer: Squirrel's expensive work happens
  // INSIDE quitAndInstall(). Because autoInstallOnAppQuit=false (see configureUpdater),
  // electron-updater withholds the downloaded zip from Squirrel until install
  // time, so quitAndInstall() returns immediately while Squirrel is still
  // fetching ~350MB from the loopback proxy, unpacking it and verifying its
  // signature. A 5s app.exit(0) lands in the middle of that: the staged app is
  // left on disk, ShipIt is never armed, and the user relaunches into the OLD
  // version with no error shown. Observed in the field on
  // 0.1.2-nightly.20260729t073648.
  //
  // The pre-migration client was safe with the same 5s constant because it drove
  // Squirrel directly: "update-downloaded" then meant Squirrel had ALREADY
  // staged the bundle, so quitAndInstall() was a millisecond-scale handoff. The
  // migration changed what that event means; the timer did not notice.
  //
  //
  // `before-quit-for-update` is emitted by Electron's native autoUpdater when
  // the install is genuinely armed and the app is being torn down for it -- the
  // only signal that proves the handoff happened. Until it fires, exiting can
  // only destroy the update. On darwin the failsafe therefore stays DISARMED
  // and Squirrel quits the app itself; the original hazard it guarded (a
  // renderer beforeunload or lingering child blocking the quit, letting ShipIt
  // abort with "App Still Running Error" Code=-9) is handled by exiting only
  // AFTER that event.
  //
  // On darwin `before-quit-for-update` is still not the handoff itself (#29449).
  // Electron's native quitAndInstall emits it FIRST, then closes every window,
  // and only once the window list is empty asks Squirrel to relaunch into
  // ShipIt; Squirrel then terminates the app, which reaches us as `before-quit`.
  // A window that swallows its close (hide-to-tray did, before main.js began
  // treating this event as a quit) stops that sequence before ShipIt gets the
  // request, and a 5s app.exit then kills the app mid-handoff: ShipIt is
  // SIGTERMed with the bundle half-swapped and the user relaunches into the old
  // version. So on darwin the exit failsafe arms on the `before-quit` that
  // follows the handoff, and the 5s timer that used to exit instead destroys any
  // window still open, which lets Electron finish the handoff the normal way.
  function forceExitFailsafe(reason) {
    const arm = () => {
      const t = setTimeout(() => {
        log.error(`[update] still alive ${FORCE_EXIT_AFTER_MS}ms after the installer took over (${reason}) — forcing exit so the swap can proceed`);
        try { app.exit(0); } catch { process.exit(0); }
      }, FORCE_EXIT_AFTER_MS);
      if (typeof t.unref === "function") t.unref();
    };

    // The native updater is the one that emits this; electron-updater's
    // BaseUpdater re-emits it for the platforms it installs itself.
    const native = nativeAutoUpdater;
    if (native && typeof native.once === "function") {
      stagingHold.start(reason);
      native.once("before-quit-for-update", () => {
        // Release first: the installer's own quit follows this event and must
        // not be held.
        stagingHold.release();
        emitInstalling("closing");
        if (osPlatform === "darwin") {
          awaitDarwinHandoff({ app, log, getAllWindows, isInstalling: () => installing, windowLimitMs: FORCE_EXIT_AFTER_MS }, reason, arm);
          return;
        }
        log.info(`[update] installer took over (${reason}) — arming the exit failsafe`);
        arm();
      });
      return;
    }
    // No native updater surface to listen on (tests, unexpected platform):
    // fall back to the timer rather than losing the guarantee entirely.
    arm();
  }

  // Prepared (win-prepare.js, mac-prepare.js): the new version already lies beside this
  // one, so the installer only swaps folders and shows no window. Otherwise Squirrel or
  // the assisted NSIS installer unpacks first; the latter shows its progress, whether
  // win-prepare.js starts it (for all users) or electron-updater (isSilent=false):
  // hidden, a minute without an app looks like a crash.
  // The installer's launch is the only one after a quit, for Restart now (below) too.
  // The GPU-crash fallback has already called app.relaunch(); that launch can meet the
  // installer mid-swap, so the installer still brings the app back after it.
  // Every quit brings the app back: in front after a relaunch, else behind what the person
  // does by then (opened-behind.js names the systems; Squirrel and an older NSIS installer
  // know only the front). On Linux only a relaunch does. On Windows once in a row while the
  // update cannot go in, or nobody could quit the app: electron-updater can ask for the start
  // only whatever comes of the update, so the app stays closed after the next quit with it.
  //
  // With isSilent=false electron-updater ignores isForceRunAfter and reads
  // `autoRunAppAfterInstall` (default true). On macOS it also has to be true: MacUpdater
  // hands the staged update to Squirrel, which relaunches anyway, only when it is
  // true; with false it just quits the app.
  function quitAndInstall() {
    const runAfter = relaunchAfterInstall || isRelaunching();
    // On Windows an app that somebody opens before this one has ended starts by itself, as
    // after any quit: the installer ends it and brings it back in front (KiroOpened).
    if (returns && osPlatform !== "win32") noteReturn();
    if (preparer && preparer.install({ relaunch: runAfter })) {
      setImmediate(() => { nativeAutoUpdater.emit("before-quit-for-update"); app.quit(); }); // as electron-updater does
      return;
    }
    if (osPlatform === "darwin" && !unattendedInstall) {
      try { showInstallWindow(stagedVersion); } catch (err) { log.error("[update] could not open the install window", err); }
    }
    autoUpdater.autoRunAppAfterInstall = runAfter || (returns && (osPlatform !== "win32" || returnsWithoutUpdate()));
    autoUpdater.quitAndInstall(false, runAfter);
    if (linux.kind === "appimage") appImageDisk.movedToDisk(stagedFile, linux.appImagePath, log);
  }

  /**
   * Restart now (D-d): a plain quit and relaunch. A stage, armed or not, belongs
   * to the quit this triggers: the installer relaunches the app after the
   * install, and relaunchIfAsked() does when the quit does not install it.
   * Calling app.relaunch() here as well would start the app during the install.
   * With nothing staged it is app.relaunch(), and after a log-out that was called off:
   * the quit takes that for the end of the session still and installs nothing.
   */
  function relaunch({ unattended = false } = {}) {
    // The overnight restart owns its own retry: an earlier Restart now's
    // start-time record is dropped first, whichever way this restart ends, so
    // the start after it never opens the install window at night.
    if (unattended === true && osPlatform === "darwin") {
      try { onInstallStarting({ unattended: true }); } catch (err) {
        log.error("[update] could not drop the start-time retry record", err);
      }
    }
    if (updateReady && !sessionEnds()) {
      relaunchAfterInstall = true;
      // The overnight restart: nobody is at the machine, and no update window
      // opens by itself (docs/decisions/2026-12-08-updates-install-overnight-and-never-pop-up.md).
      unattendedInstall = unattended === true;
      // The app comes back, so this quit is a restart, not a Quit.
      noteRelaunch();
      app.quit();
      return;
    }
    app.relaunch();
    app.quit();
  }

  // A package installs as root, which this process can no longer ask for.
  const mustReopen = () => !!MANUAL_INSTALL_COMMANDS[linux.format] && rootBarred();

  /**
   * The Install click. It ARMS; it does not install. An update is applied only
   * on the user's own quit, never while the app runs, so this does not stop the
   * gateway, does not call quitAndInstall and does not quit anything. It makes
   * the staged build the user's choice: the quit-time install then runs even if
   * the auto-download preference is off, and the renderer is told the update is
   * armed so it can say "installs when you quit".
   *
   * The overnight restart arms it too (`unattended`), and nobody has chosen the
   * build then: switching the overnight update off still keeps it out.
   */
  async function armInstallOnQuit({ unattended = false } = {}) {
    // A quit-time install already owns this stage (or is verifying it).
    if (installing || gate.verifyingStage || quitHandled) {
      log.info("[update] arm click ignored: an install already owns this stage");
      return;
    }
    if (!updateReady) {
      log.info("[update] arm requested with nothing staged - ignoring");
      emit(foundVersion ? "found" : "not-available", foundVersion ? { version: foundVersion } : {});
      return;
    }
    if (mustReopen()) {
      log.error("[update] this process has no_new_privs, so the package cannot install before the app is opened anew");
      emit("error", { phase: "install", code: "reopen-first", version: stagedVersion });
      return;
    }
    stagedArmed = true;
    // The user took ownership of the stage, so turning the auto-download
    // preference off no longer disarms the install on quit.
    if (!unattended) stagedWasAutomatic = false;
    app.removeListener("before-quit", deferredInstallOnQuit);
    app.once("before-quit", deferredInstallOnQuit);
    log.info(`[update] armed ${stagedVersion}: it installs when you quit, not before`);
    emit("downloaded", downloadedPayload());
  }

  /** The `downloaded` payload, carrying the armed flag once the user armed this stage. */
  function downloadedPayload(fallbackVersion = null) {
    return {
      version: stagedVersion || fallbackVersion,
      notes: stagedNotes,
      ...(stagedArmed ? { armed: true } : {}),
      ...(stagePrepared ? { installHandoff: "automatic-relaunch" } : {}), // no installer window (state-reporter.js)
    };
  }

  // If the user chose "Later", install on the natural quit. This is OUR
  // implementation rather than autoInstallOnAppQuit=true precisely because the
  // gateway must be stopped first; before-quit can't await async work, so
  // preventDefault, stop the gateway, then quitAndInstall.
  /**
   * Replay a quit that `deferredInstallOnQuit` held while the manual path owned the
   * install. Called on every exit from that path that does NOT itself quit, so the
   * user's request is honored late instead of silently dropped -- an app that ignores
   * Cmd+Q is the failure this pairs with, and it is worse than a late quit because
   * nothing tells the user their request was discarded.
   *
   * Idempotent: the flag is cleared first, so a caller reached twice cannot stack two
   * quits, and a path that both aborts and later fails cannot double-quit.
   */
  function honorDeferredQuit() {
    if (!quitDeferredForInstall) return;
    quitDeferredForInstall = false;
    // Drop the listener the defer branch re-armed. The quit being replayed is the
    // user's plain quit, not a request to install: re-entering this handler on the way
    // out would find `installing` cleared by the abort and fall through to the
    // quit-time install, so an abort would end in the very dispatch it just refused.
    app.removeListener("before-quit", deferredInstallOnQuit);
    log.info("[update] the manual install path finished — honoring the quit it deferred");
    quitWithoutInstalling();
  }

  /**
   * A Restart now whose quit-time install did not go ahead must still come back:
   * only quitAndInstall() honors relaunchAfterInstall, so every other end of the
   * quit has to ask for the relaunch itself. Clears the flag, so it is spent once.
   */
  function relaunchIfAsked() {
    if (!relaunchAfterInstall) return;
    relaunchAfterInstall = false;
    app.relaunch();
  }

  /**
   * This quit leaves the update out. On record as one that waits, it is staged again at the
   * next start, without another click when the person chose it, and goes in at the quit after.
   */
  function keepForNextQuit() {
    if (!returns || !updateReady) return;
    try { onInstallStarting({ from: app.getVersion(), to: stagedVersion, file: stagedFile, asked: !stagedWasAutomatic, waits: true }); } catch (err) {
      log.error("[update] could not record the update for the next quit", err);
    }
  }

  /**
   * Quit without installing. A Restart now comes back. So does, where the app returns after
   * an update, once and behind the others, a plain quit whose update was to go in and could
   * not (`couldNot`). One that has no update to put in stays a Quit.
   */
  function quitWithoutInstalling({ couldNot = false } = {}) {
    if (sessionEnds()) relaunchAfterInstall = false;
    else if (couldNot && !relaunchAfterInstall && !isRelaunching() && returns) {
      try {
        if (openBehind({ app, osPlatform })) noteReturn();
        else log.info("[update] the app has come back without its update before: it stays closed");
      } catch (err) { log.error("[update] could not open the app again", err); }
    }
    relaunchIfAsked();
    app.quit();
  }

  function deferredInstallOnQuit(event) {
    // No install, not even one that this quit has begun. The update waits for the next quit.
    if (sessionEnds()) {
      if (updateReady) log.info("[update] the OS is ending the session: quitting without installing");
      keepForNextQuit();
      return;
    }
    if (quitPathVerifying) {
      // A second Cmd+Q while the quit path's own freshness gate is asking the
      // feed. main.js has already begun stopping the gateway, and this quit is
      // already being handled: prevent it again, or Electron exits mid-check
      // without installing. Re-armed because the listener is registered once.
      event.preventDefault();
      app.once("before-quit", deferredInstallOnQuit);
      return;
    }
    if (quitHandled || !updateReady) return;
    // Belt-and-suspenders: if policy governance arrived just before quit,
    // skip the install. The provider will handle it. Skip one that cannot become root too.
    if (isPolicyGoverned() || mustReopen()) {
      log.info("[update] policy stand-down or no_new_privs: skipping deferred install on quit");
      relaunchIfAsked();
      return;
    }
    // `installing` and `verifyingStage` stand for "the manual path already owns this
    // install". Standing down for them would land a SECOND quitAndInstall() against
    // the same install directory plus a second forceExitFailsafe -- but returning
    // WITHOUT preventing is not the way to avoid that, because that path has not
    // quit yet. It is mid-await (the freshness verify, then stopGateway), so an
    // unprevented quit lets Electron exit before quitAndInstall() runs: the user
    // asked to install and restart and gets a plain quit with the stage still
    // uninstalled. Hold the quit and let that path replay it via
    // `honorDeferredQuit` when it finishes -- on success quitAndInstall quits
    // anyway, and on every abort the parked quit is the user's own request being
    // honored late rather than dropped.
    if (installing || gate.verifyingStage) {
      log.info("[update] quit requested while the manual install path owns the install — deferring it");
      quitDeferredForInstall = true;
      // The app is now on its way out: a newer build the manual path's gate
      // finds must not start a ~350MB download the replayed quit will kill.
      if (gate.verifyingStage) gate.verifyQuiet = true;
      event.preventDefault();
      // RE-ARM, because this listener was registered with `app.once` and Electron has
      // already unregistered it by the time we get here. Every other exit from this
      // handler either quits or hands off, so being consumed is correct for them --
      // this is the one branch that returns with the app still running. Without the
      // re-arm a SECOND Cmd+Q (the natural reaction to an app that did not quit)
      // reaches only main.js's handler and Electron exits before quitAndInstall(),
      // which is the exact "plain quit with the stage uninstalled" outcome this
      // branch exists to prevent. Re-entry is safe: `quitDeferredForInstall` is
      // already latched, so a second pass through here just prevents again.
      app.once("before-quit", deferredInstallOnQuit);
      return;
    }
    // The opt-out has to govern the update the user opted out BECAUSE OF.
    // Without this, a person who switches the overnight update off after an
    // automatic download still gets the stage on the next quit, the one
    // outcome the switch promises will not happen.
    // Only an AUTOMATIC stage is dropped: one the user downloaded on purpose
    // stays armed, because the preference is not what put it there.
    //
    // The bytes are kept either way. This disarms the install, it does not
    // discard the stage, so an explicit Install still applies it immediately
    // with nothing to re-download.
    if (stagedWasAutomatic) {
      let stillAuto = false;
      try {
        stillAuto = !!getAutoDownloadPreference(stagedVersion);
      } catch (err) {
        // Unreadable preference: treat as opted OUT here. This is the same
        // fail-toward-consent direction as the discovery path, and on this path
        // it is the one that cannot surprise anyone -- the app quits as asked
        // and the stage is still there to install later.
        log.error("[update] getAutoDownloadPreference threw on quit — not installing", err);
      }
      if (!stillAuto) {
        log.info(`[update] auto-download off — leaving ${stagedVersion} staged instead of `
          + "installing on quit");
        relaunchIfAsked();
        return;
      }
    }
    quitHandled = true;
    event.preventDefault();
    // Somebody who opens the app before it has ended looks for it: it comes back in front.
    if (returns) for (const opened of ["activate", "second-instance"]) app.once(opened, () => { relaunchAfterInstall = true; });
    (async () => {
      // Same signal as the manual path, and FIRST: main.js has already begun
      // stopping the gateway, so for the gate's round trip below the dashboard
      // would otherwise read the stoppage as an outage. A refusal quits anyway.
      emitInstalling("checking");
      // macOS: checked once more, beside all this. One that fails, or takes too long, goes in by Squirrel.
      const intact = preparer && preparer.confirm ? preparer.confirm() : null;
      // FRESHNESS GATE, before anything is torn down. This is the path the
      // stale-install bug actually took: "Later" arms this handler, the feed
      // moves on, and the quit that follows installs the superseded build
      // because nothing between the two ever consults the feed — the poll is
      // 4-hourly and the quit does not wait for it. Bounded and fail-open (see
      // verifyStageIsLatest): a quit must not hang on the network, and an
      // offline quit still installs what was already downloaded. The listener
      // is re-armed for the wait so a second Cmd+Q is held, not obeyed.
      quitPathVerifying = true;
      app.once("before-quit", deferredInstallOnQuit);
      let freshness;
      try {
        freshness = await gate.verifyStageIsLatest({ quiet: true });
      } finally {
        quitPathVerifying = false;
        app.removeListener("before-quit", deferredInstallOnQuit);
      }
      if (freshness === "superseded") {
        log.info("[update] staged build is no longer the newest — quitting without installing");
        quitWithoutInstalling();
        return;
      }
      if (freshness === "channel-changed") {
        log.info("[update] staged build came from a channel this install no longer follows — quitting without installing");
        quitWithoutInstalling();
        return;
      }
      // Re-check governance after the async freshness verify (same race as the
      // manual path): policy may have arrived during the gate's network round trip.
      if (isPolicyGoverned()) {
        log.info("[update] policy governed (post-verify on quit): quitting without installing");
        quitWithoutInstalling();
        return;
      }
      // No onInstallDispatched here: this handler only runs from before-quit,
      // where main.js has already set isQuitting -- the watchdog is covered. Nor
      // is it needed for the failure path's sake: that path quits rather than
      // recovering (see reportUpdaterFailure), so there is no gateway to restore.
      log.info("[update] deferred install on quit");
      emitInstalling("stopping");
      let stillRunning = null;
      // The stop takes seconds, and a second quit during it would find no
      // listener (this one was registered with app.once) and exit before the
      // install. Hold it for the stop, as the freshness gate above does.
      quitPathVerifying = true;
      app.once("before-quit", deferredInstallOnQuit);
      try { await stopGateway(); } catch (err) {
        stillRunning = gatewayStillRunning(err) ? err : null;
        log.error("[update] stop on quit errored", err);
      } finally {
        if (intact) {
          // A quit ends an unpacking that still runs, and with it the download it counts as:
          // what Squirrel refuses from here on is the install (failurePhase).
          if (stagePrepared === null) downloading = false;
          stagePrepared = await intact;
        }
        quitPathVerifying = false;
        app.removeListener("before-quit", deferredInstallOnQuit);
      }
      // The user asked to QUIT: with a gateway from this app's bundle still
      // running, quit without installing rather than replace its files. The
      // listener state makes the re-entry safe, as for the stage check below.
      // The next launch adopts the same gateway; the log names the command that
      // stops it, since without that step every later install is refused the
      // same way.
      if (stillRunning) {
        log.info("[update] a gateway from this app's bundle is still running — quitting without installing"
          + (stillRunning.stopCommand ? ` (stop it with: ${stillRunning.stopCommand})` : ""));
        keepForNextQuit();
        quitWithoutInstalling({ couldNot: true });
        return;
      }
      // Same stage re-check as the manual path: a feed response in flight at
      // quit time can invalidate the stage while the gateway stops. The user
      // asked to QUIT, so skip the install and let the quit proceed. What
      // makes the re-entry safe is the LISTENER state, not `quitHandled`: a
      // retraction handler resets `quitHandled = false` and removes this
      // listener, and it was registered with app.once so it has already been
      // consumed -- either way no live before-quit hook re-prevents the quit,
      // so app.quit() exits normally without installing the withdrawn build.
      // `checking` is the manual path's abort too (see applyUpdateAndRestart) and
      // it is here for the same reason, which the freshness gate did not remove:
      // the gate abandons any check it waits out, but it does not wait for one at
      // all when the stage carries no version (nothing to compare), so a poll
      // straddling the quit can still reach this line live in that case.
      // Its late failure would then arrive with `installing` claimed below and be
      // reported as the installer's — recovery for a feed error, mid-swap. Only a
      // check WE abandoned is exempt: that one the identity check in the `error`
      // handler can tell apart, and refusing for it would break the fail-open
      // promise the gate just made.
      if (!updateReady || (gate.checking && !gate.abandonedCheck)) {
        if (!updateReady) {
          log.info("[update] stage invalidated — quitting without installing");
        } else {
          log.info("[update] a check straddles the quit — quitting without installing");
        }
        keepForNextQuit();
        quitWithoutInstalling({ couldNot: updateReady });
        return;
      }
      // Claim the install BEFORE dispatching it, so a genuine installer failure
      // on this path is REPORTED as one: the error handler derives the phase from
      // the flags, and without this a Squirrel rejection here reads as
      // `phase: "check"` — the renderer stays on the installing overlay emitted
      // above instead of the retryable install-failure card, a second dispatch is
      // not blocked mid-swap, and onInstallFailed is never even called. The
      // failsafe is no backstop either: it only arms on `before-quit-for-update`,
      // which a rejected installer never emits, so the app survives the failed
      // quit until the user notices and quits again.
      //
      // `deferredInstalling` alongside it, because the two install paths want
      // OPPOSITE things from a failure and only this flag can tell them apart:
      // the manual path recovers in place, this one finishes the quit it
      // preventDefault'ed. See reportUpdaterFailure.
      //
      // Set both here rather than beside the "installing" event so the freshness
      // gate above still awaits the feed with the flag clear (`installing`
      // outranks `checking`, so an early claim would misattribute that check's
      // own failure), and so neither quit-time refusal leaves it latched.
      // Re-check governance after the gateway stopped (same race as manual path).
      if (isPolicyGoverned()) {
        log.info("[update] policy governed (post-gateway-stop on quit): quitting without installing");
        quitWithoutInstalling();
        return;
      }
      if (sessionEnds()) {
        // macOS has asked for a quit of its own then, which has gone on (see above). Windows
        // asks for none.
        if (osPlatform === "win32") {
          log.info("[update] Windows is ending the session: quitting without installing");
          keepForNextQuit();
          quitWithoutInstalling();
        }
        return;
      }
      installing = true;
      if (stagePrepared === null) downloading = false; // the installer waits for the unpacking
      deferredInstalling = true;
      // An overnight install that does not land stays with the overnight
      // scheduler (one try a night, no window): it records nothing for the
      // start-time retry (relaunch() already dropped any older record).
      if (osPlatform !== "linux" && !unattendedInstall) {
        try { onInstallStarting({ from: app.getVersion(), to: stagedVersion, file: stagedFile, asked: !stagedWasAutomatic }); } catch (err) {
          log.error("[update] could not record the install for a retry at start", err);
        }
      }
      emitInstalling("preparing");
      quitAndInstall();
      forceExitFailsafe("deferred install on quit");
      // Whatever threw: the quit this holds goes on, and a restart comes back.
    })().catch((err) => { deferredInstalling = true; reportUpdaterFailure(err, "install"); });
  }

  /** releaseNotes is string | {version,note}[] | null depending on the feed. */
  function notesFrom(info) {
    const n = info && info.releaseNotes;
    if (typeof n === "string") return n;
    if (Array.isArray(n)) return n.map((e) => (e && e.note) || "").filter(Boolean).join("\n\n");
    return "";
  }

  /**
   * Attribute a failure to the operation in flight, then report it.
   *
   * The library funnels every failure through one event, so derive the phase
   * from the operation actually in flight. Read the flags BEFORE clearing
   * `downloading`, or a mid-download failure would be reported as a check
   * failure. `installing` must outrank `checking`: once an install is dispatched
   * the gateway is stopped ON PURPOSE, and a genuine installer failure (observed
   * live in the OTA lane: a Squirrel signature rejection) that arrives while a
   * check happens to be in flight would otherwise be labelled "check" —
   * onInstallFailed never fires, nothing restores the stopped gateway, and the
   * app survives with a dead dashboard. The converse misattribution is the
   * recoverable one: a straddling check's feed error killing the install runs the
   * same onInstallFailed recovery the post-stopGateway abort would run anyway.
   * The `downloading`-before-`installing` precedence is long-standing behavior,
   * preserved as-is.
   */
  function failurePhase() {
    return downloading ? "download" : installing ? "install" : "check";
  }

  // `phase` is read when the `error` EVENT fires and passed in by the deferred
  // callers: one macrotask later the flags it derives from have moved (a failed
  // download has already cleared `downloading`), and re-deriving then would
  // relabel that download failure as a check failure.
  function reportUpdaterFailure(err, phase = failurePhase()) {
    downloading = false;
    if (phase === "install") {
      // The dispatch is over: allow a retry (updateReady is still true -- the
      // zip is still staged).
      installing = false;
      // Stop holding quits before either branch below quits or recovers. A quit
      // held while Squirrel staged is the same request as one held before the
      // dispatch, so the manual branch replays it the same way.
      if (stagingHold.release()) quitDeferredForInstall = true;
      if (deferredInstalling) {
        // Dispatched from the quit handler, so recovery is the WRONG answer here
        // even though this is the same Squirrel rejection: that quit was
        // preventDefault'ed and is still waiting, the gateway is already stopped,
        // and `before-quit-for-update` never fires for a refused installer -- so
        // the failsafe never arms either. Bringing the gateway back would leave
        // the app running with a window the user asked to close, and the host's
        // recovery could not do it anyway (it bails while the app is quitting).
        // Finish the quit instead: the stage survives on disk and is offered
        // again next launch.
        deferredInstalling = false;
        log.error("[update] deferred install on quit failed — quitting without installing", err);
        // A .deb or .rpm whose pkexec could not elevate: the log names the
        // command that installs the staged package by hand.
        const manual = MANUAL_INSTALL_COMMANDS[linux.format];
        if (manual && stagedFile) log.info(`[update] to install it by hand: ${manual} ${shellQuote(stagedFile)}`);
        emitError(phase, err);
        quitWithoutInstalling({ couldNot: true });
        return;
      }
      // Tell the host to bring the gateway back. Observed live in the OTA lane: a
      // Squirrel signature rejection lands here; without recovery the app
      // survives with a dead dashboard.
      try { if (onInstallFailed) onInstallFailed(); } catch { /* advisory */ }
      // Recovering in place is the right answer for a manual failure -- but if the
      // user pressed Cmd+Q while this install was running, that quit was held rather
      // than obeyed. Recovery restores the gateway; it must not also swallow the
      // request to leave. Emit the error first so the failure is on screen for the
      // brief moment before the app goes.
      if (quitDeferredForInstall) {
        emitError(phase, err);
        honorDeferredQuit();
        return;
      }
    }
    emitError(phase, err);
  }

  autoUpdater.on("error", (err) => {
    if (gate.ownsCheck() && failurePhase() === "check") {
      // A freshness gate's own re-check (or the check it joined) failed. The gate
      // folds that into "unknown" and proceeds: the download starts, or the
      // install emits `installing`. Reporting it would land a "Couldn't check for
      // updates" state between the click and that outcome, and on the quit path,
      // AFTER `installing`, unmounting the installing overlay while the gateway
      // stops. No install is running while a gate runs, so the failure cannot be
      // the installer's.
      log.info("[update] a freshness gate's check failed — proceeding on the stage it has", err);
      return;
    }
    if (gate.abandonedCheck || gate.abandonedError) {
      // The freshness gate stopped waiting for this check and let the install
      // proceed (fail-open). Reporting the check's OWN failure now would derive
      // phase "install" — `installing` outranks `checking` — reset `installing`,
      // and fire the host's gateway recovery in the middle of the bundle swap.
      // That failure changes nothing: the stage is exactly what it was, and it is
      // already being installed.
      //
      // But `error` is the one event BOTH the check and the installer are
      // funnelled through (`update-available`/`update-not-available` can only come
      // from a check, which is why those suppress unconditionally), and this flag
      // says only "a check was abandoned" — not "this error is that check's". The
      // window is wide, not instantaneous: an abandoned request is by definition
      // one that gave no answer in 8s, so a hung socket holds it open for the OS
      // TCP timeout while the install handoff it released takes about a second.
      // Deciding here would swallow exactly the Squirrel rejection the phase note
      // above exists for, latching `installing` with the gateway deliberately
      // stopped, no `error` state for the renderer (it sits on the installing
      // overlay) and nothing to restore the gateway.
      //
      // So ask WHICH error this is instead of assuming. The abandoned request's
      // own failure is the one it REJECTED with, and its rejection continuation
      // keeps that object in `abandonedError` — so the question is settled by
      // identity, not by which of the two arrived first.
      //
      // The one macrotask of delay is still needed, but only to give the
      // rejection somewhere to land: electron-updater today emits `error` and
      // then rejects, so at this instant the object may not have been captured
      // yet, and every microtask drains before any macrotask. Unlike the flag,
      // the ANSWER read one tick later does not depend on that order — a library
      // that rejects first, or emits a tick late, produces the same match.
      // Identity ALONE decides it, and deliberately so: "a failure is on record"
      // would be enough for one error but not for two, and two is the case that
      // matters. If the installer refuses and the abandoned request then fails in
      // the same tick, both events queue their decision before either rejection
      // lands, so a record-based read answers both with the first evidence it
      // finds and gets them exactly backwards — suppressing the installer's and
      // reporting the check's. Matching the object is the only read that keeps
      // them apart. The cost is a library that emits an error object it does not
      // then reject with: this would report that check's failure as the
      // install's. Nothing does that today, and it would take a deliberate
      // rewrap to start.
      const phase = failurePhase();
      setTimeout(() => {
        if (err === gate.abandonedError) {
          // Spent — not because the verdict needs it (identity would answer a
          // later error correctly anyway) but so a single failed check does not
          // route every error for the rest of the process through this deferral.
          gate.abandonedError = null;
          log.info("[update] abandoned freshness check failed after the install was dispatched — ignoring", err);
          return;
        }
        // No rejection carrying this object: the request is still running, or it
        // answered successfully, or it failed with something else. Either way
        // this error is someone else's — the installer's, on this very path.
        log.info("[update] failure during an abandoned freshness check was not the check's own — reporting", err);
        reportUpdaterFailure(err, phase);
      }, 0);
      return;
    }
    if (gate.checking && installing) {
      // A check was already running when this install dispatched — the one order
      // `safeCheck`'s early return cannot prevent, since it only refuses to START a
      // check during an install. `installing` outranks `checking` in the phase
      // derivation, so this check's own feed failure would be reported as the
      // install's and fire the host's gateway recovery while the dispatch is still
      // inside `stopGateway()`, respawning a gateway whose predecessor is still
      // flushing.
      //
      // Ask WHOSE failure this is rather than assuming, exactly as the abandoned case
      // does. One macrotask of delay lets the rejection land in `inFlightCheckError`
      // (the library emits, then throws the same object), and identity — not arrival
      // order — decides. A genuine installer failure never matches, so it still
      // reaches recovery, which is what the deliberately-stopped gateway needs.
      const phase = failurePhase();
      setTimeout(() => {
        if (err === gate.inFlightCheckError) {
          // `safeCheck`'s own catch already reported this as phase "check", which is
          // what it is. Reporting it again as the install's would be the misdiagnosis.
          log.info("[update] a check straddling an install dispatch failed — reported as the check's own, not the install's", err);
          return;
        }
        reportUpdaterFailure(err, phase);
      }, 0);
      return;
    }
    reportUpdaterFailure(err);
  });
  // Suppressed for the Download click's own re-check, for the reason spelled out
  // at the emit in safeCheck: `checking` unmounts the update card, so the gate
  // running inside that click would blank the surface the user just acted on.
  // The pre-install gate sends no check of its own (it reads the feed), so the
  // click's flag is the only one this needs.
  autoUpdater.on("checking-for-update", () => {
    log.info("[update] checking…");
    if (!gate.preparingDownload) emit("checking");
  });
  autoUpdater.on("update-not-available", () => {
    if (gate.abandonedCheck) {
      // Same reason as the error handler: this is the outcome of a check the
      // freshness gate stopped waiting for, and an install is already running on
      // the promise that it would. Clearing the stage now would pull the bytes
      // out from under a dispatch that has passed every guard.
      //
      // Known consequence, accepted: a POSITIVE retraction landing in this window
      // is treated as unknown, so a withdrawn build can still install. That is
      // fail-open behaving as specified rather than an oversight -- and it is why
      // the `!updateReady` half of the post-stopGateway abort below is unreachable
      // for an abandoned check: nothing on this path ever clears the stage.
      //
      // Not settled here: the check's owner settles it once electron-updater has
      // released its own in-flight promise. A waiter woken from inside this emit
      // would call checkForUpdates() too early and be handed this request back.
      log.info("[update] abandoned freshness check reports up to date after the install was dispatched — ignoring");
      return;
    }
    downloading = false;
    foundVersion = null;
    // The feed's gate is DIFFERENCE-based (allowDowngrade=true), so "not
    // available" means the followed lane publishes exactly the running version:
    // record that, which is what makes the lane pair a definite not-ahead
    // instead of an unknown for the whole up-to-date population.
    recordLaneVersion(app.getVersion(), feedChannel);
    // Clear the STAGED state too, not just the found state. The feed reporting
    // "no update" while something is staged is exactly the retraction path
    // (a feed repointed to the running version) and the channel-switch-back
    // path -- and a stage left armed here would still install the withdrawn or
    // wrong-channel build on the next quit, because deferredInstallOnQuit only
    // checks updateReady. Disarm the quit hook as well or the listener
    // survives to fire against a stage we just invalidated.
    if (updateReady) {
      log.info(`[update] feed reports up to date -- discarding staged ${stagedVersion}`);
    }
    dropStage();
    quitHandled = false;
    log.info("[update] up to date");
    emit("not-available");
  });
  /**
   * What the followed lane's offer of `version` means for this lane: the one
   * verdict the `update-available` handler below acts on and the freshness
   * gate's read reports. "not-newer" is the direction gate, the fix for the
   * "update to an OLDER version" nag: with allowDowngrade=true electron-updater
   * offers ANY version that differs from the running one, so a same-channel
   * version that is not newer is up to date (a deliberate channel switch,
   * followed !== default lane, is exempt). "staged" is the build already
   * staged, "newer" anything else.
   */
  function offerVerdict(version) {
    if (
      version &&
      !shouldAutoOffer({
        candidate: version,
        current: app.getVersion(),
        // The channel THIS candidate's feed was configured for, captured at
        // check time (feedChannel), NOT a live currentChannel() read. If the
        // preference flipped while this check was in flight, a live read would
        // pair the new channel with the OLD feed's candidate and wrongly treat
        // a stale-feed downgrade as a deliberate switch. Falls back to a live
        // read only before the first configureFeed() has run.
        followedChannel: feedChannel || currentChannel(),
        // The lane this build follows with NO preference. Folds a promoted
        // stable build's insider-stamped bytes back to stable, so only an
        // explicit preference that MOVES the install off its default lane reads
        // as a deliberate channel switch (see shouldAutoOffer). A required
        // channel is the default lane too, so an LTS build on lts is no switch.
        defaultChannel: resolveChannel(channelForVersion(app.getVersion()), "", getRequiredChannel()),
      })
    ) {
      return "not-newer";
    }
    // Because the RUNNING version never changes mid-session, the updater
    // reports "available" for the staged version too — so this comparison is
    // what separates a stage that is still the latest from a superseded one.
    return updateReady && stagedVersion && version === stagedVersion ? "staged" : "newer";
  }

  // DISCOVERY, before any bytes move. electron-updater's autoDownload stays
  // false so it never fetches inside checkForUpdates; whether a download
  // follows is OUR decision, made here from the preference, so the automatic
  // and the consent paths share one guarded entry point (startDownload).
  autoUpdater.on("update-available", (info) => {
    // If policy governance is active while a check was in flight, discard the
    // available build. The provider owns updates; the feed lane must not surface
    // or auto-download. Governance arriving mid-check is the race this covers.
    // Emit not-available so the renderer exits the "checking" state cleanly.
    if (isPolicyGoverned()) {
      log.info("[update] policy governed: ignoring update-available from in-flight check");
      emit("not-available");
      return;
    }
    if (gate.abandonedCheck) {
      // Same reason as the error handler: an install is already running on the
      // fail-open promise this check's wait made. Dropping the stage for the
      // newer build here would invalidate a dispatch that has passed every
      // guard, and starting its download would spend ~350MB during the swap.
      // The next launch's check finds this version and offers it then. Not
      // settled here, for the reason given in update-not-available.
      log.info(`[update] abandoned freshness check found ${(info && info.version) || "a newer build"} after the install was dispatched — ignoring`);
      return;
    }
    foundVersion = (info && info.version) || null;
    foundChannel = feedChannel;
    // What the followed lane publishes, recorded BEFORE the direction gate
    // below can null `foundVersion` out. The suppressed case is precisely the
    // one the display layer needs it for: an insider build whose preference was
    // flipped to stable reaches here with the stable lane's OLDER release, is
    // (correctly) not auto-offered, and must still be able to say "stable
    // publishes 0.4.1; you are running bytes it never shipped" instead of
    // folding its version to a stable release that does not exist.
    recordLaneVersion(foundVersion, feedChannel);
    const verdict = offerVerdict(foundVersion);
    if (verdict === "not-newer") {
      log.info(
        `[update] feed offers ${foundVersion} but running ${app.getVersion()} is not older `
          + "on the same channel — treating as up to date (suppressing downgrade nag)",
      );
      if (updateReady || stagedVersion) {
        // A downgrade staged before this guard existed (or by a race) must not
        // survive to install on the next quit.
        dropStage();
        quitHandled = false;
      }
      foundVersion = null;
      emit("not-available");
      return;
    }
    // A stage is only useful if it is still the latest thing on the feed.
    if (verdict === "staged") {
      log.info(`[update] ${stagedVersion} already downloaded — awaiting install`);
      // This lane serves the very build that is staged (a promoted release is
      // the same bytes on both channels), so the stage now belongs to it.
      stagedChannel = feedChannel;
      // Not for a check an install gate joined: the quit path has already
      // emitted `installing`, and a `downloaded` here would replace that
      // overlay with the "Update ready" dialog while the gateway stops.
      if (!gate.verifyingStage) emit("downloaded", downloadedPayload());
      return;
    }
    if (updateReady && stagedVersion) {
      // Superseded: drop the stale stage so the next download takes the NEWEST
      // build rather than installing an already-old one.
      log.info(`[update] staged ${stagedVersion} superseded by ${foundVersion} — discarding stage`);
      dropStage();
    }
    let autoDownload = false;
    try {
      autoDownload = !!getAutoDownloadPreference(foundVersion);
    } catch (err) {
      // A throwing preference reader must not be read as consent: fall back to
      // the consent path, which is the safe half.
      log.error("[update] getAutoDownloadPreference threw — treating as off", err);
    }
    log.info(`[update] found ${foundVersion} (running ${app.getVersion()}) — `
      + (autoDownload ? "auto-downloading" : "awaiting user consent"));
    // Not for the download gate's own re-check: it emits `downloading` for
    // whatever this leaves in `foundVersion`, and a `found` in between would
    // put the Download button back under the user's click.
    if (!gate.preparingDownload) {
      emit("found", {
        version: foundVersion,
        notes: notesFrom(info),
        pubDate: (info && info.releaseDate) || "",
        // The decision above, so a renderer waiting for a click's download
        // reads this one instead of a cached preference that may have changed.
        autoDownload,
      });
    }
    // AFTER the "found" emit: the renderer must see the version it is about to
    // download, and startDownload() emits "downloading" over the top of it.
    // Fire-and-forget — startDownload owns its own error reporting, and this
    // handler is a synchronous event listener that cannot await.
    //
    // `verifyQuiet` marks the quitting caller of verifyStageIsLatest: the
    // process is seconds from exiting, so a fetch started here would only be
    // killed mid-flight. The next launch's check re-finds this version and
    // downloads it then, which is one transfer rather than one and a fragment.
    if (autoDownload && gate.verifyQuiet) {
      log.info(`[update] not auto-downloading ${foundVersion} — the app is quitting`);
    } else if (autoDownload) {
      void startDownload({ automatic: true });
    }
  });
  autoUpdater.on("download-progress", (p) => {
    // If policy governance became active while this download is in progress,
    // suppress the progress events: emitting "downloading" here while
    // update-downloaded will discard the stage would leave the badge stuck
    // on "downloading" until the next scheduled check clears it.
    if (isPolicyGoverned()) return;
    // New capability vs. the hand-rolled updater: real progress, so the card
    // can show a percentage instead of an indeterminate "downloading".
    emit("downloading", {
      version: pendingVersion(),
      percent: p && typeof p.percent === "number" ? p.percent : undefined,
      bytesPerSecond: p && p.bytesPerSecond,
    });
  });
  autoUpdater.on("update-downloaded", (info) => {
    if (osPlatform !== "linux") {
      stageDownloaded(info);
      return;
    }
    // Linux bytes are staged only once they match a manifest the pinned release
    // key signed (see linux-manifest.js). `downloading` stays set until then, so
    // no check runs over the verify.
    const format = linux.kind === "appimage" ? "appimage" : linux.format;
    Promise.resolve()
      .then(() => verifyLinuxUpdate({ info, arch: osArch, format, channel: foundChannel || feedChannel }))
      // On the disk before the offer: at the restart this file takes the place of the app.
      .then((verdict) => (verdict && verdict.ok && format === "appimage" ? appImageDisk.downloadToDisk(info.downloadedFile, log).then(() => verdict) : verdict))
      .then(
        (verdict) => (verdict && verdict.ok ? stageDownloaded(info) : refuseDownloaded(info, verdict && verdict.reason)),
        (err) => refuseDownloaded(info, String((err && err.message) || err)),
      );
  });

  // A Linux download the signed manifest does not vouch for: nothing is staged,
  // nothing installs, and the running app carries on.
  function refuseDownloaded(info, reason) {
    downloading = false;
    const err = new Error(`Linux update ${(info && info.version) || ""} not installed: ${reason || "unverified"}`);
    err.code = "ERR_KIROCREW_UPDATE_UNVERIFIED";
    emitError("download", err);
  }

  function stageDownloaded(info) {
    // If policy governance arrived while this download was in flight, discard
    // the build. The policy provider owns updates on this install; installing
    // from the feed lane would violate the exclusive-owner goal.
    if (isPolicyGoverned()) {
      log.info(`[update] policy stand-down mid-download: discarding ${info && info.version}`);
      downloading = false;
      // Explicitly clear any stale "downloading" badge: the progress handler
      // may have been suppressed partway through, leaving the renderer on an
      // intermediate state that never self-clears until the next check poll.
      emit("not-available");
      return;
    }
    // The direction gate, applied to the bytes themselves. electron-updater
    // downloads the LAST offer it reported available, which is not always the
    // one this lane accepted: a check abandoned by a Download click's freshness
    // wait can answer late with a same-channel older build, which the
    // update-available handler ignores while the library keeps it, and the next
    // fail-open download then fetches that build under the newer one's name.
    // Staging it would arm a downgrade that discovery itself refuses.
    if (offerVerdict((info && info.version) || null) === "not-newer") {
      log.info(
        `[update] downloaded ${info.version} but running ${app.getVersion()} is not older `
          + "on the same channel — not staging it",
      );
      downloading = false;
      foundVersion = null;
      emit("not-available");
      return;
    }
    updateReady = true;
    stagePrepared = preparer ? null : false;
    downloading = stagePrepared === null;
    stagedVersion = (info && info.version) || null;
    // electron-updater downloads what the last successful check offered, so the
    // bytes come from the channel that offered `foundVersion`. No check runs
    // while a download is in flight (safeCheck stands down on `downloading`), so
    // that record still describes this download.
    stagedChannel = foundChannel || feedChannel;
    stagedNotes = notesFrom(info);
    stagedFile = (info && info.downloadedFile) || null;
    stagedWasAutomatic = downloadWasAutomatic;
    // One that the person chose and that stayed out of a quit asks for no second click.
    stagedArmed = returns && waitsForQuit(stagedVersion);
    log.info(`[update] downloaded ${stagedVersion}`);
    // No prompt: the stage installs on the next quit (or the overnight restart,
    // overnight.js) while the auto-download preference allows it.
    app.once("before-quit", deferredInstallOnQuit);
    if (preparer) void prepareBeside(stagedFile); else emit("downloaded", downloadedPayload(app.getVersion()));
  }

  // Offer the restart once the new version lies unpacked beside the running one. Until
  // then the card says that the update is prepared; a quit installs all the same.
  async function prepareBeside(file) {
    emitDownloading();
    const { ready, error } = await preparer.prepare(file, stagedVersion);
    if (installing || quitHandled) return;
    downloading = false;
    if (!updateReady || stagedFile !== file) { void preparer.sweep(); return; }
    if (error) { dropStage(); emitError("download", error); return; }
    stagePrepared = ready;
    emit("downloaded", downloadedPayload(app.getVersion()));
  }

  configureFeed();
  if (preparer) preparer.sweepAfterStart(() => updateReady);
  const launchTimer = setTimeout(safeCheck, launchCheckDelayMs);
  // The poll must keep consulting the feed even while an update is STAGED
  // (see the note in safeCheck). Gating it on !updateReady would pin a
  // long-running session to its stale stage whenever a newer version ships
  // mid-session -- the supersede path in the update-available handler is only
  // reachable if some check actually runs. safeCheck() already owns the
  // staged case: re-surface when the stage is still latest, discard and
  // re-find when it is superseded.
  //
  // INSTALL ACTIVITY is the one state the poll must still skip, and there are
  // exactly two install entry points to cover: `installing` (the manual
  // Restart & Update dispatch) and `quitHandled` (the deferred install on a
  // natural quit, which sets `installing` only at the last moment, once its
  // freshness gate has released the feed — so `quitHandled` is what covers the
  // whole of that window and this condition still needs both). In either the
  // gateway is being stopped on purpose and the process is about to hand off
  // to the platform installer -- a check there is useless at best, and at
  // worst its outcome (an error event, or a retraction clearing the stage
  // under a dispatch that already passed its guard) races the handoff.
  // Staged-but-idle and installing are different states; only the latter is
  // unsafe to probe.
  const pollTimer = setInterval(() => { if (!installing && !quitHandled) safeCheck(); }, checkIntervalMs);
  // Timers must never hold the process open (Electron quit, tests).
  if (typeof launchTimer.unref === "function") launchTimer.unref();
  if (typeof pollTimer.unref === "function") pollTimer.unref();

  // Renderer-callable triggers (wired to ipcMain in main.js). Background
  // timers only ever DISCOVER (safeCheck emits "found") — downloading
  // requires the explicit download() consent call.
  return {
    // A feed has nothing installed beside the app to read, so a check limited to
    // what is installed (the overnight update's later looks) does nothing.
    check: (options) => (options && options.installedOnly ? Promise.resolve() : safeCheck()),
    download: () => startDownload(),
    install: armInstallOnQuit,
    relaunch: (options) => relaunch(options),
    getInfo,
    isReady: () => updateReady,
    // The staged build the next quit installs, or null; while it is unpacked only for `unpacking`.
    pendingVersion: ({ unpacking = false } = {}) => (updateReady && (unpacking || stagePrepared !== null) && !installing && !quitHandled ? stagedVersion : null),
    // The version the last check found and offered, or null; the start-time
    // retry reads it before it downloads anything (install-retry.js).
    offeredVersion: () => foundVersion,
    // The lane's phase flags, read and never written: auto-update.lane-phases.test.js
    // pins each combination the lane reaches to the enum values that will hold it.
    flags: () => ({
      checking: gate.checking,
      checkInFlight: gate.checkInFlight !== null,
      abandonedCheck: gate.abandonedCheck,
      verifyQuiet: gate.verifyQuiet,
      preparingDownload: gate.preparingDownload,
      verifyingStage: gate.verifyingStage,
      downloading,
      quitHandled,
      quitPathVerifying,
      installing,
      deferredInstalling,
      stagingHold: stagingHold.holds(),
      stagingQuitHeld: stagingHold.quitHeld(),
      quitDeferredForInstall,
      stagedArmed,
      relaunchAfterInstall,
    }),
  };
}

module.exports = { createFeedLane };
