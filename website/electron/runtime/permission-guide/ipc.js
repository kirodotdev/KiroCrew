"use strict";

// The permission guide's six channels. The first four answer the guide's own
// top document only:
//
// - `permission-guide:drag` (send): the tile's `dragstart`. Main starts the
//   drag of its own bundle (`drag`), never a file the page names. No argument.
// - `permission-guide:tile` (invoke): the tile's name and icon, `{ name, icon }`
//   with the icon as a data URL, or null. No argument.
// - `permission-guide:close` (send): the close button. No argument.
// - `permission-guide:handoff` (invoke): the guide's "Ask the agent". Its one
//   argument is the prompts the page staged, a list of 1 to
//   `MAX_HANDOFF_PROMPTS` strings of 1 to `MAX_HANDOFF_PROMPT_CHARS`
//   characters; `handoff` sends them to the main window's chat, which never
//   sends them, and answers whether that window staged them. Anything else
//   answers false.
//
// A call from any other sender, a frame inside the guide included, does
// nothing and answers null (false for the hand-off).
//
// The last two answer the main window's top document on the dashboard only
// (`fromMainWindow`), and do nothing for any other sender:
//
// - `permission-guide:handoff-take` (invoke): the request id main sent with the
//   prompts, before that window asks its page to be left. Answers true only
//   while that request is the one main waits on, within its time (`handoffTaken`);
//   anything else answers false.
// - `permission-guide:handoff-answer` (send): that request id and whether that
//   window staged the prompts, `true` only.

const DRAG_CHANNEL = "permission-guide:drag";
const TILE_CHANNEL = "permission-guide:tile";
const CLOSE_CHANNEL = "permission-guide:close";
const HANDOFF_CHANNEL = "permission-guide:handoff";
const HANDOFF_TAKE_CHANNEL = "permission-guide:handoff-take";
const HANDOFF_ANSWER_CHANNEL = "permission-guide:handoff-answer";

/** The most prompts one hand-off carries: each click of the guide's "Ask the agent" stages one. */
const MAX_HANDOFF_PROMPTS = 8;
/** The longest prompt one hand-off carries: an error report with its stack fits well inside. */
const MAX_HANDOFF_PROMPT_CHARS = 64 * 1024;

/** `value` when it is a list of prompts a hand-off may carry, else null. Pure. */
function handoffPrompts(value) {
  if (!Array.isArray(value) || value.length < 1 || value.length > MAX_HANDOFF_PROMPTS) return null;
  const fits = (prompt) => typeof prompt === "string" && prompt.length > 0 && prompt.length <= MAX_HANDOFF_PROMPT_CHARS;
  return value.every(fits) ? [...value] : null;
}

/**
 * @param {object} deps
 * @param {{ on: Function, handle: Function }} deps.ipcMain
 * @param {(webContents: object) => boolean} deps.isGuideContents
 * @param {(webContents: object) => void} deps.drag starts the bundle's drag from `webContents`
 * @param {() => Promise<object|null>} deps.tile
 * @param {() => void} deps.close
 * @param {(prompts: string[]) => Promise<boolean>} deps.handoff sends `prompts` to the main
 *   window's chat and resolves whether that window staged them
 * @param {(event: object) => boolean} deps.fromMainWindow the main window's top document sent `event`
 * @param {(id: string) => boolean} deps.handoffTaken that window takes `id` up: whether it may
 * @param {(id: string, staged: boolean) => void} deps.handoffAnswered that window's answer for `id`
 * @param {(line: string) => void} [deps.log]
 */
function registerPermissionGuideIpc({
  ipcMain,
  isGuideContents,
  drag,
  tile,
  close,
  handoff,
  fromMainWindow,
  handoffTaken,
  handoffAnswered,
  log = () => {},
}) {
  const fromGuide = (event) => {
    const sender = event && event.sender;
    if (!sender || !isGuideContents(sender)) return false;
    return Boolean(event.senderFrame) && event.senderFrame === sender.mainFrame;
  };
  const refused = (channel) => log(`permission guide: ${channel} refused for a sender that is not the guide`);

  ipcMain.on("permission-guide:drag", (event) => {
    if (!fromGuide(event)) return refused(DRAG_CHANNEL);
    try {
      drag(event.sender);
    } catch (err) {
      log(`permission guide: drag failed: ${err && err.message}`);
    }
  });
  ipcMain.handle("permission-guide:tile", async (event) => {
    if (!fromGuide(event)) {
      refused(TILE_CHANNEL);
      return null;
    }
    try {
      return await tile();
    } catch (err) {
      log(`permission guide: tile failed: ${err && err.message}`);
      return null;
    }
  });
  ipcMain.on("permission-guide:close", (event) => {
    if (!fromGuide(event)) return refused(CLOSE_CHANNEL);
    close();
  });
  ipcMain.handle("permission-guide:handoff", async (event, value) => {
    if (!fromGuide(event)) {
      refused(HANDOFF_CHANNEL);
      return false;
    }
    const prompts = handoffPrompts(value);
    if (!prompts) {
      log("permission guide: hand-off refused: not a list of prompts");
      return false;
    }
    try {
      return (await handoff(prompts)) === true;
    } catch (err) {
      log(`permission guide: hand-off failed: ${err && err.message}`);
      return false;
    }
  });
  const notMain = (channel) => log(`permission guide: ${channel} refused for a sender that is not the main window`);
  ipcMain.handle("permission-guide:handoff-take", (event, id) => {
    if (!fromMainWindow(event)) {
      notMain(HANDOFF_TAKE_CHANNEL);
      return false;
    }
    return typeof id === "string" && handoffTaken(id) === true;
  });
  ipcMain.on("permission-guide:handoff-answer", (event, id, staged) => {
    if (!fromMainWindow(event)) {
      notMain(HANDOFF_ANSWER_CHANNEL);
      return;
    }
    if (typeof id !== "string") return;
    handoffAnswered(id, staged === true);
  });

  return () => {
    for (const channel of [DRAG_CHANNEL, CLOSE_CHANNEL, HANDOFF_ANSWER_CHANNEL]) {
      if (typeof ipcMain.removeAllListeners === "function") ipcMain.removeAllListeners(channel);
    }
    for (const channel of [TILE_CHANNEL, HANDOFF_CHANNEL, HANDOFF_TAKE_CHANNEL]) {
      if (typeof ipcMain.removeHandler === "function") ipcMain.removeHandler(channel);
    }
  };
}

module.exports = {
  registerPermissionGuideIpc,
  handoffPrompts,
  DRAG_CHANNEL,
  TILE_CHANNEL,
  CLOSE_CHANNEL,
  HANDOFF_CHANNEL,
  HANDOFF_TAKE_CHANNEL,
  HANDOFF_ANSWER_CHANNEL,
  MAX_HANDOFF_PROMPTS,
  MAX_HANDOFF_PROMPT_CHARS,
};
