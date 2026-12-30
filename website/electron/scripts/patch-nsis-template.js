"use strict";

// electron-builder's NSIS section runs the previous version's uninstaller and
// then installs the new files, so an update has no complete install on disk for
// most of its run, and the uninstaller moves the installed files one by one
// first. electron-builder offers hooks before and after that pair of steps and
// none in place of it. Keep the dependency pin and make the smallest possible,
// fail-closed template patch: an installer that defines customReplaceInstall
// replaces the installed version its own way (build/installer-switch.nsh), and
// every other installer keeps upstream's steps.

const fs = require("node:fs");
const path = require("node:path");

const EXPECTED_APP_BUILDER_VERSION = "26.15.3";
const HOOK_MARKER = "!ifmacrodef customReplaceInstall";

const ORIGINAL_LINES = [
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

const PATCHED_LINES = [
  HOOK_MARKER,
  "!insertmacro customReplaceInstall",
  "!else",
  ...ORIGINAL_LINES,
  "!endif",
];

function patchTemplateText(source) {
  const eol = source.includes("\r\n") ? "\r\n" : "\n";
  const patched = PATCHED_LINES.join(eol);
  if (source.includes(HOOK_MARKER)) {
    const occurrences = source.split(patched).length - 1;
    if (occurrences !== 1) {
      throw new Error(
        `electron-builder NSIS template drift: replace hook is incomplete or duplicated (${occurrences})`
      );
    }
    return { text: source, changed: false };
  }

  const original = ORIGINAL_LINES.join(eol);
  const occurrences = source.split(original).length - 1;
  if (occurrences !== 1) {
    throw new Error(
      `electron-builder NSIS template drift: expected one uninstall-and-install block, found ${occurrences}`
    );
  }
  return { text: source.replace(original, () => patched), changed: true };
}

function patchInstalledTemplate() {
  const packageJsonPath = require.resolve("app-builder-lib/package.json");
  const packageJson = JSON.parse(fs.readFileSync(packageJsonPath, "utf8"));
  if (packageJson.version !== EXPECTED_APP_BUILDER_VERSION) {
    throw new Error(
      `refusing to patch app-builder-lib ${packageJson.version}; expected ${EXPECTED_APP_BUILDER_VERSION}`
    );
  }

  const templatePath = path.join(path.dirname(packageJsonPath), "templates", "nsis", "installSection.nsh");
  const result = patchTemplateText(fs.readFileSync(templatePath, "utf8"));
  if (result.changed) {
    fs.writeFileSync(templatePath, result.text, "utf8");
    process.stdout.write("Patched electron-builder's NSIS replace-install hook.\n");
  } else {
    process.stdout.write("electron-builder's NSIS replace-install hook is already patched.\n");
  }
}

if (require.main === module) {
  patchInstalledTemplate();
}

module.exports = {
  EXPECTED_APP_BUILDER_VERSION,
  HOOK_MARKER,
  patchTemplateText,
};
