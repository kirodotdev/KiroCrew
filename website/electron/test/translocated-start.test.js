"use strict";
// The app that macOS shows as a hidden copy of the bundle in Applications: it is opened
// from there and never moved (translocated-start.js says why).

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const bundleLocation = require("../bundle-location");
const { readTranslocationSource, isInApplications, openAfterThis } = require("../translocated-start");

const APP = "/Applications/KiroCrew.app";
const VIEW = "/private/var/folders/ab/cd/T/AppTranslocation/DEAD-BEEF";
const RESOURCES = VIEW + "/d/KiroCrew.app/Contents/Resources";

test("the bundle behind the hidden copy is read from mount, and is unknown when that fails", () => {
  const mount = (file) => {
    assert.equal(file, "/sbin/mount");
    return `${APP} on ${VIEW} (nullfs, local, nodev, nosuid, read-only)\n`;
  };
  assert.equal(readTranslocationSource(RESOURCES, { execFileSync: mount }), APP);
  assert.equal(readTranslocationSource(RESOURCES, { execFileSync: () => { throw new Error("no mount"); } }), "");
});

test("only a bundle in an Applications folder counts as installed", () => {
  assert.equal(isInApplications(APP), true);
  assert.equal(isInApplications("/Users/a/Downloads/KiroCrew.app"), false);
  assert.equal(isInApplications("/Volumes/KiroCrew/KiroCrew.app"), false);
});

test("the mark comes off first, then the app is opened once this process has ended", () => {
  const calls = [];
  const child = { once: () => {}, unref: () => calls.push("unref") };
  openAfterThis(APP, {
    execFileSync: (file, args) => calls.push([file, ...args]),
    spawn: (file, args, options) => { calls.push([file, args, options]); return child; },
    pid: 42,
  });
  assert.deepEqual(calls[0], ["/usr/bin/xattr", "-dr", "com.apple.quarantine", APP]);
  const [file, args, options] = calls[1];
  assert.equal(file, "/bin/sh");
  assert.match(args[1], /^while kill -0 "\$1" .*; exec \/usr\/bin\/open -n "\$2"$/);
  assert.deepEqual(args.slice(3), ["42", APP]);
  assert.deepEqual(options, { detached: true, stdio: "ignore" });
  assert.equal(calls[2], "unref");
});

test("nothing is started when the mark stays", () => {
  assert.throws(() => openAfterThis(APP, {
    execFileSync: () => { throw new Error("not permitted"); },
    spawn: () => assert.fail("started"),
  }), /not permitted/);
});

/** main.js's question, run against fakes; answers what the person saw and what was done. */
async function ask({ source, response = 0, opens = true, resources = RESOURCES }) {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8");
  const code = main.slice(main.indexOf("async function offerRelocationIfUnupdatable("), main.indexOf("async function resolveGatewayAuth("));
  const done = [];
  const boxes = [];
  const context = vm.createContext({
    ...bundleLocation,
    classifyBundleLocation: (p) => bundleLocation.classifyBundleLocation(p, { platform: "darwin" }),
    readTranslocationSource: () => source,
    isInApplications,
    openAfterThis: (bundle) => { if (!opens) throw new Error("not permitted"); done.push("open " + bundle); },
    process: { resourcesPath: resources, platform: "darwin" },
    glog: () => {},
    fs: { constants: fs.constants, accessSync: () => { throw new Error("read-only"); } },
    path,
    isBundleReplaceable: () => false,
    dialog: { showMessageBox: async (box) => { boxes.push(box); return { response }; } },
    app: { isPackaged: true, exit: () => done.push("exit"), moveToApplicationsFolder: () => { done.push("move"); return true; } },
  });
  const answer = await vm.runInContext(`${code}\nofferRelocationIfUnupdatable()`, context);
  return { answer, done, boxes };
}

test("the hidden copy of the app in Applications is restarted from there, never moved", async () => {
  const { answer, done, boxes } = await ask({ source: APP });
  assert.deepEqual(done, ["open " + APP, "exit"]);
  assert.equal(answer, "leaving");
  assert.equal(boxes[0].buttons[0], "Restart from Applications");
});

test("when it cannot be opened from there the person is told, and nothing is moved", async () => {
  const { answer, done, boxes } = await ask({ source: APP, opens: false });
  assert.deepEqual(done, []);
  assert.equal(answer, "translocated");
  assert.equal(boxes.length, 2);
});

test("a hidden copy of an app elsewhere is still moved, and one of unknown origin is left alone", async () => {
  const downloads = await ask({ source: "/Users/a/Downloads/KiroCrew.app" });
  assert.deepEqual(downloads.done, ["move"]);
  assert.equal(downloads.boxes[0].buttons[0], "Move to Applications");
  const unknown = await ask({ source: "" });
  assert.deepEqual(unknown.done, []);
  assert.equal(unknown.boxes.length, 2);
});

test("Continue Anyway changes nothing", async () => {
  assert.deepEqual((await ask({ source: APP, response: 1 })).done, []);
});
