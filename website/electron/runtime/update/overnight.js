"use strict";

/**
 * The desktop app's overnight update: bring a staged update in at night, with
 * no prompt and no notification.
 *
 * The gateway skips its own overnight cycle when the desktop app hosts it, so
 * the app runs this one. Each night, inside 00:00 to 06:00 local time (plus a
 * per-night jitter of up to 20 minutes), it:
 *
 *   1. reads the gateway's `overnight_update` switch (GET /api/update/auto); OFF
 *      stops everything, and the same value is the lane's auto-download
 *      preference, so one switch governs both;
 *   2. asks the lane for the staged build (`pendingVersion()`), and runs one
 *      discovery check when there is none yet; while there is still none, it
 *      looks again every 15 minutes until the window ends with a local check
 *      (`check({ installedOnly: true })`: what an install manager such as
 *      Builder Toolbox installed after the first look, no network), so an
 *      update installed at 01:46 still comes in that night;
 *   3. at its scheduled time, busy chats or not (owner ruling 2026-12-08), arms
 *      the stage and restarts through the lane's own Restart now path
 *      (`install()` then `relaunch()`). That path stops the gateway gracefully
 *      before the bundle swap, and the quit is noted as the overnight update's
 *      relaunch (relaunch-intent.js), so main.js stops the gateway with
 *      userStop=false and YOLO and chat trust survive (decision 2026-11-18), and
 *      the stop says `overnight`, so the session yeses survive too. The gateway's
 *      graceful stop records the chats it cuts (restart_resume, the last-stop
 *      record), and its first boot on the new build resumes them. The relaunch
 *      reopens the windows.
 *
 * Guards: at most one restart per night (a record in the app's store); the
 * staged build must differ from the running one; a build that did not come in
 * (the app started again on the version it left) is tried again the next night
 * (decision 2026-12-13: the night waits for nothing and skips nothing it can do);
 * a .deb or .rpm install, which asks for a password, is never started
 * unattended and installs on the person's quit (the Windows installer runs
 * overnight, at times with its own progress window: see installsUnattended); the
 * switch is read only from a gateway on this computer, so a remote crew's switch
 * never drives this app, and only the gateway this app runs is restarted for.
 *
 * Time zone: the `overnight_update_tz` of the gateway answer that last set the
 * switch, when it names a zone this runtime can load, else the system zone. The
 * loop sleeps at most 15 minutes at a time and re-reads the wall clock, so
 * sleep, a clock jump or a zone change is seen on the next tick. The first tick
 * past a night's 06:00 end writes one log line when that night never ran while
 * the app was running (the computer asleep from before its window until after
 * it, say); a wake inside a later night's window runs that night and names no
 * earlier one.
 */

const { noteOvernightRelaunch } = require("../../relaunch-intent");

// The app's cache of the gateway's `overnight_update`, so an OFF holds before
// the gateway answers. Only the new switch writes it: the old
// `autoDownloadUpdates` key is never read, so an old OFF does not carry over.
const PREF_KEY = "overnightUpdate";
const RECORD_KEY = "overnightUpdateRecord";
const FAILED_KEY = "overnightUpdateFailed";
// That version again, until the next gateway this app starts takes it in
// NOTICE_ENV (update_overnight.DESKTOP_NOT_INSTALLED_ENV) and posts the one bell
// entry: this app runs the night of the gateway it hosts, which skips its own.
const NOTICE_KEY = "overnightUpdateNotice";
const NOTICE_ENV = "KIROCREW_OVERNIGHT_NOT_INSTALLED";

const WINDOW_END_MINUTES = 6 * 60;
const JITTER_MAX_MINUTES = 20;
const CHUNK_MS = 15 * 60 * 1000;
const FIRST_TICK_MS = 60 * 1000;
const PENDING_POLL_MS = 60 * 1000;
// A night with nothing staged looks again this often (a local check only).
const RECHECK_MS = 15 * 60 * 1000;

/** Whether the overnight update (and the lane's auto-download) is on. Absent = OFF. */
function overnightPreference(store) {
  try { return store.get(PREF_KEY, false) === true; } catch { return false; }
}

function loadableZone(name) {
  if (!name || typeof name !== "string") return "";
  try {
    new Intl.DateTimeFormat("en-US", { timeZone: name });
    return name;
  } catch {
    return "";
  }
}

function systemZone() {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch { return ""; }
}

/** The configured zone when it loads, else the system zone, else UTC. */
function resolveZone(configured, readSystemZone = systemZone) {
  return loadableZone(configured) || loadableZone(readSystemZone()) || "UTC";
}

/** `{night: "YYYY-MM-DD", minutes}`: the local date and minutes after midnight at `ms` in `zone`. */
function localClock(ms, zone) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: zone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(ms));
  const get = (type) => (parts.find((p) => p.type === type) || {}).value || "0";
  return {
    night: `${get("year")}-${get("month")}-${get("day")}`,
    minutes: Number(get("hour")) * 60 + Number(get("minute")),
  };
}

// Per store, numbered in the order reads start: how many started, the latest
// one that set the switch (a gateway answer with it, or a save that kept the
// window's value), and the zone of the last answer that set it, which a save
// keeping the window's value leaves as it is.
const readOrder = new WeakMap();

function orderFor(store) {
  let order = readOrder.get(store);
  if (!order) {
    order = { started: 0, decided: 0, zone: "" };
    readOrder.set(store, order);
  }
  return order;
}

/** refreshPreference, plus the read's number in this store's order (0: not read). */
async function readPreference({ store, gateway, log }) {
  let local = false;
  try { local = (await gateway.isLocal()) === true; } catch { local = false; }
  if (!local) return { setting: null, read: 0 };
  const order = orderFor(store);
  const read = ++order.started;
  let setting = null;
  try { setting = await gateway.readSetting(); } catch { setting = null; }
  if (!setting || typeof setting.enabled !== "boolean" || read < order.decided) return { setting, read };
  order.decided = read;
  if (typeof setting.zone === "string") order.zone = setting.zone;
  if (overnightPreference(store) !== setting.enabled) {
    store.set(PREF_KEY, setting.enabled);
    log.info(`[update] overnight update ${setting.enabled ? "on" : "off"} (the gateway's switch)`);
  }
  return { setting, read };
}

/**
 * Read the gateway's switch into the app's cache. Only a gateway on this
 * computer is read (the one this app runs, or one it did not start): a remote
 * crew's switch belongs to that crew's host. A read that answers after a later
 * read or save already set the switch writes nothing, so an answer from before
 * a save cannot undo the save.
 * @returns {Promise<{enabled: boolean|null, zone: string}|null>}
 */
async function refreshPreference({ store, gateway, log = console }) {
  return (await readPreference({ store, gateway, log })).setting;
}

/**
 * Save the switch the person just set in a window. The gateway on this computer
 * is the source, so its switch is read back. When it does not answer, or answers
 * without the switch (an older gateway), the value the person set is kept here,
 * if `isLocal` says the window shows that gateway and nothing that started after
 * this save's read (a read answering the switch, a later save keeping its value)
 * has set the switch; a read that started before this save's then writes
 * nothing. A remote crew's switch never reaches this app.
 */
async function savePreference({ store, gateway, enabled, isLocal, log = console }) {
  const { setting, read } = await readPreference({ store, gateway, log });
  if (setting && typeof setting.enabled === "boolean") return;
  let local = false;
  try { local = isLocal() === true; } catch { local = false; }
  if (!local) return;
  const order = orderFor(store);
  const mine = read || order.started;
  if (order.decided > mine) return;
  order.decided = mine;
  if (overnightPreference(store) === enabled) return;
  store.set(PREF_KEY, enabled);
  log.info(`[update] overnight update ${enabled ? "on" : "off"} (set in this window)`);
}

/**
 * The lane's auto-download preference for this run. Off until the gateway on
 * this computer has answered its switch, so a launch check does not download past
 * an OFF the app has not read yet. A gateway that never answers within `graceMs`
 * (a remote crew, an older gateway) leaves the cached value in charge, as before.
 * `onKnown` runs once, when the preference becomes readable.
 */
function createPreferenceGate({
  store,
  gateway,
  onKnown = () => {},
  graceMs = 2 * 60 * 1000,
  retryMs = 5000,
  now = () => Date.now(),
  setTimer = setTimeout,
  log = console,
}) {
  let known = false;
  let startedAt = null;
  function settle() {
    if (known) return;
    known = true;
    try { onKnown(); } catch (err) { log.error("[update] onKnown threw", err); }
  }
  async function poll() {
    if (known) return;
    let setting = null;
    try { setting = await refreshPreference({ store, gateway, log }); } catch { setting = null; }
    if ((setting && typeof setting.enabled === "boolean") || now() - startedAt >= graceMs) {
      settle();
      return;
    }
    const timer = setTimer(poll, retryMs);
    if (timer && typeof timer.unref === "function") timer.unref();
  }
  return {
    allowed: () => known && overnightPreference(store),
    start() {
      if (startedAt !== null) return;
      startedAt = now();
      poll();
    },
  };
}

/**
 * Settle the record of last night's restart at app start: an app that came back
 * on the version it left did not bring the target in, so that target is marked
 * (the About page reads it, and the next gateway this app starts posts the bell
 * entry for it); the next night tries it again, and a start on another version
 * drops a notice no gateway took.
 */
function settleLastNight({ store, currentVersion, log = console }) {
  const rec = store.get(RECORD_KEY, null);
  // A notice no gateway took is stale once the app runs another version than that restart came back on.
  if (rec && rec.from !== currentVersion && store.get(NOTICE_KEY, "")) store.set(NOTICE_KEY, "");
  if (!rec || typeof rec !== "object" || rec.settled || !rec.to) return;
  if (currentVersion === rec.from && rec.to !== rec.from) {
    store.set(FAILED_KEY, rec.to);
    store.set(NOTICE_KEY, rec.to);
    log.error(`[update] the overnight restart did not bring ${rec.to} in (still ${currentVersion}); the next night tries it again`);
  }
  store.set(RECORD_KEY, { ...rec, settled: true });
}

/** The version an overnight restart did not bring in, or "": Settings > About names it. */
function failedVersion(store) {
  try {
    const failed = store.get(FAILED_KEY, "");
    return typeof failed === "string" ? failed : "";
  } catch { return ""; }
}

/** The spawn environment that hands settleLastNight's version to one gateway: `{}` once taken. */
function takeNoticeEnvironment(store) {
  try {
    const version = store.get(NOTICE_KEY, "");
    if (typeof version !== "string" || !version) return {};
    store.set(NOTICE_KEY, "");
    return { [NOTICE_ENV]: version };
  } catch { return {}; }
}

/** Put a takeNoticeEnvironment result back, so the next gateway takes it: nothing for `{}`. */
function returnNoticeEnvironment(store, environment) {
  try {
    const version = environment[NOTICE_ENV];
    if (typeof version === "string" && version) store.set(NOTICE_KEY, version);
  } catch {}
}

/**
 * @param {object} deps
 * @param {{pendingVersion: Function, check: Function, install: Function, relaunch: Function}} deps.lane
 * @param {{get: Function, set: Function}} deps.store  the app's electron-store
 * @param {{isOwn: Function, isLocal: Function, readSetting: Function}} deps.gateway
 * @param {() => string} deps.currentVersion
 * @param {boolean} [deps.canInstallUnattended]  false where the update cannot be silent
 */
function createOvernightUpdate({
  lane,
  store,
  gateway,
  currentVersion,
  canInstallUnattended = true,
  now = () => Date.now(),
  random = Math.random,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
  readSystemZone = systemZone,
  log = console,
}) {
  let timer = null;
  let stopped = true;
  let tonight = null;
  // Whether this run's last tick had the switch on: only then can a tick past a
  // night's window tell that the night never ran in this run.
  let watching = false;
  // The nights whose window end a tick already saw in this run, so each line is written once.
  const endedNights = new Set();
  // The nights that ran in this run (a look for a staged build, a restart, or a
  // skip), kept when a zone or clock change moves `tonight` to another date.
  const ranNights = new Set();

  function nightState(night) {
    if (!tonight || tonight.night !== night) {
      const jitter = Math.min(JITTER_MAX_MINUTES, Math.max(0, Math.floor(random() * (JITTER_MAX_MINUTES + 1))));
      tonight = { night, jitter, done: false, checkedAt: null };
    }
    return tonight;
  }

  /** The first tick past a night's window: one line when that night never ran (asleep through it, say). */
  function endWindow(night, zone, watched) {
    if (endedNights.has(night)) return;
    endedNights.add(night);
    const rec = store.get(RECORD_KEY, null);
    const ran = (rec && rec.night === night) || ranNights.has(night);
    if (!watched || ran) return;
    const [y, m, d] = night.split("-").map(Number);
    const next = new Date(Date.UTC(y, m - 1, d + 1)).toISOString().slice(0, 10);
    log.info(`[update] overnight update: the night of ${night} ended before the update could run (this computer may have been asleep, or its clock or time zone changed); the next night's window is 00:00 to 06:00 on ${next} (${zone})`);
  }

  function endNight(state, why) {
    state.done = true;
    ranNights.add(state.night);
    log.info(`[update] overnight update skipped for ${state.night}: ${why}`);
    return CHUNK_MS;
  }

  /** One pass. Returns how long to wait before the next one. */
  async function step() {
    await refreshPreference({ store, gateway, log });
    const order = orderFor(store);
    const decided = order.decided;
    if (!overnightPreference(store)) {
      watching = false;
      return CHUNK_MS;
    }
    const at = now();
    const zone = resolveZone(order.zone, readSystemZone);
    const { night, minutes } = localClock(at, zone);
    const watched = watching;
    watching = true;
    if (minutes >= WINDOW_END_MINUTES) {
      endWindow(night, zone, watched);
      return CHUNK_MS;
    }
    const state = nightState(night);
    if (state.done) return CHUNK_MS;
    if (minutes < state.jitter) return Math.min(CHUNK_MS, (state.jitter - minutes) * 60 * 1000);
    const rec = store.get(RECORD_KEY, null);
    if (rec && rec.night === night) return endNight(state, "already restarted tonight");
    if (!canInstallUnattended) return endNight(state, "this install cannot update without a password or a window");
    const version = lane.pendingVersion();
    const running = currentVersion();
    if (!version) {
      // The first look is the lane's full check; every later one only reads
      // what is installed, so the looks add no network call.
      if (state.checkedAt === null || at - state.checkedAt >= RECHECK_MS) {
        const first = state.checkedAt === null;
        state.checkedAt = at;
        ranNights.add(night);
        try {
          if (first) lane.check();
          else lane.check({ installedOnly: true });
        } catch (err) { log.error("[update] overnight check threw", err); }
      }
      return PENDING_POLL_MS;
    }
    if (version === running) return endNight(state, `the staged build is the running version ${running}`);
    // A version an earlier night's restart did not bring in is tried again: the
    // night waits for nothing and skips nothing (decision 2026-12-13).
    let own = false;
    try { own = (await gateway.isOwn()) === true; } catch { own = false; }
    // A read or save during the await may have moved the zone this night is dated by.
    if (order.decided !== decided) return PENDING_POLL_MS;
    if (!own) return endNight(state, "this app does not run the gateway it shows");
    // Re-read after the await: the switch or the stage may have moved.
    if (!overnightPreference(store) || lane.pendingVersion() !== version) return PENDING_POLL_MS;
    store.set(RECORD_KEY, { night, from: running, to: version, at });
    state.done = true;
    ranNights.add(night);
    log.info(`[update] overnight update: restarting ${running} -> ${version}`);
    try {
      await lane.install({ unattended: true });
      // A restart, not a Quit the person chose: main.js stops the gateway with
      // userStop=false, so YOLO and chat trust are kept, and as the overnight
      // update's, so the session yeses are kept too (decision 2026-12-28).
      noteOvernightRelaunch();
      // Unattended: the install opens no window of its own on macOS.
      lane.relaunch({ unattended: true });
    } catch (err) {
      log.error("[update] overnight restart failed before the quit", err);
      // No restart ran, so the next start must not read the target as failed;
      // the night stays spent.
      store.set(RECORD_KEY, { night, from: running, at });
    }
    return CHUNK_MS;
  }

  function schedule(ms) {
    if (stopped) return;
    timer = setTimer(tick, ms);
    if (timer && typeof timer.unref === "function") timer.unref();
  }

  async function tick() {
    timer = null;
    if (stopped) return;
    let wait = CHUNK_MS;
    try { wait = await step(); } catch (err) { log.error("[update] overnight tick threw", err); }
    schedule(Math.min(CHUNK_MS, Math.max(1000, wait)));
  }

  return {
    start() {
      if (!stopped) return;
      stopped = false;
      try { settleLastNight({ store, currentVersion: currentVersion(), log }); } catch { /* best effort */ }
      schedule(FIRST_TICK_MS);
    },
    stop() {
      stopped = true;
      if (timer) clearTimer(timer);
      timer = null;
    },
    step,
  };
}

/**
 * Whether this install's update can run with nobody at the machine. A .deb or .rpm
 * asks for a password, so it never does. The Windows NSIS installer asks nothing.
 * It shows its own progress window for an update that was not unpacked beside the
 * app beforehand (win-prepare.js), an all-users install among them: an accepted
 * known limit of the overnight update on Windows.
 */
function installsUnattended(platform, linuxInstallKind) {
  if (platform === "linux") return linuxInstallKind !== "package";
  return platform === "darwin" || platform === "win32";
}

module.exports = {
  RECHECK_MS,
  createOvernightUpdate,
  installsUnattended,
  overnightPreference,
  refreshPreference,
  savePreference,
  createPreferenceGate,
  settleLastNight,
  failedVersion,
  takeNoticeEnvironment,
  returnNoticeEnvironment,
  resolveZone,
  localClock,
  PREF_KEY,
  RECORD_KEY,
  FAILED_KEY,
};
