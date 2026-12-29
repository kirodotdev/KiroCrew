"use strict";

// The desktop agent's global shortcut.
//
// A global accelerator is exclusive: while this app holds a chord, the app in
// front never sees it. So nothing is registered until the person turns the
// agent on and picks a chord in setup, and the chord is released the moment the
// agent is turned off, the chord changes, the gateway stops being this app's
// own, or the app quits.
//
// The chord is reserved under one owner in shell-shortcut-reservations.js, as
// the summon hotkey and Mochi reserve theirs, so the desktop window host never
// hands it to an app. A chord another shell owner reserves is refused, and so is
// one `globalShortcut.register` cannot take (another program holds it).
//
// Teardown targets only the accelerator this owner registered, never
// `globalShortcut.unregisterAll()`, which would drop the other owners' chords.
// Electron and the registry are injected, so this file loads in plain Node.

/** The one owner name this module reserves its chord under. */
const RESERVATION_OWNER = "shell:desktop-agent";

/** What setup offers prefilled. Shown to the person as Command+Shift+Space. */
const SUGGESTED_HOTKEY = "CommandOrControl+Shift+Space";

/**
 * @param {object} deps
 * @param {{ register: Function, unregister: Function }} deps.globalShortcut
 * @param {{ reserve: Function, isReserved: Function }} deps.reservations
 * @param {(value: unknown) => (string|null)} deps.parseRecordedHotkey the
 *   recorder's own check (global-hotkey.js)
 * @param {() => void} deps.onPress runs on every press of the live chord
 * @param {(line: string) => void} [deps.log]
 */
function createDesktopAgentHotkey({ globalShortcut, reservations, parseRecordedHotkey, onPress, log = () => {} }) {
  /** The accelerator handed to Electron now, or "" when none is. */
  let live = "";

  /**
   * A chord as setup may store it: "" for none, the accelerator when the
   * recorder can produce it (or it is the suggested one), null when refused.
   */
  function parse(value) {
    if (value === SUGGESTED_HOTKEY) return value;
    let parsed = null;
    try {
      parsed = parseRecordedHotkey(value);
    } catch {
      parsed = null;
    }
    return typeof parsed === "string" ? parsed : null;
  }

  function reserve(accelerator) {
    try {
      reservations.reserve(RESERVATION_OWNER, accelerator ? [accelerator] : []);
    } catch (err) {
      log(`desktop agent hotkey: reserve failed: ${err && err.message}`);
    }
  }

  /** Another shell owner keeps this chord. A failed read counts as taken. */
  function reservedByAnother(accelerator) {
    try {
      return reservations.isReserved(accelerator, "", { except: RESERVATION_OWNER }) === true;
    } catch {
      return true;
    }
  }

  function release() {
    if (live) {
      try {
        globalShortcut.unregister(live);
      } catch {
        /* not registered or rejected: nothing to undo */
      }
    }
    live = "";
  }

  function tryRegister(accelerator) {
    try {
      const ok = globalShortcut.register(accelerator, () => {
        try {
          onPress();
        } catch (err) {
          log(`desktop agent hotkey: press handler threw: ${err && err.message}`);
        }
      });
      if (ok !== true) log(`desktop agent hotkey: ${accelerator} is held by another program`);
      return ok === true;
    } catch (err) {
      log(`desktop agent hotkey: error registering ${accelerator}: ${err && err.message}`);
      return false;
    }
  }

  /**
   * Make what is registered match `{ configured, active }`.
   *
   * `configured` is the chord the stored settings name ("" when the agent is
   * off or has no chord): it is reserved whether or not it is held, so an app
   * cannot take it while it is released. `active` says whether to hold it now.
   * A new chord is checked against the other owners and against Electron;
   * when either refuses, the previous chord is put back as it was.
   *
   * @param {{ configured: string, active: boolean, previous?: string }} want
   *   `previous` is the chord configured before this change, restored on a refusal;
   *   the same chord keeps its reservation when it could not be registered
   * @returns {"" | "reserved" | "unavailable"}
   */
  function apply({ configured, active, previous = live }) {
    if (!configured || !active) {
      release();
      reserve(configured);
      return "";
    }
    if (live === configured) {
      reserve(configured);
      return "";
    }
    if (reservedByAnother(configured)) return "reserved";
    const restore = previous;
    release();
    reserve(configured);
    if (tryRegister(configured)) {
      live = configured;
      return "";
    }
    reserve(restore);
    if (restore && restore !== configured && tryRegister(restore)) live = restore;
    return "unavailable";
  }

  return {
    parse,
    apply,
    release,
    /** Release the chord and its reservation, for the app's quit. */
    dispose() {
      release();
      reserve("");
    },
    /** The accelerator registered now ("" when none is). */
    live: () => live,
  };
}

module.exports = { createDesktopAgentHotkey, RESERVATION_OWNER, SUGGESTED_HOTKEY };
