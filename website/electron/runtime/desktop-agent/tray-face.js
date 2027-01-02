"use strict";

// The desktop agent's face on the menu bar item: a second channel beside the
// panel, which is a small icon with no words until the person attends to it. It
// says what must not be missed: a card that waits, a microphone that is on, and
// an ending the person may not have seen. A live run needs none: the panel's
// icon shows the run's ring. Each badged face is the crew mark the item already shows,
// with one small badge in place of its top-right head, and every badge has
// its own outline, so the faces differ by shape:
//
// - `rest`: no badge: the crew mark the item is made with, its own
//   `trayTemplate.png`.
// - `done`: a check, while a done ending is unread.
// - `notdone`: a triangle with `!` cut out, while a not done ending is
//   unread. Nothing else shows it: a voice failure shows on the panel alone.
// - `needs`: a bell, while an approval or a question waits on the person.
// - `mic`: a microphone, while the panel listens.
//
// The page rules which face shows (orbRuling.ts `trayFace`) and reports it
// with its state (ipc.js `desktop-agent:state`); the owner keeps the last one
// and puts it on the item (index.js).
//
// Each badged face is a template image beside main.js,
// `agent-<face>Template.png` with its `@2x`, so AppKit draws it in the menu
// bar's own color on light, dark and tinted bars. One still image per face
// and a tooltip that names it: no title, no color and no timer. The item keeps its menu, its click and its
// width. `apply` changes the image and the tooltip only when the face or the
// tray object changed, so the same face twice costs nothing, and a tray made
// again (the person turned the icon off and on) gets the face on its first
// rebuild. An image that did not load changes nothing and counts as not shown,
// so the next `apply` tries it again. Off macOS nothing changes: the item keeps
// the icon it was made with.
//
// Electron's `nativeImage` and the directory are injected, so this file loads
// in plain Node and reaches neither Electron nor the disk itself.

/** The faces, a closed list: anything else reads as `rest`. */
const TRAY_FACES = Object.freeze(["rest", "done", "notdone", "needs", "mic"]);

/** What each face's tooltip says after the app's name; `rest` says the name alone.
 *  Main-process copy, so English only (website/docs/i18n-catalog.md, "Scope"). */
const TOOLTIP_WORDS = Object.freeze({
  rest: "",
  done: "Done",
  notdone: "Not done",
  needs: "Needs you",
  mic: "Microphone on",
});

/** Whether *value* is one of the faces. */
const isTrayFace = (value) => TRAY_FACES.includes(value);

/**
 * The face a state report names: *value* when it is one of the faces, else
 * `rest`. Pure.
 *
 * @param {unknown} value
 * @returns {string}
 */
function reportedTrayFace(value) {
  return isTrayFace(value) ? value : "rest";
}

/** The tooltip for *face*: the app's name, then the face's words. Pure. */
function trayFaceTooltip(appName, face) {
  const words = TOOLTIP_WORDS[isTrayFace(face) ? face : "rest"];
  return words ? `${appName}: ${words}` : appName;
}

/** The template image's file name for *face*, beside main.js: `rest` is the
 *  item's own image. Pure. */
const trayFaceFile = (face) => (face === "rest" ? "trayTemplate.png" : `agent-${face}Template.png`);

/**
 * @param {object} deps
 * @param {() => (object|null)} deps.getTray the menu bar item, or null
 *   while it is off (window-lifecycle.js `getTray`)
 * @param {{ createFromPath: Function }} deps.nativeImage Electron's
 * @param {string} deps.dir the directory the images are in: main.js's own
 * @param {string} deps.platform `process.platform`
 * @param {string} [deps.appName] the name the tooltip starts with (`app.name`)
 * @param {(line: string) => void} [deps.log]
 * @returns {{ apply: (face: unknown) => boolean }}
 */
function createTrayFace({ getTray, nativeImage, dir, platform, appName = "Kiro Crew", log = () => {} }) {
  /** Each face's image, kept once it loaded. */
  const images = new Map();
  /** The tray object and the face last put on it. */
  let shownOn = null;
  let shown = "";

  /** *face*'s image, or null when it did not load: then it is read again
   *  the next time. */
  function imageFor(face) {
    if (images.has(face)) return images.get(face);
    const image = nativeImage.createFromPath(`${dir}/${trayFaceFile(face)}`);
    if (typeof image.isEmpty === "function" && image.isEmpty()) return null;
    image.setTemplateImage(true);
    images.set(face, image);
    return image;
  }

  function trayNow() {
    try {
      const tray = getTray();
      if (!tray || (typeof tray.isDestroyed === "function" && tray.isDestroyed())) return null;
      return tray;
    } catch {
      return null;
    }
  }

  return {
    /**
     * Put *face* on the menu bar item (an unknown face is `rest`). Nothing
     * off macOS, with no item, or when the item already shows it. An image
     * that did not load leaves the item as it is and is not counted as
     * shown, so the next call tries it again. Never throws; returns whether
     * the item changed.
     */
    apply(face) {
      if (platform !== "darwin") return false;
      const next = isTrayFace(face) ? face : "rest";
      const tray = trayNow();
      if (!tray) {
        shownOn = null;
        return false;
      }
      if (tray === shownOn && next === shown) return false;
      try {
        const image = imageFor(next);
        if (!image) {
          log(`desktop agent tray: ${trayFaceFile(next)} did not load`);
          return false;
        }
        tray.setImage(image);
        tray.setToolTip(trayFaceTooltip(appName, next));
      } catch (err) {
        log(`desktop agent tray: face ${next} failed: ${err && err.message}`);
        return false;
      }
      shownOn = tray;
      shown = next;
      return true;
    },
  };
}

module.exports = { createTrayFace, reportedTrayFace, trayFaceTooltip, trayFaceFile, TRAY_FACES };
