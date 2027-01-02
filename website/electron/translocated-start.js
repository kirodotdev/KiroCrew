"use strict";
//
// translocated-start.js: start the app from Applications when macOS runs a hidden copy of it.
//
// App Translocation shows a quarantined app through a read-only view of its real
// bundle. When that bundle is already in Applications (put there by a terminal or a
// tool, not by Finder), Electron's moveToApplicationsFolder() first puts the app at the
// target into the Trash and then copies from the view, whose source is now gone: the
// app is missing from Applications. So there is nothing to move. The quarantine mark is
// taken off the real bundle, as that call does with the bundle it copied, and the app is
// opened from there.

const childProcess = require("node:child_process");
const { classifyBundleLocation, translocationSource } = require("./bundle-location");

const TIMEOUT_MS = 10000;

/** The real bundle behind the translocated `resourcesPath`, or "" when macOS does not say. */
function readTranslocationSource(resourcesPath, { execFileSync = childProcess.execFileSync } = {}) {
  try {
    return translocationSource(resourcesPath, execFileSync("/sbin/mount", [], { encoding: "utf8", timeout: TIMEOUT_MS }));
  } catch {
    return "";
  }
}

/** Whether `bundle`, a readTranslocationSource() answer, is where a move would put it. */
function isInApplications(bundle) {
  return classifyBundleLocation(bundle + "/", { platform: "darwin" }) === "applications";
}

/**
 * Open `bundle` once this process has ended. Throws, with nothing started, when its
 * quarantine mark stays: macOS would run the hidden copy again.
 */
function openAfterThis(bundle, { execFileSync = childProcess.execFileSync, spawn = childProcess.spawn, pid = process.pid } = {}) {
  execFileSync("/usr/bin/xattr", ["-dr", "com.apple.quarantine", bundle], { stdio: "ignore", timeout: TIMEOUT_MS });
  const wait = 'while kill -0 "$1" 2>/dev/null; do sleep 0.1; done; exec /usr/bin/open -n "$2"';
  const child = spawn("/bin/sh", ["-c", wait, "sh", String(pid), bundle], { detached: true, stdio: "ignore" });
  child.once("error", () => {});
  child.unref();
}

module.exports = { readTranslocationSource, isInApplications, openAfterThis };
