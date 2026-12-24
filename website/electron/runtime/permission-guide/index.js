"use strict";

// The permission guide: after an Allow asked macOS for a Computer Use grant
// (computer-use-grant.js), a small window under System Settings' window holds
// this app's tile for the person to drag into the grant's list. main.js
// composes it once, macOS only, and disposes it at quit.
//
// - `show(grant, asker)` opens the guide for `accessibility` or
//   `screen_recording`. One guide shows at a time: a second Allow replaces it.
//   It runs one session (session.js): it sits under System Settings' window
//   while the gateway reads one (`GET
//   /api/computer-use/desktop-agent/settings-window`), at the bottom center of
//   the display under the pointer while it reads none, and it closes once this
//   app's own reading of the grant turns granted, once the gateway has answered
//   no window for a second, on its close button, or after ten minutes. It never
//   reopens by itself.
// - While it runs, each change in this app's readings of the two grants goes
//   to `asker`, the dashboard document whose Allow showed it, as
//   `computer-use:grant-changed` with the readings `computer-use:grant-state`
//   answers, so its Permissions card reads them again.
// - The tile is this app's bundle, the `.app` that holds `app.getPath("exe")`,
//   with its Finder icon and its name. The icon is a Quick Look thumbnail at the
//   tile's size (`nativeImage.createThumbnailFromPath`), else the `normal` file
//   icon (`app.getFileIcon`; `large` is no macOS size and aborts the process
//   there), else the icon this app ships. The drag is that bundle, started by
//   main (`webContents.startDrag`) with that icon, or with the shipped one
//   before the tile was read; the page names no file.
// - The guide's "Ask the agent" (a failed tile read, or its page's crash) never
//   loads the chat in this small window. Its page hands the prompts it staged
//   to main (`permission-guide:handoff`), and main sends them with a request id
//   to the main window, while that window shows the dashboard's origin, as
//   `permission-guide:stage-handoff`, then shows and focuses that window. That
//   window takes the request up first (`permission-guide:handoff-take`): main
//   grants it once, and only while it is the request main waits on within
//   HANDOFF_TAKE_UP_MS. From then on the hand-off is that window's: main sets no
//   deadline on it, since the page there may be asking the person whether to
//   discard their work, and answers any newer hand-off no until it ends. Its
//   dashboard asks the page on screen to be left, with the staging as that
//   page's continuation, which never refuses: a page that discards its work for
//   it always gets a fresh chat with the prompts, never sent. That window
//   answers on `permission-guide:handoff-answer` whether it staged them, and
//   main closes the guide only on its yes for that id. A no, no take-up in time,
//   a main window that leaves the page that took it up, or no main window on
//   the dashboard leaves the guide on screen with its notice. A newer hand-off
//   replaces one not yet taken up: main answers the older one no.
// - The person does the drag and the switch. Nothing here sends anything to
//   System Settings.

const path = require("node:path");

const { createGuideWindow, originOf } = require("./guide-window");
const { fallbackBounds, guideBounds } = require("./placement");
const { startGuideSession } = require("./session");
const { registerPermissionGuideIpc } = require("./ipc");

const GRANTS = Object.freeze(["accessibility", "screen_recording"]);

/** The main-to-page event that carries this app's new grant readings. */
const GRANT_CHANGED_CHANNEL = "computer-use:grant-changed";
/** The main-to-page event that carries the guide's hand-off prompts to the main window. */
const HANDOFF_STAGE_CHANNEL = "permission-guide:stage-handoff";
/**
 * How long main waits for the main window to take a hand-off up, or to answer
 * it before taking it up: that window does so as the request arrives, so this
 * is only for a window that does not hear it. Once taken up, a hand-off has no
 * deadline.
 */
const HANDOFF_TAKE_UP_MS = 10 * 1000;
/** The main window's events that end the page which took a hand-off up. */
const MAIN_PAGE_GONE_EVENTS = Object.freeze(["did-navigate", "render-process-gone", "destroyed"]);

/** The tile's icon in pixels: the page draws it at 36 CSS px, so 72 is sharp at 2x. */
const TILE_ICON_PX = 72;
/** The drag image's size when it is the shipped icon, which is 1024 px. */
const SHIPPED_ICON_PX = 64;
/** The icon this app ships (package.json `build.files`). */
const SHIPPED_ICON_PATH = path.join(__dirname, "..", "..", "icon.png");

/**
 * The `.app` folder that holds `exePath`, the nearest one, or "" when there is
 * none. macOS paths only. Pure.
 *
 * @param {unknown} exePath
 * @returns {string}
 */
function bundlePathOf(exePath) {
  if (typeof exePath !== "string" || !exePath.startsWith("/")) return "";
  const parts = exePath.split("/");
  for (let i = parts.length - 2; i > 0; i -= 1) {
    if (parts[i].endsWith(".app") && parts[i].length > ".app".length) return parts.slice(0, i + 1).join("/");
  }
  return "";
}

/** The name a `.app` path shows in Finder and in a Privacy list: its folder name without `.app`. */
function bundleNameOf(bundlePath) {
  const folder = bundlePath.slice(bundlePath.lastIndexOf("/") + 1);
  return folder.slice(0, folder.length - ".app".length);
}

/**
 * @param {object} deps
 * @param {object} deps.electron `ipcMain`, `BrowserWindow`, `screen` and `nativeImage`
 * @param {{ getPath: Function, getFileIcon: Function }} deps.app
 * @param {string} deps.platform `process.platform`
 * @param {string} deps.backendUrl
 * @param {string} deps.preloadPath the dashboard preload
 * @param {(url: string) => Promise<string>} deps.mintLocalToken
 * @param {(webContents: object, win: object) => () => void} deps.admitLocalSurface
 * @param {(win: object) => boolean} deps.isLocalSurface
 * @param {() => { accessibility: string, screen_recording: string }} deps.readState
 *   this app's own readings (computer-use-grant.js `createGrantReadings`)
 * @param {() => object|null} deps.mainContents the main window's dashboard
 *   WebContents, or null while there is none
 * @param {() => void} deps.showMainWindow shows and focuses the main window
 * @param {(line: string) => void} [deps.log]
 * @param {object} [deps.timers] `setInterval`, `clearInterval`, `setTimeout`, `clearTimeout`
 * @param {() => number} [deps.now] the monotonic clock in milliseconds
 * @param {string} [deps.shippedIconPath] the drag image when no Finder icon was read
 * @returns {{ show: (grant: string, asker?: object) => boolean, close: () => void,
 *   isGuideContents: (webContents: object) => boolean, dispose: () => void }}
 */
function init({
  electron,
  app,
  platform,
  backendUrl,
  preloadPath,
  mintLocalToken,
  admitLocalSurface,
  isLocalSurface,
  readState,
  mainContents,
  showMainWindow,
  log = () => {},
  timers = { setInterval, clearInterval, setTimeout, clearTimeout },
  now = () => performance.now(),
  shippedIconPath = SHIPPED_ICON_PATH,
}) {
  const { ipcMain, BrowserWindow, screen, nativeImage } = electron;
  const dashboardOrigin = originOf(backendUrl);
  let session = null;
  let disposed = false;
  /** The hand-off waiting for the main window's answer, `{ id, settle, timer, taken }`, or null. */
  let waiting = null;
  let handoffs = 0;
  /** The drag image and the tile's data URL, read once, on the first tile read. */
  let icons = null;

  const bundlePath = () => {
    try {
      return bundlePathOf(app.getPath("exe"));
    } catch {
      return "";
    }
  };

  const guideWindow = createGuideWindow({
    BrowserWindow,
    platform,
    backendUrl,
    preloadPath,
    mintLocalToken,
    isLocalSurface,
    admitLocalSurface,
    onGone: () => session?.end("closed"),
    log,
  });

  const workAreaUnderPointer = () => screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).workArea;
  const workAreaOf = (frame) => screen.getDisplayMatching(frame).workArea;

  const usable = (image) => (image && typeof image.isEmpty === "function" && !image.isEmpty() ? image : null);

  async function readThumbnail(file) {
    try {
      return usable(await nativeImage.createThumbnailFromPath(file, { width: TILE_ICON_PX, height: TILE_ICON_PX }));
    } catch (err) {
      log(`permission guide: thumbnail failed: ${err && err.message}`);
      return null;
    }
  }

  async function readFileIcon(file) {
    try {
      return usable(await app.getFileIcon(file, { size: "normal" }));
    } catch (err) {
      log(`permission guide: file icon failed: ${err && err.message}`);
      return null;
    }
  }

  /** The icon this app ships, at drag size, or null. Synchronous, for a drag that cannot wait. */
  function shippedIcon() {
    try {
      const image = usable(nativeImage.createFromPath(shippedIconPath));
      return image && usable(image.resize({ width: SHIPPED_ICON_PX, height: SHIPPED_ICON_PX }));
    } catch (err) {
      log(`permission guide: shipped icon failed: ${err && err.message}`);
      return null;
    }
  }

  async function readIcons() {
    if (icons) return icons;
    const file = bundlePath();
    if (!file) return null;
    const image = (await readThumbnail(file)) || (await readFileIcon(file)) || shippedIcon();
    if (!image) return null;
    icons = { image, dataUrl: image.toDataURL() };
    return icons;
  }

  /** `state` to the document whose Allow showed the guide, while it still shows the dashboard. */
  function tell(asker, state) {
    try {
      if (!asker || asker.isDestroyed() || originOf(asker.getURL()) !== dashboardOrigin) return;
      asker.send(GRANT_CHANGED_CHANNEL, state);
    } catch (err) {
      log(`permission guide: grant change not sent: ${err && err.message}`);
    }
  }

  function close() {
    session?.end("closed");
  }

  /** `contents` shows the dashboard's origin. */
  function onDashboard(contents) {
    try {
      return Boolean(contents) && !contents.isDestroyed() && originOf(contents.getURL()) === dashboardOrigin;
    } catch {
      return false; /* torn down between the reads */
    }
  }

  /**
   * Send the guide's hand-off `prompts` to the main window's chat and raise
   * that window. Resolves true once that window answers that it staged them,
   * and closes the guide then; false, with the guide left as it is, when there
   * is no main window on the dashboard, when that window answers no, when it
   * neither takes it up nor answers in HANDOFF_TAKE_UP_MS, when it leaves the
   * page that took it up, or when a newer hand-off replaces this one before it
   * is taken up. While that window holds a hand-off it took up, a newer one
   * answers false at once and sends nothing: the guide stays, and the person
   * can click again once they answered the page there.
   */
  function handOff(prompts) {
    if (waiting?.taken) {
      log("permission guide: hand-off not delivered: the main window still holds an earlier one");
      return Promise.resolve(false);
    }
    waiting?.settle(false, "a newer hand-off replaced it");
    const main = mainContents();
    if (!onDashboard(main)) {
      log("permission guide: hand-off not delivered: no main window on the dashboard");
      return Promise.resolve(false);
    }
    const asked = session;
    handoffs += 1;
    const id = `handoff-${handoffs}`;
    return new Promise((resolve) => {
      const settle = (staged, why) => {
        if (!waiting || waiting.id !== id) return;
        timers.clearTimeout(waiting.timer);
        waiting.unwatch?.();
        waiting = null;
        if (staged) asked?.end("handed_off");
        else log(`permission guide: hand-off not staged: ${why}`);
        resolve(staged);
      };
      const timer = timers.setTimeout(() => settle(false, "the main window did not take it up"), HANDOFF_TAKE_UP_MS);
      waiting = { id, settle, timer, taken: false, unwatch: null };
      try {
        main.send(HANDOFF_STAGE_CHANNEL, { id, prompts });
      } catch (err) {
        settle(false, `not sent: ${err && err.message}`);
        return;
      }
      showMainWindow();
    });
  }

  /** The main window's top document on the dashboard sent `event`. */
  function fromMainWindow(event) {
    const sender = event && event.sender;
    if (!sender || sender !== mainContents() || !onDashboard(sender)) return false;
    return Boolean(event.senderFrame) && event.senderFrame === sender.mainFrame;
  }

  /**
   * The main window takes hand-off `id` up, before it asks its page to be left.
   * True once, while `id` is the hand-off main waits on and not yet taken up,
   * which is the one check of its time and of a newer hand-off: from then on it
   * has no deadline, and ends only on that window's answer, on that window
   * leaving the page that took it, or at quit.
   */
  function handoffTaken(id) {
    if (!waiting || waiting.id !== id || waiting.taken) {
      log("permission guide: hand-off take-up for no hand-off waiting for one");
      return false;
    }
    timers.clearTimeout(waiting.timer);
    waiting.taken = true;
    const main = mainContents();
    const gone = () => waiting?.id === id && waiting.settle(false, "the main window left the page that took it up");
    try {
      for (const name of MAIN_PAGE_GONE_EVENTS) main.on(name, gone);
      waiting.unwatch = () => {
        for (const name of MAIN_PAGE_GONE_EVENTS) main.off(name, gone);
      };
    } catch (err) {
      log(`permission guide: main window not watched: ${err && err.message}`);
    }
    return true;
  }

  /** The main window's answer for hand-off `id`: `staged` it, or not. */
  function handoffAnswered(id, staged) {
    if (!waiting || waiting.id !== id) {
      log("permission guide: hand-off answer for no waiting hand-off");
      return;
    }
    waiting.settle(staged, "the main window did not stage it");
  }

  /**
   * Show the guide for `grant`, replacing one that shows. `asker` is the
   * WebContents whose Allow asked; it hears each change in the readings while
   * the guide shows. False where there is nothing to drag (no `.app` holds this
   * process) or after dispose.
   */
  function show(grant, asker = null) {
    if (disposed || platform !== "darwin" || !GRANTS.includes(grant)) return false;
    if (!bundlePath()) return false;
    session?.end("replaced");
    guideWindow.open(grant);
    /** The guide's size at its fallback place while it is there. */
    let fallback = null;
    const fallBack = (area) => {
      fallback = guideWindow.size();
      guideWindow.place(fallbackBounds(area, fallback));
    };
    const current = startGuideSession({
      grant,
      readFrame: () => {
        // Each look for a frame also follows the page's zoom, on the display the guide is on.
        const at = fallback && guideWindow.bounds();
        if (at && guideWindow.size().width !== fallback.width) fallBack(workAreaOf(at));
        return guideWindow.readFrame();
      },
      readState,
      onState: (state) => tell(asker, state),
      onFrame: (frame) => {
        fallback = null;
        guideWindow.place(guideBounds(frame, workAreaOf(frame), guideWindow.size()));
      },
      onFallback: () => fallBack(workAreaUnderPointer()),
      onEnd: (reason) => {
        if (session === current) {
          session = null;
          guideWindow.close();
        }
        log(`permission guide: closed (${reason})`);
      },
      timers,
      now,
      log,
    });
    session = current.ended() ? null : current;
    return true;
  }

  const unregister = registerPermissionGuideIpc({
    ipcMain,
    isGuideContents: (webContents) => guideWindow.isGuideContents(webContents),
    drag: (webContents) => {
      const file = bundlePath();
      if (!file) return;
      // macOS starts no drag without an image: before the tile's read, the shipped icon.
      const icon = (icons && icons.image) || shippedIcon();
      if (!icon) {
        log("permission guide: drag has no icon");
        return;
      }
      webContents.startDrag({ file, icon });
    },
    tile: async () => {
      const file = bundlePath();
      if (!file) return null;
      const read = await readIcons();
      return { name: bundleNameOf(file), icon: read ? read.dataUrl : "" };
    },
    close,
    handoff: handOff,
    fromMainWindow,
    handoffTaken,
    handoffAnswered,
    log,
  });

  return {
    show,
    close,
    isGuideContents: (webContents) => guideWindow.isGuideContents(webContents),
    dispose() {
      disposed = true;
      waiting?.settle(false, "the app is quitting");
      close();
      guideWindow.close();
      unregister();
    },
  };
}

module.exports = {
  init,
  bundlePathOf,
  bundleNameOf,
  GRANTS,
  GRANT_CHANGED_CHANNEL,
  HANDOFF_STAGE_CHANNEL,
  HANDOFF_TAKE_UP_MS,
  TILE_ICON_PX,
};
