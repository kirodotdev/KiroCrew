"use strict";

// The app that comes back by itself after a plain quit (opened-behind.js): who opens it, and
// what main.js does with such a start. The window is in ask-launch-hidden-window.test.js, the
// quit that asks for it in mac-prepare.test.js.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const childProcess = require("node:child_process");
const { EventEmitter } = require("node:events");

const {
  VARIABLE, WITH_UPDATE, WITHOUT_UPDATE, returnsAfterUpdate, takeOpenedBehind, openBehindAfterThis,
} = require("../opened-behind");

const read = (...parts) => fs.readFileSync(path.join(__dirname, "..", ...parts), "utf8").replace(/\r\n/g, "\n");
const APP = "/Applications/Kiro Crew.app";

const taken = (env) => takeOpenedBehind({ env, osPlatform: "darwin" });

/** What openBehindAfterThis() would start for an app with this environment, or null. */
function started(env = {}) {
  let call = null;
  const spawn = (file, args, options) => {
    call = { file, args, options };
    return Object.assign(new EventEmitter(), { unref() {} });
  };
  const opens = openBehindAfterThis({ osPlatform: "darwin", bundle: APP, pid: 7, spawn, env });
  assert.equal(opens, call !== null, "it says whether the app comes back");
  return call;
}

test("a start says once that nobody waits for it, and what it starts itself does not hear it", () => {
  for (const [says, behind] of [[WITH_UPDATE, true], [WITHOUT_UPDATE, true], [undefined, false], ["1", false]]) {
    const env = says === undefined ? {} : { [VARIABLE]: says };
    assert.equal(taken(env), behind, String(says));
    assert.deepEqual(env, {});
  }
});

test("the exchange program and the app agree on the words", () => {
  const program = read("runtime", "update", "mac-switch.py");
  assert.ok(program.includes(`word = "${WITH_UPDATE}" if came_in else "${WITHOUT_UPDATE}"`));
  assert.ok(program.includes(`{"${VARIABLE}": word}`));
});

test("a system without a way of its own is asked nothing and opens nothing", () => {
  assert.deepEqual(["darwin", "win32", "linux", "toString"].map(returnsAfterUpdate), [true, false, false, false]);
  const env = { [VARIABLE]: WITH_UPDATE };
  assert.equal(takeOpenedBehind({ env, osPlatform: "linux" }), false);
  assert.deepEqual(env, { [VARIABLE]: WITH_UPDATE });
});

test("after a quit whose update could not go in the app opens once, not at every quit after it", () => {
  taken({});
  const { options } = started();
  assert.deepEqual(options, { detached: true, stdio: "ignore", env: { [VARIABLE]: WITHOUT_UPDATE } });
  taken({ ...options.env });
  assert.equal(started(), null, "the app that came back like this can be quit");
  taken({ [VARIABLE]: WITH_UPDATE });
  assert.ok(started(), "one that came back with its update is a start like any other");
  taken({});
});

test("it gets the home and the port that were chosen for this start, and nothing else", () => {
  taken({});
  const chosen = { KIROCREW_HOME: path.resolve("/data/other"), KIROCREW_PORT: "5999" };
  const { options } = started({ ...chosen, KIROCREW_NODE: "/x", PATH: "/usr/bin" });
  assert.deepEqual(options.env, { ...chosen, [VARIABLE]: WITHOUT_UPDATE });
});

test("it opens when the app has ended, and not before", { skip: process.platform === "win32" && "a shell of macOS", timeout: 10_000 }, async (t) => {
  taken({});
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kc-behind-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const gone = path.join(dir, "gone");
  const note = path.join(dir, "note");
  const app = childProcess.spawn("/bin/sh", ["-c", "read line; : > \"$1\"", "sh", gone], { stdio: ["pipe", "ignore", "inherit"] });
  t.after(() => app.kill());
  const { file, args } = started();
  assert.ok(args[1].endsWith("exec /usr/bin/open -n -g \"$2\""));
  // `open` notes what it was given and whether the app had done its last act by then.
  const script = args[1].replace("/usr/bin/open", `/bin/sh -c '[ -e "$0" ] && echo "after $*" > "$1"' "${gone}" "${note}"`);
  const waiter = childProcess.spawn(file, [args[0], script, args[2], String(app.pid), APP], { stdio: "ignore" });
  t.after(() => waiter.kill());
  const ended = new Promise((resolve) => { waiter.once("exit", resolve); });
  app.stdin.end();
  await ended;
  assert.equal(fs.readFileSync(note, "utf8"), `after ${note} -n -g ${APP}\n`);
});

test("main.js asks before it starts anything, opens the window behind and leaves out the install window", () => {
  const main = read("main.js");
  const asked = main.indexOf("const openedBehind = takeOpenedBehind();");
  assert.ok(asked !== -1 && asked < main.indexOf("createGatewaySupervisor({"), "the gateway gets this app's environment");
  assert.ok(main.includes("behind: openedBehind"));
  assert.ok(main.includes("hidden: askLaunch || openedBehind,"), "the connect would show it once more, in front");
  const retry = main.slice(main.indexOf("async function retryInstallAtStart("), main.indexOf("async function offerRelocationIfUnupdatable("));
  const left = retry.indexOf("installRetry.leaveForNextQuit(");
  assert.ok(left !== -1 && left < retry.indexOf("installSplash.show("));
});
