"use strict";
//
// Whether the desktop pets' full-display overlay windows are hidden from screen
// capture (screenshots, recordings, screen sharing). On by default. Some macOS
// display setups do not draw a capture-protected window at all, so turning this
// off is how the user gets the pet back there. The overlays themselves belong to
// the apps that draw them; this module only keeps the choice and hands it to
// `apply`.

/** electron-store key holding the user's choice. */
const PET_CONTENT_PROTECTION_KEY = "petContentProtection";

/**
 * The main process's side of the setting: the Settings facade, applied to the
 * overlays at creation and on every change.
 *
 * Only an exact `false` turns protection off, so a missing or hand-edited value
 * keeps the default.
 *
 * @param {{
 *   store: {get: (key: string) => unknown, set: (key: string, value: unknown) => void},
 *   apply: (on: boolean) => void,
 *   log: (line: string) => void,
 * }} o
 */
function createPetContentProtection({ store, apply, log }) {
  const get = () => store.get(PET_CONTENT_PROTECTION_KEY) !== false;
  apply(get());
  return {
    get,
    set(on) {
      const next = on !== false;
      // electron-store rewrites the whole file on every set; skip a no-op.
      if (store.get(PET_CONTENT_PROTECTION_KEY) !== next) store.set(PET_CONTENT_PROTECTION_KEY, next);
      apply(next);
      log(`petContentProtection set to ${next}`);
      return next;
    },
  };
}

module.exports = {
  PET_CONTENT_PROTECTION_KEY,
  createPetContentProtection,
};
