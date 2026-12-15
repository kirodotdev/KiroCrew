"use strict";

/**
 * Supervise this computer's local controller for connected computers when the
 * desktop app points at a Remote Crew and no local gateway runs (issue 29949,
 * G1/G2).
 *
 * The child is `kirocrew connected-computer desktop-host`. It speaks one JSON
 * object per line on its own stdin/stdout and opens no socket, so nothing but
 * this main process can ask it anything. It holds the grant store, the OS
 * keyring adapter, the Off generation and the controller lock the local
 * gateway would hold; this module only starts it, routes requests to it, and
 * stops it.
 *
 * Lifetime:
 * - it starts only when main.js asks, and spawns only after the switch reads
 *   on; a read that finds it off has already revoked every active grant in the
 *   data home, so a share left by an Off made while nothing ran never comes back;
 * - stdin is the lifeline: ending it is the graceful stop (the host stops every
 *   connector and keeps every grant); SIGTERM follows after STOP_GRACE_MS;
 * - exit EXIT_DISABLED (the local switch is off) and EXIT_ELSEWHERE (a local
 *   gateway runs this computer's connectors) are final for this launch;
 * - any other exit respawns after RESPAWN_DELAY_MS, at most MAX_RESPAWNS times
 *   in a row before the state reads "failed".
 *
 * A consent-only host (`consentOnly`) is the same child for one share asked
 * for from the local gateway's dashboard (connected-computers.js): its hello
 * says `consent_only` and answers state "consent", it serves only describe and
 * share, and it is stopped when that share ends and never respawned.
 *
 * Every dependency is injected: no electron, fs, child_process or network
 * import, so the whole lifecycle is testable with fakes.
 */

// Plain data from a module with no Electron or I/O at load.
const { DEFAULT_REMOTE_BIN } = require("../../remote-token");

const HOST_ARGS = Object.freeze(["connected-computer", "desktop-host"]);
const EXIT_PROTOCOL = 2;
const EXIT_DISABLED = 3;
const EXIT_ELSEWHERE = 4;
const RESPAWN_DELAY_MS = 5000;
const STOP_GRACE_MS = 8000;
const MAX_RESPAWNS = 5;
const MAX_PENDING = 16;
// A reply is a few kilobytes at most; a line this long is a broken child.
const MAX_STDOUT_BUFFER = 1024 * 1024;
const DEFAULT_TIMEOUT_MS = 30000;
// States a host is still on its way out of; every other state is settled.
const UNSETTLED = new Set(["checking", "starting", "restarting"]);
// The host refuses a hello naming more, so one more is never sent.
const MAX_INSTANCES = 16;
// The same shapes desktop_host.parse_instances accepts: an SSH destination is
// never an option (leading "-") or shell text, a remote path is plain.
const SSH_FIRST = new Set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.@:[]");
const SSH_CHARS = new Set([...SSH_FIRST, "-"]);
const REMOTE_BIN_CHARS = new Set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_./~+-");

/**
 * The Remote Crew connections this app configured (`remoteHosts`, keyed by the
 * local port its forward listens on), in the shape the host's hello takes.
 * Only this app's own store is read: a page never names a connection. An
 * entry the host would refuse is left out here, so one bad entry does not
 * keep every other crew from being shared with.
 *
 * @param {{get: (key: string) => unknown}} store
 * @returns {Array<{id: string, name: string, ssh_host: string, remote_bin: string, remote_port: number, local_port: number}>}
 */
function instancesFromStore(store) {
  const hosts = (store && store.get("remoteHosts")) || {};
  const out = [];
  for (const [key, config] of Object.entries(hosts)) {
    if (out.length >= MAX_INSTANCES) break;
    if (!config || typeof config.host !== "string" || config.host.length < 1
      || config.host.length > 253 || !SSH_FIRST.has(config.host[0])
      || [...config.host].some((ch) => !SSH_CHARS.has(ch))) continue;
    const localPort = Number.parseInt(key, 10);
    if (String(localPort) !== key || localPort < 1 || localPort > 65535) continue;
    // The desktop's default path is a sentinel for "search the usual places",
    // as remote-token.js reads it; the host gets "" so Python searches too.
    const rawBin = typeof config.binPath === "string" ? config.binPath.trim() : "";
    const remoteBin = rawBin === DEFAULT_REMOTE_BIN ? "" : rawBin;
    if (remoteBin.length > 512 || [...remoteBin].some((ch) => !REMOTE_BIN_CHARS.has(ch))) continue;
    const rawRemote = String(config.remotePort || "").trim();
    // A blank remote port is the local one, as the tunnel and token paths read it.
    const remotePort = rawRemote === "" ? localPort : Number.parseInt(rawRemote, 10);
    if (!Number.isInteger(remotePort) || remotePort < 0 || remotePort > 65535) continue;
    if (rawRemote !== "" && String(remotePort) !== rawRemote) continue;
    const name = typeof config.defaultName === "string" && config.defaultName
      ? config.defaultName.slice(0, 200)
      : config.host;
    out.push({
      id: `desktop-${localPort}`,
      name,
      ssh_host: config.host,
      remote_bin: remoteBin,
      remote_port: remotePort,
      local_port: localPort,
    });
  }
  return out;
}

function createConnectedComputersHost({
  spawn,
  resolveBin,
  getEnv = () => ({}),
  getInstances = () => [],
  // False on a system with no sharing plan (Linux, macOS and Windows have one).
  supported = true,
  enabled = () => false,
  // True for one share from the local gateway's dashboard: the hello says
  // consent_only, it serves describe and share only, takes no lock and starts
  // no connector, and it is never respawned.
  consentOnly = false,
  onState = () => {},
  log = () => {},
  setTimeoutFn = setTimeout,
  clearTimeoutFn = clearTimeout,
}) {
  let child = null;
  let wanted = false;
  let state = "stopped";
  let protection = "";
  let nextId = 1;
  let helloId = 0;
  let crashes = 0;
  let respawnTimer = null;
  let graceTimer = null;
  // True while an asynchronous switch read is in flight (spawnHost).
  let checking = false;
  // The connections the hello carried, to catch an edit made before its reply.
  let helloInstances = "";
  let buffer = "";
  // id -> { resolve, timer }
  const pending = new Map();
  // startAndWait callers, told the first settled state.
  let settledWaiters = [];

  function setState(next) {
    if (next === state) return;
    state = next;
    try {
      onState(next);
    } catch {
      // A listener's failure never stops the supervisor.
    }
    if (!UNSETTLED.has(next)) {
      const waiters = settledWaiters;
      settledWaiters = [];
      for (const wake of waiters) wake(next);
    }
  }

  function settle(id, reply) {
    const entry = pending.get(id);
    if (!entry) return;
    pending.delete(id);
    if (entry.timer) clearTimeoutFn(entry.timer);
    entry.resolve(reply);
  }

  function settleAll(reply) {
    for (const id of [...pending.keys()]) settle(id, reply);
  }

  function write(obj) {
    if (!child || !child.stdin) return false;
    try {
      child.stdin.write(JSON.stringify(obj) + "\n");
      return true;
    } catch (error) {
      log(`connected computers: could not write to the host: ${error && error.message}`);
      return false;
    }
  }

  function onLine(line) {
    let reply;
    try {
      reply = JSON.parse(line);
    } catch {
      // Not ours (a stray print the host could not redirect); never a reply.
      log(`connected computers: host said: ${line.slice(0, 200)}`);
      return;
    }
    if (!reply || typeof reply !== "object" || typeof reply.id !== "number") return;
    if (reply.id === helloId) {
      helloId = 0;
      if (reply.ok === true && typeof reply.state === "string") {
        protection = typeof reply.protection === "string" ? reply.protection : "";
        if (reply.state === "running") crashes = 0;
        setState(reply.state);
        // An edit saved while the hello was unanswered found no running host to
        // tell; send the latest list now, ahead of any request on the pipe.
        if (state === "running" && JSON.stringify(getInstances()) !== helloInstances) {
          void syncInstances();
        }
      } else {
        log(`connected computers: the host refused hello: ${reply.code || "unknown"}`);
        setState("failed");
      }
    }
    settle(reply.id, reply);
  }

  function onData(proc, chunk) {
    if (proc !== child) return;
    buffer += String(chunk);
    let index = buffer.indexOf("\n");
    while (index !== -1) {
      const line = buffer.slice(0, index).trim();
      buffer = buffer.slice(index + 1);
      if (line) onLine(line);
      index = buffer.indexOf("\n");
    }
    if (buffer.length > MAX_STDOUT_BUFFER) {
      log("connected computers: the host wrote an endless line; stopping it");
      buffer = "";
      try {
        proc.kill("SIGTERM");
      } catch {
        // Already gone; its exit handler runs either way.
      }
    }
  }

  function scheduleRespawn() {
    if (respawnTimer || !wanted) return;
    if (consentOnly) {
      // Nothing to keep running: the share it was started for is told it failed.
      wanted = false;
      setState("failed");
      return;
    }
    crashes += 1;
    if (crashes > MAX_RESPAWNS) {
      log("connected computers: the host keeps exiting; not restarting it");
      wanted = false;
      setState("failed");
      return;
    }
    setState("restarting");
    respawnTimer = setTimeoutFn(() => {
      respawnTimer = null;
      if (wanted && !child && !checking) spawnHost();
    }, RESPAWN_DELAY_MS);
  }

  function onExit(proc, code, signal) {
    if (proc !== child) return;
    child = null;
    buffer = "";
    helloId = 0;
    if (graceTimer) {
      clearTimeoutFn(graceTimer);
      graceTimer = null;
    }
    settleAll({ ok: false, code: "host_exited" });
    log(`connected computers: host exited (code=${code} signal=${signal})`);
    // A consent-only host serves one share; a new share starts a new one.
    if (consentOnly) wanted = false;
    if (!wanted) {
      if (state !== "disabled" && state !== "elsewhere" && state !== "failed") setState("stopped");
      return;
    }
    if (code === EXIT_DISABLED) {
      wanted = false;
      setState("disabled");
      return;
    }
    if (code === EXIT_ELSEWHERE) {
      wanted = false;
      setState("elsewhere");
      return;
    }
    if (code === EXIT_PROTOCOL) {
      // The same build would make the same mistake again.
      wanted = false;
      setState("failed");
      return;
    }
    scheduleRespawn();
  }

  // Reads the switch, then spawns. The app's reader answers a promise (the
  // query is a subprocess that must not hold the main thread); a plain value
  // is taken as it is.
  function spawnHost() {
    let on;
    try {
      on = enabled();
    } catch {
      on = null;
    }
    if (on && typeof on.then === "function") {
      // Not "starting": nothing is spawned yet, and the menu stays hidden.
      setState("checking");
      checking = true;
      Promise.resolve(on).then((value) => value, () => null).then((value) => {
        checking = false;
        // A stop, or a host already running, while the switch was read wins.
        if (!wanted || child) return;
        spawnChecked(value);
      });
      return true;
    }
    return spawnChecked(on);
  }

  function spawnChecked(on) {
    if (on !== true) {
      wanted = false;
      // Only an authoritative off is "disabled" (its read revoked every active
      // grant); an unknown read (null) revoked nothing. "unknown" keeps the
      // menu hidden; "failed" is a spawned host's.
      setState(on === false ? "disabled" : "unknown");
      return false;
    }
    let proc;
    try {
      proc = spawn(resolveBin(), [...HOST_ARGS], {
        stdio: ["pipe", "pipe", "pipe"],
        env: getEnv(),
        windowsHide: true,
      });
    } catch (error) {
      log(`connected computers: could not start the host: ${error && error.message}`);
      scheduleRespawn();
      return;
    }
    child = proc;
    buffer = "";
    if (proc.stdout) proc.stdout.on("data", (chunk) => onData(proc, chunk));
    if (proc.stderr) {
      proc.stderr.on("data", (chunk) => {
        for (const line of String(chunk).split("\n")) {
          if (line.trim()) log(`connected computers: ${line.trim().slice(0, 500)}`);
        }
      });
    }
    // A write to an exited host's stdin is reported by its exit, not thrown.
    if (proc.stdin && typeof proc.stdin.on === "function") proc.stdin.on("error", () => {});
    proc.on("error", (error) => onExit(proc, null, `error: ${error && error.message}`));
    proc.on("exit", (code, signal) => onExit(proc, code, signal));
    setState("starting");
    helloId = nextId++;
    // No timeout: an unanswered hello ends with the host's exit.
    pending.set(helloId, { resolve: () => {}, timer: null });
    const instances = getInstances();
    helloInstances = JSON.stringify(instances);
    write(consentOnly
      ? { id: helloId, op: "hello", instances, consent_only: true }
      : { id: helloId, op: "hello", instances });
  }

  /** Start the host; false when this computer or configuration cannot run one. */
  function start() {
    if (!supported) {
      setState("unavailable");
      return false;
    }
    const instances = getInstances();
    // A consent-only host shares with the local gateway's connections, so it
    // needs none of the app's own.
    if (!Array.isArray(instances) || (instances.length === 0 && !consentOnly)) return false;
    wanted = true;
    if (child || respawnTimer || checking) return true;
    crashes = 0;
    return spawnHost() !== false;
  }

  /** Graceful stop: end the lifeline now, SIGTERM after the grace. */
  function stop() {
    wanted = false;
    if (respawnTimer) {
      clearTimeoutFn(respawnTimer);
      respawnTimer = null;
    }
    const proc = child;
    if (!proc) {
      // Stopped while the switch was being read: nothing will be spawned.
      if (checking) setState("stopped");
      return;
    }
    try {
      if (proc.stdin) proc.stdin.end();
    } catch {
      // The grace kill below still runs.
    }
    if (!graceTimer) {
      graceTimer = setTimeoutFn(() => {
        graceTimer = null;
        if (child === proc) {
          try {
            proc.kill("SIGTERM");
          } catch {
            // Already gone.
          }
        }
      }, STOP_GRACE_MS);
    }
  }

  /**
   * Ask the running host one thing. Never rejects: resolves the host's reply or
   * `{ok: false, code}` with not_running, busy, timeout or host_exited.
   */
  function request(op, fields = {}, { timeoutMs = DEFAULT_TIMEOUT_MS } = {}) {
    const serving = consentOnly ? state === "consent" : state === "running";
    if (!child || !serving) return Promise.resolve({ ok: false, code: "not_running" });
    if (pending.size >= MAX_PENDING) return Promise.resolve({ ok: false, code: "busy" });
    const id = nextId++;
    return new Promise((resolve) => {
      const timer = setTimeoutFn(() => {
        if (!pending.has(id)) return;
        pending.delete(id);
        resolve({ ok: false, code: "timeout" });
      }, timeoutMs);
      pending.set(id, { resolve, timer });
      if (!write({ ...fields, id, op })) settle(id, { ok: false, code: "host_exited" });
    });
  }

  /**
   * Start the host and resolve the first settled state its hello (or its
   * exit) reports, or "timeout". Never rejects.
   */
  function startAndWait({ timeoutMs = DEFAULT_TIMEOUT_MS } = {}) {
    if (start() === false) return Promise.resolve(UNSETTLED.has(state) ? "stopped" : state);
    if (!UNSETTLED.has(state)) return Promise.resolve(state);
    return new Promise((resolve) => {
      let done = false;
      const finish = (value) => {
        if (done) return;
        done = true;
        clearTimeoutFn(timer);
        resolve(value);
      };
      const timer = setTimeoutFn(() => {
        settledWaiters = settledWaiters.filter((wake) => wake !== finish);
        finish("timeout");
      }, timeoutMs);
      settledWaiters.push(finish);
    });
  }

  /** Re-send the app's Remote Crew connections after an edit. */
  function syncInstances() {
    if (!child || state !== "running") return Promise.resolve({ ok: false, code: "not_running" });
    return request("instances", { items: getInstances() });
  }

  return Object.freeze({
    start,
    startAndWait,
    stop,
    request,
    syncInstances,
    state: () => state,
    protection: () => protection,
  });
}

module.exports = {
  createConnectedComputersHost,
  instancesFromStore,
  HOST_ARGS,
  MAX_INSTANCES,
  EXIT_PROTOCOL,
  EXIT_DISABLED,
  EXIT_ELSEWHERE,
  RESPAWN_DELAY_MS,
  STOP_GRACE_MS,
  MAX_RESPAWNS,
  MAX_PENDING,
  MAX_STDOUT_BUFFER,
};
