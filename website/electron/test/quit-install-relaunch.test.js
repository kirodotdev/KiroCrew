// Whether the app comes back after a quit-time install. With isSilent=false
// electron-updater ignores quitAndInstall's isForceRunAfter argument and reads
// `autoRunAppAfterInstall`, so a fake that only records the arguments cannot see
// a relaunch nobody asked for. These tests read the property at dispatch, and
// the last one runs the installed library's own quitAndInstall.
const { test, afterEach } = require("node:test");
const assert = require("node:assert");

const { initAutoUpdate } = require("../auto-update");
const intent = require("../relaunch-intent");
const { VARIABLE, WITHOUT_UPDATE, takeOpenedBehind } = require("../opened-behind");
const { makeDeps } = require("./auto-update-test-helpers");

afterEach(() => intent.resetForTests());

/**
 * Stage an automatic update, end the app with `leave`, and return what the
 * install was dispatched with. `optOut` turns auto-download off before the quit.
 */
async function quitWithStage({ osPlatform, arm = true, optOut = false, leave, wrapUpdater = (u) => u }) {
  intent.resetForTests();
  const { deps, emit } = makeDeps({ osPlatform });
  if (osPlatform === "linux") {
    deps.linuxInstall = { kind: "package", format: "deb", appImagePath: "" };
    deps.verifyLinuxUpdate = async () => ({ ok: true });
  }
  const quitListeners = [];
  deps.app.once = (ev, fn) => { if (ev === "before-quit") quitListeners.push(fn); };
  deps.app.removeListener = (_ev, fn) => {
    const at = quitListeners.indexOf(fn);
    if (at !== -1) quitListeners.splice(at, 1);
  };
  deps.app.quit = () => { for (const fn of quitListeners.splice(0)) fn({ preventDefault: () => {} }); };
  let relaunches = 0;
  deps.app.relaunch = () => { relaunches += 1; };
  intent.watchRelaunch(deps.app); // as main.js does at startup
  let autoDownload = true;
  deps.getAutoDownloadPreference = () => autoDownload;
  const dispatched = [];
  deps.autoUpdater.autoRunAppAfterInstall = true; // the library's default
  deps.autoUpdater.quitAndInstall = function quitAndInstall() {
    dispatched.push(this.autoRunAppAfterInstall);
  };
  deps.autoUpdater = wrapUpdater(deps.autoUpdater, dispatched);
  const u = initAutoUpdate(deps);
  emit("update-available", { version: "9.9.9" }); // starts the automatic download
  emit("update-downloaded", { version: "9.9.9" });
  const settle = async () => { for (let i = 0; i < 20; i += 1) await new Promise((r) => setImmediate(r)); };
  await settle();
  if (arm) await u.install();
  autoDownload = !optOut;
  leave(u, deps.app);
  await settle();
  // An app.relaunch() beside an install would start the app during the install.
  assert.deepStrictEqual(
    { installs: dispatched.length, relaunches },
    optOut ? { installs: 0, relaunches: 1 } : { installs: 1, relaunches: 0 },
  );
  return dispatched[0];
}

const plainQuit = (_u, app) => app.quit();
const restartNow = (u) => u.relaunch();

for (const osPlatform of ["linux", "win32"]) {
  const comesBack = osPlatform === "win32";
  test(`${osPlatform}: a plain quit installs and ${comesBack ? "brings the app back" : "leaves the app closed"}`, async () => {
    assert.strictEqual(await quitWithStage({ osPlatform, leave: plainQuit }), comesBack);
  });

  test(`${osPlatform}: Restart now brings the app back after the install`, async () => {
    assert.strictEqual(await quitWithStage({ osPlatform, leave: restartNow }), true);
  });

  test(`${osPlatform}: Restart now with an unarmed stage leaves the one relaunch to the installer`, async () => {
    assert.strictEqual(await quitWithStage({ osPlatform, arm: false, leave: restartNow }), true);
  });

  test(`${osPlatform}: Restart now relaunches the app itself when the quit skips an opted-out stage`, async () => {
    await quitWithStage({ osPlatform, arm: false, optOut: true, leave: restartNow });
  });
}

test("darwin: a plain quit keeps the property true, or MacUpdater never hands the update to Squirrel", async (t) => {
  assert.strictEqual(await quitWithStage({ osPlatform: "darwin", leave: plainQuit }), true);
  t.after(() => takeOpenedBehind({ osPlatform: "darwin", env: {} }));
  takeOpenedBehind({ osPlatform: "darwin", env: { [VARIABLE]: WITHOUT_UPDATE } });
  assert.strictEqual(await quitWithStage({ osPlatform: "darwin", leave: plainQuit }), true, "also in an app that came back without its update");
});

test("the real BaseUpdater installs without a forced run on a plain quit, and with one on Restart now", async () => {
  require("electron-updater"); // first: BaseUpdater's module is part of a require cycle
  const { BaseUpdater } = require("electron-updater/out/BaseUpdater");
  const wrapUpdater = (fake, dispatched) => {
    delete fake.quitAndInstall;
    return Object.assign(Object.create(BaseUpdater.prototype), fake, {
      // The skipped constructor's default; quitAndInstall logs before it installs.
      _logger: { info() {}, warn() {}, error() {}, debug() {} },
      // false: nothing was installed, so the library does not go on to quit Electron.
      install: (isSilent, isForceRunAfter) => { dispatched.push({ isSilent, isForceRunAfter }); return false; },
    });
  };
  for (const [leave, isForceRunAfter] of [[plainQuit, false], [restartNow, true]]) {
    assert.deepStrictEqual(
      await quitWithStage({ osPlatform: "linux", leave, wrapUpdater }),
      { isSilent: false, isForceRunAfter },
    );
  }
});
