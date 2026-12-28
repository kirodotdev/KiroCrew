const nodeFs = require("node:fs");
const nodeOs = require("node:os");
const path = require("node:path");

function parseLockTarget(target) {
  const dash = typeof target === "string" ? target.lastIndexOf("-") : -1;
  if (dash <= 0) return null;
  const host = target.slice(0, dash);
  const pidText = target.slice(dash + 1);
  if (!/^\d+$/.test(pidText)) return null;
  const pid = Number(pidText);
  return pid > 0 ? { host, pid } : null;
}

function probePid(pid, kill) {
  try {
    kill(pid, 0);
    return "is running";
  } catch (error) {
    if (error && error.code === "ESRCH") return "is not running";
    return "could not be probed (" + (error && error.code ? error.code : error) + ")";
  }
}

function describeSingletonLock({ userDataDir, fs = nodeFs, hostname = nodeOs.hostname(), kill = process.kill }) {
  try {
    let target;
    try {
      target = fs.readlinkSync(path.join(userDataDir, "SingletonLock"));
    } catch (error) {
      if (error && error.code === "ENOENT") return "no SingletonLock file";
      if (error && error.code === "EINVAL") return "SingletonLock is not a symlink";
      return "SingletonLock unreadable (" + (error && error.code ? error.code : error) + ")";
    }
    const owner = parseLockTarget(target);
    if (!owner) return "SingletonLock target " + JSON.stringify(target) + " is unparseable";
    const host = owner.host === hostname
      ? "host matches"
      : "host differs (this host is " + JSON.stringify(hostname) + ")";
    return "SingletonLock target " + JSON.stringify(target) + ", " + host
      + ", pid " + owner.pid + " on this machine " + probePid(owner.pid, kill);
  } catch (error) {
    return "SingletonLock could not be inspected (" + (error && error.message ? error.message : error) + ")";
  }
}

// The log line a launch writes when it does not get the single-instance lock.
// Chromium's Windows singleton is a message window plus <userData>\lockfile
// that Windows releases when the holder exits, so there is no SingletonLock to
// describe and no stale lock a crash could leave there. Electron returns the
// same false when another process holds the lock and when the lockfile cannot
// be created, so the Windows line names both and claims no handoff.
function describeLostLock({ userDataDir, platform = process.platform, ...probe }) {
  if (platform === "win32") {
    return "single-instance lock not acquired; exiting. Either a Kiro Crew process already running with userData "
      + userDataDir + " holds it (it may still be starting or installing an update), or Chromium could not create "
      + path.win32.join(userDataDir, "lockfile") + ".";
  }
  const prefix = "single-instance lock held by another process; exiting. ";
  return prefix + "If no Kiro Crew window is open, a crash may have left a stale SingletonLock in "
    + userDataDir + ". " + describeSingletonLock({ userDataDir, ...probe });
}

module.exports = { parseLockTarget, describeSingletonLock, describeLostLock };
