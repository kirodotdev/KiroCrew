"use strict";

const { describe, it, before, after } = require("node:test");
const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const PRELOAD_SOURCE = path.join(__dirname, "_preload.cjs");

const MANIFEST = {
  name: "preload-dependency-check-fixture",
  dependencies: { "electron-store": "1.0.0" },
  devDependencies: { electron: "1.0.0", "@electron/notarize": "1.0.0" },
};

/** A copy of the preload in a folder shaped like website/electron, with no node_modules. */
function makeElectronRoot(parent) {
  const root = fs.mkdtempSync(path.join(parent, "electron-root-"));
  fs.mkdirSync(path.join(root, "test"));
  fs.copyFileSync(PRELOAD_SOURCE, path.join(root, "test", "_preload.cjs"));
  fs.writeFileSync(path.join(root, "package.json"), JSON.stringify(MANIFEST));
  return root;
}

function installPackage(root, name) {
  const dir = path.join(root, "node_modules", name);
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, "package.json"), JSON.stringify({ name }));
}

function runUnderPreload(root) {
  return spawnSync(
    process.execPath,
    ["--require", path.join(root, "test", "_preload.cjs"), "-e", "process.stdout.write('spec ran')"],
    { encoding: "utf8" }
  );
}

describe("_preload.cjs dependency check", () => {
  let parent;
  before(() => {
    parent = fs.mkdtempSync(path.join(os.tmpdir(), "kc-preload-deps-"));
  });
  after(() => {
    fs.rmSync(parent, { recursive: true, force: true });
  });

  it("stops the run and names the install when nothing is installed", () => {
    const root = makeElectronRoot(parent);
    const result = runUnderPreload(root);
    assert.equal(result.status, 2);
    assert.equal(result.stdout, "");
    assert.match(result.stderr, /missing: electron-store, electron, @electron\/notarize\)/);
    assert.match(result.stderr, /^ {2}npm ci --prefix website\/electron --no-audit --no-fund$/m);
  });

  it("names only the packages a partial install lacks", () => {
    const root = makeElectronRoot(parent);
    installPackage(root, "electron-store");
    installPackage(root, "@electron/notarize");
    const result = runUnderPreload(root);
    assert.equal(result.status, 2);
    assert.match(result.stderr, /\(missing: electron\)/);
  });

  it("lets the run start when every declared package is installed", () => {
    const root = makeElectronRoot(parent);
    for (const name of ["electron-store", "electron", "@electron/notarize"]) {
      installPackage(root, name);
    }
    const result = runUnderPreload(root);
    assert.equal(result.stderr, "");
    assert.equal(result.status, 0);
    assert.equal(result.stdout, "spec ran");
  });
});
