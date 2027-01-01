"use strict";

/**
 * A macOS update that did not come in, tried again at the next start.
 *
 * An update that was not prepared (mac-prepare.js) goes in through Squirrel: the
 * app quits before its ShipIt swaps the bundle, so for
 * several seconds there is no window and no Dock icon. A person who opens the
 * app then starts the OLD bundle; ShipIt finds it running, cancels with
 * "App Still Running Error" (Code=-9) and relaunches nothing (Squirrel.Mac
 * SQRLInstaller.m, ShipIt-main.m). The person is left on the old version with
 * no error. The program that exchanges a prepared update (mac-switch.py) also
 * leaves an app alone that was opened before it.
 *
 * So the feed lane records "installing <to> from <from>" just before it hands
 * the update to either (noteInstall). At the next start, a record whose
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
// starts and About says the update did not install. An update that is here and still
// being unpacked (half a minute, usually) has not failed: past this Squirrel installs it.
const RETRY_DEADLINE_MS = 3 * 60 * 1000;
const DOWNLOAD_POLL_MS = 500;
// win32: by then an installer has ended, one that waits for its unpacking included.
const INSTALLER_LIMIT_MS = 10 * 60 * 1000;

function readRecord(store) {
  let rec = null;
  try { rec = store.get(RECORD_KEY, null); } catch { rec = null; }
  if (!rec || typeof rec !== "object" || typeof rec.from !== "string" || typeof rec.to !== "string") return null;
  return rec;
}

/**
 * Record the install that the feed lane is about to start. A record for
 * the same from/to keeps its retry count, so a retry that is itself cut short
 * still counts toward the cap. It keeps `asked` too: the person chose this build,
 * the overnight switch did not. An overnight (unattended) install records
 * nothing and drops any earlier record: the overnight scheduler owns its own
 * retry, and an old record must not open the install window at night.
 * `waits`: darwin: nothing is installed at this quit, and the version is for the next one.
 */
function noteInstall(store, { from, to, file = null, unattended = false, asked = false, waits = false }, now = Date.now()) {
  if (unattended === true) {
    store.set(RECORD_KEY, null);
    return;
  }
  if (typeof from !== "string" || !from || typeof to !== "string" || !to || from === to) return;
  const last = readRecord(store);
  const prev = last && last.from === from && last.to === to ? last : {};
  const tries = Number.isInteger(prev.tries) ? prev.tries : 0;
  store.set(RECORD_KEY, { from, to, file: typeof file === "string" ? file : null, tries, at: now, asked: asked === true || prev.asked === true, waits: waits === true });
  store.set(FAILED_KEY, null);
}

function giveUp(store, rec, log, why) {
  store.set(RECORD_KEY, null);
  store.set(FAILED_KEY, { from: rec.from, to: rec.to });
  log.error(`[update] ${rec.to} did not install and is not tried again at start: ${why}`);
  return { action: "gave-up", to: rec.to };
}

/**
 * Whether the last install did not land: the app still runs the version it left, and no
 * later quit has it. A record of one that did is dropped. main.js asks first, because what planAtStart()
 * needs to know (a gateway probe, the policy file) would hold up the first start of
 * every update that came in.
 */
function missed(store, currentVersion) {
  const rec = readRecord(store);
  if (!rec) return false;
  if (currentVersion === rec.from) return rec.waits !== true;
  store.set(RECORD_KEY, null);
  return false;
}

/**
 * Decide at start what to do with the last install. Spends one retry when it
 * says "retry".
 *
 * @returns {{action: "none"} | {action: "retry", to: string} | {action: "deferred", to: string} | {action: "gave-up", to: string}}
 */
function planAtStart({ store, currentVersion, fileExists, governance = "ungoverned", gatewayRunning = false, log = console }) {
  if (!missed(store, currentVersion)) return { action: "none" };
  const rec = readRecord(store);
  // A policy provider owns updates here, or the policy cannot be read: the feed
  // lane must not install. The record and its count stay for a later start.
  if (governance !== "ungoverned") {
    log.info(`[update] ${rec.to} did not install; not tried again at start: updates may be owned by a policy provider`);
    return { action: "deferred", to: rec.to };
  }
  // A gateway from this bundle (or one this app cannot identify) is still up:
  // nothing may swap the files under it. Tried again at a later start.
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
 * darwin: the app came back by itself after a plain quit whose update could not go in
 * (opened-behind.js). Nobody waits for it, so no install window opens: the update waits for
 * the next quit.
 */
function leaveForNextQuit(store, log = console) {
  const rec = readRecord(store);
  if (!rec) return;
  store.set(RECORD_KEY, { ...rec, waits: true });
  log.info(`[update] ${rec.to} did not install; it waits for the next quit`);
}

/**
 * Install the recorded build again through the feed lane: check, download
 * (a cache hit for the same build) and unpack, arm, then the lane's own Restart now, whose
 * quit installs it and relaunches the app.
 *
 * Never rejects. "relaunching" means the quit is under way and the caller must
 * not start the rest of the app; "failed" means the old version starts and the
 * failure is recorded for About; "superseded" means the feed now offers another
 * version, so the old version starts and that one waits for the person.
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
    // The person approved `to`. A feed that has moved on is neither downloaded
    // nor installed here: an explicit download would count as their consent,
    // and the next quit would install it. The retry is dropped, this version
    // starts, and the newer build is offered the normal way (no failure
    // notice: nothing failed).
    const superseded = (offered) => {
      log.info(`[update] not installing ${to} again at start: the feed now offers ${offered}, which waits for the person`);
      store.set(RECORD_KEY, null);
      return "superseded";
    };
    if (await bounded(lane.check()) === "timeout") return fail("the update check did not answer");
    const offered = typeof lane.offeredVersion === "function" ? lane.offeredVersion() : null;
    if (offered && offered !== to) return superseded(offered);
    // The usual case: the check found the approved build still staged in the
    // cache, so nothing is downloaded (a download re-checks the feed, and a
    // build published in between would be fetched as if the person asked).
    // shortcut: a build published between the two checks of a cold download is
    // still fetched explicitly; upgrade by giving the lane a download pinned to `to`.
    if (lane.pendingVersion() !== to && await bounded(lane.download()) === "timeout") return fail("the download did not finish");
    // An automatic download the check started answers download() at once, and an update
    // that is here is not pending while it is unpacked.
    while (!lane.pendingVersion() && lane.flags().downloading && left() > 0) await sleep(DOWNLOAD_POLL_MS);
    // The quit below ends an unpacking that still runs, and Squirrel installs the download.
    const staged = lane.pendingVersion({ unpacking: true });
    if (!staged) return fail("the feed did not offer an update to install");
    if (staged !== to) return superseded(staged);
    if (await bounded(lane.install()) === "timeout") return fail("arming the update did not finish");
    lane.relaunch();
    return "relaunching";
  } catch (err) {
    return fail(String((err && err.message) || err));
  }
}

/**
 * At start: forget the last install, unless it failed or waits.
 *
 * One that came in leaves no record, so a person who puts the older version back is
 * not told that it failed. On Windows a person can also open the app while the
 * installer still unpacks. It does not end that app, and leaves the update for the
 * next quit (build/installer-switch.nsh, KiroLeave), so nothing has failed: one the
 * person chose waits, and the lane stages it again (waitsForQuit). The same goes for one
 * whose installer was ended, or left the app closed after it had said why (KiroSayWhy), and
 * for one that a quit left out (feed-lane.js, keepForNextQuit), however late the app is
 * opened after it (`at` is 0 from the first start after an installer on).
 * When one could not go in, the app is started with --updated, by the installer or by the
 * quit that Windows did not start it for, and every start on this version tells so from then on.
 *
 * @returns {boolean} whether this is such a start
 */
function forgetSettled(store, currentVersion, { osPlatform = process.platform, argv = process.argv, now = Date.now() } = {}) {
  const rec = readRecord(store);
  if (!rec) return false;
  // The quit before this start left it out: no installer had it, whatever the restart hands on.
  const leftOut = rec.waits === true && rec.at > 0;
  const failed = !leftOut && argv.includes("--updated");
  const waits = osPlatform === "win32" && !failed && (rec.at > 0 && rec.asked || now - (rec.at || 0) < INSTALLER_LIMIT_MS);
  if (rec.from !== currentVersion || (waits && !rec.asked)) store.set(RECORD_KEY, null);
  // `at` stays for one that was left out: a second restart hands on the same.
  else if (waits || failed) store.set(RECORD_KEY, { ...rec, at: leftOut ? rec.at : 0, waits });
  return failed && rec.from === currentVersion;
}

/**
 * Whether `version` is the update that a person chose and that waits for their next quit.
 * One that nobody chose is fetched again while the switch for it is on.
 */
function waitsForQuit(store, currentVersion, version) {
  const rec = readRecord(store);
  return !!rec && rec.waits === true && rec.asked === true && rec.from === currentVersion && rec.to === version;
}

/**
 * The version that did not install, while the app still runs the version it left.
 *
 * On Windows nothing that failed is tried again at start, so the record itself answers: the
 * installer has ended by then, it puts the old version back when it cannot replace
 * it, and what stopped it (a file held open, no disk space) is most likely still
 * there. Its own account is %LOCALAPPDATA%\kirocrew-desktop-updater\install.log.
 */
function failedTarget(store, currentVersion, osPlatform = process.platform) {
  let rec = null;
  try { rec = store.get(osPlatform === "win32" ? RECORD_KEY : FAILED_KEY, null); } catch { rec = null; }
  if (!rec || typeof rec !== "object" || rec.from !== currentVersion || typeof rec.to !== "string" || rec.waits === true) return "";
  return rec.to;
}

module.exports = {
  RECORD_KEY,
  FAILED_KEY,
  MAX_START_RETRIES,
  RETRY_DEADLINE_MS,
  noteInstall,
  missed,
  planAtStart,
  leaveForNextQuit,
  retryAtStart,
  failedTarget,
  forgetSettled,
  waitsForQuit,
};
