"use strict";

const { findKirocrewBin } = require("../../find-bin");
const { confirmedFree, forceStopPort, isKirocrewCommand } = require("../../gateway-stop");
const {
  canonicalWindowsPath,
  windowsGatewayExecutablePaths,
  windowsVenvBaseInterpreterLaunches,
  windowsListenPids,
  windowsListenPidsRetrying,
  windowsProcessCommand,
  windowsTaskkill,
} = require("../../windows-port");
const {
  waitForProcessExit,
  snapshotPortPids,
  incumbentSnapshotBlocksRespawn,
} = require("../../gateway-recovery");
const { LOCAL_GATEWAY_WAIT_MS } = require("../../gateway-wait");

const LSOF_CANDIDATES = ["/usr/sbin/lsof", "/usr/bin/lsof"];

// The address the gateway binds unless its operator widens it. The check stays
// on loopback: a listener on a non-loopback address makes Windows Firewall ask
// the user to allow the app, and on Windows a wildcard holder does not block a
// loopback bind, so loopback answers the question the respawn will ask.
const GATEWAY_BIND_HOST = "127.0.0.1";

/**
 * Whether a listener could bind `port` on the gateway's loopback address right
 * now. The probe listener is closed at once. Any bind error counts as "held".
 *
 * @param {number} port
 * @param {{ net?: typeof import("node:net") }} [deps]
 * @returns {Promise<boolean>}
 */
function portBindable(port, { net = require("node:net") } = {}) {
  return new Promise((resolve) => {
    const server = net.createServer();
    server.once("error", () => resolve(false));
    server.listen({ port, host: GATEWAY_BIND_HOST, exclusive: true }, () => server.close(() => resolve(true)));
  });
}

/**
 * Every descendant of `rootPid`, deepest first, from a `ps -A -o pid=,ppid=`
 * table. `rootPid` itself is not included.
 *
 * The desktop's own child can be a launcher that forks the real gateway rather
 * than exec'ing it (a package manager's shim is one). Signalling only that
 * child leaves the gateway alive, re-parented to init, still holding the port
 * and gateway.lock.
 *
 * @param {number} rootPid
 * @param {string} psTable  one `pid ppid` pair per line
 * @returns {number[]}
 */
function descendantPids(rootPid, psTable) {
  const children = new Map();
  for (const line of String(psTable || "").split(/\r?\n/)) {
    const [pid, ppid] = line.trim().split(/\s+/).map((value) => parseInt(value, 10));
    if (!Number.isInteger(pid) || !Number.isInteger(ppid) || pid <= 1) continue;
    if (!children.has(ppid)) children.set(ppid, []);
    children.get(ppid).push(pid);
  }
  const found = [];
  const seen = new Set([rootPid]);
  const walk = (pid) => {
    for (const child of children.get(pid) || []) {
      if (seen.has(child)) continue;
      seen.add(child);
      walk(child);
      found.push(child);
    }
  };
  walk(rootPid);
  return found;
}

/**
 * The operating-system view of whoever holds a gateway port: the LISTEN pids
 * (lsof, or netstat on Windows), a pid's command line and parent, whether a
 * Windows command line is a gateway this app may treat as its own, the
 * incumbent snapshot and exit wait that stand between a freed port and
 * gateway.lock, and the force-stop that clears a wedged holder.
 *
 * The listener and command probes take the supervisor's injected execFile,
 * fs, path and process, so node:test drives them with fakes. The Windows
 * force-stop path is the exception: its netstat, command-line and taskkill
 * calls go through windows-port.js with that module's own child_process, so
 * the injected execFile does NOT fake them. The supervisor keeps the decisions
 * that read these answers (occupancy versus identity, adopt versus respawn);
 * this module only asks the host.
 *
 * @param {object} deps
 * @param {() => string[]} deps.getSpawnedExecutablePaths  executables the
 *        CURRENT child was spawned from, read at call time.
 * @param {(port:number) => Promise<boolean>} [deps.isPortBindable]  force-stop's
 *        bind check for an empty netstat answer on Windows, and for an lsof
 *        probe that could not run on macOS and Linux.
 * @param {(ms:number) => Promise<void>} [deps.sleep]  the wait between bind
 *        checks while that answer stays refused, and between the Windows
 *        snapshot's netstat attempts.
 * @param {(pid:number) => Promise<boolean>} [deps.holdsHomeGatewayLock]  whether
 *        `pid` holds this home's gateway.lock open (home-lock.js). Injected
 *        because createHomeLock is composed after createPortHolders in the
 *        supervisor; null keeps service attestation unavailable.
 * @param {string} [deps.serviceLabel]  the installed gateway service's label
 *        (launchd Label / systemd unit name), read by attestation only.
 */
function createPortHolders({
  fs,
  os,
  path,
  execFile,
  processObj,
  dirname,
  isWindows: IS_WIN,
  log: glog,
  getSpawnedExecutablePaths,
  isPortBindable = portBindable,
  sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  holdsHomeGatewayLock = null,
  serviceLabel = "dev.kirocrew.gateway",
}) {
  const windowsRealpath = (candidate) => fs.realpathSync.native(candidate);

  function isTrustedWindowsGatewayCommand(command) {
    const gatewayBin = findKirocrewBin(
      fs,
      os,
      path,
      processObj.resourcesPath,
      dirname,
    );
    return isKirocrewCommand(command, {
      trustedExecutablePaths: [
        ...windowsGatewayExecutablePaths(gatewayBin, { realpathSync: windowsRealpath }),
        ...getSpawnedExecutablePaths(),
      ],
      // A source or pip venv's gateway listens from the venv's base
      // interpreter, a child of its `Scripts\python.exe` redirector. Trusted
      // only as a launch of the resolver's own `Scripts\kirocrew.exe`.
      trustedVenvLaunches: windowsVenvBaseInterpreterLaunches(gatewayBin, {
        readFileSync: fs.readFileSync,
        realpathSync: windowsRealpath,
      }),
      canonicalizePath: (candidate) => canonicalWindowsPath(candidate, windowsRealpath),
    });
  }

  // The Windows OS probes take the factory's injected execFile, exactly as the
  // POSIX ones do; production passes the real child_process.execFile.
  const winListenPids = (p) => windowsListenPids(p, { execFileFn: execFile });

  // For callers that refuse on a failed probe: one slow or failed netstat run
  // gets a second bounded attempt before it rejects.
  const winListenPidsRetrying = (p) => windowsListenPidsRetrying(p, {
    execFileFn: execFile,
    attempts: 2,
    timeoutMs: 5000,
    sleep,
    log: glog,
  });

  // Signal 0 probes without delivering on POSIX. EPERM still means the process
  // is alive and may be holding gateway.lock.
  function pidAlive(pid) {
    try { processObj.kill(pid, 0); return true; }
    catch (error) { return !!(error && error.code === "EPERM"); }
  }

  // Capture the listener while the socket is still bound. Once it clears,
  // neither lsof nor netstat can name the process still holding gateway.lock.
  // Its callers refuse on a failed probe, so on Windows one slow or failed
  // netstat run gets a second bounded attempt before it reads as unknown.
  function snapshotGatewayPortPids(probePort) {
    return snapshotPortPids({
      port: probePort,
      isWindows: IS_WIN,
      getWindowsPids: winListenPidsRetrying,
      getPosixPids: lsofListenPids,
    });
  }

  // The local mint's listener proof. The mint refuses when it cannot be taken,
  // so on Windows one failed or slow netstat run must not decide that: two
  // bounded attempts, rejecting with how the last one failed so the refusal can
  // say so. Force-stop's three of 10 s would hold a boot connect for ~31 s.
  // On macOS the question is first put about `ownPid` alone: the mint is
  // satisfied by that pid whoever else listens, and lsof answers for one process
  // several times faster than for all of them. Any other answer takes the full
  // snapshot; a probe that could not run is "could not establish", as there.
  // Linux takes the full snapshot at once: there `lsof -p` slows down with the
  // open-file limit, past its timeout when that limit is unbounded (a container),
  // while the full question takes milliseconds at any limit.
  async function mintPortPids(probePort, ownPid) {
    if (IS_WIN) {
      return windowsListenPidsRetrying(probePort, { execFileFn: execFile, attempts: 2, timeoutMs: 5000, sleep });
    }
    if (processObj.platform !== "darwin") return snapshotGatewayPortPids(probePort);
    const own = await lsofListenPids(probePort, { pid: ownPid }).catch(() => null);
    if (own === null || own.includes(ownPid)) return own;
    return snapshotGatewayPortPids(probePort);
  }

  function unverifiedIncumbent(pids) {
    return incumbentSnapshotBlocksRespawn({ pids, isWindows: IS_WIN });
  }

  // Port free is not lock free. Wait for captured incumbent PIDs to die so the
  // kernel has released gateway.lock before attempting the replacement spawn.
  // `options` ({ isServing, timeoutMs, pollMs }) lets a caller also stop on a
  // holder that starts answering; see waitForProcessExit.
  async function waitForIncumbentExit(pids, label, options = {}) {
    const verdict = await waitForProcessExit({
      ...options,
      pids,
      isAlive: pidAlive,
      sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    });
    if (verdict === "timeout") {
      glog(`${label}: incumbent gateway process still alive after the exit grace (port already free) — spawning anyway; a lock refusal will surface via the start-failure watcher`);
    }
    return verdict;
  }

  // Packaged GUI apps inherit a minimal PATH. macOS and Linux install lsof in
  // different absolute locations; probe both before falling back to PATH.
  function resolveLsof() {
    for (const candidate of LSOF_CANDIDATES) {
      try { if (fs.existsSync(candidate)) return candidate; }
      catch { /* unreadable candidate */ }
    }
    return "lsof";
  }

  // `pid` narrows the question to that one process.
  function lsofListenPids(probePort, { pid = 0 } = {}) {
    return new Promise((resolve, reject) => {
      execFile(
        resolveLsof(),
        ["-nP", ...(pid ? ["-a", "-p", String(pid)] : []), `-iTCP:${probePort}`, "-sTCP:LISTEN", "-t"],
        { timeout: 5000 },
        (error, stdout) => {
          // lsof exits non-zero with empty output for no match. An EXECUTE
          // failure, or a run killed at the timeout, is unknown: reading it as
          // a free port would report a held port free and permit blind kills.
          if (error && (error.code === "ENOENT" || error.code === "EACCES" ||
              error.killed || error.signal)) {
            reject(error);
            return;
          }
          resolve(String(stdout || "").split(/\s+/)
            .map((value) => parseInt(value, 10))
            .filter((value) => Number.isInteger(value) && value > 1));
        },
      );
    });
  }

  // Whether `pid` has `file` open, from lsof's own view of the process. A pid
  // recorded in a lock file can be reused; an open descriptor on that exact
  // path cannot be left behind by a process that has exited. Resolves false on
  // any probe failure, so an unreadable host never authorises a stop.
  function lsofHoldsFile(pid, file) {
    return new Promise((resolve) => {
      execFile(
        resolveLsof(),
        ["-nP", "-a", "-p", String(pid), "-Fn"],
        { timeout: 5000 },
        (error, stdout) => {
          if (error && !stdout) { resolve(false); return; }
          resolve(String(stdout || "").split("\n").some((line) => line === `n${file}`));
        },
      );
    });
  }

  function psCommand(pid) {
    return new Promise((resolve) => {
      execFile(
        "/bin/ps",
        ["-p", String(pid), "-o", "command="],
        { timeout: 5000 },
        (_error, stdout) => resolve(String(stdout || "")),
      );
    });
  }

  // PPID 1 marks a gateway a service manager may own, which must never be
  // evicted into a launchd/systemd respawn race. An orphan has that parent too;
  // on macOS isLaunchdJob tells the two apart.
  function psPpid(pid) {
    return new Promise((resolve) => {
      execFile(
        "/bin/ps",
        ["-p", String(pid), "-o", "ppid="],
        { timeout: 5000 },
        (_error, stdout) => resolve(String(stdout || "")),
      );
    });
  }

  // A pid's process group, raw; "" when ps fails.
  function psGroup(pid) {
    return new Promise((resolve) => {
      execFile(
        "/bin/ps",
        ["-p", String(pid), "-o", "pgid="],
        { timeout: 5000 },
        (_error, stdout) => resolve(String(stdout || "")),
      );
    });
  }

  // macOS only: the pids launchd runs as jobs in this user's gui and user
  // domains and in the system domain. PPID 1 alone cannot tell a LaunchAgent
  // gateway from an orphan the previous app left behind (both are children of
  // launchd), but only the agent is a job. Resolves null when any domain cannot
  // be read or lists no services, so the caller keeps its fail-closed verdict.
  function launchdJobPids() {
    let uid;
    try {
      uid = typeof processObj.getuid === "function" ? processObj.getuid() : os.userInfo().uid;
    } catch {
      return Promise.resolve(null);
    }
    if (!Number.isInteger(uid)) return Promise.resolve(null);
    const readDomain = (domain) => new Promise((resolve) => {
      execFile(
        "/bin/launchctl",
        ["print", domain],
        { timeout: 5000, maxBuffer: 8 * 1024 * 1024 },
        (error, stdout) => resolve(error ? null : launchdServicePids(stdout)),
      );
    });
    return Promise.all([`gui/${uid}`, `user/${uid}`, "system"].map(readDomain)).then((sets) => {
      if (sets.some((set) => set === null)) return null;
      return new Set(sets.flatMap((set) => [...set]));
    });
  }

  // macOS only: whether launchd runs `pid` as a job. null when the job list
  // cannot be read, which the service-managed check reads as a service.
  function isLaunchdJob(pid) {
    return launchdJobPids().then((jobs) => (jobs ? jobs.has(Number(pid)) : null));
  }

  // The pid launchd runs the installed gateway service as, from
  // `launchctl print gui/<uid>/<label>`. 0 when the job is not loaded, not
  // running, or cannot be read: an unproven answer attests nothing.
  function launchdServicePid(label) {
    let uid;
    try {
      uid = typeof processObj.getuid === "function" ? processObj.getuid() : os.userInfo().uid;
    } catch {
      return Promise.resolve(0);
    }
    if (!Number.isInteger(uid)) return Promise.resolve(0);
    return new Promise((resolve) => {
      execFile(
        "/bin/launchctl",
        ["print", `gui/${uid}/${label}`],
        { timeout: 5000, maxBuffer: 1024 * 1024 },
        (error, stdout) => {
          if (error) { resolve(0); return; }
          const match = /^\s*pid = (\d+)\s*$/m.exec(String(stdout || ""));
          const pid = match ? parseInt(match[1], 10) : 0;
          resolve(Number.isInteger(pid) && pid > 0 ? pid : 0);
        },
      );
    });
  }

  // The MainPID systemd runs the installed gateway unit as. 0 when the unit
  // is not loaded, inactive, or systemctl cannot be read.
  function systemdServicePid(unit) {
    return new Promise((resolve) => {
      execFile(
        "/bin/systemctl",
        ["show", "--property=MainPID", "--value", unit],
        { timeout: 5000 },
        (error, stdout) => {
          if (error) { resolve(0); return; }
          const pid = parseInt(String(stdout || "").trim(), 10);
          resolve(Number.isInteger(pid) && pid > 0 ? pid : 0);
        },
      );
    });
  }

  // Whether the OS service manager attests `pid` as this home's installed
  // gateway service: `pid` is the pid the manager runs the service job/unit
  // as (launchd job pid on macOS, systemd MainPID on Linux) AND `pid` holds
  // this home's gateway.lock open. Both facts are the host's, not the
  // process's argv: a renamed wrapper, a hook bootstrap, or a dev checkout
  // running as the service classifies "service" (reuse, never evict) instead
  // of "foreign" (the port-conflict refusal). Either fact alone proves
  // nothing -- a pid can be reused and a lock file outlives its writer -- so
  // an unprovable leg resolves false. Windows has neither manager here and
  // proves its gateway through the trusted-executable path instead.
  function attestServiceGateway(pid) {
    if (IS_WIN || !holdsHomeGatewayLock) return Promise.resolve(false);
    const servicePid = processObj.platform === "darwin"
      ? launchdServicePid(serviceLabel)
      : processObj.platform === "linux"
        ? systemdServicePid(serviceLabel.endsWith(".service") ? serviceLabel : `${serviceLabel}.service`)
        : Promise.resolve(0);
    return servicePid.then(async (servicePidValue) => {
      if (!servicePidValue || servicePidValue !== Number(pid)) return false;
      return Boolean(await holdsHomeGatewayLock(pid));
    });
  }

  // Every live descendant of `pid`, deepest first. Empty when ps cannot run
  // or hangs: the caller still signals `pid` itself, exactly as before. The
  // execFile timeout only signals ps; a ps stuck in an uninterruptible read
  // never exits, so a JS-side deadline keeps recovery from waiting forever.
  function posixDescendantPids(pid) {
    return new Promise((resolve) => {
      const deadline = setTimeout(() => resolve([]), 6000);
      if (typeof deadline.unref === "function") deadline.unref();
      execFile(
        "/bin/ps",
        ["-A", "-o", "pid=,ppid="],
        { timeout: 5000 },
        (error, stdout) => {
          clearTimeout(deadline);
          resolve(error ? [] : descendantPids(pid, stdout));
        },
      );
    });
  }

  /**
   * @param {number} probePort
   * @param {{ onBindWait?: () => void, isAborted?: () => boolean }} [o]
   *        `onBindWait` is called once when a port with no known owner refuses
   *        a bind and recovery starts waiting for it to free; `isAborted` ends
   *        that wait.
   */
  async function forceStopGatewayPort(probePort, { onBindWait = null, isAborted = null } = {}) {
    if (IS_WIN) {
      return forceStopPort(probePort, {
        // Recovery fails closed on a probe error, so one slow netstat spawn
        // would strand a gateway whose kill already worked: a busy host pushed
        // netstat past its bound once and the app stopped at "restart required".
        getListenPids: (p) => windowsListenPidsRetrying(p, { execFileFn: execFile, log: glog }),
        getCommand: windowsProcessCommand,
        kill: (pid) => windowsTaskkill(pid, {
          isTrustedCommand: isTrustedWindowsGatewayCommand,
        }),
        sleep,
        isKirocrew: isTrustedWindowsGatewayCommand,
        failClosedOnProbeError: true,
        // netstat can leave a held port out of its table, so "no owner" is
        // checked with a real bind before recovery respawns into the port. A
        // netstat that fails every attempt is settled by the same bind. A
        // gateway that served connections leaves the port refusing binds for a
        // while after it exits, so a refusal is waited out for as long as the
        // splash already allows a Windows gateway to start.
        confirmFree: (p) => isPortBindable(p),
        confirmFreeWaitMs: LOCAL_GATEWAY_WAIT_MS,
        onConfirmFreeWait: onBindWait,
        isAborted,
        log: glog,
      });
    }
    const result = await forceStopPort(probePort, {
      getListenPids: lsofListenPids,
      getCommand: psCommand,
      getPpid: psPpid,
      // An orphan nothing restarts is evicted like any wedged holder.
      isLaunchdJob: processObj.platform === "darwin" ? isLaunchdJob : null,
      // A service gateway attested by its manager + this home's lock is never
      // signalled, whatever spelling its launcher chose.
      attestServiceGateway: attestServiceGateway,
      kill: (pid, signal) => processObj.kill(pid, signal),
      sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
      failClosedOnProbeError: true,
      log: glog,
    });
    if (!result.probeFailed) return result;
    // lsof can be missing for good, so a failed probe is settled with a real
    // bind: a port that opens within the wait the splash already allows is
    // free, and one that never does goes to the restart-required dialog.
    const bindable = await confirmedFree(probePort, {
      confirmFree: (p) => isPortBindable(p),
      waitMs: LOCAL_GATEWAY_WAIT_MS,
      sleep,
      onWait: onBindWait,
      isAborted,
      log: glog,
    });
    if (!bindable) return result;
    const { probeFailed: _probeFailed, ...probed } = result;
    return { ...probed, freed: true };
  }

  return {
    windowsRealpath,
    isTrustedWindowsGatewayCommand,
    posixDescendantPids,
    winListenPids,
    winListenPidsRetrying,
    lsofListenPids,
    lsofHoldsFile,
    psCommand,
    psPpid,
    psGroup,
    launchdJobPids,
    isLaunchdJob,
    launchdServicePid,
    systemdServicePid,
    attestServiceGateway,
    snapshotGatewayPortPids,
    mintPortPids,
    unverifiedIncumbent,
    waitForIncumbentExit,
    forceStopGatewayPort,
  };
}

/**
 * The running job pids in one `launchctl print <domain>` listing: the rows of
 * its `services = { ... }` block, each `<pid> <status> <label>`, where a job
 * that is not running shows pid 0. Returns null when the block is missing or
 * has no rows, because a listing with no services is not one this parser
 * understands, and the caller must then fail closed.
 *
 * @param {string} stdout
 * @returns {Set<number>|null}
 */
function launchdServicePids(stdout) {
  const lines = String(stdout || "").split("\n");
  const start = lines.findIndex((line) => /^\s*services = \{\s*$/.test(line));
  if (start < 0) return null;
  const pids = new Set();
  let rows = 0;
  for (const line of lines.slice(start + 1)) {
    if (/^\s*\}\s*$/.test(line)) break;
    const match = /^\s*(-?\d+)\s+\S+\s+\S/.exec(line);
    if (!match) continue;
    rows += 1;
    const pid = parseInt(match[1], 10);
    if (pid > 0) pids.add(pid);
  }
  return rows ? pids : null;
}

module.exports = { createPortHolders, descendantPids, launchdServicePids };
