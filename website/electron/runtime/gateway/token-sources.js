"use strict";

const { getRemoteHostConfig } = require("../../host-config");
const { validateRemoteSettings } = require("../../validation");
const { findSshBin } = require("../../find-bin");
const {
  buildRemoteTokenCommand,
  buildRemoteTokenSshArgs,
  describeSshFailure,
  parseTokenFromStdout,
} = require("../../remote-token");
const { defaultedPort } = require("../../gateway-auth-hint");
const { dialTarget, listenerSecretsFor, mintLocalToken: mintTokenFromHome } = require("../../local-token");
const { resolveHome } = require("../../home-dir");

// How long a boot connect looks for the credential of its own gateway, and how
// often. The gateway publishes it right after it starts to serve.
const CREDENTIAL_WAIT_MS = 1_000;
const CREDENTIAL_POLL_MS = 25;

/**
 * Where a dashboard token comes from: minted locally against this machine's
 * `.local_secret`, or fetched over SSH from the crew configured for a port.
 *
 * The local mint is the security-sensitive half. It sends the machine's
 * secret, so it runs only for a gateway this process spawned, that is still
 * alive, and that the kernel names as the port's listener: our child itself,
 * or a direct child of it that holds this data home's gateway.lock (the case
 * where our child is a launcher); everything else falls through to the SSH
 * path and then to the token prompt.
 *
 * @param {object} deps
 * @param {(port: number, ownPid: number) => Promise<number[]|null>} deps.mintPortPids
 *        the kernel's listener pids for a port, or `ownPid` alone when that
 *        process is one of them; null or a rejection is "could not establish".
 * @param {() => object|null} deps.getGatewayProcess  the supervisor's current
 *        child, re-read at every site because it changes across awaits.
 * @param {(pid: number) => Promise<string>} deps.psPpid  the raw
 *        `ps -o ppid=` stdout for a pid; anything that does not parse as an
 *        integer is "not our child".
 * @param {(pid: number) => Promise<boolean>} deps.holdsHomeGatewayLock
 *        whether this data home's gateway.lock names `pid` and `pid` has it
 *        open, the same two facts the supervisor's stuck-gateway path proves.
 * @param {() => Promise<boolean>} [deps.gatewayStarting]  whether the gateway at
 *        `backendUrl` is still starting: it says so (`/api/ready`), or it is too
 *        busy to answer in time.
 */
function createTokenSources({
  store,
  port: PORT,
  backendUrl: BACKEND_URL,
  execFile,
  fs,
  path,
  http,
  isWindows,
  log: glog,
  sendStatus,
  mintPortPids,
  getGatewayProcess,
  psPpid,
  holdsHomeGatewayLock,
  gatewayStarting = async () => false,
  setTimeoutFn = setTimeout,
}) {
  // The app window host asks for a token every few seconds, so a refusal that
  // holds (a remote crew on the port, no gateway of ours) would otherwise
  // write the same line on every tick. Each refusal is logged when it first
  // appears and again only after the reason changes or a mint goes ahead.
  // This shapes the log only: every refusal still returns "".
  let lastRefusal = null;
  function refuse(message) {
    if (message !== lastRefusal) {
      glog(message);
      lastRefusal = message;
    }
    return "";
  }

  function fetchRemoteToken(tokenPort) {
    const config = getRemoteHostConfig(store, tokenPort || PORT);
    if (!config || !config.host) return Promise.resolve({ token: "", error: null });
    const { host: remoteHost, binPath, remotePort, remotePath } = config;
    const validationError = validateRemoteSettings(
      remoteHost,
      binPath,
      remotePort,
      remotePath,
    );
    if (validationError) {
      console.error(`Refusing SSH token fetch: ${validationError}`);
      return Promise.resolve({ token: "", error: validationError });
    }

    const effectivePort = remotePort || tokenPort || PORT;
    const remoteCommand = buildRemoteTokenCommand(binPath, {
      port: effectivePort,
      remotePath: remotePath || undefined,
    });
    const timeoutMs = Math.max(store.get("sshTimeoutMs") || 20000, 5000);
    const sshArgs = buildRemoteTokenSshArgs(remoteHost, remoteCommand, { timeoutMs });
    const sshBin = findSshBin(fs, path, isWindows);
    if (!sshBin) {
      const error = "ssh client not found: the Windows system directory did not resolve.";
      console.error(`Refusing SSH token fetch: ${error}`);
      return Promise.resolve({ token: "", error });
    }

    return new Promise((resolve) => {
      sendStatus("Fetching token from remote dev desktop…");
      glog(`SSH token fetch: ${sshBin} ${remoteHost} for port ${effectivePort}`);
      execFile(
        sshBin,
        sshArgs,
        { timeout: timeoutMs, windowsHide: true },
        (error, stdout, stderr) => {
          if (error) {
            console.error("SSH token fetch failed:", error.message);
            if (stderr) console.error("SSH stderr:", stderr.trim().slice(0, 500));
            resolve({
              token: "",
              error: describeSshFailure(error, stderr, { sshBin, remoteHost, timeoutMs }),
            });
            return;
          }
          resolve({ token: parseTokenFromStdout(stdout), error: null });
        },
      );
    });
  }

  /**
   * Mint a dashboard token for `targetBackendUrl`.
   *
   * The token is delivered to the URL it was minted for, unchanged: the mint only
   * produces one after confirming this gateway holds every loopback family that
   * URL's host resolves to (`listenerSecretsFor`), so the host as written can
   * reach no other listener. Every refusal below answers with the same empty
   * string a miss produces, so a refusal and an absent credential are one case
   * for the caller.
   *
   * @returns {Promise<string>}
   */
  async function mintLocalToken(targetBackendUrl = BACKEND_URL) {
    // The secret is the thing that must not leave this machine, so the check
    // belongs here rather than on the adoption. `local-token.js` sends
    // `X-Local-Secret` to whatever answers a literal loopback origin, and an
    // `ssh -L` local end is one, so a gateway forwarded from another machine
    // receives it -- and the header is on the wire before its 403 is read, so
    // there is no recovering afterwards.
    //
    // The ONLY thing that authorises the send is first-hand knowledge: this
    // process started that gateway and that child is still alive, on our own
    // port. Nothing else is asked, and in particular the port's LISTEN owner is
    // NOT asked, because the answer cannot be trusted for this decision --
    // `isKirocrewCommand` matches the basename of the command line `ps` reports,
    // so any process running as this user can present itself as ours with
    // `exec -a kirocrew` and collect the secret. `gatewayOwnership`'s own
    // `reused-local` and `reused-service` states are no substitute:
    // `classifyAdoptedGateway` derives them from that same predicate.
    //
    // So silent authentication for a gateway this app merely adopted is not a
    // capability being traded away for safety -- it never worked. Reimplementing
    // it on an identity judgement that holds is its own design change, tracked
    // separately; until then an adopted gateway asks for a token, which is the
    // honest answer when this app cannot tell whose gateway it is.
    //
    // Refusing is not a dead end: the caller falls through to the remote-token
    // path and then to the token prompt, which is what the supervisor's own
    // comment already says should happen for a gateway this machine cannot mint
    // against.
    const mintPort = Number(defaultedPort(targetBackendUrl)) || PORT;
    // Reachable even for a gateway we spawned: the failure dialog's Add Remote
    // Crew writes a crew for this very port, so the store can name one after the
    // spawn. That port's holder is then a tunnel by construction.
    if (getRemoteHostConfig(store, mintPort)?.host) {
      return refuse(`not minting a local token for :${mintPort}: a remote crew is configured there`);
    }
    // The gateway must be this process's child AND still running. The child is
    // the supervisor's `gatewayProcess`; its `gatewayOwnership` is NOT, and
    // reaching for it here was the bug. Ownership answers "may the recovery hook
    // respawn?", and `stopGatewayGracefully`'s own docstring says it deliberately
    // stays `"spawned"` after a stop so an aborted update can respawn -- the
    // child's `exit` handler likewise clears the child and leaves ownership
    // alone. So ownership outlives the child, and between that death and the
    // next spawn anything may bind the freed port: a token refresh would then
    // hand the secret to whatever took it over.
    //
    // Liveness is the same test `stopGatewayGracefully` uses on the same field.
    const liveChild = getGatewayProcess() && getGatewayProcess().exitCode === null;
    if (!liveChild || targetBackendUrl !== BACKEND_URL) {
      return refuse(`not minting a local token for :${mintPort}: no live gateway of this process on that port`);
    }
    // Liveness says our child is RUNNING; it does not say our child is what
    // ANSWERED. The pre-spawn probe established the port was free then, and our
    // child binds only after its interpreter has imported -- seconds on a cold
    // bundled tree -- so anything may bind inside that window. An `ssh -L`
    // reconnect answers `/api/live` exactly as the gateway would, `waitForBackend`
    // accepts it, and the secret would go to the far end of the tunnel.
    //
    // The kernel's own pid-to-port mapping settles it, and that is the whole
    // reason to use it here: a pid cannot be presented the way a command line can,
    // so this is not the argv0 judgement #13826 is about -- `mintPortPids`
    // returns raw pids and `isKirocrewCommand` is not involved. The gateway binds
    // in its own process (`web.TCPSite` in the dashboard server, no fork), so the
    // kernel reports our child, or -- when our child is a launcher that runs the
    // gateway as a subprocess -- a direct child of it. A direct child is
    // accepted only when it also holds this data home's gateway.lock
    // (`ownedListener`): in the common case our child IS the gateway, and its
    // own direct children are agent processes and tunnels, which never hold
    // that lock.
    //
    // A null snapshot is "could not establish", whether the probe cannot run or
    // nothing is listening, and both refuse: the port is confirmed ours or the
    // secret stays put. A Windows probe that failed every attempt rejects, and
    // the refusal says how, so the log can tell it from a foreign listener.
    const child = getGatewayProcess();
    let holders;
    try {
      holders = await mintPortPids(mintPort, child.pid);
    } catch (error) {
      return refuse(`not minting a local token for :${mintPort}: its listener could not be read (${error.message})`);
    }
    const owned = holders && await ownedListener(holders, child.pid);
    // The awaits above give the supervisor time to lose or replace its child, and
    // a parent pid is only meaningful while that parent is alive: once it exits,
    // its children re-parent and its pid may be reused.
    if (!owned || getGatewayProcess() !== child || child.exitCode !== null) {
      return refuse(`not minting a local token for :${mintPort}: the kernel does not name our gateway (pid ${child.pid}), or a direct child of it holding this home's gateway.lock, as its listener`);
    }
    lastRefusal = null;
    // Re-resolve the home at call time so a KIROCREW_HOME change after Electron
    // starts is honored. The mint dials the configured loopback origin exactly
    // as written; `mintTokenFromHome` never rewrites it to a literal address.
    return mintTokenFromHome({
      backendUrl: targetBackendUrl,
      resolveHome,
      path,
      fs,
      http,
    });
  }

  // Whether `targetBackendUrl` is the gateway this process spawned and still
  // runs, on a port no remote crew is configured for: the only one the mint
  // above can answer for.
  function runsHere(targetBackendUrl) {
    const child = getGatewayProcess();
    return targetBackendUrl === BACKEND_URL && !!child && child.exitCode === null
      && !getRemoteHostConfig(store, PORT)?.host;
  }

  // The secrets a mint for `targetBackendUrl` would send, as one string to
  // compare; "" when it would send none.
  function credentialOnDisk(targetBackendUrl) {
    const target = dialTarget(targetBackendUrl);
    const secrets = target && listenerSecretsFor({ target, home: resolveHome(), path, fs });
    return secrets ? secrets.join("\n") : "";
  }

  /**
   * `mintLocalToken` for the connect that follows a gateway's first answer.
   *
   * A gateway answers `/api/live` before it publishes the credential. So while
   * our own child is starting, this looks for one on disk and mints with it. A
   * refused one is not sent again until the files change: a crashed gateway
   * leaves its own behind. The looking ends when the gateway is done starting,
   * which is after it publishes, or after CREDENTIAL_WAIT_MS of pauses: time in
   * which the gateway is too busy to answer is not counted. One last attempt
   * follows. Every attempt makes all of the mint's own checks.
   */
  async function mintLocalTokenAtBoot(targetBackendUrl = BACKEND_URL) {
    let refused = "";
    for (let waited = 0; waited < CREDENTIAL_WAIT_MS && runsHere(targetBackendUrl); waited += CREDENTIAL_POLL_MS) {
      const credential = credentialOnDisk(targetBackendUrl);
      if (credential && credential !== refused) {
        const token = await mintLocalToken(targetBackendUrl);
        if (token) return token;
        refused = credential;
      }
      if (!(await gatewayStarting())) break;
      await new Promise((resolve) => setTimeoutFn(resolve, CREDENTIAL_POLL_MS));
    }
    return mintLocalToken(targetBackendUrl);
  }

  /**
   * Whether one of the port's `holders` is our child `ownPid`, or a direct
   * child of it that holds this data home's gateway.lock.
   *
   * The exact-pid match is the ordinary case and needs no probe. The second
   * case exists for a launcher in front of the gateway: a package manager's
   * shim, or a bundled entry point that execs into a supervisor, keeps the pid
   * we spawned and runs the real gateway one level down. Being one level down
   * is not enough on its own, because in the ordinary case our child IS the
   * gateway and its direct children are the agent processes and tunnels it
   * starts; the lock is what tells the gateway apart from them, by the same two
   * facts the stuck-gateway path proves (gateway.lock in KIROCREW_HOME names
   * the pid, and the pid has that file open). A parent pid that does not parse
   * as an integer is "not our child". Windows keeps the exact-pid rule: its
   * probe has no parent-pid lookup here, so a launcher there still falls
   * through to the token prompt.
   */
  /**
   * Does the kernel name this process's own live gateway child (or a direct child of
   * it holding this home's gateway.lock) as the listener on the launch port? The
   * proof `mintLocalToken` demands before it sends a secret, as a question. Anything
   * unproven (no child, a configured remote crew, an unreadable snapshot, Windows
   * where none can be taken, a gateway that reports another process on its other
   * loopback family) is false.
   */
  async function ownsLocalListener() {
    const child = getGatewayProcess();
    if (!child || child.exitCode !== null) return false;
    if (getRemoteHostConfig(store, PORT)?.host) return false;
    if (loopbackNameUncovered(BACKEND_URL)) return false;
    const holders = await mintPortPids(PORT, child.pid).catch(() => null);
    const owned = holders && await ownedListener(holders, child.pid);
    // The record is asked again: a listener can be lost while the pids are read.
    return Boolean(owned) && getGatewayProcess() === child && child.exitCode === null
      && !loopbackNameUncovered(BACKEND_URL);
  }

  /**
   * Whether `url` names both loopback families (`localhost`) while the gateway
   * on its port reported that it does not hold one of them.
   *
   * When the gateway cannot bind the second loopback family because something
   * else holds that address, it records the literal it does hold in
   * `run/gateway-<port>.login-host` and its own login links name that literal.
   * A `localhost` dial can then land on the other holder, which the kernel's
   * pid list may not even show (another account's socket is invisible to an
   * unprivileged `lsof`). So a `localhost` origin on that port is not this
   * gateway's alone, and nothing that trusts the origin may treat it as ours.
   *
   * No record means the gateway holds every family the host has, which is the
   * ordinary case and changes nothing. A record that cannot be read counts as
   * shared. A literal URL dials one family, so the record does not apply to it.
   */
  function loopbackNameUncovered(url) {
    const target = dialTarget(url);
    if (!target || target.families.length < 2) return false;
    let held = "";
    try {
      held = fs
        .readFileSync(path.join(resolveHome(), "run", `gateway-${target.port}.login-host`), "utf8")
        .trim();
    } catch (error) {
      // Absent: the gateway recorded no unheld family. Any other failure
      // (a denied read, a Windows sharing violation while the record is being
      // replaced) leaves the answer unknown, and unknown is not ours.
      return !(error && error.code === "ENOENT");
    }
    return held === "127.0.0.1" || held === "::1";
  }

  async function ownedListener(holders, ownPid) {
    if (holders.includes(ownPid)) return true;
    if (isWindows) return false;
    for (const holder of holders) {
      const ppid = parseInt(String(await psPpid(holder)).trim(), 10);
      if (!Number.isInteger(ppid) || ppid !== ownPid) continue;
      if (await holdsHomeGatewayLock(holder)) return true;
    }
    return false;
  }

  return { fetchRemoteToken, mintLocalToken, mintLocalTokenAtBoot, ownsLocalListener, loopbackNameUncovered };
}

module.exports = { createTokenSources };
