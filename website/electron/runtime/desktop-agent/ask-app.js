"use strict";

// Opening the Ask app (native/ask-app/), the small Mac app nested in this one,
// for Settings' Open button (ipc.js `desktop-agent:open-ask-app`). The Ask app
// is the one .app directly in this app's Contents/Applications, the rule both
// signing lanes sign and verify it by (scripts/mac-sign.js,
// packaging/signing/), so its name, which staging takes from the pack's
// display name, is never computed here. The folder is this app's own bundle,
// never a path from the page, and the app is opened the way a Dock click opens
// it; the Ask app then hands off to the panel over `kirocrew://ask`. Electron
// and the disk come in as callbacks (main.js), so this runs in tests.

const NOT_IN_BUNDLE = "the Ask app is not in this app's bundle";

/**
 * The Ask app nested in *appBundle*: the one entry of its Contents/Applications
 * whose name ends in ".app". A folder that is missing or holds no such entry,
 * or more than one, names no Ask app.
 *
 * @param {string} appBundle this app's .app path (bundle-location.js `appBundlePath`)
 * @param {(dir: string) => string[]} readdir the names in *dir* (`fs.readdirSync`);
 *   a missing folder throws ENOENT, any other error is the caller's
 * @returns {{ path: string, refusal: string }} the Ask app's path and "", or ""
 *   and why there is none
 */
function findAskApp(appBundle, readdir) {
  if (typeof appBundle !== "string" || !appBundle.startsWith("/") || !appBundle.endsWith(".app")) {
    return { path: "", refusal: "no Ask app path for this app" };
  }
  const dir = `${appBundle}/Contents/Applications`;
  let names;
  try {
    names = readdir(dir);
  } catch (err) {
    if (err && err.code === "ENOENT") return { path: "", refusal: NOT_IN_BUNDLE };
    throw err;
  }
  const apps = names.filter((name) => typeof name === "string" && name.endsWith(".app"));
  if (apps.length === 0) return { path: "", refusal: NOT_IN_BUNDLE };
  if (apps.length > 1) return { path: "", refusal: `this app's bundle holds ${apps.length} apps in Contents/Applications` };
  return { path: `${dir}/${apps[0]}`, refusal: "" };
}

/**
 * @param {object} deps
 * @param {() => string} deps.appBundle this app's .app path, "" when it runs from none
 * @param {(dir: string) => string[]} deps.readdir the names in a folder (`fs.readdirSync`)
 * @param {(target: string) => Promise<string>} deps.openPath Electron's
 *   `shell.openPath`: "" once opened, an error message otherwise
 * @param {(line: string) => void} [deps.log]
 * @returns {{ open: () => Promise<boolean>, present: () => boolean }} `open`
 *   answers whether the Ask app was opened, and never rejects; `present`
 *   whether this app's bundle holds one, and a folder it cannot read holds none
 */
function createAskAppOpener({ appBundle, readdir, openPath, log = () => {} }) {
  async function open() {
    try {
      const found = findAskApp(appBundle(), readdir);
      if (!found.path) {
        log(`desktop agent: ${found.refusal}`);
        return false;
      }
      const error = await openPath(found.path);
      if (error) {
        log(`desktop agent: opening the Ask app failed: ${error}`);
        return false;
      }
      return true;
    } catch (err) {
      log(`desktop agent: opening the Ask app failed: ${err && err.message}`);
      return false;
    }
  }
  function present() {
    try {
      return findAskApp(appBundle(), readdir).path !== "";
    } catch {
      return false;
    }
  }
  return { open, present };
}

module.exports = { findAskApp, createAskAppOpener };
