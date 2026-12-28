"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const {
  EXPECTED_APP_BUILDER_VERSION,
  HOOK_MARKER,
  patchTemplateText,
} = require("../scripts/patch-nsis-template");

const upstreamSteps = [
  "!insertmacro uninstallOldVersion SHELL_CONTEXT",
  "!insertmacro handleUninstallResult SHELL_CONTEXT",
  "",
  '${if} $installMode == "all"',
  "  !insertmacro uninstallOldVersion HKEY_CURRENT_USER",
  "  !insertmacro handleUninstallResult HKEY_CURRENT_USER",
  "${endIf}",
  "",
  "SetOutPath $INSTDIR",
  "",
  "!ifdef UNINSTALLER_ICON",
  '  File /oname=uninstallerIcon.ico "${UNINSTALLER_ICON}"',
  "!endif",
  "",
  "!insertmacro installApplicationFiles",
];
const upstreamBlock = ["${endif}", "", ...upstreamSteps, "!insertmacro registryAddInstallInfo"].join("\n");

test("the NSIS template patch puts one guarded hook in place of uninstall-and-install", () => {
  const result = patchTemplateText(upstreamBlock);

  assert.equal(result.changed, true);
  assert.equal(
    result.text,
    [
      "${endif}",
      "",
      HOOK_MARKER,
      "!insertmacro customReplaceInstall",
      "!else",
      ...upstreamSteps,
      "!endif",
      "!insertmacro registryAddInstallInfo",
    ].join("\n"),
    "an installer without the hook keeps every upstream step",
  );
});

test("the NSIS template patch is idempotent, with either line ending", () => {
  for (const source of [upstreamBlock, upstreamBlock.replaceAll("\n", "\r\n")]) {
    const once = patchTemplateText(source);
    const twice = patchTemplateText(once.text);
    assert.equal(once.changed, true);
    assert.equal(twice.changed, false);
    assert.equal(twice.text, once.text);
  }
});

test("the NSIS template patch fails closed when upstream drifts", () => {
  assert.throws(
    () => patchTemplateText("SetOutPath $INSTDIR\n!insertmacro installApplicationFiles\n"),
    /template drift/
  );
  assert.throws(
    () => patchTemplateText(`before\n${HOOK_MARKER}\nafter\n`),
    /incomplete or duplicated/
  );
  assert.equal(EXPECTED_APP_BUILDER_VERSION, "26.15.3");
});

test("npm install patches the template the installed electron-builder compiles", () => {
  const root = path.join(__dirname, "..");
  const pkg = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8"));
  assert.equal(pkg.scripts.postinstall, "node scripts/patch-nsis-template.js");
  assert.equal(pkg.devDependencies["electron-builder"], EXPECTED_APP_BUILDER_VERSION);
  const template = path.join(root, "node_modules", "app-builder-lib", "templates", "nsis", "installSection.nsh");
  // Either state is fine here: patched by postinstall, or upstream's own text.
  assert.doesNotThrow(() => patchTemplateText(fs.readFileSync(template, "utf8")));
});
