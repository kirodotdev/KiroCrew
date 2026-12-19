"use strict";

/**
 * A macOS update that did not come in, tried again at the next start.
 *
 * On macOS the app quits before Squirrel's ShipIt swaps the bundle, so for
 * several seconds there is no window and no Dock icon. A person who opens the
 * app then starts the OLD bundle; ShipIt finds it running, cancels with
 * "App Still Running Error" (Code=-9) and relaunches nothing (Squirrel.Mac
 * SQRLInstaller.m, ShipIt-main.m). The person is left on the old version with
 * no error.
 *
 * So the feed lane records "installing <to> from <from>" just before it hands
 * the update to Squirrel (noteInstall). At the next start, a record whose
 * `from` is still the running version means that install did not land: the
 * install window opens and the same build is installed again from the
 * electron-updater cache (retryAtStart), before the gateway or the main window
 * start. A start on any other version clears the record.
 *
 * Two retries at most (MAX_START_RETRIES), and none when the cached file is
 * gone. After that the record is dropped and Settings > About says the update
 * did not install (failedTarget), with an Install again button that runs a check.
 * A policy provider or a gateway that may still be running defers the retry
 * without spending a try.
 */

const RECORD_KEY = "macInstallRecord";
const FAILED_KEY = "macInstallRetryFailed";
// Each retry keeps the person behind the install window for about a minute, and
// a second open during the first retry is still covered by the second.
const MAX_START_RETRIES = 2;
// Guards a hang, not a size: a feed that never answers would otherwise keep the
// install window up with no dashboard behind it. Past this the old version
// starts and About says the update did not install. A cache hit takes seconds.
const RETRY_DEADLINE_MS = 3 * 60 * 1000;
const DOWNLOAD_POLL_MS = 500;

function readRecord(store) {
  let rec = null;
  try { rec = store.get(RECORD_KEY, null); } catch { rec = null; }
  if (!rec || typeof rec !== "object" || typeof rec.from !== "string" || typeof rec.to !== "string") return null;
  return rec;
}

/**
 * Record the install the feed lane is about to hand to Squirrel. A record for
 * the same from/to keeps its retry count, so a retry that is itself cut short
 * still counts toward the cap.
 */
function noteInstall(store, { from, to, file = null }) {
  if (typeof from !== "string" || !from || typeof to !== "string" || !to || from === to) return;
  const prev = readRecord(store);
  const tries = prev && prev.from === from && prev.to === to && Number.isInteger(prev.tries) ? prev.tries : 0;
  store.set(RECORD_KEY, { from, to, file: typeof file === "string" ? file : null, tries });
  store.set(FAILED_KEY, null);
}

function giveUp(store, rec, log, why) {
  store.set(RECORD_KEY, null);
  store.set(FAILED_KEY, { from: rec.from, to: rec.to });
  log.error(`[update] ${rec.to} did not install and is not tried again at start: ${why}`);
  return { action: "gave-up", to: rec.to };
}

/**
 * Decide at start what to do with the last install. Spends one retry when it
 * says "retry".
 *
 * @returns {{action: "none"} | {action: "retry", to: string} | {action: "deferred", to: string} | {action: "gave-up", to: string}}
 */
function planAtStart({ store, currentVersion, fileExists, governance = "ungoverned", gatewayRunning = false, log = console }) {
  const rec = readRecord(store);
  if (!rec) return { action: "none" };
  if (currentVersion !== rec.from) {
    store.set(RECORD_KEY, null);
    return { action: "none" };
  }
  // A policy provider owns updates here, or the policy cannot be read: the feed
  // lane must not install. The record and its count stay for a later start.
  if (governance !== "ungoverned") {
    log.info(`[update] ${rec.to} did not install; not tried again at start: updates may be owned by a policy provider`);
    return { action: "deferred", to: rec.to };
  }
  // A gateway from this bundle (or one this app cannot identify) is still up:
  // ShipIt must not swap the files under it. Tried again at a later start.
  if (gatewayRunning) {
    log.info(`[update] ${rec.to} did not install; not tried again at start: a gateway may still be running`);
    return { action: "deferred", to: rec.to };
  }
  if (!rec.file || !fileExists(rec.file)) return giveUp(store, rec, log, "the downloaded update is no longer on disk");
  const tries = Number.isInteger(rec.tries) ? rec.tries : 0;
  if (tries >= MAX_START_RETRIES) return giveUp(store, rec, log, `already tried ${tries} times at start`);
  store.set(RECORD_KEY, { ...rec, tries: tries + 1 });
  log.info(`[update] ${rec.to} did not install (still ${currentVersion}); installing it again (try ${tries + 1} of ${MAX_START_RETRIES})`);
  return { action: "retry", to: rec.to };
}

/**
 * Install the recorded build again through the feed lane: check, download
 * (a cache hit for the same build), arm, then the lane's own Restart now, whose
 * quit installs it and relaunches the app.
 *
 * Never rejects. "relaunching" means the quit is under way and the caller must
 * not start the rest of the app; "failed" means the old version starts and the
 * failure is recorded for About.
 */
async function retryAtStart({
  lane,
  store,
  to,
  log = console,
  deadlineMs = RETRY_DEADLINE_MS,
  now = () => Date.now(),
  sleep = (ms) => new Promise((resolve) => { const t = setTimeout(resolve, ms); if (t && t.unref) t.unref(); }),
}) {
  const deadline = now() + deadlineMs;
  const fail = (why) => {
    log.error(`[update] installing ${to} again at start failed: ${why}`);
    const rec = readRecord(store);
    if (rec) {
      store.set(RECORD_KEY, null);
      store.set(FAILED_KEY, { from: rec.from, to: rec.to });
    }
    return "failed";
  };
  const left = () => Math.max(0, deadline - now());
  const bounded = (promise) => Promise.race([
    Promise.resolve(promise),
    new Promise((resolve) => { sleep(left()).then(() => resolve("timeout")); }),
  ]);
  try {
    if (await bounded(lane.check()) === "timeout") return fail("the update check did not answer");
    if (await bounded(lane.download()) === "timeout") return fail("the download did not finish");
    // An automatic download the check started answers download() at once.
    while (!lane.pendingVersion() && lane.flags().downloading && left() > 0) await sleep(DOWNLOAD_POLL_MS);
    if (!lane.pendingVersion()) return fail("the feed did not offer an update to install");
    if (await bounded(lane.install()) === "timeout") return fail("arming the update did not finish");
    lane.relaunch();
    return "relaunching";
  } catch (err) {
    return fail(String((err && err.message) || err));
  }
}

/** The version a start-time retry gave up on, while the app still runs the version it left. */
function failedTarget(store, currentVersion) {
  let rec = null;
  try { rec = store.get(FAILED_KEY, null); } catch { rec = null; }
  if (!rec || typeof rec !== "object" || rec.from !== currentVersion || typeof rec.to !== "string") return "";
  return rec.to;
}

module.exports = {
  RECORD_KEY,
  FAILED_KEY,
  MAX_START_RETRIES,
  RETRY_DEADLINE_MS,
  noteInstall,
  planAtStart,
  retryAtStart,
  failedTarget,
};
