"use strict";

// Asking macOS for Computer Use's two grants, Accessibility and Screen
// Recording, from a setup click, and reading this app's own readings of them.
//
// macOS shows an app one prompt per grant, and a prompt cannot be taken back,
// so only this process asks, never the gateway or anything it starts. The page
// calls one channel with one word and gets one word back. The checks run in
// this order, and the first that fails answers:
//
// 1. The sender is the local dashboard's top document: the registrar's
//    local-dashboard gate, then the main-frame check, since a frame inside the
//    window shares the dashboard's origin. A refusal throws, as it does for
//    every gated channel.
// 2. A real mouse or key input reached that window in the two seconds before
//    the call arrived, timed on the monotonic clock, so a step of the wall
//    clock cannot stretch the window. WebContents `input-event` reports only
//    input the window received from the OS, which page script cannot produce.
//    Otherwise `no_click`.
// 3. This app spawned the gateway, and the kernel names that child as the
//    listener on the launch port. Only then does the gateway run under this
//    app's grant, so the prompt names the app whose grant it uses. Otherwise
//    `not_owner`.
// 4. macOS, and the argument `accessibility` or `screen_recording`. Anything
//    else answers `unsupported`.
// 5. Accessibility: `isTrustedAccessibilityClient(false)` reads true:
//    `already_granted`. Asked once already in this run: `already_asked`.
//    Otherwise `isTrustedAccessibilityClient(true)` raises macOS's own prompt:
//    `asked`.
//    Screen Recording: `getMediaAccessStatus("screen")` reads `granted`:
//    `already_granted`. Asked once already in this run: `already_asked`.
//    Otherwise one `desktopCapturer.getSources` for screens with a zero-size
//    thumbnail, whose result is never read, is the ask: `asked`. No pixels are
//    requested.
// 6. On `asked` and `already_asked`, the grant's System Settings pane opens
//    (the allowlisted URL in external-scheme.js) and the permission guide shows
//    for that grant (runtime/permission-guide/). While it shows, the guide
//    sends the asking document each change in the readings below
//    (`computer-use:grant-changed`). Neither changes the answer.
//
// The reading before the ask comes from this process, which holds the grant,
// never from the gateway's probe child, so a wrong "missing" reading there
// cannot become a prompt for a grant the person already holds.
//
// `computer-use:grant-state` answers the same readings to the setup card, with
// no argument and behind the same top-document gate: `{ accessibility,
// screen_recording }`, each `granted`, `missing` or `unknown`, and Screen
// Recording `restart` once it reads granted after a reading in this run said
// otherwise, since macOS applies that grant only to an app started after it.
// It never prompts. The page reads it when it needs to (a mount, a focus, a
// summon, a `computer-use:grant-changed`), never on a timer: each call runs the
// registrar's gate.

const { EXTERNAL_URLS } = require("./external-scheme");

const CHANNEL = "computer-use:ask-grant";

/** Every answer the channel gives. The page maps each one to its own words. */
const GRANT_ANSWERS = Object.freeze([
  "asked",
  "already_granted",
  "already_asked",
  "not_owner",
  "no_click",
  "unsupported",
]);

const STATE_CHANNEL = "computer-use:grant-state";

/** The grants a click can ask for. */
const GRANTS = Object.freeze(["accessibility", "screen_recording"]);

/** The System Settings pane each grant is turned on in: the allowlisted URLs. */
const PANE_URLS = Object.freeze({
  accessibility: EXTERNAL_URLS[0],
  screen_recording: EXTERNAL_URLS[1],
});

/** The words `computer-use:grant-state` answers for each grant. */
const READ_GRANTED = "granted";
const READ_MISSING = "missing";
const READ_UNKNOWN = "unknown";
/** Screen Recording reads granted, after a reading in this run said otherwise. */
const READ_RESTART = "restart";

/** The Screen Recording ask: screens only, and no thumbnail pixels. */
const SCREEN_ASK = Object.freeze({ types: ["screen"], thumbnailSize: { width: 0, height: 0 } });

/** How recent the window's last real input must be when the call arrives. */
const RECENT_INPUT_MS = 2000;

/** The `input-event` types a click or a key press on a button produces. */
const PRESS_INPUT_TYPES = new Set(["mouseDown", "mouseUp", "rawKeyDown", "keyDown", "keyUp"]);

/**
 * Watch every WebContents for real input, the evidence a setup click leaves.
 * One watch serves every channel that asks macOS for something only from a
 * click (this one, the desktop agent's microphone step). Create it before the
 * first dashboard window exists, so a window's first click is seen.
 *
 * @param {object} deps
 * @param {{ on: Function }} deps.app emits `web-contents-created`
 * @param {() => number} [deps.now] the monotonic clock in milliseconds, injected
 *   for tests
 * @returns {{ arrival: (webContents: object) => { arrived: number, input: (number|undefined) } }}
 *   `arrival` is read the moment a call arrives, before any await, so an input
 *   during the awaits says nothing about what made the call.
 */
function watchRealInput({ app, now = () => performance.now() }) {
  const lastInput = new WeakMap();
  const watched = new WeakSet();
  const watchInput = (webContents) => {
    if (!webContents || watched.has(webContents)) return;
    watched.add(webContents);
    webContents.on("input-event", (_event, input) => {
      if (input && PRESS_INPUT_TYPES.has(input.type)) lastInput.set(webContents, now());
    });
  };
  app.on("web-contents-created", (_event, webContents) => watchInput(webContents));
  return {
    arrival: (webContents) => ({
      arrived: now(),
      input: webContents && typeof webContents === "object" ? lastInput.get(webContents) : undefined,
    }),
  };
}

/** A press in the two seconds before the call arrived, never after it. */
function pressedJustBefore({ arrived, input }) {
  if (input === undefined) return false;
  const gap = arrived - input;
  return gap >= 0 && gap <= RECENT_INPUT_MS;
}

/**
 * This app spawned the gateway, and the kernel names that child as the
 * listener on the launch port. Anything unreadable answers false.
 *
 * @param {() => string} getGatewayOwnership
 * @param {() => Promise<boolean>} ownsLocalListener
 * @returns {Promise<boolean>}
 */
async function ownsSpawnedGateway(getGatewayOwnership, ownsLocalListener) {
  try {
    return getGatewayOwnership() === "spawned" && (await ownsLocalListener()) === true;
  } catch {
    return false;
  }
}

/**
 * This process's own readings of the two grants. Never prompts, never throws.
 *
 * @param {object} deps
 * @param {{ isTrustedAccessibilityClient: (prompt: boolean) => boolean,
 *   getMediaAccessStatus: (type: string) => string }} deps.systemPreferences
 * @param {string} deps.platform `process.platform`
 * @returns {{ accessibilityGranted: () => (boolean|null),
 *   screenRecordingGranted: () => (boolean|null),
 *   state: () => { accessibility: string, screen_recording: string } }}
 *   `null` where the reading failed.
 */
function createGrantReadings({ systemPreferences, platform }) {
  // A reading in this run that said Screen Recording is not on: a later
  // `granted` then waits for a relaunch.
  let screenSawMissing = false;

  const accessibilityGranted = () => {
    if (platform !== "darwin") return null;
    try {
      return systemPreferences.isTrustedAccessibilityClient(false) === true;
    } catch {
      return null;
    }
  };
  const screenRecordingGranted = () => {
    if (platform !== "darwin") return null;
    let status;
    try {
      status = systemPreferences.getMediaAccessStatus("screen");
    } catch {
      return null;
    }
    if (status === "granted") return true;
    if (status === "unknown" || typeof status !== "string") return null;
    screenSawMissing = true;
    return false;
  };
  const word = (granted) => {
    if (granted === null) return READ_UNKNOWN;
    return granted ? READ_GRANTED : READ_MISSING;
  };

  return {
    accessibilityGranted,
    screenRecordingGranted,
    state() {
      const screen = screenRecordingGranted();
      return {
        accessibility: word(accessibilityGranted()),
        screen_recording: screen === true && screenSawMissing ? READ_RESTART : word(screen),
      };
    },
  };
}

/** The top document of the local dashboard, or a throw, as every gated channel does. */
async function assertTopDocument(event, assertLocalDashboard, channel) {
  await assertLocalDashboard(event, channel);
  if (!event.senderFrame || event.senderFrame !== event.sender.mainFrame) {
    throw new Error(`${channel} is restricted to the local dashboard`);
  }
}

/** A promise's outcome, dropped unread. */
const DROP = () => {};

/**
 * Register the `computer-use:ask-grant` handler, and start watching every
 * WebContents for real input. Call it before the first dashboard window exists,
 * so a window's first click is seen.
 *
 * @param {object} deps
 * @param {{ handle: Function }} deps.ipcMain
 * @param {{ on: Function }} deps.app emits `web-contents-created`
 * @param {(event: object, channel: string) => Promise<void>} deps.assertLocalDashboard
 *   the registrar's local-dashboard gate; it throws for any other sender
 * @param {() => string} deps.getGatewayOwnership the supervisor's ownership state
 * @param {() => Promise<boolean>} deps.ownsLocalListener the kernel names this
 *   app's own gateway child as the launch port's listener
 * @param {{ isTrustedAccessibilityClient: (prompt: boolean) => boolean,
 *   getMediaAccessStatus: (type: string) => string }} deps.systemPreferences
 * @param {{ getSources: (options: object) => Promise<unknown> }} [deps.desktopCapturer]
 *   main's own; called only for a Screen Recording ask
 * @param {string} deps.platform `process.platform`
 * @param {ReturnType<typeof createGrantReadings>} [deps.readings] shared with
 *   the permission guide; one of its own otherwise
 * @param {(url: string) => void} [deps.openPane] hands a pane URL to the OS
 * @param {(grant: string, asker: object) => void} [deps.showGuide] the permission
 *   guide, told the WebContents that asked
 * @param {(line: string) => void} [deps.log]
 * @param {() => number} [deps.now] the monotonic clock in milliseconds, injected
 *   for tests
 * @param {ReturnType<typeof watchRealInput>} [deps.inputWatch] a watch shared
 *   with other channels; one of its own is made from `app` and `now` otherwise
 */
function registerComputerUseGrant({
  ipcMain,
  app,
  assertLocalDashboard,
  getGatewayOwnership,
  ownsLocalListener,
  systemPreferences,
  desktopCapturer,
  platform,
  readings = createGrantReadings({ systemPreferences, platform }),
  openPane = () => {},
  showGuide = () => {},
  log = () => {},
  now = () => performance.now(),
  inputWatch = watchRealInput({ app, now }),
}) {
  const asked = new Set();

  const askAccessibility = () => {
    const trusted = readings.accessibilityGranted();
    if (trusted === null) return "unsupported";
    if (trusted) return "already_granted";
    if (asked.has("accessibility")) return "already_asked";
    // Marked before the call, so no second call in this run can ask again.
    asked.add("accessibility");
    try {
      systemPreferences.isTrustedAccessibilityClient(true);
    } catch {
      return "unsupported";
    }
    return "asked";
  };

  const askScreenRecording = () => {
    const granted = readings.screenRecordingGranted();
    if (granted === null) return "unsupported";
    if (granted) return "already_granted";
    if (asked.has("screen_recording")) return "already_asked";
    // Marked before the call, as for Accessibility.
    asked.add("screen_recording");
    try {
      // The enumeration is the ask. Its answer is not waited for and never read.
      const pending = desktopCapturer.getSources(SCREEN_ASK);
      if (pending && typeof pending.then === "function") pending.then(DROP, DROP);
    } catch {
      return "unsupported";
    }
    return "asked";
  };

  /** The grant's pane and the guide, after macOS asked now or earlier in this run. */
  const guide = (grant, asker) => {
    try {
      openPane(PANE_URLS[grant]);
    } catch (err) {
      log(`computer use grant: pane failed: ${err && err.message}`);
    }
    try {
      showGuide(grant, asker);
    } catch (err) {
      log(`computer use grant: guide failed: ${err && err.message}`);
    }
  };

  const answer = async (event, grant) => {
    // Read on arrival: an input during the awaits below says nothing about
    // what made this call.
    const arrival = inputWatch.arrival(event.sender);
    await assertTopDocument(event, assertLocalDashboard, CHANNEL);
    if (!pressedJustBefore(arrival)) return "no_click";
    if (!(await ownsSpawnedGateway(getGatewayOwnership, ownsLocalListener))) return "not_owner";
    if (platform !== "darwin" || !GRANTS.includes(grant)) return "unsupported";
    const code = grant === "accessibility" ? askAccessibility() : askScreenRecording();
    if (code === "asked" || code === "already_asked") guide(grant, event.sender);
    return code;
  };

  // The literal, not CHANNEL: the channel-owner contract test reads it here.
  ipcMain.handle("computer-use:ask-grant", async (event, grant) => {
    const code = await answer(event, grant);
    log(`computer use grant: ${code}`);
    return code;
  });

  // Read-only: this process's readings, for the setup card's rows.
  ipcMain.handle("computer-use:grant-state", async (event) => {
    await assertTopDocument(event, assertLocalDashboard, STATE_CHANNEL);
    return readings.state();
  });
}

module.exports = {
  registerComputerUseGrant,
  createGrantReadings,
  watchRealInput,
  pressedJustBefore,
  ownsSpawnedGateway,
  CHANNEL,
  STATE_CHANNEL,
  GRANTS,
  GRANT_ANSWERS,
  PANE_URLS,
  RECENT_INPUT_MS,
  SCREEN_ASK,
};
