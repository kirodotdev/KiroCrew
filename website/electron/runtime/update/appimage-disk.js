// electron-updater puts an AppImage update in by deleting the running file, moving the
// download to its place (`mv -f`) and starting it (AppImageUpdater.doInstall). It has none of
// it written to the disk. The new name can be there minutes before the bytes, so a power cut
// in between leaves a piece of the new AppImage and no old one: no app at all.

const childProcess = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

async function sync(target) {
  const handle = await fs.promises.open(target, "r");
  try {
    await handle.sync();
  } finally {
    await handle.close();
  }
}

/**
 * Write the downloaded AppImage, and the folder entry that names it, to the disk. The lane
 * waits for this before it offers the restart, so that nobody waits at the restart: the move
 * then only changes names. Never rejects. A disk that refuses costs the protection, not the
 * update.
 */
async function downloadToDisk(file, log) {
  const started = Date.now();
  try {
    await sync(file);
    await sync(path.dirname(file));
    log.info(`[update] the new AppImage is on the disk (${Date.now() - started} ms)`);
  } catch (err) {
    log.warn("[update] could not write the new AppImage to the disk, so a power cut soon after the update can damage it", err);
  }
}

/**
 * After the move. Between two file systems `mv` copies the file and deletes the download, and
 * that copy has to get to the disk too. The app is quitting, so a process that outlives it
 * waits for that. On one file system there is nothing left to write.
 */
function movedToDisk(file, appImagePath, log) {
  try {
    const folder = path.dirname(appImagePath);
    if (fs.statSync(path.dirname(file)).dev === fs.statSync(folder).dev) return;
    const child = childProcess.spawn("sync", ["-f", folder], { detached: true, stdio: "ignore" });
    child.once("error", (err) => log.warn("[update] could not write the moved AppImage to the disk", err));
    child.unref();
  } catch (err) {
    log.warn("[update] could not write the moved AppImage to the disk", err);
  }
}

module.exports = { downloadToDisk, movedToDisk };
