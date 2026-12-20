const { execFileSync } = require("node:child_process");
const os = require("node:os");
const { findKirocrewBin } = require("./find-bin");

// Only needed when a generation exists. Ask this shell's backend, never a
// python from PATH or a binary chosen by the contents of the Crew home.
function selectedBase(fs, path, home) {
  const bin = findKirocrewBin(fs, os, path, process.resourcesPath, __dirname);
  const root = path.resolve(path.dirname(bin), "..");
  const bundled = process.resourcesPath &&
    path.dirname(root) === path.resolve(process.resourcesPath, "backend-dist");
  const checkoutVenv = path.resolve(__dirname, "..", "..", ".venv");
  if (!bundled && root !== checkoutVenv) return null;
  const python = process.platform === "win32"
    ? path.join(root, bundled ? "" : "Scripts", "python.exe")
    : path.join(root, "bin", bundled ? "python3.12" : "python");
  const code = "from pathlib import Path; import sys; " +
    "from kiro_crew.config.document_paths import base_config_path; " +
    "home = Path(sys.argv[1]); print(base_config_path(home).relative_to(home).as_posix())";
  const name = execFileSync(python, ["-I", "-B", "-c", code, home], {
    timeout: 2000, maxBuffer: 1024, encoding: "utf8", windowsHide: true,
    stdio: ["ignore", "pipe", "ignore"],
  }).trim();
  if (name !== "config.json" && name !== "memory-generation/active/config.json") return null;
  return path.join(home, name);
}

// Compare the handle to the inspected regular file before reading any bytes.
// O_NONBLOCK keeps a replaced FIFO from hanging the main process during open.
function readBase(fs, file, activePath) {
  const info = fs.lstatSync(file);
  if (!info.isFile() || info.nlink !== 1) return null;
  const { O_RDONLY, O_NOFOLLOW, O_NONBLOCK } = fs.constants;
  const fd = fs.openSync(file, O_RDONLY | (O_NOFOLLOW || 0) | (O_NONBLOCK || 0));
  try {
    const opened = fs.fstatSync(fd);
    if (!opened.isFile() || opened.nlink !== 1 || opened.ino !== info.ino || opened.dev !== info.dev) {
      return null;
    }
    // On Linux (where publication is supported), check the kernel's name for
    // the open handle, not the current name of a possibly replaced ancestor.
    if (activePath && process.platform === "linux" && fs.readlinkSync(`/proc/self/fd/${fd}`) !== activePath) {
      return null;
    }
    return JSON.parse(fs.readFileSync(fd, "utf8"));
  } finally {
    fs.closeSync(fd);
  }
}

/**
 * Read the first valid dashboard.url port from the given candidate homes, in
 * order. Returns null when no usable configured port exists.
 */
function findConfiguredDashboardPort(fs, path, homeCandidates, resolveBase = selectedBase) {
  for (const home of homeCandidates) {
    try {
      const parent = path.join(home, "memory-generation");
      const generation = fs.lstatSync(parent, { throwIfNoEntry: false });
      if (generation && !generation.isDirectory()) continue;
      // An empty mask needs no backend process, even on a legacy-only install.
      const entries = generation ? fs.readdirSync(parent) : [];
      let file = path.join(home, "config.json");
      let activePath;
      if (entries.length) {
        if (!entries.every((name) => (name === "active" || name === "pending") &&
          fs.lstatSync(path.join(parent, name)).isDirectory())) continue;
        if (entries.includes("active")) {
          file = path.join(parent, "active", "config.json");
          activePath = path.join(fs.realpathSync(home), "memory-generation", "active", "config.json");
        }
        // The trusted backend validates the generation. Never read pending or
        // fall back to a retired base if selection fails or publication races.
        if (resolveBase(fs, path, home) !== file) continue;
      }
      const cfg = readBase(fs, file, activePath);
      let url = cfg && cfg.dashboard && cfg.dashboard.url;
      if (!url) continue;
      if (!url.includes("://")) url = "http://" + url;
      const port = parseInt(new URL(url).port, 10);
      if (Number.isInteger(port) && port > 0 && port <= 65535) return port;
    } catch {
      // Unreadable/malformed — try the next candidate home.
    }
  }
  return null;
}

module.exports = {
  findConfiguredDashboardPort,
};
