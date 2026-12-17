"use strict";

// Asking macOS for Computer Use's Accessibility grant, from a setup click.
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
// 4. macOS, and the argument `accessibility`. Anything else answers
//    `unsupported`, `screen_recording` included.
// 5. `isTrustedAccessibilityClient(false)` reads true: `already_granted`.
//    Asked once already in this run: `already_asked`. Otherwise
//    `isTrustedAccessibilityClient(true)` raises macOS's own prompt: `asked`.
//
// The reading before the ask comes from this process, which holds the grant,
// never from the gateway's probe child, so a wrong "missing" reading there
// cannot become a prompt for a grant the person already holds.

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
 * @param {{ isTrustedAccessibilityClient: (prompt: boolean) => boolean }} deps.systemPreferences
 * @param {string} deps.platform `process.platform`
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
  platform,
  log = () => {},
  now = () => performance.now(),
  inputWatch = watchRealInput({ app, now }),
}) {
  const asked = new Set();

  const askAccessibility = () => {
    let trusted;
    try {
      trusted = systemPreferences.isTrustedAccessibilityClient(false) === true;
    } catch {
      return "unsupported";
    }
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

  const answer = async (event, grant) => {
    // Read on arrival: an input during the awaits below says nothing about
    // what made this call.
    const arrival = inputWatch.arrival(event.sender);
    await assertLocalDashboard(event, CHANNEL);
    if (!event.senderFrame || event.senderFrame !== event.sender.mainFrame) {
      throw new Error(`${CHANNEL} is restricted to the local dashboard`);
    }
    if (!pressedJustBefore(arrival)) return "no_click";
    if (!(await ownsSpawnedGateway(getGatewayOwnership, ownsLocalListener))) return "not_owner";
    if (platform !== "darwin" || grant !== "accessibility") return "unsupported";
    return askAccessibility();
  };

  // The literal, not CHANNEL: the channel-owner contract test reads it here.
  ipcMain.handle("computer-use:ask-grant", async (event, grant) => {
    const code = await answer(event, grant);
    log(`computer use grant: ${code}`);
    return code;
  });
}

module.exports = {
  registerComputerUseGrant,
  watchRealInput,
  pressedJustBefore,
  ownsSpawnedGateway,
  CHANNEL,
  GRANT_ANSWERS,
  RECENT_INPUT_MS,
};
