/**
 * petOverlays.js — Mochi's pet overlay windows (multi-display model).
 *
 * PORTED from the original `src/main/petWindowManager.ts` (744 lines) plus the
 * overlay half of `broadcastService.ts`. The port is deliberately LINE-FOR-LINE
 * where it can be; see MOCHI_MIGRATION.md "petWindowManager.ts port inventory"
 * for the item-by-item PORT / DROP / FOLLOW-UP table.
 *
 * Only four MECHANICAL transforms were applied, so re-syncing with upstream is
 * re-running the same pass and diffing:
 *
 *   1. TypeScript annotations removed (this directory has no build step —
 *      package.json `main` is main.js and Electron loads CJS directly).
 *   2. `import` -> `require`.
 *   3. Channel prefix `pet:*` / `displays:*` -> `mochi-pet:*`. The builtin shares
 *      ONE ipcMain with the host, so the namespace is deliberate.
 *   4. Renderer/preload paths -> the gateway origin + this directory's preload.
 *
 * NOT ported, because the host already owns them: `createTray` /
 * `rebuildTrayMenu` (a second tray icon would appear beside KiroCrew's) and
 * `toggleHideAll`'s `app.hide()` (it would hide the dashboard too — main.js
 * hides Mochi's windows individually instead).
 *
 * THE ARCHITECTURE, in one sent: each display gets its own full-screen
 * transparent overlay, the pet lives in exactly one of them at a time, and the
 * MAIN process — not the renderer — owns the handoff, because mousemove events
 * stop at the window edge and only `screen.getCursorScreenPoint()` can follow a
 * drag across displays.
 */

const { app, BrowserWindow, ipcMain, screen } = require("electron");
const fs = require("fs");
const path = require("path");
const {
  createAppWindowErrorLatch,
  isAppWindowErrorResponse,
} = require("../app-window-error-latch");
const { mochiPageUrl } = require("./pageUrl");
const { registerTunnelDocument } = require("../permission-handler");

/** ~60fps. Same value for the hitbox poll and the drag poll, as upstream. */
const POLL_MS = 16;

/**
 * Pet box, mirroring `src/shared/constants.ts` (PET_W/PET_H = 128).
 *
 * The hand-written predecessor used 120 here while the renderer used 128, so
 * every clamp in the drag path was 8px off. Keep these in sync with the shared
 * constants module the renderer imports.
 */
const PET_W = 128;
const PET_H = 128;

/** Force-stop a drag that never saw a mouseup (upstream value). */
const DRAG_SAFETY_MS = 10_000;

// ── Overlay error-page recovery ────────────────────────────────────────────
//
// A pet overlay covers a WHOLE display and is frameless, click-through and
// always-on-top. If its `pet.html` load is answered with a gateway error page
// (a token-required 401/403 — e.g. the session cookie expired while the machine
// slept and a reconnected display builds a fresh overlay — or any other
// 4xx/5xx), that opaque page blankets the entire display with no title bar to
// close and no click target: the only escape is force-quitting the whole app.
//
// An error page is a COMPLETED navigation (the gateway serves an HTML/JSON
// body), so `did-fail-load` never fires and `did-finish-load` DOES — meaning
// the overlay would happily show it. `did-navigate`'s httpResponseCode is the
// only signal that the page is an error, not the pet.
//
// Recovery is owned entirely by the host's 5s reconcile tick. The handler here
// only HIDES an error page and latches the overlay; the host re-arms it with a
// token it already resolved for the current target (rearmBlankedOverlays). One
// recovery path, living inside the loop that owns target/switch state — so there
// is no provider seam, no retry budget, and no superseded-window race to guard.

/**
 * The shared latch owns HTTP/transport classification and blanked-window state.
 * Mochi owns the visible consequence: a failed full-display overlay is hidden.
 */
const overlayErrorLatch = createAppWindowErrorLatch({ onBlank: (win) => win.hide() });
const handleOverlayNavigation = overlayErrorLatch.handleNavigation;
const handleOverlayLoadFailure = overlayErrorLatch.handleLoadFailure;

/** True when any live overlay is currently hidden on an error page, so the host
 * only re-mints a token when there is actually one to heal. */
function hasBlankedOverlay() {
  return overlayErrorLatch.hasBlanked(overlays.values());
}

/**
 * Re-arm every overlay hidden on an error page by reloading it with the
 * (baseUrl, token, viaCookie) the host ALREADY resolved for the current target this
 * reconcile tick. The host owns target resolution AND switches, so this takes
 * concrete values rather than resolving again — no provider seam, no retry
 * budget, and no superseded-window race (the reload is synchronous inside the
 * tick). A minted credential goes on the URL; a borrowed session uses the
 * overlay's default BrowserWindow session. An absent credential means stay
 * blank and let the next tick try. Recovering an expired cookie and a transient
 * 5xx share this one path.
 */
function rearmBlankedOverlays(baseUrl, token, viaCookie = false) {
  if (!baseUrl || (!token && !viaCookie)) return;
  const pageToken = viaCookie ? "" : token;
  currentBaseUrl = baseUrl;
  currentToken = pageToken;
  overlayErrorLatch.rearm(overlays.values(), (win) => {
    win.loadURL(mochiPageUrl(currentBaseUrl, "pet.html", pageToken));
  });
}

// ── Overlay registry (broadcastService.ts, overlay half) ───────────────────

/** @type {Map<number, BrowserWindow>} displayId -> overlay */
const overlays = new Map();

function registerOverlay(displayId, win) {
  overlays.set(displayId, win);
  // Self-cleaning, exactly as upstream: a closed window must not linger in the
  // map, or a later broadcast targets a dead webContents.
  //
  // Identity-checked delete: a pet-instance switch runs closePetWindow() ->
  // openPetWindow() and may have already registered a REPLACEMENT window for the
  // same displayId before this old window's async `closed` fires. A bare
  // delete(displayId) would then evict the live replacement, leaking an
  // unreachable always-on-top full-screen window. Only remove ourselves.
  win.on("closed", () => {
    if (overlays.get(displayId) === win) overlays.delete(displayId);
  });
}

function removeOverlay(displayId) {
  overlays.delete(displayId);
}

function getOverlays() {
  return overlays;
}

/**
 * Whether the overlays are hidden from screen capture: the desktop app's pet
 * content-protection setting (pet-content-protection.js), on by default.
 */
let overlayContentProtection = true;

/** Apply the content-protection setting to the open overlays and every later one. */
function setOverlayContentProtection(on) {
  overlayContentProtection = on !== false;
  for (const win of overlays.values()) {
    if (!win.isDestroyed()) win.setContentProtection(overlayContentProtection);
  }
}

/** Send to every live overlay (upstream broadcastToRenderers, overlay half). */
function broadcastToOverlays(channel, ...args) {
  for (const win of overlays.values()) {
    if (!win.isDestroyed()) {
      try {
        win.webContents.send(channel, ...args);
      } catch {
        /* window torn down mid-broadcast */
      }
    }
  }
}

// ── Module state ──────────────────────────────────────────────────────────

/** @type {number|null} which display currently hosts the pet */
let activeDisplayId = null;
/** Gateway origin, captured on open. */
let currentBaseUrl = "";
/** First-load token for a REMOTE instance; "" for the local gateway. */
let currentToken = "";
let ipcBound = false;
let displayListenersBound = false;
/**
 * Synchronized hide-all policy; index.js remains authoritative because its
 * toggle also owns the panel window's visibility.
 */
let petWindowsHidden = false;

function canRevealOverlay(win) {
  return !petWindowsHidden && !overlayErrorLatch.isBlanked(win);
}

function setPetWindowsHidden(hidden) {
  petWindowsHidden = Boolean(hidden);
}

/**
 * Gateway log sink, injected by the shell (index.js `glog`) so a pet overlay's
 * load failure, renderer crash or page error lands in gateway-launch.log instead
 * of a console the packaged app throws away. Defaults to console.warn so the
 * module is usable (and testable) before the shell wires it.
 */
let petLog = (line) => console.warn(line);
function setPetLogger(fn) {
  if (typeof fn === "function") petLog = fn;
}

/**
 * Drop a URL's query string. The pet window URL carries the session credential
 * (`?token=…`), which must never be written to a log line.
 */
function stripQuery(url) {
  return String(url || "").split("?")[0];
}

/**
 * Mask every `token=` value inside free text. A page error message can quote the
 * page's own URL, credential included, anywhere in its text.
 */
function maskTokens(text) {
  let out = String(text ?? "").replace(/([?&#;]token=)[^&#\s"'<>)]*/gi, "$1<redacted>");
  // The page credential itself, raw or URL-encoded, wherever the text quotes it.
  if (currentToken) {
    for (const form of new Set([currentToken, encodeURIComponent(currentToken)])) {
      out = out.split(form).join("<redacted>");
    }
  }
  return out;
}

/** Page-error lines written per minute, so a page that errors every frame cannot
 *  grow gateway-launch.log without bound. */
const PAGE_ERROR_LINES_PER_MIN = 20;
let pageErrorWindowStart = 0;
let pageErrorLines = 0;
let pageErrorsDropped = 0;

/** Log one pet page error, within the per-minute cap. */
function logPageError(message) {
  const now = Date.now();
  if (now - pageErrorWindowStart >= 60_000) {
    if (pageErrorsDropped > 0) {
      petLog(`Mochi pet page error: ${pageErrorsDropped} more suppressed in the last minute`);
    }
    pageErrorWindowStart = now;
    pageErrorLines = 0;
    pageErrorsDropped = 0;
  }
  if (pageErrorLines >= PAGE_ERROR_LINES_PER_MIN) {
    pageErrorsDropped += 1;
    return;
  }
  pageErrorLines += 1;
  petLog(`Mochi pet page error: ${maskTokens(message)}`);
}

/** @type {{x:number,y:number,w:number,h:number}|null} */
let petHitbox = null;
/** @type {{x:number,y:number,w:number,h:number}|null} */
let bubbleHitbox = null;
/**
 * The open context menu's rectangle.
 *
 * Load-bearing: the menu is drawn INSIDE the click-through overlay, so without
 * its own hitbox every click on a menu row is forwarded to whatever sits behind
 * the pet. Upstream excluded it explicitly (`!inPet && !inBubble && !inMenu`).
 *
 * @type {{x:number,y:number,w:number,h:number}|null}
 */
let menuHitbox = null;
/**
 * While a menu is open EVERY overlay accepts clicks — that is how a click on
 * another screen dismisses it. Restoring click-through is left to the poll.
 */
let menuOpen = false;
let lastIgnoreState = true;

/** @type {ReturnType<typeof setInterval>|null} */
let hitPollTimer = null;
/** The active overlay's page zoom at the poll's last tick; null before one. */
let pollZoom = null;
/** @type {ReturnType<typeof setInterval>|null} */
let dragPollTimer = null;
/** @type {ReturnType<typeof setTimeout>|null} */
let dragSafetyTimer = null;
let dragOffsetX = 0;
let dragOffsetY = 0;

// ── Position persistence ──────────────────────────────────────────────────

/**
 * Upstream wrote `mochi-pet-position.json` into Mochi's own data dir. The shell
 * cannot resolve the gateway's data dir, so it uses Electron's `userData` —
 * which is also where the host keeps its own window geometry (window-state.js).
 * DIVERGENCE IS THE LOCATION ONLY; the shape and the 0600 mode are upstream's.
 *
 * This was a no-op stub in the hand-written predecessor, which meant the pet's
 * position was never remembered across restarts.
 */
function petPosPath() {
  return path.join(app.getPath("userData"), "mochi-pet-position.json");
}

/** @type {{x:number,y:number,displayId?:number}|null} */
let savedPetPos = null;
try {
  savedPetPos = JSON.parse(fs.readFileSync(petPosPath(), "utf-8"));
} catch {
  /* first run, or unreadable — fall back to a computed start position */
}

function savePetPos(x, y, displayId) {
  savedPetPos = { x, y, displayId };
  try {
    fs.writeFileSync(petPosPath(), JSON.stringify(savedPetPos), { mode: 0o600 });
  } catch {
    /* a failed position write must never break the pet */
  }
}

function getSavedPetPos() {
  return savedPetPos;
}

// ── Display geometry helpers (upstream, verbatim logic) ────────────────────

/**
 * Every display's geometry in whole page pixels at `zoom` (see toPagePixels):
 * the page clamps walks against this work area and reports this list to the
 * backend, so a move target computed from it is in page pixels too.
 */
function getAllDisplayInfo(zoom = 1) {
  const primaryId = screen.getPrimaryDisplay().id;
  const all = screen.getAllDisplays();
  const page = (v) => Math.round(v / zoom);
  return all.map((d, i) => ({
    id: d.id,
    // 1-based, in the order the OS reports them — this is the number the user
    // means by "screen 2". Without it the pet has only opaque display ids and
    // has to guess which monitor it is standing on.
    index: i + 1,
    primary: d.id === primaryId,
    x: page(d.bounds.x),
    y: page(d.bounds.y),
    width: page(d.bounds.width),
    height: page(d.bounds.height),
    // EXTENSION over the original payload. Upstream computed walk targets in the
    // main process, where `workArea` was in scope; as a builtin the walk intent
    // arrives on the gateway's event bus, which the shell cannot subscribe to,
    // so the geometry moved to the renderer and needs the work area (bounds
    // minus Dock / menu bar / taskbar) to clamp against. Additive, so the
    // vendored useDisplayActivation is unaffected.
    workArea: {
      x: page(d.workArea.x),
      y: page(d.workArea.y),
      width: page(d.workArea.width),
      height: page(d.workArea.height),
    },
  }));
}

/** Send every overlay the display geometry at its own page zoom. */
function broadcastDisplaysInfo() {
  for (const [id, win] of overlays) {
    if (!win.isDestroyed()) {
      win.webContents.send(
        "mochi-pet:displays-info",
        getAllDisplayInfo(overlayZoom(win)),
        id,
        activeDisplayId,
      );
    }
  }
}

function findDisplayAtPoint(sx, sy) {
  return (
    screen
      .getAllDisplays()
      .find(
        (d) =>
          sx >= d.bounds.x &&
          sx < d.bounds.x + d.bounds.width &&
          sy >= d.bounds.y &&
          sy < d.bounds.y + d.bounds.height,
      ) || null
  );
}

/** Nearest display by squared edge distance — the fallback when the cursor sits
 *  in a gap between mismatched display bounds. */
function findNearestDisplay(sx, sy) {
  const displays = screen.getAllDisplays();
  let best = displays[0];
  let bestDist = Infinity;
  for (const d of displays) {
    const dx = Math.max(d.bounds.x - sx, 0, sx - (d.bounds.x + d.bounds.width));
    const dy = Math.max(d.bounds.y - sy, 0, sy - (d.bounds.y + d.bounds.height));
    const dist = dx * dx + dy * dy;
    if (dist < bestDist) {
      bestDist = dist;
      best = d;
    }
  }
  return best;
}

/** Clamp a local position the way the drag path does (upstream formula: the pet
 *  may hang half off the left/right edge, but never off the top/bottom). Both
 *  the position and `bounds`' size are in page pixels (see toPagePixels). */
function clampLocal(localX, localY, bounds) {
  return {
    x: Math.max(-PET_W / 2, Math.min(bounds.width - PET_W / 2, localX)),
    y: Math.max(0, Math.min(bounds.height - PET_H, localY)),
  };
}

/**
 * A screen point relative to `bounds`' origin, and `bounds`' size, in page
 * pixels. pet.html shares the dashboard's origin, so it renders at the
 * dashboard's persisted per-host zoom, and the hitboxes and positions the
 * renderer trades are CSS pixels of `zoom` DIP each. Every overlay loads that
 * origin, so the active one's zoom, read per call to follow a live change,
 * serves them all.
 */
function toPagePixels(point, bounds) {
  const zoom = overlayZoom(getActiveOverlay());
  return {
    x: (point.x - bounds.x) / zoom,
    y: (point.y - bounds.y) / zoom,
    width: bounds.width / zoom,
    height: bounds.height / zoom,
  };
}

/** An overlay's page zoom; 1 when there is no live overlay. */
function overlayZoom(win) {
  return win && !win.isDestroyed() ? win.webContents.getZoomFactor() : 1;
}

// ── Click-through state ───────────────────────────────────────────────────

/**
 * Make an overlay click-through. Every click-through call goes through here.
 *
 * Off Windows the overlay keeps `forward: true`, as upstream did.
 *
 * On Windows `forward` is NOT used (#23345). Electron implements it there by
 * re-posting every mouse move to the overlay's Chromium widget, and Chromium
 * answers each one by setting the cursor for the transparent page. The
 * dashboard window shares the same UI thread, so its I-beam/hand and the
 * overlay's arrow took turns on every move: the cursor flickered over text and
 * buttons whenever Mochi was on.
 *
 * Mochi does not need the forwarded moves. Whether the pointer is over the pet,
 * bubble or menu is decided in the MAIN process from
 * `screen.getCursorScreenPoint()` (startHitPoll), and the overlay is made fully
 * interactive (setIgnoreMouseEvents(false)) for the pet, the open menu and a
 * drag before the renderer needs any mouse event.
 *
 * Read `process.platform` at call time so tests can switch it per case.
 */
function setClickThrough(win) {
  if (process.platform === "win32") win.setIgnoreMouseEvents(true);
  else win.setIgnoreMouseEvents(true, { forward: true });
}

// ── The handoff ───────────────────────────────────────────────────────────

/**
 * Move the pet to another display's overlay.
 *
 * The old overlay is told it is no longer active (so it stops rendering the pet)
 * and returns to click-through — unless a drag is in flight, which manages its
 * own ignore-mouse state across every overlay.
 */
function transferPetToDisplay(targetDisplayId, localX, localY, isDragging = false) {
  if (activeDisplayId !== null && activeDisplayId !== targetDisplayId) {
    const oldWin = overlays.get(activeDisplayId);
    if (oldWin && !oldWin.isDestroyed()) {
      oldWin.webContents.send("mochi-pet:set-active", false);
      if (!isDragging) {
        setClickThrough(oldWin);
      }
    }
  }

  activeDisplayId = targetDisplayId;
  // The old owner's box no longer describes where the pet is, and the new owner
  // has not reported yet. Clearing hands the poll to its "no hitbox -> stay
  // click-through" safety net for those few frames instead of testing the cursor
  // against a stale rectangle on a different monitor.
  petHitbox = null;
  bubbleHitbox = null;
  const newWin = overlays.get(targetDisplayId);
  if (newWin && !newWin.isDestroyed()) {
    newWin.webContents.send("mochi-pet:set-active", true, localX, localY, isDragging);
  }
}

// ── Click-through decision ────────────────────────────────────────────────

function inRect(x, y, r) {
  return r !== null && r !== undefined && x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h;
}

/**
 * The whole click-through decision as one pure function.
 *
 * Extracted (upstream had it inline) so it is unit-testable: a missing term here
 * is INVISIBLE at runtime — the affected surface simply never receives clicks,
 * which is how the menu term went missing once already.
 */
function shouldIgnoreAt(x, y, boxes) {
  return !inRect(x, y, boxes.pet) && !inRect(x, y, boxes.bubble) && !inRect(x, y, boxes.menu);
}

// ── Cross-display drag polling ────────────────────────────────────────────

/**
 * While dragging, the renderer cannot follow the cursor: mousemove stops when
 * the pointer leaves the overlay. The main process polls the global cursor and
 * drives the position — and the transfer — itself.
 */
function startDragPolling(offsetX, offsetY) {
  stopDragPolling();
  dragOffsetX = offsetX;
  dragOffsetY = offsetY;

  // Every overlay must accept mouse events so whichever one the cursor ends up
  // over can report the mouseup.
  for (const win of overlays.values()) {
    if (!win.isDestroyed()) win.setIgnoreMouseEvents(false);
  }
  broadcastToOverlays("mochi-pet:drag-listen-mouseup");

  dragSafetyTimer = setTimeout(() => {
    if (dragPollTimer !== null) stopDragPolling();
  }, DRAG_SAFETY_MS);

  dragPollTimer = setInterval(() => {
    const cursor = screen.getCursorScreenPoint();
    const targetDisplay =
      findDisplayAtPoint(cursor.x, cursor.y) || findNearestDisplay(cursor.x, cursor.y);

    const page = toPagePixels(cursor, targetDisplay.bounds);
    const localX = page.x - dragOffsetX;
    const localY = page.y - dragOffsetY;

    if (targetDisplay.id !== activeDisplayId) {
      // Note: upstream transfers with the UNCLAMPED local position — the pet is
      // mid-drag under the cursor, and clamping here would snap it away from the
      // pointer at the moment of handoff.
      transferPetToDisplay(targetDisplay.id, localX, localY, true);
      savePetPos(localX, localY, targetDisplay.id);
      return;
    }

    const clamped = clampLocal(localX, localY, page);
    const win = overlays.get(activeDisplayId);
    if (win && !win.isDestroyed()) {
      win.webContents.send("mochi-pet:drag-update", clamped.x, clamped.y);
    }
  }, POLL_MS);
}

function stopDragPolling() {
  if (dragPollTimer === null) return; // not polling — nothing to do
  clearInterval(dragPollTimer);
  dragPollTimer = null;
  if (dragSafetyTimer !== null) {
    clearTimeout(dragSafetyTimer);
    dragSafetyTimer = null;
  }

  // Final position, so the renderer can run its edge-snap animation.
  const cursor = screen.getCursorScreenPoint();
  if (activeDisplayId !== null) {
    const display = screen.getAllDisplays().find((d) => d.id === activeDisplayId);
    if (display) {
      const page = toPagePixels(cursor, display.bounds);
      const clamped = clampLocal(page.x - dragOffsetX, page.y - dragOffsetY, page);
      const win = overlays.get(activeDisplayId);
      if (win && !win.isDestroyed()) {
        win.webContents.send("mochi-pet:drag-ended", clamped.x, clamped.y);
      }
      savePetPos(clamped.x, clamped.y, activeDisplayId);
    }
  }

  // CRITICAL (upstream's word): restore ignore-mouse on ALL overlays, including
  // the active one. Hitbox data may be stale right after a drag, and leaving an
  // overlay interactive with no valid hitbox swallows every click on that
  // display. The hitbox poll switches the active overlay back once the renderer
  // reports a real rectangle.
  for (const win of overlays.values()) {
    if (!win.isDestroyed()) setClickThrough(win);
  }
  lastIgnoreState = true;
}

// ── Hitbox poll ───────────────────────────────────────────────────────────

function startHitPoll() {
  if (hitPollTimer !== null) return;
  hitPollTimer = setInterval(() => {
    if (dragPollTimer !== null) return; // drag polling owns ignore-mouse
    if (menuOpen) return; // all overlays accept clicks so a click elsewhere dismisses
    if (activeDisplayId === null) return;
    const win = overlays.get(activeDisplayId);
    if (!win || win.isDestroyed()) return;

    // A dashboard zoom change re-renders every overlay at the new zoom and
    // tells this process nothing, so re-send the geometry the page walks in.
    const zoom = overlayZoom(win);
    if (pollZoom !== null && zoom !== pollZoom) broadcastDisplaysInfo();
    pollZoom = zoom;

    if (petHitbox === null) {
      // Safety net: an interactive overlay with no known hitbox swallows every
      // click on the display — the worst failure this module can produce.
      if (!lastIgnoreState) {
        setClickThrough(win);
        lastIgnoreState = true;
      }
      return;
    }

    const cursor = screen.getCursorScreenPoint();
    // `win.getBounds()`, NOT `display.bounds`: upstream learned the two drift
    // apart (macOS menu-bar offset, display rearrangement, scaling), and the
    // window's own bounds are the ground truth for where the overlay sits.
    const page = toPagePixels(cursor, win.getBounds());
    const shouldIgnore = shouldIgnoreAt(page.x, page.y, {
      pet: petHitbox,
      bubble: bubbleHitbox,
      menu: menuHitbox,
    });

    if (shouldIgnore !== lastIgnoreState) {
      lastIgnoreState = shouldIgnore;
      if (shouldIgnore) setClickThrough(win);
      else win.setIgnoreMouseEvents(false);
    }
  }, POLL_MS);
}

function stopHitPoll() {
  if (hitPollTimer !== null) {
    clearInterval(hitPollTimer);
    hitPollTimer = null;
  }
  pollZoom = null;
}

/**
 * Is this IPC frame from the overlay that currently owns the pet?
 *
 * There is ONE pet but N overlays (one per display), and every one of them runs
 * the same renderer. `petHitbox` is a single slot, so an inactive overlay that
 * reports its own position overwrites the real one — the poll then alternates
 * between two boxes and flips click-through on every tick, which reads as "the
 * pet ignores clicks" and, on the interactive half of the flip, as a full-screen
 * transparent window swallowing input meant for other apps.
 *
 * The renderer cannot police this: it has no way to know it lost the race, and a
 * "report anyway in case set-active hasn't arrived" fallback there is exactly how
 * the second reporter got in. The main process is the only party that knows which
 * overlay is active, so the authority check belongs here.
 */
function isActiveSender(event) {
  if (activeDisplayId === null) return false;
  const win = overlays.get(activeDisplayId);
  if (!win || win.isDestroyed()) return false;
  return event.sender.id === win.webContents.id;
}

// ── IPC ───────────────────────────────────────────────────────────────────

function bindIpc() {
  if (ipcBound) return;
  ipcBound = true;

  ipcMain.on("mochi-pet:update-hitbox", (e, pet, bubble) => {
    if (!isActiveSender(e)) return;
    petHitbox = pet || null;
    bubbleHitbox = bubble || null;
  });

  ipcMain.on("mochi-pet:menu-hitbox", (e, rect) => {
    if (!isActiveSender(e)) return;
    menuHitbox = rect || null;
  });

  ipcMain.on("mochi-pet:menu-open", () => {
    menuOpen = true;
    for (const win of overlays.values()) {
      if (!win.isDestroyed()) win.setIgnoreMouseEvents(false);
    }
    lastIgnoreState = false;
  });

  ipcMain.on("mochi-pet:menu-close", () => {
    menuOpen = false;
    menuHitbox = null;
    // Non-active overlays go back to click-through immediately; the active one
    // is left to the poll, which needs a state change to act on — hence the
    // false below.
    for (const [id, win] of overlays) {
      if (!win.isDestroyed() && id !== activeDisplayId) {
        setClickThrough(win);
      }
    }
    lastIgnoreState = false;
  });

  // Legacy direct setter, kept because upstream kept it for edge cases.
  ipcMain.on("mochi-pet:ignore-mouse", (_e, ignore) => {
    const win = activeDisplayId !== null ? overlays.get(activeDisplayId) : null;
    if (!win || win.isDestroyed()) return;
    if (ignore) setClickThrough(win);
    else win.setIgnoreMouseEvents(false);
    lastIgnoreState = !!ignore;
  });

  ipcMain.handle("mochi-pet:get-position", () => {
    if (savedPetPos !== null) return { x: savedPetPos.x, y: savedPetPos.y };
    const win = activeDisplayId !== null ? overlays.get(activeDisplayId) : null;
    if (!win || win.isDestroyed()) return { x: 0, y: 0 };
    const b = win.getBounds();
    return { x: b.x, y: b.y };
  });

  ipcMain.on("mochi-pet:save-position", (_e, x, y) => {
    savePetPos(x, y, activeDisplayId ?? undefined);
  });

  ipcMain.on("mochi-pet:transfer-display", (_e, displayId, x, y) => {
    void transferPetToDisplayById(displayId, x || 0, y || 0);
  });

  // Cross-display drag.
  ipcMain.on("mochi-pet:drag-start", (_e, offsetX, offsetY) => {
    startDragPolling(offsetX || 0, offsetY || 0);
  });
  ipcMain.on("mochi-pet:drag-end", () => {
    stopDragPolling();
  });
  // ANY overlay reporting mouseup ends the drag — that is the point of
  // broadcasting drag-listen-mouseup to all of them.
  ipcMain.on("mochi-pet:drag-mouseup", () => {
    if (dragPollTimer !== null) stopDragPolling();
  });

  ipcMain.on("mochi-pet:pet-ready", handlePetReady);

  // The panel is opened BY the pet, so its IPC is bound here — one place, once.
  require("./panelWindow").bindPanelIpc(currentBaseUrl);
}

// ── Overlay lifecycle ─────────────────────────────────────────────────────

function createOverlayForDisplay(display) {
  const win = new BrowserWindow({
    x: display.bounds.x,
    y: display.bounds.y,
    width: display.bounds.width,
    height: display.bounds.height,
    // A NON-ACTIVATING panel, macOS only (NSWindowStyleMaskNonactivatingPanel).
    // Without it, a click on the pet activates the app, and the shell's
    // app.on("activate") pulls a deliberately-hidden dashboard back up -- the
    // user petted the cat and the whole app resurfaced. It also removes the
    // knock-on where closing the chat panel revealed the dashboard: that only
    // happened because the app had already been activated by the pet click, so
    // hiding the panel handed key status to the dashboard window.
    //
    // Gated on darwin because `type` values are per-platform: "panel" is not
    // one of Linux's (desktop/dock/toolbar/splash/notification) nor Windows'
    // (toolbar) legal values, so passing it there would be rejected.
    ...(process.platform === "darwin" ? { type: "panel" } : {}),
    frame: false,
    transparent: true,
    alwaysOnTop: true,
    resizable: false,
    // Not fullscreenable: a fullscreenable window created while the app is in native
    // full screen gets a full-screen Space of its own on macOS, and the display
    // switches to it, hiding the main window. snipWindow.js does the same.
    fullscreenable: false,
    skipTaskbar: true,
    hasShadow: false,
    enableLargerThanScreen: true,
    show: false,
    // Deliver the FIRST click to the page. This overlay is never focusable and is
    // shown inactive, so on macOS every click is a first-mouse click and would
    // otherwise be eaten activating a window that can never activate — leaving the
    // pet hoverable but unclickable. Constructor-only: there is no
    // `setAcceptFirstMouse()` on BrowserWindow, and the optional call that used to
    // sit below hid that fact.
    acceptFirstMouse: true,
    webPreferences: {
      preload: path.join(__dirname, "pet-preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      // The pet animates continuously and the window is never focusable, so
      // without this it stalls for its entire lifetime.
      backgroundThrottling: false,
    },
  });

  // Not on Windows: there a non-activatable window has every mouse button-down
  // eaten by Chromium's WM_MOUSEACTIVATE handler (MA_NOACTIVATEANDEAT), so the pet
  // could never be clicked or dragged. acceptFirstMouse is the macOS-only analogue.
  if (process.platform !== "win32") win.setFocusable(false);
  setClickThrough(win);
  // On every Space and over full-screen apps. `skipTransformProcessType` keeps the
  // app Regular: without it Electron on macOS makes the app an accessory here, which
  // takes its Dock tile away and makes an active app hand activation to the next
  // one. The panel `type` above alone keeps the pet over a full-screen app.
  win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true, skipTransformProcessType: true });
  // INVISIBLE TO SCREEN CAPTURE (macOS NSWindowSharingNone, Windows
  // WDA_EXCLUDEFROMCAPTURE; no-op elsewhere). This window covers a whole display,
  // so without this it is the topmost window at EVERY point: the macOS screenshot
  // picker (Cmd+Shift+4 space / Cmd+Shift+5 window mode) offers the overlay
  // instead of the app the user is pointing at, and a region capture bakes the pet
  // into the image. Doubly necessary here because of the screen-saver level below.
  // The user can turn it off: some macOS display setups do not draw such a window.
  win.setContentProtection(overlayContentProtection);
  // "screen-saver" — above ordinary always-on-top windows, so the pet is not
  // buried by other floating panels.
  win.setAlwaysOnTop(true, "screen-saver");
  // A remote crew's pet is trusted for its permissions on this origin only.
  registerTunnelDocument(win.webContents, currentBaseUrl);
  win.loadURL(mochiPageUrl(currentBaseUrl, "pet.html", currentToken));

  // A transport failure (gateway unreachable, tunnel gone) commits Chromium's
  // own error document, and `did-finish-load` would reveal it like a pet page.
  // Hide + latch, same as the >=400 path below; the reconcile tick re-arms it.
  win.webContents.on("did-fail-load", (_e, code, desc, url, isMainFrame) => {
    petLog(`Mochi pet: load failed (${code} ${maskTokens(desc)}) for ${stripQuery(url)}`);
    handleOverlayLoadFailure(win, code, isMainFrame);
  });

  // A gateway error page (any status >= 400) is a COMPLETED navigation, not a
  // did-fail-load, so without this the frameless full-display overlay would
  // reveal it with no way to close it. Hide + latch here; the reconcile tick
  // re-arms the overlay with a fresh token (rearmBlankedOverlays).
  win.webContents.on("did-navigate", (_e, _url, httpResponseCode) => {
    handleOverlayNavigation(win, httpResponseCode);
  });
  win.webContents.on("render-process-gone", (_e, details) => {
    const reason = details && details.reason;
    const exitCode = details && details.exitCode;
    petLog(`Mochi pet: renderer gone — reason=${reason} exitCode=${exitCode}`);
    // Tear down so the reconcile loop recreates it: isDestroyed() stays false
    // on a window with a dead renderer, so it would otherwise be handed back
    // forever and the pet would be gone until the app restarted.
    closePetWindow();
  });
  win.webContents.on("console-message", (_e, level, message) => {
    if (level >= 2) logPageError(message);
  });

  return win;
}

/** Where the pet should start when there is no saved position, in page pixels at `zoom`. */
function defaultStartPos(display, zoom = 1) {
  return {
    x: Math.max(0, display.bounds.width / zoom - PET_W - 80),
    y: Math.max(0, display.bounds.height / zoom - PET_H - 120),
  };
}

/**
 * The saved position each overlay was wired with, used when no saved position
 * names that overlay's display.
 *
 * @type {WeakMap<BrowserWindow, {x:number,y:number}>}
 */
const handshakePos = new WeakMap();

/**
 * Where the active overlay should draw the pet: the saved position when it was
 * saved on this display, otherwise the overlay's wired start position, otherwise
 * the display's default corner at the overlay's zoom.
 */
function activationPos(win, displayId) {
  if (savedPetPos !== null && savedPetPos.displayId === displayId) return savedPetPos;
  const wired = handshakePos.get(win);
  if (wired) return wired;
  if (savedPetPos !== null) return savedPetPos;
  const display =
    screen.getAllDisplays().find((d) => d.id === displayId) || screen.getPrimaryDisplay();
  return defaultStartPos(display, overlayZoom(win));
}

/**
 * Tell one overlay its geometry and whether it hosts the pet.
 *
 * The one place an overlay's activation state is sent, so every delivery obeys
 * the same two rules: an overlay that does not host the pet is only ever told
 * set-active(false), and an overlay activated while a drag is in flight gets the
 * pet under the cursor with the drag flag set, so the drag keeps going instead
 * of the pet snapping back to a resting position.
 */
function sendActivationTo(win, displayId) {
  if (win.isDestroyed()) return;
  win.webContents.send(
    "mochi-pet:displays-info",
    getAllDisplayInfo(overlayZoom(win)),
    displayId,
    activeDisplayId,
  );
  if (displayId !== activeDisplayId) {
    win.webContents.send("mochi-pet:set-active", false);
    return;
  }
  const dragDisplay =
    dragPollTimer !== null ? screen.getAllDisplays().find((d) => d.id === displayId) : undefined;
  if (dragDisplay) {
    // Unclamped, as the drag poll's own handoff is: clamping would pull the pet
    // away from the pointer mid-drag.
    const page = toPagePixels(screen.getCursorScreenPoint(), dragDisplay.bounds);
    const x = page.x - dragOffsetX;
    const y = page.y - dragOffsetY;
    win.webContents.send("mochi-pet:set-active", true, x, y, true);
    return;
  }
  const pos = activationPos(win, displayId);
  win.webContents.send("mochi-pet:set-active", true, pos.x, pos.y, false);
}

/**
 * Answer an overlay's `mochi-pet:pet-ready`, which its renderer sends once its
 * set-active listener is mounted. This reply is the reliable activation path: it
 * reaches the renderer however late its listener mounted. Only the overlay that
 * sent it is answered, and an overlay hidden on an error page is not answered.
 */
function handlePetReady(event) {
  const senderId = event && event.sender ? event.sender.id : undefined;
  if (senderId === undefined) return;
  for (const [displayId, win] of overlays) {
    if (win.isDestroyed() || win.webContents.id !== senderId) continue;
    if (overlayErrorLatch.isBlanked(win)) return;
    sendActivationTo(win, displayId);
    return;
  }
}

/**
 * Activation handshake for one overlay.
 *
 * PetWidget renders NOTHING until it receives set-active(true) —
 * useDisplayActivation starts inactive — so this is what makes the pet appear.
 * The sends at load and 300ms later are a fast path only: the page's React
 * effects may not have registered their listeners yet, and an event sent before
 * then is dropped. The renderer's `mochi-pet:pet-ready` (handlePetReady) is the
 * delivery that cannot be missed.
 */
function wireHandshake(win, displayId, pos) {
  if (pos) handshakePos.set(win, pos);
  win.webContents.on("did-finish-load", () => {
    const send = () => sendActivationTo(win, displayId);
    send();
    setTimeout(send, 300);
    // Never reveal an overlay while hide-all is active or while it is latched on
    // a gateway error page. A later restore or healed reload re-fires the shared
    // reveal policy.
    if (canRevealOverlay(win) && !win.isVisible()) win.showInactive();
    startHitPoll();
  });
}

/**
 * The display events that make the overlay set stale.
 *
 * Named once so binding and unbinding cannot drift apart: an event added to the
 * bind side but forgotten on the unbind side is the exact shape of the leak
 * below.
 */
const DISPLAY_EVENTS = ["display-added", "display-removed", "display-metrics-changed"];

/**
 * Bind the display listeners, once per live pet.
 *
 * Paired with `unbindDisplayListeners` in `closePetWindow`. The pairing is the
 * whole point: this used to be a ONE-WAY latch that was never released, so the
 * handler outlived every teardown and kept rebuilding overlays for a pet that
 * was no longer supposed to exist.
 */
function bindDisplayListeners() {
  if (displayListenersBound) return;
  displayListenersBound = true;
  for (const event of DISPLAY_EVENTS) screen.on(event, onDisplayChange);
}

/**
 * Release the display listeners on teardown.
 *
 * Without this, a disabled Mochi still flashed its pet back onto the desktop
 * (#4673): macOS fires `display-metrics-changed` on a space switch and on wake
 * from sleep, the leaked handler found an empty overlay map, rebuilt one overlay
 * per display and `wireHandshake` revealed them — visible until the host's next
 * 5s reconcile tick tore them down again.
 */
function unbindDisplayListeners() {
  if (!displayListenersBound) return;
  displayListenersBound = false;
  for (const event of DISPLAY_EVENTS) screen.removeListener(event, onDisplayChange);
}

/**
 * Rebuild overlays when displays are added, removed or rearranged.
 *
 * Upstream's version contains a duplicated `if (isHidden)` block (a copy/paste
 * slip); it is ported once here.
 */
function onDisplayChange() {
  // No live overlay means there is no pet on screen, so there is nothing to
  // rebuild — REBUILDING would CREATE one, which is the opposite of what a
  // torn-down pet wants. Belt to `unbindDisplayListeners`' braces: the unbind
  // stops the event arriving at all, and this makes the handler itself correct
  // for an event already dispatched when teardown ran, and for any future
  // caller that binds without checking.
  if (overlays.size === 0) return;

  const newDisplays = screen.getAllDisplays();
  const newIds = new Set(newDisplays.map((d) => d.id));

  // Displays that went away.
  for (const [id, win] of [...overlays]) {
    if (newIds.has(id)) continue;
    if (!win.isDestroyed()) win.close();
    removeOverlay(id);
    if (activeDisplayId !== id) continue;
    // The pet was on the display that vanished — move it to primary, clamped.
    const primary = screen.getPrimaryDisplay();
    activeDisplayId = primary.id;
    const pWin = overlays.get(primary.id);
    const zoom = overlayZoom(pWin);
    const pos = savedPetPos ?? defaultStartPos(primary, zoom);
    const x = Math.max(0, Math.min(primary.bounds.width / zoom - PET_W, pos.x));
    const y = Math.max(0, Math.min(primary.bounds.height / zoom - PET_H, pos.y));
    savePetPos(x, y, primary.id);
    if (pWin && !pWin.isDestroyed()) {
      pWin.webContents.send("mochi-pet:set-active", true, x, y, false);
    }
  }

  // Displays that appeared, and bounds updates for the rest.
  for (const d of newDisplays) {
    const existing = overlays.get(d.id);
    if (existing === undefined) {
      const win = createOverlayForDisplay(d);
      registerOverlay(d.id, win);
      wireHandshake(win, d.id, savedPetPos);
    } else if (!existing.isDestroyed()) {
      existing.setBounds(d.bounds);
    }
  }

  // Everyone needs the new geometry for edge detection.
  broadcastDisplaysInfo();
}

/**
 * Open the pet overlays — one per display (upstream `createAllOverlays`).
 * Idempotent: returns the active overlay if they already exist.
 *
 * @param {string} baseUrl gateway origin, e.g. http://localhost:6777
 */
function openPetWindow(baseUrl, token = "") {
  if (overlays.size > 0) return getActiveOverlay();

  currentBaseUrl = baseUrl;
  currentToken = token || "";
  bindIpc();

  const primary = screen.getPrimaryDisplay();
  // The saved position is local to whatever display it was on; upstream also
  // starts from primary and lets a later transfer correct it.
  activeDisplayId = savedPetPos?.displayId ?? primary.id;
  if (!screen.getAllDisplays().some((d) => d.id === activeDisplayId)) {
    activeDisplayId = primary.id; // saved display is no longer connected
  }

  // Pre-seed the hitbox so the active overlay is interactive before the
  // renderer's first updateHitbox arrives (upstream did the same). With no
  // saved position the start depends on the page's zoom, known only once it
  // loads, so the poll's no-hitbox safety net holds until the page reports.
  petHitbox = savedPetPos ? { x: savedPetPos.x, y: savedPetPos.y, w: PET_W, h: PET_H } : null;

  for (const d of screen.getAllDisplays()) {
    const win = createOverlayForDisplay(d);
    registerOverlay(d.id, win);
    // No default here: the page's zoom is known only once it loads (activationPos).
    wireHandshake(win, d.id, savedPetPos);
  }

  bindDisplayListeners();

  return getActiveOverlay();
}

function closePetWindow() {
  // FIRST, before any window closes: a `close()` can synchronously reshape the
  // display arrangement (an overlay leaving a space), and a listener still bound
  // at that moment would re-enter this module mid-teardown.
  unbindDisplayListeners();
  stopHitPoll();
  stopDragPolling();
  for (const win of [...overlays.values()]) {
    if (!win.isDestroyed()) win.close();
  }
  overlays.clear();
  petHitbox = null;
  bubbleHitbox = null;
  menuHitbox = null;
  menuOpen = false;
}

/**
 * Hide every overlay without destroying it (hideAll hotkey). Returns whether any
 * WAS visible, so the caller can restore the prior state.
 *
 * alwaysOnTop is lowered first, mirroring upstream: an overlay pinned at the
 * screen-saver level can stay above the menu bar even when hidden.
 */
function hidePetWindow() {
  petWindowsHidden = true;
  let wasVisible = false;
  for (const win of overlays.values()) {
    if (win.isDestroyed()) continue;
    if (win.isVisible()) wasVisible = true;
    win.setAlwaysOnTop(false);
    win.hide();
  }
  return wasVisible;
}

function showPetWindow() {
  petWindowsHidden = false;
  for (const win of overlays.values()) {
    if (win.isDestroyed()) continue;
    win.setAlwaysOnTop(true, "screen-saver");
    // Honor the error-page latch: the hide-all restore must not re-reveal an
    // overlay currently hidden on a gateway error page (same guard as the
    // load-finished handler), or CMD+SHIFT+H would bring the uncloseable page
    // back after a persisted auth failure.
    if (canRevealOverlay(win) && !win.isVisible()) win.showInactive();
  }
}

function isPetWindowOpen() {
  for (const win of overlays.values()) {
    if (!win.isDestroyed()) return true;
  }
  return false;
}

// ── Query surface ─────────────────────────────────────────────────────────

/** The overlay currently hosting the pet (upstream getMainWindow). */
function getActiveOverlay() {
  if (activeDisplayId !== null) {
    const win = overlays.get(activeDisplayId);
    if (win && !win.isDestroyed()) return win;
  }
  return null;
}

function getActiveDisplayId() {
  return activeDisplayId;
}

/** Screen-coordinate origin of the active display — local<->global conversion. */
function getOverlayOrigin() {
  if (activeDisplayId !== null) {
    const display = screen.getAllDisplays().find((d) => d.id === activeDisplayId);
    if (display) return { x: display.bounds.x, y: display.bounds.y };
  }
  const primary = screen.getPrimaryDisplay();
  return { x: primary.bounds.x, y: primary.bounds.y };
}

/** Display list for the pet-action tool. */
function getDisplaysForMcp() {
  const primary = screen.getPrimaryDisplay();
  return screen.getAllDisplays().map((d, i) => ({
    id: d.id,
    width: d.bounds.width,
    height: d.bounds.height,
    label: d.id === primary.id ? "Primary" : `Display ${i + 1}`,
    primary: d.id === primary.id,
  }));
}

/**
 * Move the pet to a specific display (tool-driven, no drag).
 *
 * Creates the overlay on demand: a display connected after startup may not have
 * one yet, and upstream waited 300ms after load before transferring so the
 * renderer's listeners exist.
 */
async function transferPetToDisplayById(displayId, localX, localY) {
  const display = screen.getAllDisplays().find((d) => d.id === displayId);
  if (!display) return false;

  if (!overlays.has(displayId)) {
    const win = createOverlayForDisplay(display);
    registerOverlay(displayId, win);
    return new Promise((resolve) => {
      win.webContents.on("did-finish-load", () => {
        if (win.isDestroyed()) {
          resolve(false);
          return;
        }
        win.webContents.send(
          "mochi-pet:displays-info",
          getAllDisplayInfo(overlayZoom(win)),
          displayId,
          activeDisplayId,
        );
        setTimeout(() => {
          if (win.isDestroyed()) {
            resolve(false);
            return;
          }
          transferPetToDisplay(displayId, localX, localY);
          savePetPos(localX, localY, displayId);
          resolve(true);
        }, 300);
      });
      // Transfers obey the same hide-all/error-page reveal policy as loads.
      if (canRevealOverlay(win) && !win.isVisible()) win.showInactive();
    });
  }

  transferPetToDisplay(displayId, localX, localY);
  savePetPos(localX, localY, displayId);
  return true;
}

module.exports = {
  openPetWindow,
  closePetWindow,
  hidePetWindow,
  showPetWindow,
  setPetWindowsHidden,
  isPetWindowOpen,
  getActiveOverlay,
  getActiveDisplayId,
  getOverlayOrigin,
  getDisplaysForMcp,
  transferPetToDisplayById,
  getSavedPetPos,
  broadcastToOverlays,
  rearmBlankedOverlays,
  hasBlankedOverlay,
  setOverlayContentProtection,
  setPetLogger,
  // Exported for tests: the pure geometry decisions, no Electron needed.
  _inRect: inRect,
  _shouldIgnoreAt: shouldIgnoreAt,
  _clampLocal: clampLocal,
  _findNearestDisplay: findNearestDisplay,
  // Exported for tests: the error-page recovery policy + navigation handler.
  _isOverlayErrorPage: isAppWindowErrorResponse,
  _handleOverlayNavigation: handleOverlayNavigation,
  _handleOverlayLoadFailure: handleOverlayLoadFailure,
  // Exported for tests: overlay-map lifecycle (identity-checked cleanup).
  _registerOverlay: registerOverlay,
  _getOverlays: getOverlays,
  PET_W,
  PET_H,
  POLL_MS,
  DRAG_SAFETY_MS,
};
