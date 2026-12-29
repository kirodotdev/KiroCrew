// electron-builder custom macOS sign hook: electron-builder's own signing,
// except that the nested Ask app (Contents/Applications/*.app) is signed with
// the empty build/entitlements.ask-app.plist.
//
// electron-builder gives every nested path its `entitlementsInherit`
// (build/entitlements.mac.plist: JIT, library validation, the microphone), and
// @electron/osx-sign always passes `--entitlements`, so without this hook the
// Ask app would carry the main app's entitlements. It holds none: it only hides
// itself and opens a kirocrew:// link. Every other path keeps the options
// electron-builder computed.
//
// osx-sign verifies only the outer app, and `codesign --verify --deep` does
// not treat Contents/Applications as a place for nested code, so after signing
// each nested app is verified on its own and must hold no entitlement
// (`verifyNestedApps`). A failure fails the build and is not retried.
//
// electron-builder calls this only once it found a signing identity, so a
// build with none (CI's unsigned build, a local build without CSC_LINK) is
// unchanged. The release lane signs through packaging/signing instead, whose
// twin files are packaging/signing/AskApp.entitlements and
// packaging/signing/verify-nested-apps.sh.
"use strict";

const childProcess = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const ASK_APP_ENTITLEMENTS = path.join(__dirname, "..", "build", "entitlements.ask-app.plist");
// electron-builder's own sign retries three times, 5 s apart and backing off.
const SIGN_ATTEMPTS = 4;
const RETRY_DELAY_MS = 5000;

/** Whether *filePath* is a nested app under *appPath*'s Contents/Applications, or inside one. */
function inNestedApplication(appPath, filePath) {
  const nested = path.join(appPath, "Contents", "Applications") + path.sep;
  return typeof filePath === "string" && filePath.startsWith(nested);
}

/**
 * The osx-sign options *opts* with its per-file options kept for every path
 * but a nested application's, which is signed with the Ask app entitlements.
 *
 * @param {{ app: string, optionsForFile?: (filePath: string) => object | null }} opts
 */
function withAskAppEntitlements(opts) {
  const base = opts.optionsForFile;
  return {
    ...opts,
    optionsForFile(filePath) {
      const options = typeof base === "function" ? base(filePath) : null;
      if (!inNestedApplication(opts.app, filePath)) return options;
      return { ...(options || {}), entitlements: ASK_APP_ENTITLEMENTS };
    },
  };
}

/** @electron/osx-sign as electron-builder resolves it, so the hook signs with the copy electron-builder uses. */
function osxSign() {
  const builder = path.dirname(require.resolve("electron-builder"));
  const lib = path.dirname(require.resolve("app-builder-lib", { paths: [builder] }));
  return require(require.resolve("@electron/osx-sign", { paths: [lib] }));
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Run *file* with *args*, writing *input* to its stdin. Resolves its stdout;
 * rejects with its stderr when it exits non-zero or cannot start.
 *
 * @returns {Promise<string>}
 */
function run(file, args, input = "") {
  return new Promise((resolve, reject) => {
    const options = { encoding: "utf8", maxBuffer: 16 * 1024 * 1024 };
    const child = childProcess.execFile(file, args, options, (err, stdout, stderr) => {
      if (err) reject(new Error(`${file} ${args.join(" ")}: ${String(stderr || err.message).trim()}`));
      else resolve(stdout);
    });
    child.stdin.end(input);
  });
}

/** The .app bundles directly under *appPath*'s Contents/Applications, sorted; none when it has no such folder. */
function nestedApps(appPath, readdir = fs.readdirSync) {
  const dir = path.join(appPath, "Contents", "Applications");
  let names;
  try {
    names = readdir(dir);
  } catch (err) {
    if (err && err.code === "ENOENT") return [];
    throw err;
  }
  return names
    .filter((name) => name.endsWith(".app"))
    .sort()
    .map((name) => path.join(dir, name));
}

/**
 * Refuse a signed *appPath* unless every nested app passes
 * `codesign --verify --strict` and its signature holds no entitlement: none
 * at all, or an empty dict (the Ask app is signed with one). Resolves the
 * apps it checked.
 *
 * @param {string} appPath
 * @param {{ exec?: typeof run, readdir?: (dir: string) => string[] }} [deps]
 */
async function verifyNestedApps(appPath, { exec = run, readdir = fs.readdirSync } = {}) {
  const apps = nestedApps(appPath, readdir);
  for (const app of apps) {
    await exec("codesign", ["--verify", "--strict", "-vv", app]);
    const entitlements = await exec("codesign", ["-d", "--entitlements", "-", "--xml", app]);
    if (entitlements.trim() === "") continue;
    const json = (await exec("plutil", ["-convert", "json", "-o", "-", "-"], entitlements)).trim();
    if (json !== "{}") throw new Error(`nested app ${app} carries entitlements ${json}`);
  }
  return apps;
}

/**
 * Sign *opts* through *signAsync* with the Ask app entitlements, retrying as
 * electron-builder does, then verify the nested apps once (`verify`).
 */
async function signWith(signAsync, opts, wait = sleep, verify = verifyNestedApps) {
  const options = withAskAppEntitlements(opts);
  let signed;
  for (let attempt = 1; ; attempt += 1) {
    try {
      signed = await signAsync(options);
      break;
    } catch (err) {
      if (attempt >= SIGN_ATTEMPTS) throw err;
      await wait(RETRY_DELAY_MS * attempt);
    }
  }
  await verify(opts.app);
  return signed;
}

async function sign(opts) {
  return signWith(osxSign().signAsync, opts);
}

module.exports = sign;
module.exports.default = sign;
module.exports.signWith = signWith;
module.exports.osxSign = osxSign;
module.exports.withAskAppEntitlements = withAskAppEntitlements;
module.exports.verifyNestedApps = verifyNestedApps;
module.exports.nestedApps = nestedApps;
module.exports.run = run;
module.exports.ASK_APP_ENTITLEMENTS = ASK_APP_ENTITLEMENTS;
