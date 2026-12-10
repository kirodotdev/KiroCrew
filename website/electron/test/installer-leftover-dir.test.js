const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const installer = fs.readFileSync(
  path.join(__dirname, "..", "build", "installer.nsh"),
  "utf8"
);

function normalizedNsisBlock(source, pattern) {
  const match = source.match(pattern);
  assert.ok(match, `expected NSIS block matching ${pattern}`);
  return match[0]
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(Boolean)
    .join("\n");
}

describe("Windows installer leftover install folder", () => {
  it("reuses a default install folder that holds only an uninstall's leftovers", () => {
    // An uninstall of a nested install leaves its over-long paths behind, and a
    // reinstall nesting past them goes one folder deeper each time. Only a
    // listed directory is offered for reuse, and the nesting step stays the
    // fallback for every folder the check refuses.
    const ensureInstallDir = normalizedNsisBlock(
      installer,
      /Function KiroEnsureAppInstallDir[\s\S]*?FunctionEnd/
    );
    assert.match(
      ensureInstallDir,
      /IfFileExists "\$KiroInstallDir\\\*\.\*" KiroFreshInstallDirFound 0\nIfFileExists "\$KiroInstallDir" KiroFreshInstallDirExists KiroFreshInstallDirReady\nKiroFreshInstallDirFound:\nCall KiroAdoptLeftoverDir\nStrCmp \$KiroLeftoverOnly 1 KiroFreshInstallDirReady\nKiroFreshInstallDirExists:\nStrCpy \$KiroInstallDir "\$KiroInstallDir\\\$\{APP_FILENAME\}"/
    );
  });

  it("reuses only the default per-user folder chain, and only when nothing in it is a link", () => {
    const adopt = normalizedNsisBlock(installer, /Function KiroAdoptLeftoverDir\n[\s\S]*?FunctionEnd/);
    assert.match(adopt, /^Function KiroAdoptLeftoverDir\nPush \$1\nPush \$2\nStrCpy \$KiroLeftoverOnly 0\n/);
    assert.match(adopt, /\$\{If\} \$KiroScope == "current"\n\$\{AndIf\} \$KiroLeftoverRoot != ""/);
    assert.match(adopt, /\$\{If\} \$1 == \$KiroLeftoverRoot\nStrCpy \$KiroLeftoverOnly 1/);
    assert.match(adopt, /\$\{GetFileName\} "\$1" \$2\n\$\{If\} \$2 != "\$\{APP_FILENAME\}"\n\$\{ExitDo\}/);
    assert.match(adopt, /\$\{OrIf\} \$2 != 0\nStrCpy \$KiroLeftoverOnly 0/);
    // The check pass runs over the whole folder before the delete pass starts.
    assert.match(
      adopt,
      /StrCpy \$KiroLeftoverClear 0\nPush ""\nCall KiroWalkLeftovers[\s\S]*?\$\{If\} \$KiroLeftoverOnly == 1\nStrCpy \$KiroLeftoverClear 1\nPush ""\nCall KiroWalkLeftovers/
    );
    // Reuse needs the folder gone: a non-recursive RMDir fails on any file a
    // listing missed or a delete left, and the install then nests.
    assert.match(
      adopt,
      /Call KiroWalkLeftovers\n(?:;.*\n)*RMDir "\$KiroLeftoverPrefix\$KiroLeftoverDir"\n\$\{If\} \$\{FileExists\} "\$KiroLeftoverDir\\\*\.\*"\nStrCpy \$KiroLeftoverOnly 0\n\$\{EndIf\}\n\$\{EndIf\}/
    );
    // The callers read a leftover error flag as an unwritable folder.
    assert.match(adopt, /ClearErrors\nPop \$2\nPop \$1\nFunctionEnd$/);
    // Captured before a registered folder replaces $KiroPerUserDefault.
    assert.match(
      normalizedNsisBlock(installer, /!macro customInit[\s\S]*?!macroend/),
      /StrCpy \$KiroPerUserDefault "\$LOCALAPPDATA\\Programs\\\$\{APP_FILENAME\}"\nStrCpy \$KiroLeftoverRoot \$KiroPerUserDefault\n/
    );
    assert.match(installer, /!define KIRO_FILE_ATTRIBUTE_REPARSE_POINT 0x400\r?\n/);
  });

  it("refuses a folder holding a link, a file within the path limit, or one it cannot list", () => {
    const walk = normalizedNsisBlock(installer, /Function KiroWalkLeftovers\n[\s\S]*?FunctionEnd/);
    assert.match(walk, /\$\{If\} \$R2 == ""\nStrCpy \$KiroLeftoverOnly 0/);
    assert.match(
      walk,
      /IntOp \$R4 \$R3 & \$\{KIRO_FILE_ATTRIBUTE_REPARSE_POINT\}\n\$\{If\} \$R3 == \$\{KIRO_INVALID_FILE_ATTRIBUTES\}\n\$\{OrIf\} \$R4 != 0\nStrCpy \$KiroLeftoverOnly 0/
    );
    assert.match(
      walk,
      /StrLen \$R4 "\$KiroLeftoverDir\$R0\\\$R2"\n\$\{If\} \$R4 <= \$\{KIRO_MAX_MOVE_PATH\}\nStrCpy \$KiroLeftoverOnly 0\n\$\{ElseIf\} \$KiroLeftoverClear == 1\nDelete "\$KiroLeftoverPrefix\$KiroLeftoverDir\$R0\\\$R2"/
    );
    // A folder is removed only once its walk found nothing but leftovers.
    assert.match(
      walk,
      /\$\{If\} \$KiroLeftoverClear == 1\n\$\{AndIf\} \$KiroLeftoverOnly == 1\nRMDir "\$KiroLeftoverPrefix\$KiroLeftoverDir\$R0\\\$R2"/
    );
  });
});
