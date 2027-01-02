"use strict";

// Starts the real Electron with the real main.js on a throwaway profile and checks
// where the cookie store is on disk. It needs the Electron binary and a display, so it
// is outside `npm test`'s glob; build.yml's Build Desktop job runs it, from website/electron:
//   node --test test/real-electron/network-folder.test.js

const test = require("node:test");
const { once } = require("node:events");
const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");

const APP = path.join(__dirname, "..", "..");
const HOOK = path.join(__dirname, "network-folder-hook.js");
const STORE_FILES = ["Cookies", "Cookies-journal"];

// The app looks for a gateway on its port as it starts. A free one reaches no service.
let port;
test.before(async () => {
  const server = net.createServer().listen(0, "127.0.0.1");
  await once(server, "listening");
  port = server.address().port;
  server.close();
  await once(server, "close");
});

/** Run *app* once on *userData*; returns what the hook wrote. */
function launch(app, userData, root, { write = false } = {}) {
  const result = path.join(root, "result.json");
  fs.rmSync(result, { force: true });
  // The made-up cookie needs no key from the person's own keychain or keyring.
  const keys = { darwin: ["--use-mock-keychain"], linux: ["--password-store=basic"] };
  const run = spawnSync(require("electron"), [...(keys[process.platform] || []), "-r", HOOK, app], {
    encoding: "utf8",
    timeout: 120_000,
    env: {
      ...process.env,
      HOME: root,
      KIROCREW_HOME: path.join(root, "crew"),
      KIROCREW_PORT: String(port),
      KC_TEST_USER_DATA: userData,
      KC_TEST_RESULT: result,
      KC_TEST_WRITE: write ? "1" : "",
      KC_TEST_WINDOW: app === APP ? "1" : "",
    },
  });
  assert.equal(run.status, 0, `the app ended with ${run.error || run.signal || run.status}\n${run.stderr}`);
  return JSON.parse(fs.readFileSync(result, "utf8"));
}

/** A throwaway root and a profile whose app starts no gateway and takes no shortcut. */
function profile(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "kc-network-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true, maxRetries: 5 }));
  const userData = path.join(root, "kirocrew-desktop");
  fs.mkdirSync(userData);
  fs.mkdirSync(path.join(root, "crew"));
  const settings = { runLocalGateway: false, globalHotkey: "" };
  fs.writeFileSync(path.join(userData, "config.json"), JSON.stringify(settings));
  return { root, userData };
}

const stored = (folder) => STORE_FILES.filter((name) => fs.existsSync(path.join(folder, name)));

test("a new profile keeps its cookie store in Network", (t) => {
  const { root, userData } = profile(t);
  assert.deepEqual(launch(APP, userData, root, { write: true }), { kept: true });
  assert.ok(stored(path.join(userData, "Network")).includes("Cookies"));
  assert.deepEqual(stored(userData), []);
});

test("an existing profile moves to Network and stays signed in", (t) => moves(t));

// A sandboxed agent on Linux makes the folder before the app's first launch.
test("an existing profile moves into a Network folder that is already there", (t) => {
  moves(t, { networkExists: true });
});

function moves(t, { networkExists = false } = {}) {
  const { root, userData } = profile(t);
  const network = path.join(userData, "Network");

  // A plain Electron app writes the profile with Chromium's own defaults.
  const plain = path.join(root, "plain");
  fs.mkdirSync(plain);
  fs.writeFileSync(path.join(plain, "package.json"), JSON.stringify({ name: "plain", main: "main.js" }));
  fs.writeFileSync(path.join(plain, "main.js"), "");
  assert.deepEqual(launch(plain, userData, root, { write: true }), { kept: true });
  if (process.platform !== "win32") assert.ok(stored(userData).includes("Cookies"));
  if (networkExists) fs.mkdirSync(network, { recursive: true, mode: 0o700 });

  assert.deepEqual(launch(APP, userData, root), { kept: true });
  assert.ok(stored(network).includes("Cookies"));
  assert.deepEqual(stored(userData), []);

  // Files put back at the old place go at the next launch, and the sign-in stays.
  for (const name of STORE_FILES) fs.writeFileSync(path.join(userData, name), "left over");
  assert.deepEqual(launch(APP, userData, root), { kept: true });
  assert.deepEqual(stored(userData), []);

  // An app that leaves the feature at its default still finds the moved profile.
  assert.deepEqual(launch(plain, userData, root), { kept: true });
  assert.deepEqual(stored(userData), []);
}
