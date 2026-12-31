// macOS folder and media-library privacy prompts.
//
// These prompts are TCC consent only: no entitlement grants them, and macOS
// shows a prompt whether or not the app declares a usage string. Kiro Crew's
// home-rooted walks keep out of these folders (the $HOME walk prune in
// src/kiro_crew/platform_compat_files.py), but several actions still reach
// them: opening a file there, browsing or searching a project that lives there
// (the @-mention picker searches before anything is sent), and a command an
// agent runs. The app also saves dashboard downloads and exports into
// Downloads. With no declared string the prompt gives no reason, which leaves
// the user nothing to judge it by. A string does not reduce the number of
// prompts. It names what can request access, without claiming which action did,
// and says what Don't Allow costs. The microphone and local-network strings are
// pinned in packaging.test.js; see docs/build/desktop-app.md for the folder
// prompts.
const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..");

const KEYS = [
  "NSAppleMusicUsageDescription",
  "NSFileProviderDomainUsageDescription",
  "NSDesktopFolderUsageDescription",
  "NSDocumentsFolderUsageDescription",
  "NSDownloadsFolderUsageDescription",
];

describe("macOS folder and media-library privacy prompts", () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));
  const extendInfo = pkg.build.mac.extendInfo || {};

  for (const key of KEYS) {
    it(`declares ${key} with copy that names every source and what Don't Allow costs`, () => {
      const usage = extendInfo[key];
      assert.equal(typeof usage, "string", `${key} must be declared`);
      // macOS refuses an empty purpose string, so assert real copy, not the key alone.
      assert.ok(usage.trim().length >= 20, `${key} must be real prompt copy, not a placeholder`);
      assert.equal(
        /this app needs access to/i.test(usage),
        false,
        `${key} must not ship Electron's generic boilerplate as the prompt copy`
      );
      // The dashboard's own browse and search reach these folders as well as an
      // agent's command, so the copy names both and blames neither.
      assert.match(usage, /browse or search/, `${key} must name the dashboard's own browse and search`);
      assert.match(usage, /an agent runs/, `${key} must name an agent's command as a source`);
      assert.equal(
        /\bonly\b|did not just open/i.test(usage),
        false,
        `${key} must not claim which action asked for access`
      );
      assert.match(usage, /Don't Allow/, `${key} must say the user can refuse`);
      // Consent covers writes as well as reads: an agent's command can write
      // there, so the cost names both.
      assert.match(usage, /reads or writes/, `${key} must say an agent's command can write there too`);
      assert.match(usage, /cannot read or save/, `${key} must say refusing blocks saving as well as reading`);
      assert.match(usage, /System Settings/, `${key} must say where to allow it later`);
    });
  }

  it("names saving downloads and exports in the Downloads prompt", () => {
    // download-handler.js saves a dashboard download (an export, for one)
    // straight into app.getPath("downloads") with no dialog, so Don't Allow
    // there also fails the export the user just asked for.
    const usage = extendInfo.NSDownloadsFolderUsageDescription;
    assert.match(usage, /saves a download or export you started/, "must name saving as a reason");
    assert.match(usage, /downloads and exports from Kiro Crew fail/, "must say refusing fails downloads");
  });
});
