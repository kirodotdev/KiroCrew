"use strict";

// The desktop agent's shell side: a global shortcut that shows a small panel
// over whatever app is in front, the panel itself, its tray items, its IPC
// channels and the microphone hand-off. main.js composes it once, after the
// IPC registrar, and disposes it at quit.
//
// It is offered only on macOS and only while this app runs the gateway it
// spawned (the ownership test computer-use-grant.js uses): only then does the
// gateway act under this app's grants. Until the person turns it on in setup,
// nothing is registered.
//
// It is also a feature preview (Settings > Developer > Feature Previews), off
// by default, that the gateway answers for (run-stop.js `previewOn`): off or
// unread is not offered, whatever is stored, and the stored settings stay. A
// run that was live keeps its Stop, which asks only that this app still runs
// the gateway (`owned`). The dashboard has the shell read it again as the switch
// is saved; on its own the shell reads it every PREVIEW_READ_MS while a turned-on
// agent waits on the answer, and sooner after a read that failed, so a change
// nobody told it of (an edited or repaired config file, a slow gateway) is heard.
//
// Settings live in the app's electron-store: `desktopAgent.enabled` (only a
// stored true is on), `desktopAgent.hotkey` (an accelerator, "" for none) and
// `desktopAgent.iconSize` (how large the person made the panel's icon by its grip, in
// the page's pixels; anything but a size they can choose is the usual one).
//
// A run the panel reported live outlives the panel's document only under the
// shell's watch. The panel asks for a run only once the shell has answered its
// live report (ipc.js `desktop-agent:state`), so every run it starts is live
// here first, and stays live here when the panel goes away right after that
// answer. When that document goes away during a run (its renderer died, it
// closed, it navigated, or the app quits), the shell stops the run at the
// gateway itself (run-stop.js) and keeps Stop in the tray until the stop
// answered or a read of the state says the run is not going.
//
// Every stop that starts in the shell (the tray's Stop, the shortcut pressed
// during a run, a lost panel, quit) is sent by the shell, once, and only by
// the shell: a hung or reloading panel cannot swallow it. The panel hears it on
// `desktop-agent:shell-stop`, to end its own listening and sends, and sends no
// stop of its own, since a second one would find the first winding down and
// end the turn hard. The panel's own Stop button is the panel's one request.
//
// The panel never listens while its window is hidden. Whatever hid it (the
// agent turned off, the gateway no longer this app's, the panel's own hide,
// macOS), the window's `hide` tells the panel's document so
// (`desktop-agent:panel-hidden`), and the document ends its listening. A
// screen lock, which leaves the window on screen behind it, tells it the same.
// Either one drops a press still waiting for the document to load, and a press
// or the tray's Ask behind a locked screen starts nothing. A document that
// reports listening while the window is hidden or the screen is locked (a
// press it heard only after either) is told the same.
//
// The menu bar item shows the panel's state as a face (tray-face.js): the
// panel's document rules it and reports it with its state, and the owner
// keeps the last one and puts it on the item each time the tray rebuilds,
// so a tray made again gets it back. While the agent cannot show the panel
// and no run is live, and while a lost panel's run waits for the shell's
// stop, the face is `rest`.
//
// The Ask app (native/ask-app/) reaches the panel through one link the
// deep-link handler hands here: `kirocrew://ask` is `ask()`, which shows the
// panel as the tray's Ask does, but the panel hears `desktop-agent:summon`,
// never the shortcut: any program can open the link, so the field takes the
// keys and a click is never a listen, a send or a stop. It takes them only
// while the app in front when the link arrived is still in front
// (front-app.js), and only for the latest ask's panel, still shown and not
// listening. Settings opens the Ask app itself
// (`desktop-agent:open-ask-app`, ask-app.js). The Ask app's Quit opens
// `kirocrew://ask/quit`, which is `askAppQuit()`: the panel's document ends
// its listening as a hidden window tells it to, and nothing shows, hides or
// stops a run.

const { createDesktopAgentHotkey, SUGGESTED_HOTKEY } = require("./hotkey");
const { createPanelWindow } = require("./panel-window");
const { orbSize, PANEL_ORB_LEAST, PANEL_ORB_MOST, PANEL_ORB_SIZE } = require("./panel-placement");
const { desktopAgentTrayItems } = require("./tray-items");
const { registerDesktopAgentIpc } = require("./ipc");
const { createMicOwner } = require("./mic-owner");
const { createRunStopper } = require("./run-stop");
const { ownsSpawnedGateway } = require("../../computer-use-grant");
const { sameFrontApp } = require("./front-app");
const { createFrontReturn } = require("./front-return");
const { reportedTrayFace } = require("./tray-face");

const ENABLED_KEY = "desktopAgent.enabled";
const HOTKEY_KEY = "desktopAgent.hotkey";
const ICON_SIZE_KEY = "desktopAgent.iconSize";
/** How long after an answer the shell reads the preview again. */
const PREVIEW_READ_MS = 30_000;
/** How long after a read with no answer it tries again: doubled for each more in a
 *  row, up to PREVIEW_READ_MS. */
const PREVIEW_RETRY_MS = 2_000;
/** How long after the agent is first usable its panel's page is loaded: the app's own page starts first. */
const PANEL_LOAD_MS = 3_000;

/**
 * @param {object} deps
 * @param {object} deps.electron `app`, `ipcMain`, `globalShortcut`,
 *   `BaseWindow`, `BrowserWindow`, `screen`, `webContents` and `systemPreferences`
 * @param {{ get: Function, set: Function }} deps.store the app's electron-store
 * @param {string} deps.platform `process.platform`
 * @param {string} deps.backendUrl
 * @param {string} deps.preloadPath the dashboard preload
 * @param {(url: string) => Promise<string>} deps.mintLocalToken
 * @param {(event: object, channel: string) => Promise<void>} deps.assertLocalDashboard
 * @param {(webContents: object, win: object) => () => void} deps.admitLocalSurface
 * @param {(win: object) => boolean} deps.isLocalSurface
 * @param {() => string} deps.getGatewayOwnership
 * @param {() => Promise<boolean>} deps.ownsLocalListener
 * @param {{ arrival: Function }} deps.inputWatch computer-use-grant.js `watchRealInput`
 * @param {(value: unknown) => (string|null)} deps.parseRecordedHotkey
 * @param {{ reserve: Function, isReserved: Function }} deps.reservations
 * @param {() => void} deps.refreshTrayMenu
 * @param {{ apply: (face: string) => boolean }} [deps.trayFace] the menu bar
 *   item's face (tray-face.js `createTrayFace`)
 * @param {() => boolean} [deps.hasTray] whether the menu bar item is there now: the
 *   person can turn the icon off
 * @param {(request: unknown) => boolean} [deps.openInApp] bring the main window up
 *   on a session or a dashboard page (open-in-app.js `createOpenInApp`)
 * @param {(url: string) => void} [deps.openExternal]
 * @param {() => Promise<string|null>} [deps.frontApp] the app in front now
 *   (front-app.js `readFrontApp`)
 * @param {(target: string) => Promise<string>} [deps.openPath] Electron's
 *   `shell.openPath` (front-return.js)
 * @param {() => object|null} [deps.frontNow] the app in front, when it is another one;
 *   *readFront* the same without waiting, and *runs* whether it runs still: read from
 *   macOS unless given (front-return.js)
 * @param {() => Promise<boolean>} [deps.openAskApp] open the nested Ask app
 *   (ask-app.js `createAskAppOpener`); answers whether it was opened
 * @param {() => boolean} [deps.hasAskApp] whether this app's bundle holds one:
 *   a build may ship without it, and Settings then draws no Open button
 * @param {(url: string, init: object) => Promise<object>} [deps.fetchFn] the
 *   shell's own requests to the gateway (run-stop.js)
 * @param {(url: string) => boolean} [deps.holdsListener] whether the files this app's gateway
 *   wrote cover every listener the URL can reach (run-stop.js)
 * @param {() => Promise<boolean|null>} [deps.previewOn] whether the feature preview
 *   is on, null when unread; the gateway's own answer (run-stop.js) unless given
 * @param {(line: string) => void} [deps.log]
 * @returns {{ refresh: () => Promise<void>, trayItems: () => object[],
 *   isPanelContents: (webContents: object) => boolean, ask: (request?: object) => boolean,
 *   askAppQuit: () => void, previewOff: () => boolean, whenAskSettled: () => Promise<void>,
 *   whenStopSettled: () => Promise<void>, dispose: () => void }}
 */
function init({
  electron,
  store,
  platform,
  backendUrl,
  preloadPath,
  mintLocalToken,
  holdsListener,
  assertLocalDashboard,
  admitLocalSurface,
  isLocalSurface,
  getGatewayOwnership,
  ownsLocalListener,
  inputWatch,
  parseRecordedHotkey,
  reservations,
  refreshTrayMenu,
  trayFace = { apply: () => false },
  hasTray = () => false,
  openInApp = () => false,
  openExternal = () => {},
  frontApp = async () => null,
  openPath = async () => "",
  frontNow,
  readFront,
  runs,
  openAskApp = async () => false,
  hasAskApp = () => false,
  fetchFn,
  previewOn,
  log = () => {},
}) {
  const { app, ipcMain, globalShortcut, BaseWindow, BrowserWindow, screen, webContents, systemPreferences, powerMonitor } = electron;

  let offered = false;
  /** This app runs the gateway it spawned, whether or not the preview is on. */
  let owned = false;
  /** Reads of the preview in a row that gave no answer. */
  let missed = 0;
  let previewTimer = null;
  /** The wait before the panel's page is first loaded, and whether it is over. */
  let loadTimer = null;
  let loads = false;
  let live = false;
  let disposed = false;
  // The panel's document went away while it reported a run: until the stop
  // below answers, nothing else will say the run ended.
  let orphaned = false;
  // Bumped by every state the panel reports, so a stop that answers after a
  // newer document reported does not overwrite that report.
  let reports = 0;
  /** The shell's stop in flight, or null. */
  let settling = null;
  /** That stop is the shell's own, for a panel that is gone. */
  let settlingLost = false;
  /** When the person pressed a Stop the gateway has not answered yet, or null: a retry is theirs
   *  too, whatever became of the panel since, and it also ends what is drawn on the screen. */
  let pressedStop = null;
  /** When the panel of a live run went away. */
  let lostAt = 0;
  /** An ask's check of the front app in flight, or null. */
  let asking = null;
  /** Counts the asks, so only the latest one's check gives the panel the keys. */
  let asks = 0;
  /** The panel's document says that only sub-agents work and its field is not on
   *  screen: a press opens it, and the next one stops. */
  let askFirst = false;
  /** A press opened it since the document last said otherwise. */
  let askOpened = false;
  /** The panel's document last reported it is listening. */
  let listening = false;
  /** The screen is locked: from `lock-screen` until `unlock-screen`. */
  let locked = false;
  /** The panel's document that reported last (`panelDocument`). */
  let reported = null;
  /** The menu bar item's face the panel's document reported last (tray-face.js). */
  let face = "rest";
  /** The stored switch the tray and the panel were last matched to. */
  let enabledShown = false;
  /** The panel was on screen as the tray was last told (`noteOnScreen`). */
  let onScreen = false;

  /** The gateway is this app's own, runs, and is what listens now. */
  const runsOwnGateway = () => ownsSpawnedGateway(getGatewayOwnership, ownsLocalListener);
  const stopper = createRunStopper({
    backendUrl,
    mintLocalToken,
    // The files say which loopback families it holds and outlive a crash, so the live
    // listener is asked too, and last.
    holdsListener: async (url) => holdsListener?.(url) === true && (await runsOwnGateway()) === true,
    fetchFn,
    log,
  });
  const readPreview = previewOn || stopper.previewOn;

  /** The face the menu bar item shows: the panel's, except while the
   *  agent cannot show the panel and nothing is live. A lost panel's face is
   *  `rest` (`panelGone`). */
  function faceNow() {
    if (disposed) return "rest";
    if (!live && !usable()) return "rest";
    return face;
  }

  function showFace() {
    try {
      trayFace.apply(faceNow());
    } catch (err) {
      log(`desktop agent: tray face failed: ${err && err.message}`);
    }
  }

  const rebuildTray = () => {
    try {
      refreshTrayMenu();
    } catch (err) {
      log(`desktop agent: tray rebuild failed: ${err && err.message}`);
    }
    showFace();
  };

  /** The size the person chose for the panel's icon. */
  function iconSize() {
    try {
      return orbSize(store.get(ICON_SIZE_KEY));
    } catch (err) {
      log(`desktop agent: icon size read failed: ${err && err.message}`);
      return PANEL_ORB_SIZE;
    }
  }

  const front = createFrontReturn({ app, platform, openPath, BaseWindow, isPanel: (one) => panel.isPanelContents(one.webContents), frontNow, front: readFront, runs, log });
  const panel = createPanelWindow({
    BrowserWindow,
    screen,
    platform,
    backendUrl,
    preloadPath,
    mintLocalToken,
    isLocalSurface,
    admitLocalSurface,
    openExternal,
    front,
    orb: iconSize(),
    log,
    onGone: () => panelGone(),
    onHidden: () => {
      tellHidden();
      noteOnScreen();
    },
    // After what was sent as it was shown (a summon), so the page opens an
    // ending nobody saw before it counts what it shows as seen.
    onShown: () => {
      setImmediate(tellShown);
      noteOnScreen();
    },
  });
  /** The tray's item hides a panel on screen and asks with none there, so the
   *  menu is built again as that changes, and only then. */
  function noteOnScreen() {
    if (disposed || panel.isVisible() === onScreen) return;
    onScreen = !onScreen;
    rebuildTray();
  }
  const mic = createMicOwner({ webContents, systemPreferences, platform, backendUrl, log });
  const hotkey = createDesktopAgentHotkey({
    globalShortcut,
    reservations,
    parseRecordedHotkey,
    onPress: () => press(),
    log,
  });
  // A screen lock leaves the panel's window on screen behind the lock, so no
  // hide reaches its document, and nothing in reach ends its listening: the
  // document is told as a hide tells it, until the screen unlocks. Electron
  // emits `lock-screen` and `unlock-screen` on macOS and Windows only, as for
  // the dashboard's relay (session-lock.js).
  const onScreenLocked = () => {
    locked = true;
    tellHidden();
  };
  const onScreenUnlocked = () => {
    locked = false;
    tellShown();
    matchPanel();
  };
  let unwatchLock = () => {};
  try {
    powerMonitor.on("lock-screen", onScreenLocked);
    powerMonitor.on("unlock-screen", onScreenUnlocked);
    unwatchLock = () => {
      powerMonitor.removeListener("lock-screen", onScreenLocked);
      powerMonitor.removeListener("unlock-screen", onScreenUnlocked);
    };
  } catch (err) {
    log(`desktop agent: could not watch for screen lock: ${err && err.message}`);
  }

  function setLive(next) {
    if (live === next) return;
    live = next;
    rebuildTray();
    matchPanel();
  }

  // The panel's document is gone. During a run nothing on screen can stop it
  // now, so the shell stops it; Stop stays in the tray until that answers.
  // `live` holds every run that document started: it asked only after this
  // shell applied its live report. The run is lost before the face is shown,
  // so the tray goes from the document's face straight to rest.
  function panelGone() {
    listening = false;
    // The face was that document's to say, and so was what a press does first.
    face = "rest";
    askFirst = askOpened = false;
    const lost = !disposed && live;
    if (lost) {
      orphaned = true;
      lostAt = Date.now();
    }
    showFace();
    if (lost) {
      void settle({ lost: pressedStop === null, late: pressedStop !== null });
      watchPreview();
    }
    noteOnScreen();
  }

  /**
   * Stop the run at the gateway, one attempt at a time. A lost panel's run is
   * cleared from the tray only once the stop answered, or a read of the state
   * says nothing is going. An answer to a stop sent before a newer document
   * reported says nothing about that document's run, so when that one is lost
   * too the run is stopped once more. A person's press while the shell stops a lost
   * panel's run is sent after that one, as of its own moment (*late*): it also ends what is
   * drawn on the screen. Never rejects.
   */
  function settle({ again = false, lost = false, late = again } = {}) {
    if (settling && settlingLost && !lost) return settling.then(() => settle({ late: true }));
    if (!settling) {
      settlingLost = lost;
      settling = settleOnce(again, lost, late).finally(() => {
        settling = null;
      });
    }
    return settling;
  }

  async function settleOnce(again, lost, late) {
    // Goes round again only after a newer document reported and was lost in
    // turn, or once for the loss behind a press, so it cannot spin on its own.
    for (;;) {
      const seen = reports;
      const at = lost ? lostAt : pressedStop;
      let notGoing = false;
      try {
        notGoing = await stopper.stop({ mayHaveEnded: again, lost, at: lost && !late ? 0 : at, fresh: !lost && !late, onHeard: () => { if (!lost && pressedStop === at) pressedStop = null; } });
      } catch (err) {
        log(`desktop agent: stop failed: ${err && err.message}`);
      }
      if (disposed || !orphaned) return;
      // Nobody is left at what was asked for since the press either: the loss has a stop too.
      const since = !lost && !notGoing && pressedStop === null;
      if (seen !== reports || since) {
        settlingLost = lost = true;
        continue;
      }
      if (notGoing) {
        orphaned = false;
        setLive(false);
        // A press while a lost panel's stop is out is sent after it (`settle`).
        if (pressedStop !== null && !lost) void clearDrawn();
      } else {
        log("desktop agent: the run may still be going; Stop stays in the tray");
      }
      return;
    }
  }

  /** The drawing part alone of a Stop whose run ended by itself. Tried again at each read. */
  async function clearDrawn() {
    const pressed = pressedStop;
    if (await stopper.clearDrawn(pressed) && pressedStop === pressed) pressedStop = null;
  }

  /** The panel's document ends its listening: nothing on screen could end it.
   *  A press still waiting for a document that loads is dropped with it, so
   *  that document does not start listening there either. */
  function tellHidden() {
    panel.drop("desktop-agent:shortcut");
    panel.notify("desktop-agent:panel-hidden");
  }

  /** The panel is in the person's view: its window shows and no lock covers it. */
  const isPanelShown = () => !locked && panel.isVisible();
  /** The panel's document is in the person's view again. */
  function tellShown() {
    if (isPanelShown()) panel.notify("desktop-agent:panel-shown");
  }

  /** A routine is about to start, with nobody at the panel: put it on the screen, where its
   *  Stop and its cards are, and leave the keys in the app in front. True once it is there. */
  function broughtUp() {
    if (!usable() || locked) return false;
    if (!panel.isVisible()) panel.show({ focus: false });
    return panel.isVisible();
  }

  // The agent turned off, or this app no longer runs its gateway: the panel
  // goes away, except during a run, whose Stop stays in reach until it ends: a panel hidden
  // during one comes back, without the keys, once nothing else could stop it.
  function matchPanel() {
    if (!live && !usable()) panel.hide();
    else if (live && !orphaned && !locked && !panel.isVisible() && !stopsOutside()) panel.show({ focus: false });
  }

  /** The shortcut can stop a run now with the panel hidden, or the menu bar can, whose menu has
   *  Stop while this app runs the gateway. */
  const stopsOutside = () => Boolean(hotkey.live()) || (hasTray() && owned);

  /** The stored settings, read fail-closed: a bad chord reads as none. */
  function stored() {
    let enabled = false;
    let chord = "";
    try {
      enabled = store.get(ENABLED_KEY) === true;
      chord = hotkey.parse(store.get(HOTKEY_KEY)) || "";
    } catch (err) {
      log(`desktop agent: settings read failed: ${err && err.message}`);
    }
    return { enabled, hotkey: chord };
  }

  const configured = (settings) => (settings.enabled && settings.hotkey ? settings.hotkey : "");

  async function readOffered() {
    const runsGateway = !disposed && platform === "darwin"
      && (await runsOwnGateway()) === true;
    if (!runsGateway) stopper.signOut();
    const answer = runsGateway ? await readPreview() : false;
    missed = !runsGateway || answer === null ? missed + 1 : 0;
    const next = answer === true;
    if (next !== offered || runsGateway !== owned) {
      // A panel already hidden hears of no hide, and may still be reading a reply out.
      if (offered && !next && !live && !panel.isVisible()) tellHidden();
      owned = runsGateway;
      offered = next;
      rebuildTray();
    }
    return offered;
  }

  /** This app runs the gateway, and the feature preview is off or unread. */
  const previewOff = () => owned && !offered;

  // Settings changes and re-checks run one at a time, so two overlapping
  // calls never interleave a release and a register.
  let queue = Promise.resolve();
  function serial(fn) {
    const run = queue.then(fn);
    queue = run.catch(() => {});
    return run;
  }

  /** This app started the gateway, whether or not the listener could be read just now. */
  function spawnedGateway() {
    try {
      return platform === "darwin" && getGatewayOwnership() === "spawned";
    } catch {
      return false;
    }
  }

  /** The next read of the preview by the shell itself, the one timer: only while
   *  the gateway is one this app started and the agent is turned on, or a run is live,
   *  whose lost panel's stop is tried again then. */
  function watchPreview() {
    clearTimeout(previewTimer);
    previewTimer = null;
    if (disposed || !spawnedGateway() || !(stored().enabled || live || pressedStop !== null)) return;
    const delay = missed === 0 ? PREVIEW_READ_MS : Math.min(PREVIEW_READ_MS, PREVIEW_RETRY_MS * 2 ** (missed - 1));
    previewTimer = setTimeout(() => { void refresh({ quiet: true }); }, delay);
    previewTimer.unref?.();
  }

  /** Have the panel's page there, hidden, before the person opens the panel: until it has loaded
   *  no field takes what they type. During a run it is there, or it was lost and its run is being
   *  stopped, which a new page's report would end. */
  function loadPanel() {
    if (live || !usable()) return;
    if (loads) {
      panel.load();
      return;
    }
    loadTimer ??= setTimeout(() => {
      loads = true;
      loadPanel();
    }, PANEL_LOAD_MS);
    loadTimer.unref?.();
  }

  /** Match what is registered to the stored settings and the gateway's owner. Never
   *  rejects. *quiet*: a read, which touches nothing while the answer, the held
   *  chord and the turned-on switch stay, so an open tray menu is not rebuilt under
   *  the person. */
  function refresh({ quiet = false } = {}) {
    return serial(async () => {
      if (disposed) return;
      const was = offered;
      const ownedWas = owned;
      const active = await readOffered();
      if (stopper.routineDue()) loads = true; // a routine asks the panel's page before it starts
      loadPanel();
      // A lost panel's stop that could not reach the gateway tries again once
      // this app runs it. Not awaited: a slow gateway must not hold settings.
      if (owned && orphaned) void settle({ again: true, lost: pressedStop === null });
      // The person's Stop did not get there: it goes out again, or once the run is over the part
      // for what is drawn.
      else if (owned && pressedStop !== null && !settling) void (live ? settle({ again: true }) : clearDrawn());
      const settings = stored();
      const chord = configured(settings);
      const held = hotkey.live();
      // A stored chord another program holds stays reserved for the person, and is
      // asked for again at each read, since nobody says when it is free.
      hotkey.apply({ configured: chord, active, previous: chord });
      // The config file can be edited by hand.
      const same = settings.enabled === enabledShown;
      enabledShown = settings.enabled;
      if (!(quiet && active === was && owned === ownedWas && hotkey.live() === held && same)) rebuildTray();
      matchPanel();
    }).catch((err) => log(`desktop agent: refresh failed: ${err && err.message}`)).finally(watchPreview);
  }

  /** The request `setConfig` may apply, or null when it is malformed. */
  function parseRequest(cfg) {
    if (!cfg || typeof cfg !== "object" || Array.isArray(cfg)) return null;
    const own = (key) => Object.prototype.hasOwnProperty.call(cfg, key);
    if (Object.keys(cfg).some((key) => key !== "enabled" && key !== "hotkey")) return null;
    const request = {};
    if (own("enabled")) {
      if (typeof cfg.enabled !== "boolean") return null;
      request.enabled = cfg.enabled;
    }
    if (own("hotkey")) {
      const chord = hotkey.parse(cfg.hotkey);
      if (chord === null) return null;
      request.hotkey = chord;
    }
    return request;
  }

  // A read, so quiet: with nothing changed the tray's menu stays as it is, open
  // under the person or not.
  async function getConfig() {
    await refresh({ quiet: true });
    const settings = stored();
    return { enabled: settings.enabled, hotkey: settings.hotkey, suggested: SUGGESTED_HOTKEY, offered, owned, askApp: hasAskApp(), registered: hotkey.live(), menuBarIcon: hasTray(), stopsOutside: stopsOutside() };
  }

  function setConfig(cfg) {
    return serial(async () => {
      const request = parseRequest(cfg);
      if (!request) return { ok: false, error: "invalid" };
      if (disposed) return { ok: false, error: "unavailable" };
      const before = stored();
      const next = { ...before, ...request };
      // A change that leaves no chord to hold (turning the agent off, clearing
      // its chord) registers nothing, so it applies whoever runs the gateway:
      // the person can always give a reserved chord back.
      const holds = configured(next) !== "";
      try {
        if (holds && !(await readOffered())) {
          hotkey.apply({ configured: configured(before), active: false });
          return { ok: false, error: "unavailable" };
        }
        const error = hotkey.apply({ configured: configured(next), active: holds, previous: configured(before) });
        if (error) return { ok: false, error };
        store.set(ENABLED_KEY, next.enabled);
        enabledShown = next.enabled;
        store.set(HOTKEY_KEY, next.hotkey);
        return { ok: true, error: "" };
      } finally {
        // A refused change can let the shortcut go too.
        rebuildTray();
        matchPanel();
      }
    }).finally(watchPreview);
  }

  /** May the panel be shown now: the agent is on and offered. */
  const usable = () => !disposed && offered && stored().enabled;

  // Shows the panel when it is hidden. With nothing live it also takes key, so
  // the field, Enter, Escape and Command+D hear the person's keys instead of
  // the app in front. During a run a press means stop, and the keys stay where
  // they are.
  function present() {
    panel.show({ focus: !live });
  }

  // During a run a press is the shell's stop, but while only sub-agents work the
  // first one opens the panel with its field, and the next one stops, whatever
  // became of the first. Otherwise what it means (listen, send) is the panel
  // document's to decide.
  function press() {
    // Behind a locked screen a press never listens; during a run it still stops.
    if (!usable() || (locked && !live)) return;
    if (live && askFirst && !askOpened && !locked && !settling) {
      askOpened = true;
      panel.show({ focus: true });
      panel.send("desktop-agent:open-field");
      return;
    }
    present();
    if (live) {
      void shellStop();
      return;
    }
    panel.send("desktop-agent:shortcut");
  }

  // A stop that starts in the shell: the panel hears it, to end its own
  // listening and sends, and the shell sends the one stop request. A press
  // while that one is out joins it.
  function shellStop() {
    if (!live) return Promise.resolve();
    panel.send("desktop-agent:shell-stop");
    // Each press is of its own moment: one that failed before was for the run it was pressed in.
    pressedStop = Date.now();
    return settle();
  }

  function trayItems() {
    // The tray rebuilds its menu from these items, a tray made again included
    // (the person turned the icon off and on), so its face goes on it here.
    showFace();
    return desktopAgentTrayItems({
      shown: usable(),
      accelerator: hotkey.live(),
      // Stop stays while a run is live and this app runs the gateway that can
      // stop it, even with the agent or its preview turned off or its panel gone.
      live: live && owned && !disposed,
      onScreen: panel.isVisible() && !live,
      // The window's hide ends the panel's listening (`tellHidden`). It takes
      // its turn behind the reports that already arrived, a live one still at
      // the gate included, and reads `live` then: a run that is starting, or
      // that started under an open menu, keeps its panel and its Stop.
      onHide: () => panelCalls.inTurn(() => {
        if (!live) panel.hide();
      }),
      onAsk: () => {
        if (!usable() || locked) return;
        present();
        // During a run the tray's own Stop is the stop; Ask only shows the panel.
        if (!live) panel.send("desktop-agent:shortcut");
      },
      onStop: () => shellStop(),
    });
  }

  const panelCalls = registerDesktopAgentIpc({
    ipcMain,
    assertLocalDashboard,
    inputWatch,
    log,
    agent: {
      getConfig,
      setConfig,
      micStatus: () => mic.status(),
      askMic: async (arrival) => {
        await refresh();
        if (!offered) return { granted: false, error: "unavailable" };
        return mic.ask(arrival);
      },
      reportState: ({ live: running, listening: hearing, tray, askFirst: opensFirst, show }) => {
        panel.heard();
        if (show === true && !broughtUp()) return false;
        // A panel document that reports owns the run's state again. Applied
        // before the report is answered, so a live report the panel was told
        // the shell took is live here whatever happens to the panel next.
        reports += 1;
        orphaned = false;
        listening = hearing === true;
        face = reportedTrayFace(tray);
        askFirst = running === true && opensFirst === true;
        if (!askFirst) askOpened = false;
        const hidden = !panel.isVisible();
        setLive(running === true);
        showFace();
        // A window hidden, or a screen locked, before this report did so while
        // its document was not listening yet, so the one listening now is told
        // here. A hide setLive makes tells the document itself. So is a document
        // that reports for the first time: what was said before it heard is lost.
        const reporting = panel.panelDocument(panel.webContents());
        const first = reporting !== reported;
        reported = reporting;
        if ((listening || first) && (hidden || locked)) tellHidden();
        return true;
      },
      // A live run keeps its panel while neither the shortcut nor the menu bar could stop it:
      // the panel's own Stop is the only one then.
      hidePanel: () => {
        if (!live || stopsOutside()) panel.hide();
      },
      giveKeys: () => panel.giveKeys(),
      pressAgain: () => panel.pressAgain(),
      pointerAt: () => panel.pointerAt(),
      passClicks: (on) => panel.passClicks(on),
      // Settings' Open: only while the panel could show, as the button reads it.
      openAskApp: async () => {
        await refresh();
        if (!usable()) return false;
        return openAskApp();
      },
      claimMic: (sender) => mic.claim(sender),
      iconSize: () => ({ size: iconSize(), least: PANEL_ORB_LEAST, most: PANEL_ORB_MOST, usual: PANEL_ORB_SIZE }),
      keepIconSize: (size) => {
        if (orbSize(size) === size) store.set(ICON_SIZE_KEY, size);
      },
      fitPanel: (size) => {
        panel.fitSize(size);
        return panel.room();
      },
      isPanelContents: (wc) => panel.isPanelContents(wc),
      isPanelShown,
      // The person goes on in the main window: it takes the keys, and no other app comes forward.
      staysInApp: () => front.keysLeft(),
      panelDocument: (wc) => panel.panelDocument(wc),
      // Asked of the gateway when the open's turn comes: while it waited the person may have
      // paused, stopped or replaced the run, or closed the session.
      openInApp: async (request) => (await stopper.mayOpen(request && request.id)) && openInApp(request),
    },
  });

  return {
    refresh,
    trayItems,
    previewOff,
    isPanelContents: (wc) => panel.isPanelContents(wc),
    /**
     * `kirocrew://ask`: show the panel as the tray's Ask does. Outside a run
     * the panel hears a summon, which records it and focuses the field but
     * never listens or sends; during one it only shows. False when the panel
     * may not show now, and the link opens the agent's setup page instead, or
     * the feature preview's switch while `previewOff()`.
     * *request.front* is the app in front when the link arrived: the panel
     * takes the keys only while that app is still in front, since a cold
     * launch can show it long after the click. They go only to the panel the
     * latest ask showed, still on screen and not listening: a check that
     * answers after Escape, a newer ask or the start of dictation gives none.
     */
    ask(request = {}) {
      if (!usable()) return false;
      const turn = ++asks;
      panel.show({ focus: false });
      if (live) return true;
      panel.send("desktop-agent:summon");
      asking = sameFrontApp(request && request.front, frontApp()).then((kept) => {
        if (!kept || turn !== asks || !panel.isVisible() || listening || live || !usable()) return;
        panel.show({ focus: true });
      });
      return true;
    },
    /**
     * `kirocrew://ask/quit`, the Ask app's Quit: the panel's document ends its
     * listening as a hidden window or a locked screen tells it to, so a
     * hands-free session closes, its reply stops and the microphone and the
     * gateway's stream close with it; a press still waiting for the document
     * is dropped. Any program can open the link, so it does nothing else, as
     * the screen lock any program can start does nothing else: the panel stays
     * as it is, and a run goes on with its Stop. Every time, whether the agent
     * is usable or not.
     */
    askAppQuit() {
      if (disposed) return;
      tellHidden();
      // The panel stays in view.
      tellShown();
    },
    /** Resolves once the last ask's front check has acted (tests await it). */
    whenAskSettled: () => asking || Promise.resolve(),
    /** Resolves once the stop in flight has answered, at once when none is (tests await it). */
    whenStopSettled: () => settling || Promise.resolve(),
    /**
     * Release the chord and close the panel; for the app's quit. A run still
     * live is stopped at the gateway, best effort: quit never waits for it. A
     * stop already out is that stop, so quit sends no second one.
     */
    dispose() {
      if (!disposed && live && !settling) {
        void stopper.stop({ lost: true });
      }
      disposed = true;
      offered = false;
      owned = false;
      clearTimeout(loadTimer);
      watchPreview();
      unwatchLock();
      front.dispose();
      try {
        hotkey.dispose();
      } catch (err) {
        log(`desktop agent: hotkey release failed: ${err && err.message}`);
      }
      try {
        panel.dispose();
      } catch (err) {
        log(`desktop agent: panel close failed: ${err && err.message}`);
      }
    },
  };
}

module.exports = { init, ENABLED_KEY, HOTKEY_KEY, ICON_SIZE_KEY, PREVIEW_READ_MS, PREVIEW_RETRY_MS, PANEL_LOAD_MS };
