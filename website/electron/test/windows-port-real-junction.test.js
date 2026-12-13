"use strict";

// Windows-only integration probes for the two platform premises the junction
// fix rests on. Every other test in this directory fakes realpath and CIM; these
// two ask the real OS, so they run only on a Windows host (CI: the
// electron-test-windows job) and are skipped elsewhere.
//
//   1. `fs.realpathSync.native` follows an NTFS directory junction, so the two
//      spellings of one interpreter canonicalise to the same path.
//   2. However Win32_Process spells the ExecutablePath of a process launched
//      THROUGH a junction, canonicalising both sides makes the launcher's
//      resolver spelling and the reported spelling one file, and the
//      path-bound matcher accepts it.
//
// A third probe covers the lock-holder probe's launcher: Node's shell-free
// execFile refuses a `.cmd` here (EINVAL), so `kirocrew gateway-pid` is reached
// only through gatewayCliInvocation's unwrap of the bundled
// backend-dist\kirocrew-backend\bin\kirocrew.cmd to the python.exe beside it.
//
// A fourth asks real PowerShell 5.1 for a process's ExecutablePath under an
// ASCII and a non-ASCII folder, so the identity probe's UTF-8 output line is
// proven on Windows, not only by the argv it sends.

const { describe, it, test } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { execFile, spawn } = require("node:child_process");
const {
  canonicalWindowsPath,
  windowsGatewayExecutablePaths,
  windowsProcessCommand,
} = require("../windows-port");
const { gatewayCliInvocation } = require("../gateway-recovery");
const { isKirocrewCommand } = require("../gateway-stop");

const IS_WIN = process.platform === "win32";
const skip = IS_WIN ? false : "real NTFS junctions and Win32_Process exist only on Windows";

// Bundle layout under one versioned root: python.exe at the tree root, the
// launcher shim under bin\ (build-desktop.sh build_backend_windows).
function makeBundle(root, version) {
  const tree = path.join(root, version, "resources", "backend-dist", "kirocrew-backend");
  fs.mkdirSync(path.join(tree, "bin"), { recursive: true });
  return tree;
}

function withScratch(fn) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "kc-junction-"));
  return Promise.resolve()
    .then(() => fn(root))
    .finally(() => fs.rmSync(root, { recursive: true, force: true }));
}

test("realpathSync.native follows a real directory junction to the versioned tree", { skip }, () => withScratch((root) => {
  const target = makeBundle(root, "0.7.0.5");
  fs.writeFileSync(path.join(target, "python.exe"), "");
  const link = path.join(root, "current");
  fs.symlinkSync(path.join(root, "0.7.0.5"), link, "junction");
  const viaLink = path.join(link, "resources", "backend-dist", "kirocrew-backend");

  const linkPython = path.join(viaLink, "python.exe");
  const targetPython = path.join(target, "python.exe");
  const canonicalLink = canonicalWindowsPath(linkPython);
  const canonicalTarget = canonicalWindowsPath(targetPython);
  assert.ok(canonicalLink, "the junction spelling resolves");
  assert.strictEqual(canonicalLink.toLowerCase(), canonicalTarget.toLowerCase(),
    "both spellings canonicalise to one file");
  assert.notStrictEqual(canonicalLink.toLowerCase(), path.win32.normalize(linkPython).toLowerCase(),
    "the junction was actually followed, not merely normalised");

  // What the launcher trusts when its resolver picked the shim through the junction.
  const trusted = windowsGatewayExecutablePaths(path.join(viaLink, "bin", "kirocrew.cmd"));
  assert.ok(
    trusted.some((candidate) => candidate.toLowerCase() === canonicalTarget.toLowerCase()),
    `trusted set names the resolved interpreter: ${JSON.stringify(trusted)}`
  );
}));

// `windowsProcessCommand`'s defaults (PowerShell 8 s, WMIC 5 s) are the
// launcher's stop-path budget: a probe that overruns them returns "" so the
// caller treats the process as foreign. This test proves the spelling
// contract, not that budget, and a hosted Windows runner's first
// Get-CimInstance call can take longer than 8 s while wmic.exe is absent on
// current runner images. The asserted probe therefore gets a CI-sized budget,
// and the CIM cold start is paid once beforehand against our own pid.
const CI_PROBE_BUDGET = { powershellTimeoutMs: 30000, wmicTimeoutMs: 15000 };
const CIM_WARMUP_BUDGET = { powershellTimeoutMs: 60000, wmicTimeoutMs: 15000 };

async function warmUpCimProvider() {
  await windowsProcessCommand(process.pid, CIM_WARMUP_BUDGET);
}

test("a process launched through a junction is matched however Win32_Process spells it", { skip }, () => withScratch(async (root) => {
  // A real interpreter is needed so the OS has a process to report. Node
  // itself stands in, copied under the name the matcher expects.
  const target = makeBundle(root, "0.7.0.5");
  const targetPython = path.join(target, "python.exe");
  fs.copyFileSync(process.execPath, targetPython);
  const link = path.join(root, "current");
  fs.symlinkSync(path.join(root, "0.7.0.5"), link, "junction");
  const viaLink = path.join(link, "resources", "backend-dist", "kirocrew-backend");
  const linkPython = path.join(viaLink, "python.exe");

  await warmUpCimProvider();

  const child = spawn(linkPython, ["-e", "setTimeout(() => {}, 120000)"], {
    stdio: "ignore",
    windowsHide: true,
  });
  try {
    await new Promise((resolve, reject) => {
      child.once("spawn", resolve);
      child.once("error", reject);
    });
    const identity = await windowsProcessCommand(child.pid, CI_PROBE_BUDGET);
    assert.ok(
      identity,
      "identity probe returned nothing within "
        + `${CI_PROBE_BUDGET.powershellTimeoutMs} ms (PowerShell timed out or failed and WMIC was unavailable)`
    );
    const reported = /^"([^"]+)"/.exec(identity);
    assert.ok(reported, `identity starts with a quoted ExecutablePath: ${identity}`);

    // The reported spelling is whatever Windows chose. Canonicalised, it is
    // the same file the resolver spelled through the junction.
    assert.strictEqual(
      canonicalWindowsPath(reported[1]).toLowerCase(),
      canonicalWindowsPath(linkPython).toLowerCase()
    );

    // The path-bound matcher, fed the real ExecutablePath spelling and the
    // gateway argv the launcher would have used, accepts the process as ours.
    // (Node cannot run `-m kiro_crew`, so the argv is synthesised; the
    // executable spelling under test is the OS's.)
    const trustedExecutablePaths = windowsGatewayExecutablePaths(
      path.join(viaLink, "bin", "kirocrew.cmd")
    );
    const command = `"${reported[1]}" "${reported[1]}" -s -m kiro_crew gateway --no-open --port 5476`;
    assert.strictEqual(
      isKirocrewCommand(command, { trustedExecutablePaths, canonicalizePath: canonicalWindowsPath }),
      true,
      `reported=${reported[1]} trusted=${JSON.stringify(trustedExecutablePaths)}`
    );
  } finally {
    child.kill();
    await new Promise((resolve) => child.once("exit", resolve));
  }
}));

// The identity probe's output encoding, asked of real Windows PowerShell 5.1
// from a hidden-console child, as the desktop app spawns it. An interpreter
// under an ASCII folder and one under a non-ASCII folder must each come back
// as the exact path it was launched from: the ASCII one proves the encoding
// line changes nothing for an ordinary install, the non-ASCII one that it
// keeps the letters the OEM code page used to turn into replacement marks.
for (const folder of ["Programs", "José Zoë Ünïcode"]) {
  test(`the identity probe reports a process under "${folder}" byte-exact`, { skip }, () => withScratch(async (root) => {
    const dir = path.join(root, folder);
    fs.mkdirSync(dir);
    const exe = path.join(dir, "python.exe");
    fs.copyFileSync(process.execPath, exe);

    await warmUpCimProvider();

    const child = spawn(exe, ["-e", "setTimeout(() => {}, 120000)"], {
      stdio: "ignore",
      windowsHide: true,
    });
    try {
      await new Promise((resolve, reject) => {
        child.once("spawn", resolve);
        child.once("error", reject);
      });
      const identity = await windowsProcessCommand(child.pid, CI_PROBE_BUDGET);
      const reported = /^"([^"]+)"/.exec(identity);
      assert.ok(reported, `identity starts with a quoted ExecutablePath: ${JSON.stringify(identity)}`);
      assert.ok(!reported[1].includes("\uFFFD"), `no replacement character: ${JSON.stringify(reported[1])}`);
      assert.ok(canonicalWindowsPath(exe), "the launched interpreter resolves");
      assert.strictEqual(
        canonicalWindowsPath(reported[1]),
        canonicalWindowsPath(exe),
        `reported=${JSON.stringify(reported[1])} launched=${JSON.stringify(exe)}`
      );
    } finally {
      child.kill();
      await new Promise((resolve) => child.once("exit", resolve));
    }
  }));
}

test("DIAG timing", { skip }, () => withScratch(async (root) => {
  const t = () => Number(process.hrtime.bigint() / 1000000n);
  const lap = async (label, fn) => {
    const s = t();
    const r = await fn();
    console.log(`DIAG ${label}: ${t() - s} ms`);
    return r;
  };
  const ps = (cmd) => new Promise((resolve) => {
    execFile("powershell.exe", ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", cmd],
      { timeout: 60000, windowsHide: true }, (err, out) => resolve(`${err ? "ERR " : ""}${out}`.trim()));
  });
  const runChild = async (exe) => {
    const child = spawn(exe, ["-e", "setTimeout(() => {}, 120000)"], { stdio: "ignore", windowsHide: true });
    await new Promise((resolve, reject) => { child.once("spawn", resolve); child.once("error", reject); });
    return child;
  };
  const stop = (child) => {
    const done = new Promise((resolve) => child.once("exit", resolve));
    child.kill();
    return done;
  };
  console.log(`DIAG os ${os.release()} node ${process.version} exe ${process.execPath} size ${fs.statSync(process.execPath).size}`);
  await lap("ps-noop-1", () => ps("1"));
  await lap("ps-noop-2", () => ps("1"));
  await lap("probe-self-1", () => windowsProcessCommand(process.pid, CIM_WARMUP_BUDGET));
  await lap("probe-self-2", () => windowsProcessCommand(process.pid, CIM_WARMUP_BUDGET));
  console.log(`DIAG defender ${await lap("mp-status", () => ps("$s = Get-MpComputerStatus; \"rtp=$($s.RealTimeProtectionEnabled) am=$($s.AMServiceEnabled) ver=$($s.AMProductVersion)\""))}`);
  console.log(`DIAG mp-prefs ${await ps("$p = Get-MpPreference; \"excl=$($p.ExclusionPath -join ';') cloud=$($p.MAPSReporting)\"")}`);
  const copied = path.join(root, "copied.exe");
  await lap("copy", () => fs.copyFileSync(process.execPath, copied));
  let c = await lap("spawn-copied-1", () => runChild(copied));
  await lap("probe-copied-1", () => windowsProcessCommand(c.pid, CI_PROBE_BUDGET));
  await stop(c);
  c = await lap("spawn-copied-2", () => runChild(copied));
  await stop(c);
  const linked = path.join(root, "linked.exe");
  try {
    await lap("hardlink", () => fs.linkSync(process.execPath, linked));
    c = await lap("spawn-linked", () => runChild(linked));
    await lap("probe-linked", () => windowsProcessCommand(c.pid, CI_PROBE_BUDGET));
    await stop(c);
  } catch (err) {
    console.log(`DIAG hardlink failed: ${err.message}`);
  }
  c = await lap("spawn-node", () => runChild(process.execPath));
  await lap("probe-node", () => windowsProcessCommand(c.pid, CI_PROBE_BUDGET));
  await stop(c);
}));

describe("gatewayCliInvocation on a real Windows host", { skip: IS_WIN ? false : "a .cmd launcher and its EINVAL refusal exist only on Windows" }, () => {
  it("unwraps the bundled kirocrew.cmd to the bundled python.exe with -s -P -m kiro_crew", () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "kc-cli-inv-"));
    try {
      const backend = path.join(root, "backend-dist", "kirocrew-backend");
      const cmd = path.join(backend, "bin", "kirocrew.cmd");
      const { bin, args } = gatewayCliInvocation(cmd, ["gateway-pid"]);
      assert.strictEqual(bin, path.join(backend, "python.exe"));
      assert.ok(path.isAbsolute(bin), "the unwrapped interpreter path is absolute");
      assert.deepStrictEqual(args, ["-s", "-P", "-m", "kiro_crew", "gateway-pid"]);
    } finally {
      fs.rmSync(root, { recursive: true, force: true });
    }
  });

  it("passes a non-.cmd bin through unchanged", () => {
    const exe = path.join(os.tmpdir(), "kirocrew.exe");
    assert.deepStrictEqual(gatewayCliInvocation(exe, ["gateway-pid"]), { bin: exe, args: ["gateway-pid"] });
  });

  it("execFile refuses a .cmd as-is, the failure the unwrap exists to avoid", async () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "kc-cli-cmd-"));
    try {
      const cmd = path.join(root, "kirocrew.cmd");
      fs.writeFileSync(cmd, "@echo off\r\necho hi\r\n");
      const error = await new Promise((resolve) => {
        try {
          execFile(cmd, ["gateway-pid"], { windowsHide: true }, (err) => resolve(err));
        } catch (err) {
          resolve(err);
        }
      });
      assert.ok(error, "a shell-free execFile of a .cmd must fail on Windows");
      assert.strictEqual(error.code, "EINVAL");
    } finally {
      fs.rmSync(root, { recursive: true, force: true });
    }
  });
});
