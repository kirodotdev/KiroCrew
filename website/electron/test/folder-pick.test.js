// folder-pick.js: where the native folder chooser starts, and the pick built on
// it. The start folder comes from the renderer, so only an absolute path to an
// existing local directory is used; anything else starts in the home folder.
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("path");

const { createFolderPicker, resolvePickStartFolder } = require("../folder-pick");

const HOME = path.resolve(path.sep, "home-of-test");
const DIR = path.resolve(path.sep, "work", "project");
const FILE = path.resolve(path.sep, "work", "notes.txt");

// A fake disk: DIR is a directory, FILE is a file, everything else is missing.
function fakeStat() {
  const calls = [];
  const stat = async (p) => {
    calls.push(p);
    if (p === DIR) return { isDirectory: () => true };
    if (p === FILE) return { isDirectory: () => false };
    const err = new Error(`ENOENT: ${p}`);
    err.code = "ENOENT";
    throw err;
  };
  return { stat, calls };
}

const deps = (stat) => ({ stat, homedir: () => HOME });

test("an existing local directory is where the chooser starts", async () => {
  const { stat } = fakeStat();
  assert.equal(await resolvePickStartFolder(DIR, deps(stat)), DIR);
  assert.equal(await resolvePickStartFolder(`  ${DIR}  `, deps(stat)), DIR);
});

test("the string stat checked is returned unchanged, `..` included", async () => {
  // Through a symlink, stat resolves `..` from the link target, while
  // path.resolve drops it by text; only the checked string names the checked folder.
  const dotted = `${DIR}${path.sep}..${path.sep}project`;
  const stat = async (p) => {
    if (p === dotted) return { isDirectory: () => true };
    throw Object.assign(new Error(`ENOENT: ${p}`), { code: "ENOENT" });
  };
  assert.equal(await resolvePickStartFolder(dotted, deps(stat)), dotted);
});

test("anything else starts in the home folder", async () => {
  // Refused by the string checks alone: none of these may reach stat, so the fake disk
  // sending unknown paths home cannot hide a missing guard.
  for (const [label, value] of [
    ["missing", undefined],
    ["null", null],
    ["a number", 42],
    ["an object", { defaultPath: DIR }],
    ["empty", ""],
    ["blank", "   "],
    ["relative", "work/project"],
    ["a NUL byte", `${DIR}\0x`],
    ["too long", path.resolve(path.sep, "a".repeat(5000))],
  ]) {
    const { stat, calls } = fakeStat();
    assert.equal(await resolvePickStartFolder(value, deps(stat)), HOME, label);
    assert.deepEqual(calls, [], `${label} may not reach stat`);
  }
  // Well-formed paths that the disk answers for.
  const { stat } = fakeStat();
  for (const [label, value] of [
    ["a file", FILE],
    ["a folder that does not exist", path.resolve(path.sep, "nope")],
  ]) {
    assert.equal(await resolvePickStartFolder(value, deps(stat)), HOME, label);
  }
});

test("a network share or device path is refused without looking it up", async () => {
  const { stat, calls } = fakeStat();
  for (const value of ["\\\\host\\share", "//host/share", "\\\\?\\C:\\x", "\\\\.\\pipe\\x", "\\/host/share"]) {
    assert.equal(await resolvePickStartFolder(value, deps(stat)), HOME, value);
  }
  assert.deepEqual(calls, [], "no share path may reach stat");
});

test("on Windows the backslash share forms are refused by the share guard itself", async () => {
  // On Linux and macOS path.isAbsolute already refuses these, so only Windows'
  // own rule shows that the two-separator guard, not the absolute check, stops them.
  const { stat, calls } = fakeStat();
  for (const value of ["\\\\host\\share", "\\\\?\\C:\\x", "\\\\.\\pipe\\x", "\\/host/share"]) {
    assert.equal(path.win32.isAbsolute(value), true, `${value} is absolute on Windows`);
    const got = await resolvePickStartFolder(value, { ...deps(stat), isAbsolute: path.win32.isAbsolute });
    assert.equal(got, HOME, value);
  }
  assert.deepEqual(calls, [], "no share path may reach stat on Windows");
});

function picker({ dialogResult = { canceled: true, filePaths: [] }, owner = null } = {}) {
  const dialogCalls = [];
  const dialog = {
    showOpenDialog: async (...args) => {
      dialogCalls.push(args);
      return typeof dialogResult === "function" ? dialogResult() : dialogResult;
    },
  };
  const { stat } = fakeStat();
  const pick = createFolderPicker({
    dialog,
    windowForWebContents: () => owner,
    stat,
    homedir: () => HOME,
  });
  return { pick, dialogCalls };
}

test("the dialog opens in the checked start folder with fixed properties", async () => {
  const owner = { fake: "window" };
  const h = picker({ owner, dialogResult: { canceled: false, filePaths: [DIR] } });
  assert.equal(await h.pick({}, DIR), DIR);
  assert.equal(await h.pick({}, "\\\\host\\share"), DIR);
  assert.deepEqual(h.dialogCalls, [
    [owner, { properties: ["openDirectory"], defaultPath: DIR }],
    [owner, { properties: ["openDirectory"], defaultPath: HOME }],
  ]);
});

test("a destroyed owner window opens an unparented dialog", async () => {
  const h = picker({ owner: { isDestroyed: () => true } });
  assert.equal(await h.pick({}, DIR), null);
  assert.deepEqual(h.dialogCalls, [[{ properties: ["openDirectory"], defaultPath: DIR }]]);
});
