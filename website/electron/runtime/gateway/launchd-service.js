"use strict";

const { waitForServiceRebind } = require("../../gateway-recovery");

// The LaunchAgent `kirocrew service install` loads (src/kiro_crew/service/
// macos.py: LAUNCHD_LABEL, PLIST_PATH), in the domains it may load it into.
const LAUNCHD_LABEL = "dev.kirocrew.gateway";
const LAUNCHCTL = "/bin/launchctl";
const LAUNCHCTL_TIMEOUT_MS = 10_000;

/**
 * Stopping the gateway LaunchAgent for an update, and starting it again after.
 *
 * A signal or /api/shutdown to the service's gateway is undone at once by
 * launchd's KeepAlive, which restarts it from the bundle about to be replaced,
 * so the update is refused on every attempt. `bootout` unloads the job, so
 * nothing restarts it. The domain it left is written to a marker so the next
 * gateway start -- the relaunched new version, or this app after a failed or
 * withdrawn install -- bootstraps the same plist back into that domain. The
 * plist and its enabled state are untouched, so a login also loads it again.
 *
 * @param {object} deps
 * @param {(file: string, args: string[], opts: object, cb: Function) => void} deps.execFile
 * @param {() => string} deps.getMarkerPath  where the booted-out domain is kept.
 * @param {() => Promise<boolean>} deps.isPortBound  whether the launch port is served.
 * @param {(ms: number) => Promise<void>} deps.sleep
 */
function createLaunchdService({ execFile, fs, path, os, processObj, log, getMarkerPath, isPortBound, sleep }) {
  const isMac = processObj.platform === "darwin";

  function launchctl(args) {
    return new Promise((resolve) => {
      execFile(LAUNCHCTL, args, { timeout: LAUNCHCTL_TIMEOUT_MS }, (error, stdout) => {
        resolve({ ok: !error, stdout: String(stdout || "") });
      });
    });
  }

  function domains() {
    const uid = typeof processObj.getuid === "function" ? processObj.getuid() : -1;
    return Number.isInteger(uid) && uid >= 0 ? [`gui/${uid}`, `user/${uid}`] : [];
  }

  /**
   * Boot the agent out of the domain where it runs `pid`, the gateway the update
   * must stop. Resolves true when launchd accepted the bootout; false off macOS,
   * for an unknown pid, or when no domain runs the agent as that pid, so the
   * caller keeps its ordinary stop.
   */
  async function stopForUpdate(pid) {
    if (!isMac || !pid) return false;
    for (const domain of domains()) {
      const target = `${domain}/${LAUNCHD_LABEL}`;
      const printed = await launchctl(["print", target]);
      const running = printed.ok && printed.stdout.match(/^\s*pid = (\d+)\s*$/m);
      if (!running || Number(running[1]) !== Number(pid)) continue;
      try {
        fs.mkdirSync(path.dirname(getMarkerPath()), { recursive: true });
        fs.writeFileSync(getMarkerPath(), `${domain}\n`, { mode: 0o600 });
      } catch (error) {
        // Without the marker nothing would load the job again after the update.
        log(`update: could not record ${LAUNCHD_LABEL} for its restart (${error && error.message}); not booting it out`);
        return false;
      }
      if ((await launchctl(["bootout", target])).ok) {
        log(`update: booted ${target} out of launchd so KeepAlive does not restart it from the bundle being replaced`);
        return true;
      }
      log(`update: launchctl bootout ${target} was refused`);
      clearMarker();
      return false;
    }
    return false;
  }

  function clearMarker() {
    try { fs.unlinkSync(getMarkerPath()); } catch { /* already gone */ }
  }

  /**
   * Bootstrap the agent an update booted out back into its domain, then give it
   * the service rebind grace to bind the port, so the start that follows adopts
   * it instead of spawning a second gateway. Returns null, synchronously, when
   * no update booted it out, so a start without a marker is not delayed. The
   * marker is kept until the job is loaded again, so a start interrupted or
   * refused mid-restore is retried by the next one. An app quitting without
   * installing passes `waitForBind: false`: it only needs the job loaded again.
   */
  function restoreAfterUpdate({ waitForBind = true } = {}) {
    if (!isMac) return null;
    let domain;
    try { domain = fs.readFileSync(getMarkerPath(), "utf8").trim(); } catch { return null; }
    if (!domains().includes(domain)) { clearMarker(); return null; }
    const plist = path.join(os.homedir(), "Library", "LaunchAgents", `${LAUNCHD_LABEL}.plist`);
    return (async () => {
      // A job already loaded (an earlier restore, a login) is restored.
      if ((await launchctl(["print", `${domain}/${LAUNCHD_LABEL}`])).ok) { clearMarker(); return true; }
      const { ok } = await launchctl(["bootstrap", domain, plist]);
      if (!ok) {
        log(`update: launchctl bootstrap ${domain} ${plist} failed; the next start retries, or run "kirocrew service install"`);
        return false;
      }
      clearMarker();
      log(`update: bootstrapped ${LAUNCHD_LABEL} back into ${domain}`);
      if (!waitForBind) return true;
      try { await waitForServiceRebind({ isPortBound, sleep }); }
      catch (error) { log(`update: could not watch the service bind the port (${error && error.message})`); }
      return true;
    })();
  }

  return { stopForUpdate, restoreAfterUpdate };
}

module.exports = { createLaunchdService, LAUNCHD_LABEL };
