// The OS-native folder chooser behind `dashboard:pick-folder`. Electron's own
// dialog draws it from the main process, so it spawns nothing and needs no
// sandbox allowance. The local-dashboard gate stays with the channel in
// runtime/ipc/shell.js; this module owns what happens once a window passed it.
"use strict";

const fsPromises = require("fs").promises;
const os = require("os");
const path = require("path");

// Longer than any real folder path on the three desktop platforms; a longer
// string is not a folder anyone typed.
const MAX_START_FOLDER_LENGTH = 4096;

/**
 * The folder the chooser opens in. The renderer suggests one (the folder the
 * picker shows, or the one typed in the field), and that suggestion is trusted
 * no further than this: it must be an absolute path to an existing directory
 * on a local disk. Anything else opens in the home folder.
 *
 * A path that starts with two separators is a network share or a Windows
 * device path (`\\host\share`, `//host/share`, `\\?\`, `\\.\`). It is refused
 * before any stat, because looking one up makes Windows connect to that host
 * and offer it the user's sign-in.
 *
 * A folder that passes is returned as the exact trimmed string that stat
 * checked, not normalized: stat follows a symlink before it applies `..`,
 * while path.resolve drops `..` by text, so a normalized path could name a
 * different folder than the one checked.
 *
 * @param {unknown} suggested what the renderer sent
 * @param {{stat?: (p: string) => Promise<{isDirectory: () => boolean}>, homedir?: () => string, isAbsolute?: (p: string) => boolean}} [deps]
 * @returns {Promise<string>}
 */
async function resolvePickStartFolder(
  suggested,
  { stat = fsPromises.stat, homedir = os.homedir, isAbsolute = path.isAbsolute } = {},
) {
  const home = homedir();
  if (typeof suggested !== "string") return home;
  const candidate = suggested.trim();
  if (
    candidate === ""
    || candidate.length > MAX_START_FOLDER_LENGTH
    || candidate.includes("\0")
    || /^[\\/]{2}/.test(candidate)
    || !isAbsolute(candidate)
  ) {
    return home;
  }
  try {
    const info = await stat(candidate);
    return info && info.isDirectory() ? candidate : home;
  } catch {
    return home;
  }
}

/**
 * Build the pick for one shell. `pick(sender, suggested)` opens one chooser
 * parented to the sender's window and answers the one absolute folder the user
 * chose, or null for a cancel or a malformed result. A second pick while a
 * chooser is open answers null instead of stacking another dialog. A dialog
 * that fails to open rejects, so the picker can tell the user instead of
 * reading it as a cancel. The properties are fixed here: the renderer can
 * suggest where the chooser starts, never what it may return. The chosen path
 * is never logged.
 */
function createFolderPicker({ dialog, windowForWebContents, log = () => {}, stat, homedir } = {}) {
  let open = false;
  return async function pick(sender, suggested) {
    if (open) return null;
    open = true;
    try {
      const owner = windowForWebContents(sender);
      const parent = owner && !(typeof owner.isDestroyed === "function" && owner.isDestroyed())
        ? owner
        : null;
      const options = {
        properties: ["openDirectory"],
        defaultPath: await resolvePickStartFolder(suggested, { stat, homedir }),
      };
      let result;
      try {
        result = parent
          ? await dialog.showOpenDialog(parent, options)
          : await dialog.showOpenDialog(options);
      } catch (e) {
        log(`dashboard:pick-folder failed: ${e && e.message}`);
        throw new Error("dashboard:pick-folder could not open the folder dialog");
      }
      if (!result || result.canceled || !Array.isArray(result.filePaths)) return null;
      const picked = result.filePaths[0];
      if (typeof picked !== "string" || !path.isAbsolute(picked)) return null;
      return picked;
    } finally {
      open = false;
    }
  };
}

module.exports = { createFolderPicker, resolvePickStartFolder };
