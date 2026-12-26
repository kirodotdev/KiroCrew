"use strict";

// Which app is in front, for the panel a `kirocrew://ask` shows (index.js
// `ask`). A cold launch can show the panel many seconds after the Ask click;
// when the person has brought another app to the front by then, the panel
// shows without the keys, so what they type keeps going to that app. macOS's
// own lsappinfo names the front app by its LaunchServices ASN, one per running
// app. Off macOS, or when the read fails, the answer is null, which counts as
// a changed front.

const childProcess = require("node:child_process");

const LSAPPINFO = "/usr/bin/lsappinfo";
const READ_TIMEOUT_MS = 2000;

/**
 * The front app's ASN ("ASN:0x0-0x1a2b3c:"), or null.
 *
 * @param {object} [deps]
 * @param {string} [deps.platform] `process.platform`
 * @param {Function} [deps.execFile] `child_process.execFile`, injected for tests
 * @returns {Promise<string|null>} never rejects
 */
function readFrontApp({ platform = process.platform, execFile = childProcess.execFile } = {}) {
  if (platform !== "darwin") return Promise.resolve(null);
  return new Promise((resolve) => {
    try {
      execFile(LSAPPINFO, ["front"], { encoding: "utf8", timeout: READ_TIMEOUT_MS }, (err, stdout) => {
        const asn = err ? "" : String(stdout || "").trim();
        resolve(asn.startsWith("ASN:") ? asn : null);
      });
    } catch {
      resolve(null);
    }
  });
}

/**
 * Whether the app in front when the request arrived is the one in front now.
 * Either read missing or failed answers false.
 *
 * @param {Promise<string|null>|string|null|undefined} atRequest
 * @param {Promise<string|null>|string|null} now
 * @returns {Promise<boolean>} never rejects
 */
async function sameFrontApp(atRequest, now) {
  try {
    const [before, after] = await Promise.all([atRequest, now]);
    return typeof before === "string" && before !== "" && before === after;
  } catch {
    return false;
  }
}

module.exports = { readFrontApp, sameFrontApp };
