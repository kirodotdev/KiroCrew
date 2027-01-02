"use strict";

const { getRemoteHostConfig } = require("../../host-config");
const { decideGatewayAction } = require("../../instance-guard");
const { readBakedEdition } = require("../../edition");
const { isKirocrewGatewayCommand } = require("../../gateway-stop");
const {
  classifyAdoptedGateway,
  waitForServiceRebind,
  snapshotIncumbentForRespawn,
  recoverIncumbentWithBackoff,
  INCUMBENT_RETRY_STATUS,
  LOCK_HOLDER_START_GRACE_MS,
} = require("../../gateway-recovery");
const { INIT_PPID } = require("../../gateway-stop");
const { canonicalWindowsPath } = require("../../windows-port");

// How long a gateway that holds the port for this app's own data folder may
// go on failing its health check at launch before the user is offered to stop
// and restart it. Long enough that a gateway still importing on a slow disk
// answers first; short enough that a wedged one is not a blank splash.
const STUCK_GATEWAY_GRACE_MS = 15_000;
const STUCK_GATEWAY_POLL_MS = 1_000;
// How long after a commit was sent the app may still start a stop of that
// gateway with no dialog. The gateway takes new turns again 120 seconds after
// it took the hold (COMMIT_HOLD_SECS in restart_gate.py). A stop that was
// started can need 30 seconds to reach its signal
// (STUCK_GATEWAY_STOP_TIMEOUT_MS); the rest of the 40 seconds left is margin.
const SILENT_STOP_BUDGET_MS = 80_000;
// stopOrphanedGateway's answer when that time ran out before a stop was sent.
const HOLD_OVER = "hold-over";
// replaceOlderGateway's answer for a gateway whose idle answer was held off
// (a worktree removal or a cutover in progress): one from this app's bundle
// gets the stale warning, any other is kept.
const HELD_OFF = "held-off";
// How a Windows gateway proven to serve this data folder is adopted when the
// user chooses to use it (see provenWindowsHomeGateway): a plain local one.
const PROVEN_HOME_OWNER = "kirocrew";

// The executable a Windows process identity (`"<ExecutablePath>" <CommandLine>`,
// windowsProcessCommand) opens with, or "" when it does not open with a quoted path.
function quotedExecutable(command) {
  const end = command.startsWith('"') ? command.indexOf('"', 1) : -1;
  return end > 1 ? command.slice(1, end) : "";
}

/**
 * What a launch does about a gateway already holding its port: adopt it, wait
 * out one that is draining, replace an older one that nothing restarts (asking
 * first when it is running work), warn about any other older one from this
 * app's bundle, offer to stop and restart one for this data
 * folder that keeps failing its health check, refuse a holder it
 * cannot attribute, or hand a cross-family holder to the takeover prompt.
 *
 * Each verdict it returns is the supervisor's to act on. The one lifecycle
 * slot it changes is the ownership it records for a gateway it adopts.
 *
 * @param {object} deps
 * @param {() => Promise<boolean>} deps.requestGatewayShutdown  asks the gateway
 *        on the port to stop through its authenticated /api/shutdown, and
 *        resolves whether it accepted.
 * @param {() => boolean} deps.getRunLocalGateway  whether this launch starts a
 *        local gateway at all, read at each decision.
 * @param {(ownership: string) => void} deps.setGatewayOwnership  records how
 *        an adopted gateway is owned (see classifyAdoptedGateway).
 * @param {(options?: {commit?: boolean, release?: boolean}) => Promise<{state: string, turns?: number, background?: number}>} deps.askGatewayIdle
 *        the gateway's own answer to whether a stop would cut running work
 *        (gateway-stop.js askGatewayIdle); never rejects.
 * @param {((pid: number) => Promise<boolean|null>)|null} [deps.isLaunchdJob]
 *        macOS only: whether launchd runs a pid as a job (port-holders.js).
 *        Without it no holder is ever an orphan (see orphanedHolderPid).
 * @param {() => number} [deps.now]  a monotonic clock in milliseconds.
 */
function createHolderDecision({
  app,
  store,
  dialog,
  fs = null,
  path,
  processObj,
  port: PORT,
  isWindows: IS_WIN,
  log: glog,
  quitting,
  mainWindow,
  sendStatus,
  setTimeoutFn,
  getRunLocalGateway,
  setGatewayOwnership,
  checkBackend,
  probeGatewayPortBinding,
  probeGatewayPortOwner,
  waitForPortFree,
  snapshotGatewayPortPids,
  psCommand,
  psPpid,
  // A pid's process group from ps, raw (port-holders.js psGroup).
  psGroup = async () => "",
  unverifiedIncumbent,
  waitForIncumbentExit,
  sameHomeGatewayPid,
  // This home's live gateway.lock holder whatever the port says (home-lock.js).
  drainingLockHolderPid = null,
  runGatewayStop,
  runPortStop,
  requestGatewayShutdown,
  probeLockHolderPid,
  fetchHealthInfo,
  fetchGatewayReadiness,
  resolveFamilyConflict,
  askGatewayIdle,
  isLaunchdJob = null,
  windowsCommand = null,
  windowsStopPid = null,
  // A monotonic clock in milliseconds, for the time a commit's hold lasts.
  now = () => performance.now(),
}) {
  const portNowFree = async () => (await probeGatewayPortBinding(PORT)) === "free";
  // The older gateway the person chose to keep, held in memory only: it is
  // not offered again while this app runs, and the next launch asks again.
  let keptPid = 0;

  async function isCurrentBundleGateway() {
    if (!app.isPackaged || IS_WIN || !path.isAbsolute(processObj.resourcesPath || "")) return false;
    const pids = await snapshotGatewayPortPids(PORT);
    if (pids?.length !== 1) return false;
    const command = (await psCommand(pids[0])).trim();
    const bundleRoot = path.join(processObj.resourcesPath, "backend-dist") + path.sep;
    return command.startsWith(bundleRoot);
  }

  /**
   * isCurrentBundleGateway for the update-time stop (shutdown.js), answered on
   * Windows too: there the one listener's executable, read through
   * windowsCommand, must lie beneath this bundle's backend-dist, compared
   * without case, as spelled or through the junction a Toolbox-style install
   * is reached by (Windows reports a process by the folder it resolved to).
   * Every other caller keeps the Windows answer false, so what a launch shows
   * and the governance gate do not change.
   */
  async function isCurrentBundleGatewayForUpdate() {
    if (!IS_WIN) return isCurrentBundleGateway();
    if (!app.isPackaged || !windowsCommand || !path.isAbsolute(processObj.resourcesPath || "")) return false;
    const pids = await snapshotGatewayPortPids(PORT);
    if (pids?.length !== 1) return false;
    const executable = quotedExecutable(String((await windowsCommand(pids[0])) || "").trim()).toLowerCase();
    const realpath = fs?.realpathSync?.native;
    const resolved = realpath ? canonicalWindowsPath(processObj.resourcesPath, realpath) : "";
    return [processObj.resourcesPath, resolved].some(
      (resources) => resources && executable.startsWith((path.join(resources, "backend-dist") + path.sep).toLowerCase()),
    );
  }

  /**
   * A managed install keeps each version in its own folder, so after an update
   * the previous version's detached gateway runs from a sibling folder and
   * isCurrentBundleGateway (this bundle only) does not see it. This recognizes
   * exactly that gateway: the one listener's command starts with this app's
   * own backend-dist path with one version-named folder replaced by the
   * version the gateway itself reports.
   *
   * The folder is found by that swap, not by app.getVersion(): a packager can
   * name folders by its own build number (`0.12.0.4`) while the app reports
   * its release version (`0.12.0-rc.5`). Returns the name of this install's
   * own folder, which the stale check compares against, or "" when the
   * listener is not such a gateway.
   *
   * Only the launch-time check for an older gateway reads this, and it stops
   * such a gateway only when it holds this data folder's lock and no service
   * runs it. The update-time stop keeps isCurrentBundleGatewayForUpdate.
   */
  async function previousManagedVersionFolder(gatewayVersion) {
    if (!app.isPackaged || IS_WIN || !path.isAbsolute(processObj.resourcesPath || "")) return "";
    const oldVersion = String(gatewayVersion || "");
    // A folder named like a version: digits and dots first, then an optional
    // suffix such as -rc.5 or -nightly.<ts>. Path-safe by construction.
    const versionNamed = (value) => /^\d+(\.\d+)+([-+][0-9A-Za-z.-]+)?$/.test(value);
    if (!versionNamed(oldVersion)) return "";
    const resourcePaths = [processObj.resourcesPath];
    try {
      const realpath = fs?.realpathSync?.native || fs?.realpathSync;
      if (realpath) resourcePaths.push(realpath(processObj.resourcesPath));
    } catch { /* keep the path as given */ }
    const candidates = [];
    for (const resources of new Set(resourcePaths)) {
      const parts = path.normalize(resources).split(path.sep);
      for (let index = 1; index < parts.length; index += 1) {
        const ownFolder = parts[index];
        if (!versionNamed(ownFolder) || ownFolder === oldVersion) continue;
        const sibling = [...parts.slice(0, index), oldVersion, ...parts.slice(index + 1)].join(path.sep);
        candidates.push({ root: path.join(sibling, "backend-dist") + path.sep, ownFolder });
      }
    }
    if (!candidates.length) return "";
    const pids = await snapshotGatewayPortPids(PORT);
    if (pids?.length !== 1) return "";
    const command = (await psCommand(pids[0])).trim();
    return candidates.find(({ root }) => command.startsWith(root))?.ownFolder || "";
  }

  /**
   * The one listener on PORT when it is an orphan, else 0. An orphan is a
   * macOS gateway whose parent is launchd (PID 1) but which launchd runs as no
   * job: the app or shell that started it has exited, and nothing restarts it,
   * so a stop ends it for good. Off macOS, and whenever the job list cannot be
   * read, no holder is an orphan.
   */
  async function orphanedHolderPid() {
    if (!isLaunchdJob) return 0;
    const pids = await snapshotGatewayPortPids(PORT);
    if (pids?.length !== 1) return 0;
    if (parseInt(String(await psPpid(pids[0])).trim(), 10) !== INIT_PPID) return 0;
    let job = null;
    try { job = await isLaunchdJob(pids[0]); } catch { return 0; }
    if (job !== false) return 0;
    glog(`orphaned gateway: pid ${pids[0]} on :${PORT} has launchd as its parent but is no launchd job, so nothing restarts it`);
    return pids[0];
  }

  /**
   * The one listener on PORT when it holds this data folder's gateway.lock
   * (sameHomeGatewayPid), for a packaged app off Windows, else 0. Such a
   * gateway is this home's whatever path it runs from (another install tree,
   * a runtime copy), so an older one is treated like a bundled one, and
   * replaced when no service restarts it. Windows proves its holder
   * through provenWindowsHomeGateway instead.
   *
   * On Linux a systemd user unit's gateway has the per-user manager as its
   * parent, not PID 1, so the port owner reads it as a plain local one; its
   * cgroup names the unit, and such a holder (or one whose cgroup cannot be
   * read) is not this proof's, because the unit would restart it. A gateway in
   * a subgroup below a unit is the unit's too, so any `.service` path segment
   * but the per-user manager's (`user@<uid>.service`) fails the proof as well.
   * shortcut: any cgroup ending in `.service` fails this proof, so a gateway
   * started from a shell that itself runs as a user service (tmux, a terminal
   * server) is not replaced through it; match the gateway's own unit
   * when that is reported.
   */
  async function homeLockHolderPid() {
    if (!app.isPackaged || IS_WIN) return 0;
    const pid = await sameHomeGatewayPid();
    if (!pid) return 0;
    if (await maySupervise(pid)) {
      glog(`older gateway: pid ${pid} on :${PORT} runs in its parent's process group, so a supervisor may start it again; not replacing it`);
      return 0;
    }
    if (processObj.platform !== "linux") return pid;
    let cgroup = "";
    try { cgroup = String(await fs.promises.readFile(`/proc/${pid}/cgroup`, "utf8")); } catch { return 0; }
    const inServiceUnit = cgroup.split("\n").some((line) => line.trim().endsWith(".service")
      || line.trim().split("/").some((segment) => segment.endsWith(".service") && !isUserManagerUnit(segment)));
    return inServiceUnit || !cgroup.trim() ? 0 : pid;
  }

  // Whether a cgroup path segment is the per-user systemd manager's unit,
  // `user@<uid>.service`, which holds every process of a login session.
  function isUserManagerUnit(segment) {
    const uid = segment.slice("user@".length, -".service".length);
    return segment.startsWith("user@") && segment.endsWith(".service")
      && uid.length > 0 && [...uid].every((ch) => ch >= "0" && ch <= "9");
  }

  /**
   * Whether `pid` has the shape of a supervisor's child, the group half of the
   * gateway's own restart-in-place check (platform_compat_liveness.py
   * supervision_shape_failure): a shell-script loop or a runit or daemontools
   * service runs its child in the supervisor's own process group. Such a child
   * would be started again after a stop. A process that leads its own group, an
   * orphan, or one whose parent is outside its group does not have it. A shape
   * that cannot be read counts as one.
   */
  async function maySupervise(pid) {
    const parent = parseInt(String(await psPpid(pid)).trim(), 10);
    if (!Number.isInteger(parent) || parent <= 0) return true;
    // An orphan: nothing that started it is left to start it again.
    if (parent === INIT_PPID) return false;
    // The group alone decides: a terminal on the session says nothing, since a
    // script loop run in a terminal tab, under nohup or in tmux still has one.
    const [pgid] = String(await psGroup(pid)).trim().split(/\s+/).map((v) => parseInt(v, 10));
    if (!Number.isInteger(pgid)) return true;
    if (pgid === pid) return false;
    const [parentGroup] = String(await psGroup(parent)).trim().split(/\s+/).map((v) => parseInt(v, 10));
    if (!Number.isInteger(parentGroup)) return true;
    return parentGroup === pgid;
  }

  /**
   * Stop the holder `judgedPid` the app may stop, and report "spawn" once its
   * port is free, or {stopFailed} while it still holds the port. On Linux the
   * stop is pinned to the checked pid (`kirocrew stop --port <port>
   * --expect-pid <pid> --keeps-grants`). Elsewhere it is the lock-checked port
   * stop (`kirocrew stop --port <port> --keeps-grants`). A dialog before the
   * stop can stay open for minutes, so the holder is proven again first, by
   * the same `prove` that judged it: a port that emptied meanwhile is spawned
   * into, and any other holder goes back through the ordinary decision.
   *
   * `holdOver` says whether the answer this stop rests on has run out. It is
   * read right before the port stop is started, and a true answer starts
   * nothing and returns HOLD_OVER.
   */
  async function stopOrphanedGateway(judgedPid, rebindDepth, prove = orphanedHolderPid, {
    status = "Stopping the previous gateway…", holdOver = () => false,
  } = {}) {
    if ((await prove()) !== judgedPid) {
      if (await portNowFree()) {
        glog(`orphaned gateway: :${PORT} emptied while the dialog was open, starting the bundled backend`);
        if ((await waitForHomeLockHolder()) === "serving") return resolveGatewayConflict(rebindDepth + 1);
        return "spawn";
      }
      glog(`orphaned gateway: :${PORT} changed holder while the dialog was open, re-validating instead of stopping`);
      return resolveGatewayConflict(rebindDepth + 1);
    }
    if (holdOver()) return HOLD_OVER;
    sendStatus(status);
    // The CLI exits non-zero when nothing was left to stop, so only a holder
    // still on the port makes a refused stop a failure. The pinned stop also
    // refuses a gateway that took the port after the check above: that one
    // goes back through the decision, but only from depth 0, like the
    // hold-over and service-rebind rechecks, so a port that keeps changing
    // hands cannot loop it. Past depth 0 the failure names the pids that hold
    // the port, not the one the app stopped.
    if (!(await runPortStop(judgedPid)) && !(await portNowFree())) {
      const holders = await snapshotGatewayPortPids(PORT);
      if (holders?.length && !holders.includes(judgedPid)) {
        if (rebindDepth < 1) {
          glog(`orphaned gateway: :${PORT} changed holder during the stop, re-validating instead of stopping`);
          return resolveGatewayConflict(rebindDepth + 1);
        }
        return { stopFailed: holders };
      }
      return { stopFailed: [judgedPid] };
    }
    if (!(await waitForPortFree())) return { stopFailed: [judgedPid] };
    await waitForIncumbentExit([judgedPid], "orphaned gateway");
    glog(`orphaned gateway: :${PORT} released, starting the bundled backend`);
    return "spawn";
  }

  /**
   * The one dialog about a local gateway this app found already holding its
   * port. `stale` is a same-family gateway older than this app that the app
   * will not replace by itself (replaceOlderGateway); `stuck` is a gateway for
   * this app's own data folder that keeps failing its health check. Both name
   * the same lock-checked command, so the copy is built in one place. A stale
   * gateway that is `orphaned` (orphanedHolderPid) is also offered the stop,
   * because nothing would start it again.
   *
   * @returns {Promise<"continue"|"stop-restart"|"quit">}
   */
  async function askAboutExistingGateway(kind, {
    localOwner, orphaned = false, oldVersion = "", appVersion = app.getVersion(),
  }) {
    const stopCommand = `kirocrew stop --port ${PORT}`;
    const serviceNote = localOwner === "service"
      ? "\nIf the gateway starts again automatically, stop or update the service that restarts it."
      : "";
    if (kind === "stuck") {
      const { response } = await dialog.showMessageBox({
        type: "warning",
        message: "The gateway is not responding.",
        detail: `A Kiro Crew gateway for this data folder is running on port ${PORT} but has not answered for at least ${Math.round(STUCK_GATEWAY_GRACE_MS / 1000)} seconds.\n\nStop and restart stops that gateway and starts a fresh one. Anything the stuck gateway was still doing is stopped with it.${serviceNote ? "\nIf a background service restarts it automatically, Kiro Crew connects to it once it answers." : ""}`,
        buttons: ["Stop and restart", "Quit"],
        defaultId: 0,
        cancelId: 1,
      });
      return response === 0 ? "stop-restart" : "quit";
    }
    if (kind === "stuck-manual") {
      // No pidfd here to pin the stop to the checked process, so the app
      // does not stop it. It names the lock-checked command instead.
      await dialog.showMessageBox({
        type: "warning",
        message: "The gateway is not responding.",
        detail: `A Kiro Crew gateway for this data folder is running on port ${PORT} but has not answered for at least ${Math.round(STUCK_GATEWAY_GRACE_MS / 1000)} seconds.\n\nTo fix it, quit Kiro Crew.\nRun this command in Terminal:\n${stopCommand}${serviceNote}\nThen reopen Kiro Crew.`,
        buttons: ["Quit"],
        defaultId: 0,
        cancelId: 0,
      });
      return "quit";
    }
    if (orphaned) {
      const { response } = await dialog.showMessageBox({
        type: "warning",
        message: "The gateway is still running an older version.",
        detail: `This app is version ${appVersion}. The gateway is still running version ${oldVersion}.\n\nStop and restart stops that gateway with ${stopCommand} and starts this version's gateway. Anything the old gateway was still doing is stopped with it.\n\nContinue will try to connect to the existing gateway; updated features may be unavailable.`,
        buttons: ["Stop and restart", "Continue with existing gateway", "Quit"],
        defaultId: 0,
        cancelId: 1,
      });
      return ["stop-restart", "continue", "quit"][response] || "continue";
    }
    const { response } = await dialog.showMessageBox({
      type: "warning",
      message: "The gateway is still running an older version.",
      detail: `This app is version ${appVersion}. The gateway is still running version ${oldVersion}.\n\nContinue will try to connect to the existing gateway; updated features may be unavailable.\n\nTo finish the update, quit Kiro Crew.\nRun this command in Terminal:\n${stopCommand}${serviceNote}\nThen reopen Kiro Crew.`,
      buttons: ["Continue with existing gateway", "Quit"],
      defaultId: 0,
      cancelId: 0,
    });
    return response === 1 ? "quit" : "continue";
  }

  /**
   * Replace an older gateway the app may stop (`judgedPid`, proven by
   * `prove`), asking the person only when the gateway says work is running
   * or cannot say. An idle gateway is asked again with `commit`, so no turn
   * starts between the answer and the stop; only a committed idle answer
   * that also proves no cron run would be cut (provenCronFree) replaces it
   * with no dialog. Every stop here is the CLI's stop, never POST
   * /api/shutdown, which has none of the CLI's refusals. On Linux it is pinned
   * to the checked pid (`kirocrew stop --port <port> --expect-pid <pid>
   * --keeps-grants`). Elsewhere it is the lock-checked port stop (`kirocrew
   * stop --port <port> --keeps-grants`). A stop with no dialog is started
   * only while the gateway's hold can still be in force
   * (SILENT_STOP_BUDGET_MS); past it the app tries to release it, and
   * the decision runs again when this launch has not rechecked the holder yet,
   * else the person is asked. An answer, plain or commit, idle or busy, that
   * carries `heldOff` (a worktree removal or a cutover in progress) stops
   * nothing: a hold this app may have set is released and HELD_OFF is
   * returned, so the caller warns about one from this app's bundle, as it
   * always did, and keeps any other. Returns a
   * resolveGatewayConflict outcome, HELD_OFF, or "keep" to adopt the old gateway.
   */
  async function replaceOlderGateway(judgedPid, rebindDepth, prove, { oldVersion, appVersion }) {
    let answer = await askGatewayIdle({});
    // Whether the gateway may be holding new turns back for this app: it
    // promised to, or its answer to the commit never arrived.
    let mayHold = false;
    // Until when a stop with no dialog may be sent, or 0 when none may. It is
    // counted from before the commit is sent, so it can only end too early.
    let silentStopUntil = 0;
    if (answer.state === "idle" && !answer.heldOff) {
      const sentAt = now();
      answer = await askGatewayIdle({ commit: true });
      mayHold = answer.state === "idle" || answer.state === "down";
      if (answer.state === "idle" && !answer.heldOff) answer = provenCronFree(answer);
      if (answer.state === "idle") silentStopUntil = sentAt + SILENT_STOP_BUDGET_MS;
    }
    // The gateway takes new turns again when it stays, but only the one that
    // was asked: a release must not reach a holder that replaced it.
    const releaseIfStillAsked = async () => {
      if (!mayHold || (await prove()) !== judgedPid) return;
      const reply = await askGatewayIdle({ release: true });
      if (reply.state !== "released") glog(`older gateway: the release was not confirmed (${reply.state})`);
      else if (reply.released === false) glog("older gateway: the gateway was holding no new turns back when released");
    };
    glog(`older gateway: pid ${judgedPid} on :${PORT} answered the idle check with ${answer.state}${mayHold ? " (new turns held)" : ""}`);
    if (answer.heldOff) {
      // A stop now would cut the gateway's own work part way through, and
      // `kirocrew stop` would refuse it anyway.
      glog(`older gateway: pid ${judgedPid} is held off (${answer.heldOff}), not replacing ${oldVersion} on :${PORT}`);
      await releaseIfStillAsked();
      return HELD_OFF;
    }
    if (answer.state !== "idle" && (await askAboutOlderGateway(answer, { oldVersion, appVersion })) !== "stop") {
      glog(`older gateway: keeping ${oldVersion} on :${PORT}`);
      await releaseIfStillAsked();
      return "keep";
    }
    const stop = (holdOver) => stopOrphanedGateway(judgedPid, rebindDepth, prove, {
      status: `Updating the gateway to ${appVersion}…`,
      holdOver,
    });
    // Only a stop nobody clicked rests on the gateway's hold.
    let outcome = await stop(() => silentStopUntil > 0 && now() > silentStopUntil);
    if (outcome === HOLD_OVER) {
      // The gateway may be taking turns again, so its idle answer is spent
      // and it gets its turns back.
      glog(`older gateway: pid ${judgedPid} was not stopped in time after its idle answer`);
      await releaseIfStillAsked();
      mayHold = false;
      // One fresh try from the start. A launch that has already rechecked
      // the holder, for this or because the holder changed, asks the person
      // instead of going round again.
      if (rebindDepth < 1) return resolveGatewayConflict(rebindDepth + 1);
      if ((await askAboutOlderGateway({ state: "down" }, { oldVersion, appVersion })) !== "stop") {
        glog(`older gateway: keeping ${oldVersion} on :${PORT}`);
        return "keep";
      }
      outcome = await stop();
    }
    if (outcome !== "spawn") await releaseIfStillAsked();
    return outcome;
  }

  /**
   * A committed idle answer stops a gateway with no dialog only when no cron
   * run would be cut, which `idle` does not count. Only a gateway that sends
   * `cron_claims` can prove it, with 0; a count above 0 is running work. An
   * older gateway's answer proves nothing: its job list (`GET /api/crons`)
   * leaves out the goal check-ins and the stale-wake job its store still runs.
   * Anything but 0 is an answer the person is asked about.
   */
  function provenCronFree(answer) {
    if (answer.cronClaims === 0) return answer;
    if (answer.cronClaims > 0) {
      glog(`older gateway: ${answer.cronClaims} cron run(s) claimed or firing, asking`);
      return { state: "busy", turns: 0, background: answer.cronClaims };
    }
    glog("older gateway: its idle answer does not count cron runs, asking");
    // The gateway did answer idle, so only its cron runs are unknown.
    return { state: "unproven", cronUncounted: true };
  }

  /**
   * The one dialog about an older gateway the app may stop that is running
   * work (`busy`, with the gateway's counts) or cannot say whether it is.
   * Stop is the default; Keep, also Escape, adopts the old gateway.
   *
   * @returns {Promise<"stop"|"keep">}
   */
  async function askAboutOlderGateway(answer, { oldVersion, appVersion }) {
    const counted = (count, noun) => (count > 0 ? `${count} ${noun}${count === 1 ? "" : "s"}` : "");
    const running = answer.state === "busy"
      ? [counted(answer.turns, "chat"), counted(answer.background, "background job")].filter(Boolean).join(", ")
      : "";
    // A busy answer with no count to name reads as one that could not tell.
    // An idle answer that counts no cron runs says what it does know.
    const unknown = answer.cronUncounted
      ? "No chats are running. Scheduled jobs could not be checked."
      : "Kiro Crew could not tell whether work is running.";
    const { response } = await dialog.showMessageBox({
      type: "warning",
      message: running
        ? `Kiro Crew was updated to ${appVersion}, but work is still running on ${oldVersion}`
        : `Kiro Crew was updated to ${appVersion}, but the gateway is still running ${oldVersion}`,
      detail: `${running ? `Still running: ${running}.` : unknown}\n`
        + "Chats that are stopped keep their history and a Resume button.",
      buttons: ["Stop work and update", `Keep using ${oldVersion}`],
      defaultId: 0,
      cancelId: 1,
    });
    return response === 0 ? "stop" : "keep";
  }

  /**
   * Windows only. The port-owner probe there trusts only the executable this
   * install would launch, so a gateway left running from an older install
   * folder (or another install of the app) reads as foreign and is never
   * adopted or offered a stop. It is proven to be this data folder's Kiro Crew
   * gateway when all three hold: it is the one listener on the port, the CLI's
   * lock probe names that same pid as this home's gateway.lock holder, and its
   * command line has a Kiro Crew server shape.
   *
   * @returns {Promise<{pid:number, command:string, executable:string}|null>}
   */
  async function provenWindowsHomeGateway() {
    if (!IS_WIN || !windowsCommand) return null;
    const pids = await snapshotGatewayPortPids(PORT);
    if (pids?.length !== 1) return null;
    // With the port, a Windows lock whose stamp the mandatory lock hides is
    // named from the gateway's own fresh run record for that port.
    const lock = await probeLockHolderPid({ port: PORT });
    if (lock?.verdict !== "captured" || lock.pid !== pids[0]) return null;
    const command = String((await windowsCommand(pids[0])) || "").trim();
    const executable = quotedExecutable(command);
    // The executable is the observed one, so this checks the server shape
    // only; the lock-holder match above is what ties it to this data folder.
    if (!executable || !isKirocrewGatewayCommand(command, { trustedExecutablePaths: [executable] })) {
      return null;
    }
    return { pid: pids[0], command, executable };
  }

  /**
   * Offer the choices for a proven Windows gateway (provenWindowsHomeGateway),
   * then act on them. Returns a resolveGatewayConflict outcome, or "adopt"
   * when the caller should continue down its reuse path. A refusal carries
   * the port's `holders` as found by the owner probe.
   */
  async function resolveProvenWindowsGateway(proven, health, canUse, holders) {
    const buttons = canUse ? ["Stop it and restart", "Use it", "Quit"] : ["Stop it and restart", "Quit"];
    const { response } = await dialog.showMessageBox({
      type: "warning",
      message: `Another Kiro Crew gateway is using port ${PORT}.`,
      detail: `It serves this data folder but was not started from this install of Kiro Crew.\n\n`
        + `Process ${proven.pid}: ${proven.executable}\n`
        + `Gateway version: ${health?.version || "not reported"} (this app is version ${app.getVersion()}).\n\n`
        + "Stop it and restart stops that gateway and anything it is running, then starts this app's own gateway."
        + (canUse ? "\nUse it connects to it as it is; features of this version may be unavailable." : ""),
      buttons,
      defaultId: 0,
      cancelId: buttons.length - 1,
    });
    const choice = buttons[response];
    if (choice !== "Use it" && choice !== "Stop it and restart") return "abort";
    // The dialog can stay open for minutes. Use or stop only the same process
    // it named: same pid, still this home's lock holder, same command line.
    const again = await provenWindowsHomeGateway();
    if (!again || again.pid !== proven.pid || again.command !== proven.command) {
      glog(`windows gateway: :${PORT} changed holder while the dialog was open — ${choice === "Use it" ? "adopting" : "stopping"} nothing`);
      return { foreignHolder: holders };
    }
    if (choice === "Use it") return "adopt";
    sendStatus("Stopping the previous gateway…");
    // Ask it to shut down first, as `kirocrew stop` does, so it saves its state
    // and ends what it runs itself. Only a gateway that refuses, or is still
    // running after the wait, gets the tree kill.
    const stoppedItself = await requestGatewayShutdown()
      && await waitForPortFree()
      && (await waitForIncumbentExit([proven.pid], "windows gateway")) === "exited";
    if (!stoppedItself) {
      glog(`windows gateway: pid ${proven.pid} did not stop on request — ending its process tree`);
      try {
        await windowsStopPid(proven.pid, (command) => String(command || "").trim() === proven.command);
      } catch (error) {
        glog(`windows gateway: stopping pid ${proven.pid} failed: ${error && error.message}`);
        // It may have finished its own shutdown as the kill began.
        if ((await waitForIncumbentExit([proven.pid], "windows gateway")) !== "exited") {
          return { foreignHolder: holders };
        }
      }
      if (!(await waitForPortFree())) {
        glog(`windows gateway: :${PORT} still held after stopping pid ${proven.pid}`);
        return { foreignHolder: holders };
      }
      await waitForIncumbentExit([proven.pid], "windows gateway");
    }
    glog(`windows gateway: :${PORT} released by pid ${proven.pid} — starting the bundled backend`);
    return "spawn";
  }

  /**
   * With the port free, a gateway for this data folder can still hold its
   * gateway.lock: one shutting down releases its listener first and the lock
   * only when the process exits, and one starting takes the lock before it
   * binds. A spawn into that lock exits at once and nothing starts it again,
   * which is where a relaunch lands when the quit before it did not wait for
   * its gateway (the overnight update's restart). So wait, bounded, for the
   * holder to exit or to start serving, as reconnect.js does for the same
   * holder. Resolves "serving" when it answers and is not shutting down, else
   * "spawn" (no holder, it exited, the wait ran out, or the check failed: the
   * spawn then goes ahead as before). With no holder this is one stat and one
   * small file read.
   */
  async function waitForHomeLockHolder() {
    if (!drainingLockHolderPid) return "spawn";
    let pid = 0;
    try { pid = await drainingLockHolderPid(); }
    catch (error) {
      glog(`lock holder: check failed (${error && error.message}) — spawning as before`);
      return "spawn";
    }
    if (!pid) return "spawn";
    glog(`lock holder: pid ${pid} holds this data folder's gateway.lock with :${PORT} free — waiting up to ${LOCK_HOLDER_START_GRACE_MS}ms for it to exit or start serving`);
    sendStatus("Waiting for the existing gateway…");
    const outcome = await waitForIncumbentExit([pid], "lock holder", {
      // A holder that answers while it shuts down is still draining: keep
      // waiting for it to exit instead of adopting it.
      isServing: async () => {
        try { await checkBackend(); }
        catch { return false; }
        return (await fetchGatewayReadiness()) !== "shutting-down";
      },
      timeoutMs: LOCK_HOLDER_START_GRACE_MS,
      pollMs: 1000,
    });
    if (outcome === "serving") {
      glog(`lock holder: pid ${pid} started serving on :${PORT} — adopting it instead of spawning`);
      return "serving";
    }
    if (outcome === "exited") glog(`lock holder: pid ${pid} exited — starting the bundled backend`);
    return "spawn";
  }

  /**
   * Launch found the port held but no health answer. Today's answer is to
   * spawn anyway. That stays the answer for every holder except one: a local
   * Kiro Crew gateway for this app's own data folder that keeps failing its
   * health check past the grace window. That one is offered a stop-and-restart.
   * `holders` receives what the owner probe found when no holder is Kiro
   * Crew's (an unread command is null), so a spawn that then fails can name it.
   * `refused` says every loopback address refused the health probe, so no
   * gateway can be waited for or adopted there. The slow listener lookup is then
   * skipped and `holders` stays empty, unless a live process holds this home's
   * gateway.lock: that one is decided from the full reading, as ever.
   *
   * @returns {Promise<"spawn"|"healthy"|"abort"|{stopFailed:number[]}>}
   */
  async function resolveUnresponsiveHolder({ holders = null, refused = false } = {}) {
    if (!getRunLocalGateway() || getRemoteHostConfig(store, PORT)?.host) return "spawn";
    if (refused && !(drainingLockHolderPid && await drainingLockHolderPid())) return "spawn";
    const binding = await probeGatewayPortBinding(PORT);
    if (binding === "free") {
      return (await waitForHomeLockHolder()) === "serving" ? "healthy" : "spawn";
    }
    if (binding !== "bound") return "spawn";
    const localOwner = await probeGatewayPortOwner(PORT, { holders });
    // The listener closed between the two probes: the port is free now, so
    // this home's lock can still be held, the same as a free first reading.
    if (localOwner === "none") {
      return (await waitForHomeLockHolder()) === "serving" ? "healthy" : "spawn";
    }
    if (localOwner !== "kirocrew" && localOwner !== "service") return "spawn";
    const provenPid = await sameHomeGatewayPid();
    if (!provenPid) return "spawn";
    sendStatus("Waiting for the existing gateway to respond…");
    // Counted in polls rather than read off the clock, so the injected timer
    // fully decides how long this waits.
    for (let waited = 0; waited < STUCK_GATEWAY_GRACE_MS; waited += STUCK_GATEWAY_POLL_MS) {
      await new Promise((resolve) => setTimeoutFn(resolve, STUCK_GATEWAY_POLL_MS));
      try { await checkBackend(); return "healthy"; }
      catch { /* still not answering */ }
    }
    glog(`stuck gateway: :${PORT} is held by this data folder's gateway (owner=${localOwner}) and failed its health check for ${STUCK_GATEWAY_GRACE_MS}ms — offering stop and restart`);
    // `kirocrew stop --expect-pid` pins its signal with a pidfd, which only
    // Linux has. Elsewhere the app names the command and stops nothing.
    if (processObj.platform !== "linux") {
      await askAboutExistingGateway("stuck-manual", { localOwner });
      return "abort";
    }
    const choice = await askAboutExistingGateway("stuck", { localOwner });
    if (choice !== "stop-restart") return "abort";
    // The dialog can stay open for minutes. Prove the holder again right
    // before the stop, and require the same pid the grace window judged: a
    // replacement (even one for this home, restarted by a service) has never
    // been shown to be stuck, so it goes through the ordinary decision.
    // A port that emptied meanwhile (the stuck gateway exited on its own) is
    // free to spawn into; any other holder goes through the ordinary decision.
    if ((await sameHomeGatewayPid()) !== provenPid) {
      if (await portNowFree()) {
        glog(`stuck gateway: :${PORT} emptied while the dialog was open — starting the bundled backend`);
        return (await waitForHomeLockHolder()) === "serving" ? "healthy" : "spawn";
      }
      glog(`stuck gateway: :${PORT} changed holder while the dialog was open — re-validating instead of stopping`);
      return "healthy";
    }
    sendStatus("Stopping the previous gateway…");
    const incumbentPids = await snapshotGatewayPortPids(PORT);
    if (!(await runGatewayStop(provenPid))) {
      // The CLI refuses when the proven pid no longer holds the port. That is
      // a failed stop only if the proven pid is still there.
      if (await portNowFree()) {
        glog(`stuck gateway: :${PORT} emptied before the stop — starting the bundled backend`);
        return (await waitForHomeLockHolder()) === "serving" ? "healthy" : "spawn";
      }
      const holders = await snapshotGatewayPortPids(PORT);
      if (holders?.length && !holders.includes(provenPid)) {
        glog(`stuck gateway: :${PORT} was taken by pid ${holders.join(", ")} before the stop — re-validating the new holder`);
        return "healthy";
      }
      return { stopFailed: incumbentPids || [] };
    }
    // A fast service manager can rebind before the port is ever seen free.
    // A different listener pid is that new gateway, not a failed stop.
    const takenByNewPid = async () => {
      if (localOwner !== "service") return false;
      const holders = await snapshotGatewayPortPids(PORT);
      if (!holders?.length || holders.some((pid) => (incumbentPids || []).includes(pid))) return false;
      glog(`stuck gateway: :${PORT} was taken by a new pid ${holders.join(", ")} after the stop — re-validating the new holder`);
      return true;
    };
    if (await takenByNewPid()) return "healthy";
    if (!(await waitForPortFree())) {
      if (await takenByNewPid()) return "healthy";
      return { stopFailed: incumbentPids || [] };
    }
    if (localOwner === "service") {
      // A service manager may bring the gateway straight back. Give it the
      // same bounded rebind grace the drain path does, then re-validate the
      // new holder through the ordinary decision instead of spawning over it.
      sendStatus("Waiting for the gateway to restart…");
      const verdict = await waitForServiceRebind({
        isPortBound: async () => (await probeGatewayPortBinding(PORT)) !== "free",
        sleep: (ms) => new Promise((resolve) => setTimeoutFn(resolve, ms)),
      });
      if (verdict === "rebound") {
        glog(`stuck gateway: :${PORT} re-bound after the stop — re-validating the new holder`);
        return "healthy";
      }
    }
    await waitForIncumbentExit(incumbentPids, "stuck gateway");
    glog(`stuck gateway: :${PORT} released — starting the bundled backend`);
    return "spawn";
  }

  async function resolveGatewayConflict(rebindDepth = 0) {
    const health = await fetchHealthInfo();
    // A remote host configured for this port makes the holder a tunnel by
    // construction. Nothing local may evict it.
    const remoteHost = getRemoteHostConfig(store, PORT)?.host || "";
    if (remoteHost) {
      glog(`:${PORT} is a configured remote host (${remoteHost}) — holder treated as non-local`);
    }
    // What the owner probe found on the port, so a refusal can name it.
    const holders = [];
    const localOwner = remoteHost ? "foreign" : await probeGatewayPortOwner(PORT, { holders });
    let bundleVersion = "";
    // Whether the gateway's own path names this app's bundle: the gateways the
    // stale warning has always been for.
    let bundlePath = false;
    // This home's lock holder counts only for a plain local owner: a service
    // would start the old gateway again, so there is nothing to offer it.
    const bundledGateway = getRunLocalGateway()
      && health?.version !== app.getVersion()
      && (localOwner === "kirocrew" || localOwner === "service")
      && ((bundlePath = await isCurrentBundleGateway()
        || Boolean(bundleVersion = await previousManagedVersionFolder(health?.version)))
        || (localOwner === "kirocrew" && Boolean(await homeLockHolderPid())));
    const decision = decideGatewayAction(app.getVersion(), health, {
      localOwner, bundledGateway, bundleVersion, ownEdition: readBakedEdition(),
    });
    // The rule this enforces, as one sentence: adopt a responder on this port
    // only when the port can be attributed either to us (a Kiro Crew LISTEN
    // owner, or a service-managed one) or to a crew the user configured here.
    //
    // It is deliberately NOT gated on which reuse reason decideGatewayAction
    // returned. That function has five paths to `reuse` -- an unclassified shell,
    // an unidentified payload, a same-family gateway, a dev-family one, and a
    // cross-family one whose LISTEN owner is not ours -- and a gateway reached
    // through `ssh -L` answers with a perfectly ordinary same-family payload, so
    // a gate on one reason value misses four. `mintLocalToken` then posts this
    // machine's `.local_secret` to it, because the mint only requires a literal
    // loopback origin and a tunnel's local end is one. The header goes out before
    // any 403 is seen, so there is no recovery after the fact.
    //
    // A `foreign` owner with no `remoteHosts` entry is exactly "cannot attribute
    // it", and so is `unidentified`: netstat named a pid on the port and its
    // command line could not be read, so a holder demonstrably exists and only
    // its identity is missing. `kirocrew` and `service` still adopt, and so do
    // `none` and `unknown`: the fail-open this narrows is preserved wherever the
    // probe did not positively find someone else holding the port. `unidentified`
    // is NOT one of those -- the probe did find a holder -- which is why it is a
    // value of its own rather than another spelling of `unknown`.
    //
    // `warn-stale` cannot reach here with a `foreign` owner: the bundled-path
    // probe above only runs for a `kirocrew` or `service` owner, so that action
    // is unreachable without positive local attribution.
    let adoptOwner = localOwner;
    if (decision.action === "reuse" && (localOwner === "foreign" || localOwner === "unidentified") && !remoteHost) {
      const proven = getRunLocalGateway() ? await provenWindowsHomeGateway() : null;
      if (!proven) {
        glog(`:${PORT} is served by a process this app did not start and no remote crew is configured there — refusing to adopt it`);
        // Each holder's pid and command (null when unread) travel with the
        // refusal, because the dialog is the user's only way to learn which
        // program to end.
        return { foreignHolder: holders };
      }
      glog(`windows gateway: pid ${proven.pid} (${proven.executable}, version ${health?.version || "not reported"}) holds this data folder's gateway.lock on :${PORT} but is not this install's — asking the user`);
      const canUse = decideGatewayAction(app.getVersion(), health, {
        localOwner: PROVEN_HOME_OWNER, ownEdition: readBakedEdition(),
      }).action === "reuse";
      const outcome = await resolveProvenWindowsGateway(proven, health, canUse, holders);
      if (outcome !== "adopt") return outcome;
      adoptOwner = PROVEN_HOME_OWNER;
    }
    if (decision.action === "warn-stale") {
      const appVersion = bundleVersion || app.getVersion();
      // The app replaces by itself only this home's lock holder with no
      // service or supervisor behind it: nothing would start it again. Any
      // other older gateway gets the warning below.
      const plainLocal = localOwner === "kirocrew";
      const homePid = plainLocal ? await homeLockHolderPid() : 0;
      // Only a gateway from this app's bundle was ever warned about: one the
      // lock alone made older and that lost the lock since is reused quietly.
      let warn = !homePid && bundlePath;
      if (homePid && homePid === keptPid) {
        // The person chose to keep this gateway earlier in this app session.
        glog(`older gateway: pid ${keptPid} on :${PORT} was kept earlier in this session, reusing it`);
      } else if (homePid) {
        glog(`older gateway ${decision.oldVersion} predates app ${appVersion} — replacing it`);
        const outcome = await replaceOlderGateway(homePid, rebindDepth, homeLockHolderPid, {
          oldVersion: decision.oldVersion, appVersion,
        });
        // A held-off gateway from this app's bundle gets the warning it always
        // had; any other one is kept quietly, as one the person kept.
        if (outcome === HELD_OFF && bundlePath) warn = true;
        else if (outcome !== "keep" && outcome !== HELD_OFF) return outcome;
        else keptPid = homePid;
      }
      if (warn) {
        // The app does not replace it by itself (a service or a supervisor
        // would start it again, it does not hold this home's lock, or it is
        // held off): the warning it always had, with the stop offered to an
        // orphan.
        glog(`bundled gateway ${decision.oldVersion} predates app ${appVersion} — warning before reuse`);
        const orphanPid = await orphanedHolderPid();
        const choice = await askAboutExistingGateway("stale", {
          localOwner, orphaned: Boolean(orphanPid), oldVersion: decision.oldVersion, appVersion,
        });
        if (choice === "quit") return "abort";
        if (choice === "stop-restart") return stopOrphanedGateway(orphanPid, rebindDepth);
      }
    }
    if (decision.action === "reuse" || decision.action === "warn-stale") {
      // Adopt-or-wait. Only a positive shutting-down verdict refuses adoption;
      // every ambiguity preserves historical fail-open reuse. Remote tunnels are
      // exempt because their local socket is not expected to clear on restart.
      let adoptedDraining = false;
      const readiness = remoteHost ? "unknown" : await fetchGatewayReadiness();
      if (readiness === "shutting-down") {
        glog(`gateway on :${PORT} answers but /api/ready reports shutting-down — refusing to adopt a draining gateway`);
        sendStatus("Waiting for the previous gateway to exit…");
        // Same drain race as the liveness path: a socket lookup can name no PID
        // while the gateway sheds its socket, and a gateway that has released
        // its socket but still holds the lock is never named by a socket probe
        // at all. Take one lookup, then fall back to the CLI's socket-
        // independent lock-holder probe instead of refusing on the miss.
        // An incumbent that stays unnameable is retried on the same capped
        // backoff as the liveness path, never spawned over blind; a probe that
        // refuses ends the launch on the probe-failed error instead.
        const drainCapture = await recoverIncumbentWithBackoff({
          capture: () => snapshotIncumbentForRespawn({
            snapshot: () => snapshotGatewayPortPids(PORT),
            blocksRespawn: (pids) => unverifiedIncumbent(pids),
            sleep: (ms) => new Promise((resolve) => setTimeoutFn(resolve, ms)),
            lockHolderProbe: () => probeLockHolderPid(),
            log: (message) => glog(`drain: ${message}`),
          }),
          sleep: (ms) => new Promise((resolve) => setTimeoutFn(resolve, ms)),
          cancelled: () => quitting() || Boolean(mainWindow()?.isDestroyed()),
          onWaiting: () => sendStatus(INCUMBENT_RETRY_STATUS),
          log: (message) => glog(`drain: ${message}`),
        });
        if (drainCapture.verdict === "cancelled") return "abort";
        if (drainCapture.verdict === "refused") {
          glog(`drain: could not verify the incumbent on :${PORT} — refusing an automatic respawn that could race gateway.lock`);
          return "probe-failed";
        }
        sendStatus("Waiting for the previous gateway to exit…");
        // "released" = the lock is released (incumbent gone), nothing to outwait;
        // "captured" names the pid to wait on before spawning.
        const drainingPids = drainCapture.verdict === "released" ? null : drainCapture.pids;
        if (await waitForPortFree()) {
          if (localOwner === "service") {
            // A service may be between release and manager rebind. Off macOS an
            // orphan classifies as service too, so wait a bounded grace and then
            // spawn.
            sendStatus("Waiting for the gateway to restart…");
            const verdict = await waitForServiceRebind({
              isPortBound: async () => (await probeGatewayPortBinding(PORT)) !== "free",
              sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
            });
            if (verdict === "rebound") {
              // Revalidate the replacement through the full identity/readiness
              // decision. One recursive pass prevents an unbounded drain loop.
              if (rebindDepth < 1) {
                glog(`service rebind: :${PORT} re-bound within the grace window — re-validating the new holder`);
                return resolveGatewayConflict(rebindDepth + 1);
              }
              glog(`service rebind: :${PORT} re-bound again at depth ${rebindDepth} — treating as adopt-anyway to avoid a validation loop`);
            } else {
              glog(`service rebind: :${PORT} stayed free past the grace window (no manager respawned it) — spawning fresh`);
            }
          }
          if (localOwner !== "service" || (await probeGatewayPortBinding(PORT)) === "free") {
            await waitForIncumbentExit(drainingPids, "drain");
            glog(`drain complete: :${PORT} released — spawning a fresh gateway`);
            return "spawn";
          }
        }
        // The holder is not ours to kill. Adopt loudly and let bounded recovery
        // respawn after its eventual death instead of spawning into EADDRINUSE.
        glog(`drain wait timed out — :${PORT} still held; adopting anyway (recovery will respawn if it dies)`);
        adoptedDraining = true;
      }
      glog(`reusing existing gateway on :${PORT} (${decision.reason}) — bundled backend NOT spawned`);
      setGatewayOwnership(classifyAdoptedGateway({ reason: decision.reason, localOwner: adoptOwner }));
      sendStatus(adoptedDraining
        ? "Connecting to the existing gateway…"
        : "Gateway already running ✓");
      return "reuse";
    }

    // Quitting the other family's app cannot end a gateway that outlived it, so
    // the takeover for an orphan offers the orphan stop instead.
    const orphanPid = await orphanedHolderPid();
    return resolveFamilyConflict(decision, {
      stopOrphan: orphanPid ? () => stopOrphanedGateway(orphanPid, rebindDepth) : null,
    });
  }

  return {
    isCurrentBundleGateway,
    isCurrentBundleGatewayForUpdate,
    resolveUnresponsiveHolder,
    resolveGatewayConflict,
  };
}

module.exports = { createHolderDecision };
