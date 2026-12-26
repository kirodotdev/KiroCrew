"use strict";

// How the Windows installer replaces an installed version
// (build/installer-switch.nsh): the rules that a real run cannot show going wrong
// on every machine. The runs themselves are in .github/scripts/test-windows-installer.ps1.

const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const ROOT = path.join(__dirname, "..");
const REPO_ROOT = path.join(ROOT, "..", "..");
const read = (...parts) => fs.readFileSync(path.join(ROOT, ...parts), "utf8");

/** NSIS source without comments, blank lines and indentation. */
function codeOf(text) {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith(";"))
    .join("\n");
}

const wizard = codeOf(read("build", "installer.nsh"));
const code = codeOf(read("build", "installer-switch.nsh"));

/** One function or macro of `source`, first line to last. */
function block(name, source = code) {
  const at = [`Function ${name}\n`, `!macro ${name}\n`].map((head) => source.indexOf(head)).find((i) => i >= 0);
  assert.ok(at >= 0, `${name} is missing`);
  const ends = ["\nFunctionEnd", "\n!macroend"].map((end) => source.indexOf(end, at)).filter((i) => i > 0);
  return source.slice(at, Math.min(...ends));
}

/** The lines of `text` that contain one of `needles`, as the needles, in order. */
const order = (text, needles) =>
  text.split("\n").flatMap((line) => needles.filter((needle) => line.includes(needle)));

describe("replacing an installed version", () => {
  const replace = block("customReplaceInstall");

  it("unpacks beside the old version first, then ends its programs, then switches", () => {
    const steps = ["Call KiroTakeTurn", "Call KiroFindPrepared", "Call KiroUnpack", "Call KiroPrograms", "Call KiroLeave", "Call KiroEndPrograms", "Call KiroCloseApp", "Call KiroSwitch", "Call KiroNotInstalled"];
    // What lies unpacked already goes in at once: 20 looks, 150 ms apart, for the app to end.
    assert.match(replace, /\nKiroReplace:\n\$\{If\} \$KiroNew != ""\nPush 20\nCall KiroEndPrograms\n/);
    assert.deepEqual(order(replace, steps), ["Call KiroEndPrograms", ...steps]);
    // Nothing of the old version is deleted, moved or uninstalled before the switch.
    const before = replace.slice(0, replace.indexOf("Call KiroSwitch"));
    assert.doesNotMatch(before, /RMDir|Delete |Rename|uninstallOldVersion/);
    assert.doesNotMatch(block("KiroUnpack"), /RMDir|Rename/);
  });

  it("asks a person who started Setup before it unpacks, in the elevated process too", () => {
    const template = read("node_modules", "app-builder-lib", "templates", "nsis", "installSection.nsh");
    const asks = template.indexOf("!insertmacro CHECK_APP_RUNNING");
    assert.ok(asks > 0 && asks < template.indexOf("!insertmacro uninstallOldVersion SHELL_CONTEXT"));
    assert.match(template, /\$\{ifNot\} \$\{UAC_IsInnerInstance\}\r?\n\s*!insertmacro CHECK_APP_RUNNING/);
    assert.ok(replace.startsWith("!macro customReplaceInstall\n${If} ${UAC_IsInnerInstance}\n!insertmacro KiroBeginInstall\n${EndIf}\n"));
    assert.match(block("customCheckAppRunning"), /Call un\.KiroCloseApp\n!else\n!insertmacro KiroBeginInstall/);
    // An update ends nothing before it has unpacked. Setup asks again before the switch.
    assert.match(block("KiroBeginInstall"), /\$\{If\} \$KiroVisibleUpdate != 1\nCall KiroCloseApp\n\$\{EndIf\}$/);
    assert.match(replace, /Call KiroEndPrograms\nPop \$0\n\$\{Else\}\nCall KiroCloseApp\n\$\{EndIf\}/);
  });

  it("never ends an app that a person opened while the update unpacked", () => {
    // Older than this installer: a program the quit left behind.
    const look = block("${UN}KiroPrograms");
    assert.match(look, /StrCpy \$KiroOpened 0\n/, "each look forgets the last one");
    assert.match(look, /Int64Op \$2 > \$KiroStarted\nPop \$2\n\$\{If\} \$2 = 1\n\$\{If\} \$0 == "\$R0\\\$\{APP_EXECUTABLE_FILENAME\}"\n[^\n]*\nStrCpy \$KiroOpened 1/);
    assert.ok(look.indexOf("$KiroOpened 1") < look.indexOf("${If} $R1 = 1\nSystem::Call 'kernel32::OpenProcess(i 1,"), "a look that ends nothing sees it too");
    // Without the privilege it would not see an app that another account opened.
    assert.match(look, /AdjustTokenPrivileges[^\n]*\n[^\n]*\n[^\n]*\nStrCpy \$R9 0\n/);
    assert.doesNotMatch(look.slice(0, look.indexOf("AdjustTokenPrivileges")), /\$\{If\} \$R1/, "whether it ends them or not");
    // The process that unpacks for all users starts when somebody has agreed to it, which
    // can be long after the quit: its parent's start counts.
    assert.match(block("KiroNoteStart"), /StrCpy \$1 -1\n\$\{If\} \$\{UAC_IsInnerInstance\}\n[^]*NtQueryInformationProcess\(p -1, i 0, p r0, i 24, p 0\)'\nSystem::Call '\*\$0\(p, p, p, p, p, p\.r1\)'\n[^]*OpenProcess\(i 0x1000, i 0, i r1\)p\.r1'\n\$\{EndIf\}\nSystem::Call 'kernel32::GetProcessTimes\(p r1, \*l \.s,/);
    assert.match(block("customInit", wizard), /Call KiroNoteStart\n/);
    // Between the unpacking and the first program that is ended.
    assert.match(
      replace,
      /\$\{If\} \$KiroVisibleUpdate == 1\nPush \$INSTDIR\nPush 0\nCall KiroPrograms\nPop \$0\n\$\{If\} \$KiroOpened = 1\n\$\{AndIf\} \$KiroBlocked == ""\nCall KiroLeave\n\$\{EndIf\}\nPush 0\nCall KiroEndPrograms\n/,
    );
    // The new version stays for the next quit, or goes when it is one for all users.
    assert.match(
      block("KiroLeave"),
      /SetErrorLevel 2\n\$\{If\} \$installMode == "all"\nStrCpy \$KiroReopen 0\nCall KiroEndUpdate\n\$\{EndIf\}\nHideWindow\nCall KiroNote\nQuit$/,
    );
  });

  it("puts everything back before it waits for a blocked file", () => {
    const change = block("KiroSwitch");
    assert.deepEqual(order(change, ["KiroMoveAll", "KiroMoveBack", "Sleep 500"]), [
      "KiroMoveAll", // the old version out
      "KiroMoveAll", // the new one in
      "KiroMoveBack",
      "KiroMoveBack",
      "Sleep 500",
    ]);
    // When the way back is blocked too, what is left of the new version is not used
    // again: another one is unpacked. Without one, nothing is started or deleted.
    assert.match(change, /\$\{If\} \$KiroBlocked != ""\nStrCpy \$KiroWhy \$KiroBlocked\nPush "\$KiroNew"\nCall KiroRemove\nStrCpy \$KiroNew ""\n\$\{ExitFor\}/);
    // 30 s of tries, 250 ms apart, for the way back.
    assert.match(block("KiroMoveBack FROM TO"), /\$\{If\} \$KiroBlocked == ""\n\$\{OrIf\} \$1 >= 120\n\$\{ExitDo\}\n\$\{EndIf\}\nIntOp \$1 \$1 \+ 1\nSleep 250\n\$\{Loop\}/);
    const failed = block("KiroNotInstalled");
    assert.match(failed, /\$\{If\} \$KiroBlocked != ""\n\$\{AndIf\} \$KiroWhy == \$KiroBlocked\nReturn\n/);
    assert.match(failed, /\$\{If\} \$KiroBlocked == ""\nCall KiroEndUpdate\n\$\{EndIf\}\nQuit/);
    assert.match(failed, /\$\{If\} \$KiroBlocked == ""\nCall KiroSweep\nRMDir "\$INSTDIR"\n\$\{EndIf\}/);
  });

  it("asks nothing in an update, and lets a silent run answer every other box itself", () => {
    const boxes = code.split("\n").filter((line) => line.startsWith("MessageBox"));
    assert.equal(boxes.length, 3);
    for (const box of boxes) assert.match(box, / \/SD ID(OK|CANCEL)\b/, box);
    const close = block("${UN}KiroCloseApp");
    assert.ok(close.indexOf("${If} ${isUpdated}") < close.indexOf("${Else}"));
    assert.ok(close.indexOf("${Else}") < close.indexOf("MessageBox"), "an update asks nothing");
    const failed = block("KiroNotInstalled");
    const update = failed.slice(failed.indexOf("${If} $KiroVisibleUpdate == 1"), failed.indexOf("\nMessageBox"));
    assert.match(update, /\nQuit\n\$\{EndIf\}$/, "an update has quit before the first question");
  });

  it("says in an update with a window why it did not go in, and closes that box itself", () => {
    // The versions before this one show nothing of a failed update, and a night's
    // restart has nobody who would close the box.
    const failed = block("KiroNotInstalled");
    assert.match(
      failed,
      /\$\{If\} \$KiroVisibleUpdate == 1\n\$\{IfNot\} \$\{Silent\}\nStrCpy \$1 "\$\(KiroNotUpdated\)[^\n]*\$1"\nSystem::Call 'user32::MessageBoxTimeoutW\(p \$HWNDPARENT, w r1, w "\$\(\^SetupCaption\)", i 0x50030, i 0, i 30000\)'\n\$\{EndIf\}\nSetErrorLevel \$0\n/,
    );
    // The same reasons for a person who started Setup. The disk is told what it lacks.
    for (const reason of ['"$(^SpaceRequired)${KIRO_NEED_MB} MB$\\r$\\n$(^SpaceAvailable)$KiroHas MB"', '"$(KiroPathTooLong)$\\r$\\n$INSTDIR"', '"$(^CantWrite)$INSTDIR"', '"$(^CantWrite)$KiroWhy"']) {
      assert.ok(failed.includes(`StrCpy $1 ${reason}\n`), reason);
    }
    assert.match(failed, /\nMessageBox MB_RETRYCANCEL\|MB_ICONEXCLAMATION "\$1" \/SD IDCANCEL IDRETRY again\n/);
  });

  it("lets the next installer run at once: an update of one person's install quits when the app is started", () => {
    assert.match(
      block("KiroEndUpdate"),
      /Call StartApp\n\$\{If\} \$installMode != "all"\nQuit\n\$\{EndIf\}\nSleep 20000[^\n]*\n\$\{EndIf\}\nCall KiroSweep\nQuit$/,
    );
  });

  it("brings the app back after a restart, and when it had to end one just opened", () => {
    // Only the app's own update of one person's install comes here: a program of another
    // account does not run from it.
    assert.match(replace, /Push 20\nCall KiroEndPrograms\nPop \$0\n\$\{If\} \$KiroOpened = 1\nStrCpy \$KiroReopen 1\n\$\{EndIf\}\n\$\{Else\}/);
    assert.equal(`${wizard}\n${code}`.split("\n").filter((line) => line === "StrCpy $KiroReopen 1").length, 2);
    assert.match(block("KiroEndUpdate"), /\$\{If\} \$KiroReopen == 1\nCall StartApp/);
    assert.match(block("customInit", wizard), /StrCpy \$KiroReopen 0\n\$\{If\} \$\{isForceRun\}\nStrCpy \$KiroReopen 1\n\$\{EndIf\}/);
  });

  it("ends with 5 for the disk and with 2 for the rest", () => {
    assert.match(block("KiroNotInstalled"), /StrCpy \$0 2\n\$\{If\} \$KiroWhy == "space"\nStrCpy \$0 5\n/);
    // Told for an all-users install as well, whose update cannot be prepared.
    assert.match(
      block("KiroPrepare"),
      /\$\{If\} \$0 == ""\n\$\{OrIf\} \$0 != \$INSTDIR\n\$\{OrIfNot\} \$\{FileExists\} "\$INSTDIR\\\$\{APP_EXECUTABLE_FILENAME\}"\nCall KiroCheckSpace\n\$\{If\} \$KiroWhy == "space"\nSetErrorLevel 5\n\$\{EndIf\}\nQuit\n/,
    );
  });

  it("makes room before it declines: leftovers of earlier runs go first", () => {
    assert.match(code, /^!define \/math KIRO_TREE_MB \$\{APP_64_UNPACKED_SIZE\} \/ 768\n!define \/math KIRO_NEED_MB \$\{KIRO_TREE_MB\} \+ 50$/m, "the tree, a third of it for the archive, and 50 MB");
    assert.match(
      block("KiroUnpack"),
      /Call KiroCheckSpace\n\$\{If\} \$KiroWhy == "space"\nCall KiroSweep\n\$\{If\} \$installMode != "all"\nReadEnvStr \$2 LOCALAPPDATA\nDelete "\$2\\\$\{APP_INSTALLER_STORE_FILE\}"\n\$\{EndIf\}\nCall KiroCheckSpace\n\$\{EndIf\}\n/,
    );
  });

  it("counts what it unpacked, and measures the free space before the archive goes", () => {
    const unpack = block("KiroUnpack");
    // The second Delete is for an archive a virus scanner still had open.
    assert.deepEqual(order(unpack.slice(unpack.indexOf("Nsis7z::Extract")), ["Nsis7z::Extract", "Call KiroCheckSpace", 'Delete "$2\\app-64.7z"', "Call KiroCount"]), [
      "Nsis7z::Extract", "Call KiroCheckSpace", 'Delete "$2\\app-64.7z"', 'Delete "$2\\app-64.7z"', "Call KiroCount",
    ]);
    // In the run's own folder, which every later run and the app delete, not in %TEMP%.
    assert.match(unpack, /File "\/oname=\$2\\app-64\.7z" "\$\{APP_64\}"/);
    assert.match(unpack, /\$\{If\} \$KiroHas <= 20\nStrCpy \$KiroWhy "space"\n\$\{ElseIf\} \$1 > 0\n\$\{AndIf\} \$KiroFiles >= \$0\n/);
    assert.match(unpack, /\$\{If\} \$KiroNew == ""\nPush "\$2"\nCall KiroRemove\n/);
  });

  it("has every unpacked file on the disk before it notes that the version is complete", () => {
    // Windows writes the content of a file out later than its name, so after a power cut
    // the note could name a version of empty files, and the next quit would install it.
    const count = block("KiroCount");
    assert.match(
      count,
      /\$\{If\} \$KiroFlush = 1\nStrCpy \$R2 "\$R0\\\$R2"\nSystem::Call 'kernel32::CreateFileW\(w R2, i 0x40000000, i 7, p 0, i 3, i 0, p 0\)p\.R2'\nSystem::Call 'ntdll::NtFlushBuffersFileEx\(p R2, i 2, p 0, i 0, \*l R1\)'\nSystem::Call 'kernel32::CloseHandle\(p R2\)'\n/,
    );
    assert.match(
      block("KiroNote"),
      /StrCpy \$KiroFlush 1\nPush "\$KiroNew"\nCall KiroCount\nStrCpy \$KiroFlush 0\n[^\n]*CreateFileW[^\n]*\nSystem::Call 'kernel32::FlushFileBuffers\(p r0\)'\n[^\n]*\nWriteRegStr /,
    );
    // Nobody waits for a preparation. A person waits for an update that unpacks first.
    assert.equal(code.split("\n").filter((line) => line === "StrCpy $KiroFlush 1").length, 1);
  });

  it("unpacks only where every packed file fits", () => {
    // test_check_windows_path_budget.py holds the number against the build's path budget.
    assert.match(
      block("KiroUnpack"),
      /StrLen \$2 "\$INSTDIR"\n\$\{If\} \$2 > \$\{KIRO_MAX_ROOT\}\nStrCpy \$KiroWhy "path"\n\$\{ElseIf\} \$KiroWhy == ""/,
    );
  });
});

describe("what a preparation is trusted for", () => {
  it("is used by the app's own updates alone, and never for all users", () => {
    // Called for --updated and for --prepare. A headless update passes neither.
    assert.match(block("customInit", wizard), /\$\{If\} \$KiroVisibleUpdate == 1\nCall KiroFindPrepared\n/);
    assert.match(block("customReplaceInstall"), /\$\{If\} \$KiroVisibleUpdate == 1\n\$\{AndIf\} \$installMode != "all"\nCall KiroTakeTurn\nCall KiroFindPrepared\n\$\{EndIf\}/);
    assert.equal(`${wizard}\n${code}`.split("\n").filter((line) => line === "Call KiroFindPrepared").length, 3);
    const find = block("KiroFindPrepared");
    assert.match(
      find,
      /\$\{If\} \$installMode != "all"\n\$\{AndIf\} \$1 == "\$\{APP_64_HASH\}"/,
      "one person's install, and made from this very archive",
    );
    assert.match(find, /\$\{If\} \$0 == "\$INSTDIR\\\."/, "only from inside the install");
    assert.ok(find.indexOf('"$INSTDIR\\."') < find.indexOf("Call KiroCount"), "no other folder is even counted");
    // Not "as many": a program of the new version may have written a file of its own by then.
    assert.match(find, /ReadRegDWORD \$0 [^\n]* Files\n\$\{If\} \$0 > 0\n\$\{AndIf\} \$KiroFiles >= \$0\nStrCpy \$KiroNew \$1/, "and still complete");
    // The scope can change between .onInit and the install section.
    assert.match(
      block("customReplaceInstall"),
      /StrCpy \$0 \$KiroNew -1\n\$\{If\} \$0 != "\$INSTDIR\\\."\n\$\{OrIf\} \$installMode == "all"\nStrCpy \$KiroNew ""\n\$\{EndIf\}\nKiroReplace:/,
    );
    // Used once: the next update must not find the note of this one.
    assert.match(block("customReplaceInstall"), /\nSetOutPath \$INSTDIR\nDeleteRegKey HKCU "\$\{INSTALL_REGISTRY_KEY\}\\Prepared"\n/);
  });

  it("serves again after a restart of Windows, and is unpacked once however many runs want it", () => {
    const prepare = block("KiroPrepare");
    assert.deepEqual(order(prepare, ["Call KiroTakeTurn", "Call KiroFindPrepared", "Call KiroSweep", "Call KiroUnpack", "Call KiroNote"]), [
      "Call KiroTakeTurn", "Call KiroFindPrepared", "Call KiroSweep", "Call KiroUnpack", "Call KiroNote",
    ]);
    assert.match(prepare, /Call KiroFindPrepared\n\$\{If\} \$KiroNew == ""\nCall KiroSweep\nCall KiroUnpack\n/);
    // Only from the first run to end does the next one learn whether it still has to unpack.
    assert.match(block("KiroTakeTurn"), /CreateMutexW\(p 0, i 1, w "\$\{APP_GUID\}-prepare"\)p\.r1 \?e'\nPop \$0\n\$\{If\} \$0 = 183\nSystem::Call 'kernel32::WaitForSingleObject\(p r1, i 300000\)'\n/);
    // WriteRegStr makes a key that outlives a restart of Windows.
    assert.equal(block("KiroNote").split("\n").filter((line) => line.startsWith("WriteReg")).length, 3);
    assert.doesNotMatch(code, /RegCreateKeyEx/);
  });

  it("starts no app: the new version's programs only open the files of its first start", () => {
    // Without this line the first of them would be the whole new app, beside the running one.
    const prepare = block("KiroPrepare");
    assert.match(prepare, /SetEnvironmentVariableW\(w "ELECTRON_RUN_AS_NODE", w "1"\)'\nnsExec::Exec \/TIMEOUT=60000 '"\$KiroNew\\\$\{APP_EXECUTABLE_FILENAME\}" -e 1'\n/);
    assert.equal(code.split("\n").filter((line) => line.startsWith("nsExec::Exec")).length, 3, "these two and rd");
  });

  it("runs before the one-installer mutex, so that it does not lock out the installer a quit starts", () => {
    const template = read("node_modules", "app-builder-lib", "templates", "nsis", "installer.nsi");
    const hook = template.indexOf("!insertmacro preInit");
    assert.ok(hook > 0 && hook < template.indexOf("ALLOW_ONLY_ONE_INSTALLER_INSTANCE"));
    assert.match(block("preInit"), /TestParameter\} \$0 "prepare"\n\$\{If\} \$0 == "true"\nCall KiroPrepare/);
  });

  it("is announced by a mark in the installer, which the app looks for first", () => {
    assert.match(block("customHeader"), /VIAddVersionKey \/LANG=1033 "KiroPrepare" "1"/);
  });
});

describe("what the installer deletes and leaves alone", () => {
  it("deletes only its own folders inside the install, and no version a program still runs from", () => {
    const sweep = block("KiroSweep");
    assert.deepEqual(
      sweep.split("\n").filter((line) => line.startsWith("Push \"")),
      ['Push "$INSTDIR\\.$0"', 'Push "$INSTDIR\\.$0x"'],
    );
    const remove = block("KiroRemove");
    // Of a folder link only the link, before anything is deleted through it.
    assert.match(remove, /GetFileAttributesW\(w r0\)i\.r1'\nIntOp \$1 \$1 & 0x400\n\$\{If\} \$1 <> 0\nRMDir "\$0"\nPop \$1\nPop \$0\nReturn\n\$\{EndIf\}\nDelete /);
    const gone = remove.indexOf("${IfNot} ${FileExists}");
    assert.ok(remove.indexOf('Delete "$0\\${APP_EXECUTABLE_FILENAME}"') < gone);
    assert.ok(remove.indexOf('Delete "$0\\${KIRO_PYTHON}"') < gone && gone < remove.indexOf("rd /s /q"));
    assert.doesNotMatch(code, /RMDir \/r/, "NSIS would follow a folder link and stop at a long path");
    assert.match(code, /^!define KIRO_PYTHON "resources\\backend-dist\\kirocrew-backend\\python\.exe"$/m);
  });

  it("with administrator rights, writes and deletes nothing new in a folder the person can fill with links", () => {
    // What is left there is electron-builder's own copy of the installer.
    assert.match(block("KiroSay"), /\$\{If\} \$installMode != "all"\n\$\{AndIfNot\} \$\{UAC_IsInnerInstance\}\nReadEnvStr \$1 LOCALAPPDATA/);
    assert.match(block("KiroUnpack"), /\$\{If\} \$installMode != "all"\nReadEnvStr \$2 LOCALAPPDATA\nDelete /);
    assert.match(block("customReplaceInstall"), /\$\{If\} \$installMode != "all"\n\$\{AndIf\} \$EXEDIR == [^\n]*\nDelete /);
    // $LOCALAPPDATA is C:\ProgramData then, where a person can put a link: an uninstall
    // that ended or deleted what lies behind it could reach any program of the system.
    assert.match(
      block("customUnInstall", wizard),
      /\$\{If\} \$installMode != "all"\nPush "\$LOCALAPPDATA\\\$\{APP_PACKAGE_NAME\}-updater"\nPush 1\nCall un\.KiroPrograms\nPop \$R0\nDetailPrint [^\n]*\nRMDir \/r "\$LOCALAPPDATA\\\$\{APP_PACKAGE_NAME\}-updater"\n\$\{EndIf\}\n/,
    );
    assert.equal(wizard.split("\n").filter((line) => line.includes("$LOCALAPPDATA")).length, 3);
  });

  it("leaves the installer where the next update's differential download looks for it", () => {
    // A rename would fail: a running NSIS program holds its own file without delete sharing.
    const replace = block("customReplaceInstall");
    assert.match(
      replace,
      /Delete "\$0\\\$\{APP_INSTALLER_STORE_FILE\}"\nSystem::Call 'kernel32::CreateHardLinkW\(w "\$0\\\$\{APP_INSTALLER_STORE_FILE\}", w "\$EXEPATH", p 0\)i\.r1'\n\$\{EndIf\}\n\$\{If\} \$1 = 0\n!insertmacro copyFile "\$EXEPATH"/,
      "the app's own download gets a second name, everything else is copied",
    );
    assert.match(replace, /StrCpy \$1 0\n\$\{If\} \$installMode != "all"\n\$\{AndIf\} \$EXEDIR == "\$0\\\$\{APP_PACKAGE_NAME\}-updater\\pending"/);
    assert.doesNotMatch(code, /Rename "\$EXEPATH"/);
  });

  it("proves the folder is ours each time the template has set it, before a program is ended or a file moved", () => {
    // A switch moves everything in $INSTDIR out and deletes it. The template reads /D=
    // or the registry again on its install-mode page and, in a silent all-users run, at
    // the start of the install section: "/S /allusers /D=D:\\Apps" would empty D:\Apps.
    const templates = path.join("node_modules", "app-builder-lib", "templates", "nsis");
    const section = read(templates, "installer.nsi");
    const again = section.indexOf("!insertmacro setInstallModePerAllUsers", section.indexOf('Section "install"'));
    assert.ok(again > 0 && again < section.indexOf('!include "installSection.nsh"'), "the reason for the check in the section");
    assert.match(block("KiroBeginInstall"), /^!macro KiroBeginInstall\nCall KiroSettleInstallDir\nStrCpy \$appExe "\$INSTDIR\\\$\{APP_EXECUTABLE_FILENAME\}"\n/);
    assert.match(block("KiroInstallModeLeave", wizard), /Call KiroSettleInstallDir/);
    assert.match(block("customInit", wizard), /Call KiroSettleInstallDir/);
    const settle = block("KiroSettleInstallDir", wizard);
    assert.match(settle, /^Function KiroSettleInstallDir\nStrCpy \$KiroInstallDir \$INSTDIR\n/, "/D= counts for both scopes");
    for (const [has, root] of [["$KiroHasPerMachineInstallation", "$perMachineInstallationFolder"], ["$KiroHasPerUserInstallation", "$perUserInstallationFolder"]]) {
      assert.ok(settle.includes(`\${If} ${has} == 1\nStrCpy $KiroInstallDir ${root}\n`), "a registered root is looked at first");
    }
    // The registry alone proves nothing: a person can have deleted the app's folder by
    // hand and keep files of their own in one of the same name.
    const ensure = block("KiroEnsureAppInstallDir", wizard);
    assert.match(ensure, /StrCpy \$1 \$KiroHasPerUserInstallation\n\$\{If\} \$KiroScope == "all"\nStrCpy \$1 \$KiroHasPerMachineInstallation\n\$\{EndIf\}\n\$\{If\} \$1 == 1\nCall KiroIsOurs\n\$\{If\} \$0 = 1\nReturn\n\$\{EndIf\}\n\$\{EndIf\}\n/);
    assert.equal(ensure.split("\n").filter((line) => line === "Return").length, 3, "an update of our own app, one proven ours, and a file in the way");
    const ours = block("KiroIsOurs", wizard);
    assert.match(ours, /StrCpy \$0 1\n\$\{DirState\} "\$KiroInstallDir" \$1\n\$\{If\} \$1 = 1\nStrCpy \$0 0\n\$\{If\} \$KiroAppExeName != ""\n\$\{AndIf\} /, "what is in the folder decides, and an unset name proves nothing");
    assert.deepEqual(ours.split("\n").filter((line) => line.includes("${FileExists}")).map((line) => line.split('"')[1]), [
      "$KiroInstallDir\\$KiroAppExeName",
      "$KiroInstallDir\\Uninstall $KiroAppExeName",
      "$KiroInstallDir\\resources\\backend-dist\\kirocrew-backend\\*.*",
      "$KiroInstallDir\\.$1\\LICENSE.electron.txt",
    ]);
    // Every write to $INSTDIR of ours goes through it.
    assert.equal(`${wizard}\n${code}`.split("\n").filter((line) => line.startsWith("StrCpy $INSTDIR")).length, 1);
  });

  it("does not move what a folder link leads to", () => {
    const entry = block("KiroMoveEntry");
    assert.match(entry, /GetFileAttributesW\(w "\$KiroFrom\$R0"\)i\.R1'\nIntOp \$R1 \$R1 & 0x410\n\$\{If\} \$R2 = 0\n\$\{OrIf\} \$R1 <> 0x10\nStrCpy \$KiroBlocked/);
  });

  it("does not uninstall one person's install when the new one lies in the same folder", () => {
    const replace = block("customReplaceInstall");
    const guard = replace.indexOf('StrCpy $1 "$INSTDIR\\" $1\n${If} $1 == "$0\\"');
    assert.ok(guard > 0 && guard < replace.indexOf("!insertmacro uninstallOldVersion HKEY_CURRENT_USER"));
    // A failed removal is reported and does not end an install that is complete.
    assert.doesNotMatch(block("customUnInstallCheckCurrentUser", wizard), /Quit|MessageBox/);
  });

  it("changes nothing in an install that something else manages", () => {
    // The two shapes and their readers: test_desktop_installer_update.py and auto-update.managed.test.js.
    assert.match(wizard, /^!define KIRO_MANAGED_MARKER "resources\\EXTERNALLY-MANAGED"$/m);
    const settle = block("KiroSettleInstallDir", wizard);
    assert.match(settle, /\$\{If\} \$\{Errors\}\n\$\{OrIf\} \$\{FileExists\} "\$KiroInstallDir\\\$\{KIRO_MANAGED_MARKER\}"\n[^]*?SetErrorLevel 2\nQuit\n\$\{EndIf\}\nStrCpy \$INSTDIR \$KiroInstallDir$/);
    const prepare = block("KiroPrepare");
    const refuses = prepare.indexOf('SetErrorLevel 3\n${If} ${FileExists} "$INSTDIR\\${KIRO_MANAGED_MARKER}"\nQuit\n');
    assert.ok(refuses > 0 && refuses < prepare.indexOf("Call KiroSweep"));
  });
});

describe("the runs on a real Windows (.github/scripts/test-windows-installer.ps1)", () => {
  const script = fs.readFileSync(path.join(REPO_ROOT, ".github", "scripts", "test-windows-installer.ps1"), "utf8");

  it("covers what an update can meet, and holds a prepared one to seconds", () => {
    for (const stage of [
      "Re-install over a file held open",
      "Re-install after a killed one",
      "Install over a managed install",
      "All-users install into a managed install",
      "Preparation in a managed install",
      "Install into a folder that is no longer the app's",
      "Preparation in a folder that is not the install",
      "Preparation of a version that lies there already",
      "Switch to the prepared version",
    ]) {
      assert.ok(script.includes(`"${stage}"`), stage);
    }
    assert.match(script, /^\$MaxSwitchSeconds = 20$/m);
    assert.match(script, /-WorkingDirectory \(Join-Path \$installLocationFull "resources"\)/, "a shell works in the install");
    // The quit's installer waits for a preparation, and leaves alone an app opened meanwhile.
    assert.match(script, /if \(\$preparation\.ExitCode -ne 0 -or \$waiting\.ExitCode -ne 2\) \{/);
    assert.match(script, /if \(\$openedApp\[0\]\.HasExited\) \{/);
    assert.match(script, /if \(\(& \$unpackings\) -ne \$unpackedBefore \+ 1\) \{/, "unpacked once for all of them");
    assert.match(script, /-notlike '\* -e 1' -and \$new\.CommandLine -notlike '\*import read_all; read_all\(\)\*'/, "the new app itself is not started");
  });

  it("finds none of the installer's folders after any run, and the old version unchanged after a refused one", () => {
    const reinstall = script.slice(script.indexOf("function Invoke-SilentReinstall"), script.indexOf("$silentArguments ="));
    assert.match(reinstall, /Assert-NoInstallerFolders \$Stage/);
    for (const stage of ["Re-install over a file held open", "The installer in a managed install"]) {
      assert.ok(script.includes(`Assert-InstallUnchanged "${stage}" $before\nAssert-NoInstallerFolders "${stage}"`), stage);
    }
    assert.ok(script.includes('Assert-InstallUnchanged "An installer killed while it unpacked" $before'));
    assert.ok(script.includes('Assert-InstallUnchanged "Preparation beside the install" $before'));
  });
});

describe("the layout other programs rely on", () => {
  const pkg = JSON.parse(read("package.json"));

  it("keeps the app in the root of its folder and the launcher below resources", () => {
    // A program that unpacks the app into a folder of its own starts these two.
    assert.equal(pkg.build.productName, "KiroCrew"); // brand-ok
    assert.equal(pkg.build.win.executableName, undefined);
    assert.ok(pkg.build.extraResources.some((r) => r.from === "backend-dist" && r.to === "backend-dist"));
    const build = fs.readFileSync(path.join(REPO_ROOT, "packaging", "build-desktop.sh"), "utf8");
    assert.ok(build.includes('> "$out/bin/kirocrew.cmd"'));
    assert.ok(build.includes('"$ELECTRON_DIR/backend-dist/kirocrew-backend/bin/kirocrew.cmd"'));
    assert.ok(read("find-bin.js").includes('path.join(resourcesPath || "", "backend-dist", "kirocrew-backend", "bin", "kirocrew.cmd")'));
  });

  it("names the published installer Setup, which decides when Defender scans what it unpacks", () => {
    const publish = fs.readFileSync(path.join(REPO_ROOT, ".github", "workflows", "publish-windows.yml"), "utf8");
    const names = [.../PUBLISHED_BASENAME: (.*)/.exec(publish)[1].matchAll(/'([^']*-Setup)'/g)].map((m) => m[1]);
    assert.equal(names.length, 2, "the LTS edition's name and everybody else's");
    assert.equal(pkg.build.nsis.artifactName, undefined, "electron-builder's own name is '<product> Setup <version>.exe'");
  });

  it("counts the packed files on Windows only, and leaves a folder-only build as it is", async (t) => {
    const payloadFiles = require("../scripts/payload-files.js").default;
    const appOutDir = fs.mkdtempSync(path.join(os.tmpdir(), "kc-payload-"));
    t.after(() => fs.rmSync(appOutDir, { recursive: true, force: true }));
    fs.mkdirSync(path.join(appOutDir, "resources", "backend-dist"), { recursive: true });
    for (const file of ["KiroCrew.exe", "resources/app.asar", "resources/backend-dist/a.py"]) fs.writeFileSync(path.join(appOutDir, file), "x");
    const note = path.join(appOutDir, "resources", "payload-files.txt");
    for (const electronPlatformName of ["darwin", "linux"]) await payloadFiles({ appOutDir, electronPlatformName });
    assert.equal(fs.existsSync(note), false);
    await payloadFiles({ appOutDir, electronPlatformName: "win32" });
    assert.equal(fs.readFileSync(note, "utf8"), "3");
    assert.match(read("scripts", "after-pack.js"), /await payloadFiles\(context\)/);
    assert.match(block("KiroUnpack"), /FileOpen \$0 "\$2\\resources\\payload-files\.txt" r/);
  });
});
