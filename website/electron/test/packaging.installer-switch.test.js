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

/** The lines of `source` that match `shape` and stand in none of the functions and macros `homes`. */
function elsewhere(shape, homes, source = code) {
  const rest = homes.reduce((text, name) => text.replace(block(name, source), () => ""), source);
  return rest.split("\n").filter((line) => shape.test(line));
}

/** The lines of `text` that contain one of `needles`, as the needles, in order. */
const order = (text, needles) =>
  text.split("\n").flatMap((line) => needles.filter((needle) => line.includes(needle)));

describe("replacing an installed version", () => {
  const replace = block("customReplaceInstall");

  it("unpacks beside the old version first, then ends its programs, then switches", () => {
    const again = ["Call KiroTakeTurn", "Call KiroFindPrepared", "Call KiroEndPrograms"];
    const steps = ["Call KiroTakeTurn", "Call KiroFindPrepared", "Call KiroUnpack", "Call KiroPrograms", "Call KiroLeave", "Call KiroEndPrograms", "Call KiroCloseApp", "Call KiroSwitch", "Call KiroNotInstalled"];
    // What lies unpacked already goes in at once: 20 looks, 150 ms apart, for the app to end.
    assert.match(replace, /\nKiroReplace:\n\$\{If\} \$KiroNew != ""\nPush 20\nCall KiroEndPrograms\n/);
    assert.deepEqual(order(replace, steps), [...again, ...steps]);
    // Nothing of the old version is deleted, moved or uninstalled before the switch.
    const before = replace.slice(0, replace.indexOf("Call KiroSwitch"));
    assert.doesNotMatch(before, /RMDir|Delete |Rename|ExecWait/);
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

  it("keeps a preparation out while it installs, whoever started it", () => {
    // The app that a person opens beside a running Setup can start one, and a preparation
    // begins by deleting every version that lies unpacked in the install.
    assert.match(
      replace,
      /\n\$\{Else\}\n\$\{If\} \$installMode != "all"\nCall KiroTakeTurn\n\$\{EndIf\}\n\$\{If\} \$KiroVisibleUpdate == 1\nCall KiroFindPrepared\n\$\{EndIf\}\n\$\{If\} \$KiroNew == ""\nCall KiroUnpack\n/,
    );
    // The folder found in .onInit can hold another build by now, or half of one. The note
    // says so, and is read when no preparation can write into the folder any more. After a
    // wait of minutes every file is counted again. A program that a virus scanner has taken
    // is missed without a wait too.
    assert.ok(replace.includes([
      'StrCpy $KiroNew ""',
      "${EndIf}",
      '${If} $KiroNew != ""',
      "Call KiroTakeTurn",
      'ReadRegStr $0 HKCU "${INSTALL_REGISTRY_KEY}\\Prepared" Build',
      "${If} $KiroWaited = 1",
      "Call KiroFindPrepared",
      '${ElseIf} $0 != "${APP_64_HASH}"',
      '${OrIfNot} ${FileExists} "$KiroNew\\${APP_EXECUTABLE_FILENAME}"',
      '${OrIfNot} ${FileExists} "$KiroNew\\${KIRO_PYTHON}"',
      'StrCpy $KiroNew ""',
      "${EndIf}",
      "${EndIf}",
      "KiroReplace:",
    ].map((line) => `\n${line}`).join("")));
    assert.match(block("KiroTakeTurn"), /\n\$\{If\} \$0 <> 0\nStrCpy \$KiroWaited 1\nSystem::Call 'kernel32::WaitForSingleObject\(/);
    assert.deepEqual(elsewhere(/^StrCpy \$KiroWaited /, ["KiroTakeTurn"]), []);
    assert.doesNotMatch(code, /ReleaseMutex/, "the turn lasts until the installer ends");
  });

  it("switches to no version that has gone while a question was open", () => {
    // Else both halves of the switch move the old version, and Setup reports success.
    const steps = replace.slice(replace.indexOf("KiroReplace:"));
    assert.match(
      steps,
      /\n\$\{EndIf\}\n\$\{If\} \$KiroNew != ""\n\$\{AndIfNot\} \$\{FileExists\} "\$KiroNew\\\$\{APP_EXECUTABLE_FILENAME\}"\nStrCpy \$KiroNew ""\nGoto KiroReplace\n\$\{EndIf\}\nClearErrors\n\$\{If\} \$KiroNew == ""\nSetErrors\n\$\{Else\}\nCall KiroSwitch\n/,
    );
  });

  it("leaves nothing of the new version when a person cancels at the second question", () => {
    // Below Program Files nobody else may delete it. A version that the app prepared, which
    // $KiroNew does not name at the first question, stays.
    const close = block("${UN}KiroCloseApp");
    assert.match(
      close,
      /IDOK close\ncancel:\n!ifndef BUILD_UNINSTALLER\n\$\{If\} \$KiroNew != ""[^\n]*\nPush "\$KiroNew"\nCall KiroRemove\n\$\{EndIf\}\n!endif\nQuit\nclose:\n/,
    );
    assert.match(close, /IDRETRY close\nGoto cancel\n/, "nor when a program does not end");
    assert.match(block("customInit", wizard), /StrCpy \$KiroNew ""\n/);
  });

  it("never ends an app that a person opened while the update unpacked", () => {
    // Older than this installer: a program the quit left behind.
    const look = block("${UN}KiroPrograms");
    assert.match(look, /StrCpy \$KiroOpened 0\n/, "each look forgets the last one");
    assert.match(look, /Int64Op \$2 > \$KiroStarted\nPop \$2\n\$\{If\} \$2 = 1\n\$\{If\} \$0 == "\$R0\\\$\{APP_EXECUTABLE_FILENAME\}"\n[^\n]*\nStrCpy \$KiroOpened 1/);
    assert.ok(look.indexOf("$KiroOpened 1") < look.indexOf("${If} $R1 = 1\nSystem::Call 'kernel32::TerminateProcess("), "a look that ends nothing sees it too");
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
      /\$\{If\} \$KiroVisibleUpdate == 1\nPush \$INSTDIR\nPush 0\nCall KiroPrograms\nPop \$0\n\$\{If\} \$KiroOpened = 1\n\$\{AndIf\} \$KiroStuck == ""\nCall KiroLeave\n\$\{EndIf\}\nPush 0\nCall KiroEndPrograms\n/,
    );
    // The new version stays for the next quit, or goes when it is one for all users.
    assert.match(
      block("KiroLeave"),
      /SetErrorLevel 2\n\$\{If\} \$installMode == "all"\nStrCpy \$KiroReopen 0\nCall KiroEndUpdate\n\$\{EndIf\}\nHideWindow\nCall KiroNote\nQuit$/,
    );
  });

  it("ends the very program it has looked at, not whatever has its number by then", () => {
    // One handle from the look to the end: while it is open, Windows gives the number to
    // no other program.
    const look = block("${UN}KiroPrograms");
    const round = look.slice(look.indexOf("${DoWhile} $R5 <> 0"), look.indexOf("Process32NextW"));
    assert.match(
      round,
      /\nIntOp \$1 \$R1 \| 0x1000[^\n]*\nSystem::Call 'kernel32::OpenProcess\(i r1, i 0, i R6\)p\.R7'\n\$\{If\} \$R7 = 0\nSystem::Call 'kernel32::OpenProcess\(i 0x1000, i 0, i R6\)p\.R7'\n\$\{EndIf\}\n/,
      "with the right to end it when that is asked, and counted without it",
    );
    assert.deepEqual(order(round, ["OpenProcess(", "QueryFullProcessImageNameW(p R7", "GetExitCodeProcess(p R7", "TerminateProcess(p R7", "CloseHandle(p R7)"]), [
      "OpenProcess(", "OpenProcess(", "QueryFullProcessImageNameW(p R7", "GetExitCodeProcess(p R7", "TerminateProcess(p R7", "CloseHandle(p R7)",
    ]);
    assert.deepEqual(elsewhere(/::TerminateProcess\(/, ["${UN}KiroPrograms"]), [], "nothing else ends a program");
  });

  it("lets the app's programs finish on a computer whose processors are all busy", () => {
    // An ended program holds its files until each of its threads has run again, and one of
    // the lowest priority waits about 4 s for that behind other programs' work. 7 of 18
    // such updates gave up after 10 s and brought the old version back.
    assert.match(
      block("KiroHurry"),
      /StrCpy \$1 0\n\$\{Do\}\nSystem::Call 'ntdll::NtGetNextThread\(p r0, p r1, i 0x60, i 0, i 0, \*p \.r2\)i\.r3'[^\n]*\nSystem::Call 'kernel32::CloseHandle\(p r1\)'\n\$\{If\} \$3 <> 0\n\$\{ExitDo\}\n\$\{EndIf\}\nSystem::Call 'kernel32::GetThreadPriority\(p r2\)i\.r3'\n\$\{If\} \$3 < 0\nSystem::Call 'kernel32::SetThreadPriority\(p r2, i 2\)'[^\n]*\n\$\{EndIf\}\nStrCpy \$1 \$2\n\$\{Loop\}/,
      "the threads of one program below the normal priority, each handle closed again",
    );
    // A list of the computer's threads took 3 s to go through where 11,600 of them ran.
    assert.doesNotMatch(code, /Thread32|OpenThread/);
    // Of the app's programs alone, those too that have ended and are still there.
    const look = block("${UN}KiroPrograms");
    assert.match(
      look,
      /\$\{If\} \$1 == "\$R0\\"\n\$\{OrIf\} \$1 == "\$R3\\"\n!ifndef BUILD_UNINSTALLER\n\$\{If\} \$R1 = 0x400\nPush \$R7\nCall KiroHurry\n\$\{EndIf\}\n!endif\nSystem::Call 'kernel32::GetExitCodeProcess\(p R7, \*i \.r1\)'\n\$\{If\} \$1 = 259\nIntOp \$R9 \$R9 \+ 1\n/,
    );
    assert.deepEqual(elsewhere(/^Call KiroHurry$/, ["${UN}KiroPrograms"]), []);
    // Only when something hinders: the first try of a switch and a quick quit do without.
    assert.match(block("${UN}KiroEndPrograms"), /\$\{If\} \$R0 <= 0\nPush 1\n\$\{ElseIf\} \$R0 = 17[^\n]*\nPush 0x400\n\$\{Else\}\nPush 0\n\$\{EndIf\}\nCall \$\{UN\}KiroPrograms\n/);
    const change = block("KiroSwitch");
    assert.match(change, /Push \$INSTDIR\nPush 0x400[^\n]*\nCall KiroPrograms\nPop \$1\n\$\{If\} \$KiroBlocked != ""\n/);
    assert.ok(change.indexOf("Goto switched") < change.indexOf("Push 0x400"));
    assert.deepEqual(order(code, ["Push 0x400"]), ["Push 0x400", "Push 0x400"], "and nowhere else");
    assert.deepEqual(elsewhere(/::SetThreadPriority\(|::SetPriorityClass\(/, ["KiroHurry"]), [], "nothing else changes a priority");
  });

  it("ends the tries of a switch by the clock", () => {
    // The person waits for the app. Each try lists the computer's programs, so it takes
    // longer where many run.
    const change = block("KiroSwitch");
    const start = change.indexOf("System::Call 'kernel32::GetTickCount()i.r2'\n${Do}\n");
    assert.ok(start > 0 && !/\$\{For\}/.test(change), "no number of tries");
    const end = /\nSystem::Call 'kernel32::GetTickCount\(\)i\.r1'\nIntOp \$1 \$1 - \$2\n\$\{If\} \$1 >= 10000\n\$\{ExitDo\}\n\$\{EndIf\}\nSleep 500\n\$\{Loop\}\n/;
    assert.match(change.slice(start), end);
    // $2 holds the start all along: every function called here puts back what it uses.
    assert.equal(change.slice(start + 1).match(/\$2\b/g).length, 2);
  });

  it("looks for a copy nested in the install before the switch takes it away", () => {
    // customInstall repairs the shortcuts that lead to it, and runs after the switch.
    assert.ok(replace.indexOf("!insertmacro KiroFindSiblings") > 0);
    assert.ok(replace.indexOf("!insertmacro KiroFindSiblings") < replace.indexOf("KiroReplace:"));
    assert.doesNotMatch(block("customInstall", wizard), /StrCpy \$KiroStaleSibling/);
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
    assert.match(change, /\$\{If\} \$KiroBlocked != ""\nStrCpy \$KiroWhy \$KiroBlocked\n\$\{If\} \$KiroStuck == ""\nStrCpy \$KiroStuck \$KiroOld\n\$\{Else\}\nStrCpy \$KiroStuck "\?"\n\$\{EndIf\}\nPush "\$KiroNew"\nCall KiroRemove\nStrCpy \$KiroNew ""\n\$\{ExitDo\}/);
    // 30 s of tries, 250 ms apart, for the way back.
    assert.match(block("KiroMoveBack FROM TO"), /\$\{If\} \$KiroBlocked == ""\n\$\{OrIf\} \$1 >= 120\n\$\{ExitDo\}\n\$\{EndIf\}\nIntOp \$1 \$1 \+ 1\nSleep 250\n\$\{Loop\}/);
    const failed = block("KiroNotInstalled");
    assert.match(failed, /\$\{If\} \$KiroBlocked != ""\n\$\{AndIf\} \$KiroWhy == \$KiroBlocked\nReturn\n/);
    assert.match(failed, /\$\{If\} \$KiroStuck == ""\n\$\{AndIf\} \$KiroGone == ""\nCall KiroEndUpdate\n\$\{EndIf\}\nQuit/);
    assert.match(failed, /\$\{If\} \$KiroStuck == ""\nCall KiroSweep\nRMDir "\$INSTDIR"\n\$\{EndIf\}/);
  });

  it("keeps the old version of a switch it could not take back while that version can still return", () => {
    // A later try blanks $KiroBlocked, and the unpacking before it sweeps when the disk is
    // full: the replaced version would go, with only a part of it in the install.
    assert.ok(block("KiroSweep").startsWith('Function KiroSweep\n${If} $KiroStuck != ""\nReturn\n${EndIf}\n'));
    const sets = code.split("\n").filter((line) => line.startsWith("StrCpy $KiroStuck")).map((line) => line.split(" ")[2]);
    assert.deepEqual(sets, ['""', "$KiroOld", '"?"', '""', '""']);
    const change = block("KiroSwitch");
    assert.match(
      change,
      /KiroMoveAll "\$KiroNew" "\$INSTDIR"\n\$\{If\} \$KiroBlocked == ""\nStrCpy \$KiroStuck ""[^\n]*\nStrCpy \$KiroGone ""\nPush "switched at try \$0"/,
    );
    // Without a new version the old one gets another way back. Only when that is blocked
    // still, and its folder has the room the new version lacks, may the folder go.
    assert.match(
      block("KiroNotInstalled"),
      /Return\n\$\{EndIf\}\n\$\{If\} \$KiroStuck != ""\n(?:;[^\n]*\n)*StrCpy \$KiroBlocked \$KiroStuck\n\$\{If\} \$\{FileExists\} "\$KiroStuck\\\*\.\*"\nStrCpy \$KiroInside 1\n!insertmacro KiroMoveBack "\$KiroStuck" "\$INSTDIR"\n\$\{EndIf\}\n\$\{If\} \$KiroBlocked == ""\nPush "the old version is back"\nCall KiroSay\nRMDir "\$KiroStuck"\nStrCpy \$KiroStuck ""\n\$\{ElseIf\} \$KiroWhy == "space"\n(?:;[^\n]*\n)*StrCpy \$KiroStuck ""\nStrCpy \$KiroGone 1\nReturn\n\$\{EndIf\}\n\$\{EndIf\}\nStrCpy \$0 2\n/,
    );
    // Outside the switch, only the look at how a try or that way back ended reads $KiroBlocked.
    const reads = elsewhere(/\$\{(If|AndIf|OrIf)\} .*\$KiroBlocked/, ["KiroSwitch", "KiroMoveAll", "KiroMoveEntry", "KiroMoveBack FROM TO"]);
    assert.deepEqual(reads, ['${If} $KiroBlocked != ""', "${AndIf} $KiroWhy == $KiroBlocked", '${If} $KiroBlocked == ""']);
  });

  it("asks nothing in an update, and lets a silent run answer every other box itself", () => {
    const boxes = code.split("\n").filter((line) => line.startsWith("MessageBox"));
    assert.ok(boxes.length > 0);
    for (const box of boxes) assert.match(box, / \/SD ID(OK|CANCEL)\b/, box);
    // The first two know an update, and none calls the third. A box anywhere else would ask in one too.
    assert.deepEqual(elsewhere(/^MessageBox/, ["${UN}KiroCloseApp", "KiroNotInstalled", "KiroSayOwnInstall"]), []);
    const close = block("${UN}KiroCloseApp");
    assert.ok(close.indexOf("${If} ${isUpdated}") < close.indexOf("${Else}"));
    assert.ok(close.indexOf("${Else}") < close.indexOf("MessageBox"), "an update asks nothing");
    const failed = block("KiroNotInstalled");
    const update = failed.indexOf("\n${If} $KiroVisibleUpdate == 1\n");
    const gone = failed.indexOf("\nQuit\n${EndIf}\n", update);
    assert.ok(update > 0 && gone > update && gone < failed.indexOf("\nMessageBox"), "an update has quit before the first question");
  });

  it("says why an update did not go in, unless the app comes back to say it, and closes that box itself", () => {
    // With a window it can come from a version that shows nothing of a failed update.
    // Half way in there is no app that could start. A preparation and a headless run are no
    // update. A night's restart has nobody who would close the box. The app that comes back
    // after a plain quit hears that this was without the update (opened-behind.js).
    assert.match(
      block("KiroSayWhy"),
      /^Function KiroSayWhy\n\$\{If\} \$KiroVisibleUpdate == 1\n\$\{AndIf\} \$KiroReopen != 1\n\$\{OrIfNot\} \$\{Silent\}\n\$\{OrIf\} "\$KiroStuck\$KiroGone" != ""[^\n]*\nStrCpy \$1 "\$\(KiroNotUpdated\)[^\n]*\$1"\nSystem::Call 'user32::MessageBoxTimeoutW\(p \$HWNDPARENT, w r1, w "\$\(\^SetupCaption\)", i 0x50030, i 0, i 30000\)'\n\$\{EndIf\}\n\$\{If\} \$KiroBehind != ""\nStrCpy \$KiroBehind " --open-behind=without-update"\n\$\{EndIf\}$/,
    );
    const failed = block("KiroNotInstalled");
    // The app that a person opens while the box is there can prepare the next try, and what
    // this run deletes after the box would be that one's.
    assert.match(failed, /\$\{If\} \$KiroVisibleUpdate == 1\n\$\{If\} \$installMode != "all"\nCall KiroTakeTurn\n\$\{EndIf\}\nCall KiroSayWhy\nSetErrorLevel \$0\n/);
  });

  it("says what a person can do, and offers another try only where one can help", () => {
    const failed = block("KiroNotInstalled");
    // The numbers say it for the disk.
    assert.ok(failed.includes('StrCpy $1 "$(^SpaceRequired)${KIRO_NEED_MB} MB$\\r$\\n$(^SpaceAvailable)$KiroHas MB"\n'));
    const cannotWrite = [...`${failed}\n${block("KiroTakeTurn")}`.matchAll(/^StrCpy \$1 "\$\(\^CantWrite\)(.*)"$/gm)].map((m) => m[1]);
    assert.ok(cannotWrite.length > 0);
    for (const text of cannotWrite) assert.match(text, /^\$(INSTDIR|KiroWhy)\$\\r\$\\n\$\\r\$\\n\$\(KiroTryAgain\)$/);
    // Too long a folder: the app installed there goes into the default one after an
    // uninstall. On a first install the path says it all: whoever named that folder can
    // name a shorter one.
    assert.match(
      failed,
      /StrCpy \$1 "\$\(KiroPathTooLong\)\$\\r\$\\n\$INSTDIR"\n\$\{If\} \$\{FileExists\} "\$INSTDIR\\\$\{APP_EXECUTABLE_FILENAME\}"\nStrCpy \$1 "\$1\$\\r\$\\n\$\\r\$\\n\$\(KiroInstallAgain\)"[^\n]*\n\$\{EndIf\}\n/,
    );
    // Setup has no page for another folder, so a second try would end the same way.
    assert.match(
      failed,
      /\n\$\{If\} \$KiroWhy == "path"\nMessageBox MB_OK\|MB_ICONEXCLAMATION "\$1" \/SD IDOK[^\n]*\n\$\{Else\}\nMessageBox MB_RETRYCANCEL\|MB_ICONEXCLAMATION "\$1" \/SD IDCANCEL IDRETRY again\n\$\{EndIf\}\n/,
    );
    assert.equal(JSON.parse(read("package.json")).build.nsis.allowToChangeInstallationDirectory, false);
  });

  it("calls the product by its name in its own texts", () => {
    // ${PRODUCT_NAME} is the name of the files, written as one word.
    const own = wizard.split("\n").filter((line) => line.startsWith("LangString Kiro"));
    assert.ok(own.length > 0);
    for (const line of own) assert.doesNotMatch(line, /PRODUCT_NAME|KiroCrew/, line); // brand-ok
  });

  it("lets the next installer run at once: an update of one person's install quits when the app is started", () => {
    assert.match(
      block("KiroEndUpdate"),
      /Call StartApp\n\$\{If\} \$installMode != "all"\nQuit\n\$\{EndIf\}\nSleep 20000[^\n]*\n\$\{EndIf\}\nCall KiroSweep\nQuit$/,
    );
  });

  it("brings the app back after its own quit, and when it had to end one just opened", () => {
    // Only the app's own update of one person's install comes here: a program of another
    // account does not run from it.
    assert.match(replace, /Push 20\nCall KiroEndPrograms\nPop \$0\n\$\{If\} \$KiroOpened = 1\nStrCpy \$KiroReopen 1\nStrCpy \$KiroBehind ""[^\n]*\n\$\{EndIf\}\n\$\{Else\}/);
    const reopens = /^StrCpy \$KiroReopen 1\b/;
    assert.deepEqual([...elsewhere(reopens, ["customReplaceInstall"]), ...elsewhere(reopens, ["customInit", "customInstall"], wizard)], [], "for no other reason");
    assert.match(block("KiroEndUpdate"), /\$\{If\} \$KiroReopen == 1\nCall StartApp/);
    assert.match(block("customInit", wizard), /StrCpy \$KiroReopen 0\n\$\{If\} \$\{isForceRun\}\nStrCpy \$KiroReopen 1\n\$\{EndIf\}\nStrCpy \$KiroBehind ""\n\$\{StdUtils\.TestParameter\} \$0 "open-behind"\n\$\{If\} \$0 == "true"\nStrCpy \$KiroBehind " --open-behind"\n\$\{EndIf\}/);
  });

  it("ends with 5 for the disk and with 2 for the rest", () => {
    assert.match(block("KiroNotInstalled"), /StrCpy \$0 2\n\$\{If\} \$KiroWhy == "space"\nStrCpy \$0 5\n/);
    // Told for an all-users install as well, whose update cannot be prepared, and which its
    // app has to know as one.
    assert.match(
      block("KiroPrepare"),
      /\$\{If\} \$0 == ""\n\$\{OrIf\} \$0 != \$INSTDIR\n\$\{OrIfNot\} \$\{FileExists\} "\$INSTDIR\\\$\{APP_EXECUTABLE_FILENAME\}"\nReadRegStr \$0 HKLM "\$\{INSTALL_REGISTRY_KEY\}" InstallLocation\n\$\{If\} \$0 == \$INSTDIR\nSetErrorLevel 4\n\$\{EndIf\}\nCall KiroCheckSpace\n\$\{If\} \$KiroWhy == "space"\nSetErrorLevel 5\n\$\{EndIf\}\nQuit\n/,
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
    assert.deepEqual(order(unpack.slice(unpack.indexOf("Nsis7z::Extract")), ["Nsis7z::Extract", "Call KiroCheckSpace", 'Delete "$2\\app-64.7z"', "Call KiroCountVersion"]), [
      "Nsis7z::Extract", "Call KiroCheckSpace", 'Delete "$2\\app-64.7z"', 'Delete "$2\\app-64.7z"', "Call KiroCountVersion",
    ]);
    // In the run's own folder, which every later run and the app delete, not in %TEMP%.
    assert.match(unpack, /File "\/oname=\$2\\app-64\.7z" "\$\{APP_64\}"/);
    assert.match(unpack, /\$\{If\} \$KiroHas <= 20\nStrCpy \$KiroWhy "space"\n\$\{ElseIf\} \$1 > 0\n\$\{AndIf\} \$KiroFiles >= \$0\n/);
    assert.match(unpack, /\$\{If\} \$KiroNew == ""\nPush "\$2"\nCall KiroRemove\n/);
  });

  it("takes no version whose app, gateway or launcher is missing, however few files are", () => {
    // One file in a thousand may be missing. Without one of these the app opens and no
    // session loads.
    const count = block("KiroCountVersion");
    const needed = count.split("\n").filter((line) => line.includes("${FileExists}")).map((line) => line.split('"')[1]);
    assert.deepEqual(needed, ["$0\\${APP_EXECUTABLE_FILENAME}", "$0\\resources\\app.asar", "$0\\${KIRO_PYTHON}", "$0\\${KIRO_LAUNCHER}", "$0\\$2"]);
    assert.match(count, /StrCpy \$KiroFiles 0\n\$\{If\} [^\n]*\n\$\{AndIf\} [^\n]*\n\$\{AndIf\} [^\n]*\n\$\{AndIf\} [^\n]*\nPush "\$0"\nCall KiroCount\n/);
    assert.match(code, /^!define KIRO_LAUNCHER "resources\\backend-dist\\kirocrew-backend\\bin\\kirocrew\.cmd"$/m);
    // Asked of what was just unpacked, of what is on the disk, and before an update goes without a window.
    for (const name of ["KiroUnpack", "KiroToDisk", "KiroFindPrepared"]) assert.match(block(name), /\nCall KiroCountVersion\n/, name);
    assert.deepEqual(elsewhere(/^Call KiroCount$/, ["KiroCountVersion", "KiroCount"]), [], "and no version is counted past it");
  });

  it("asks at every count for the files thousands depend on, not only after the unpacking", () => {
    // A virus scanner can take one between that count and the noted one. It would be missing
    // in both the note and the version, and the next quit would switch to it.
    assert.match(
      block("KiroCountVersion"),
      // After the count, which would undo it. The first line is the number of files, and a
      // file with that line alone, or no file, changes nothing.
      /\nCall KiroCount\nClearErrors\nFileOpen \$1 "\$0\\resources\\payload-files\.txt" r\nFileRead \$1 \$2[^\n]*\n\$\{Do\}\nFileRead \$1 \$2\n\$\{If\} \$\{Errors\}\n\$\{ExitDo\}\n\$\{EndIf\}\nStrCpy \$2 \$2 -1[^\n]*\n\$\{IfNot\} \$\{FileExists\} "\$0\\\$2"\n[^]*?StrCpy \$KiroFiles 0\n\$\{EndIf\}\n\$\{Loop\}\nFileClose \$1\n\$\{Else\}\n/,
    );
    // The unpacking itself only compares with the number.
    assert.match(block("KiroUnpack"), /FileOpen \$0 "\$2\\resources\\payload-files\.txt" r\nFileRead \$0 \$1\nStrCpy \$1 \$1 -1[^\n]*\nFileClose \$0\n/);
    assert.deepEqual(elsewhere(/^FileRead /, ["KiroCountVersion", "KiroUnpack"]), []);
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
      block("KiroToDisk"),
      /StrCpy \$KiroFlush 1\nPush "\$KiroNew"\nCall KiroCountVersion\nStrCpy \$KiroFlush 0\n[^\n]*CreateFileW[^\n]*\nSystem::Call 'kernel32::FlushFileBuffers\(p r0\)'\n/,
    );
    assert.match(block("KiroNote"), /^Function KiroNote\nCall KiroToDisk\nWriteRegStr /);
    assert.deepEqual(elsewhere(/^StrCpy \$KiroFlush 1$/, ["KiroToDisk"]), []);
  });

  it("lets the progress bar run while it writes to the disk, and only in a run with a window", () => {
    // The unpacker has moved the bar before. A bar that stands for 6 s looks like a hang.
    const write = block("KiroToDisk");
    const shown = write.split("${IfNot} ${Silent}\n").slice(1).map((part) => part.slice(0, part.indexOf("${EndIf}")));
    assert.equal(shown.length, 2);
    assert.match(shown[0], /^FindWindow \$1 "#32770" "" \$HWNDPARENT\nGetDlgItem \$1 \$1 1004\nSystem::Call 'user32::GetWindowLongW\(p r1, i \$\{KIRO_GWL_STYLE\}\)i\.r2'\nIntOp \$0 \$2 \| \$\{KIRO_PBS_MARQUEE\}\nSystem::Call 'user32::SetWindowLongW\(p r1, i \$\{KIRO_GWL_STYLE\}, i r0\)'\nSendMessage \$1 \$\{KIRO_PBM_SETMARQUEE\} 1 0\n$/);
    // Afterwards it has the style it had.
    assert.match(shown[1], /^SendMessage \$1 \$\{KIRO_PBM_SETMARQUEE\} 0 0\nSystem::Call 'user32::SetWindowLongW\(p r1, i \$\{KIRO_GWL_STYLE\}, i r2\)'\n$/);
    const steps = ["{KIRO_PBM_SETMARQUEE} 1 0", "Call KiroCountVersion", "FlushFileBuffers", "{KIRO_PBM_SETMARQUEE} 0 0"];
    assert.deepEqual(order(write, steps), steps);
    // Without a window $HWNDPARENT is 0, and these would find a window of another program.
    assert.doesNotMatch(shown.reduce((rest, part) => rest.replace(part, ""), write), /FindWindow|GetDlgItem|SendMessage|user32::/);
  });

  it("has every file on the disk before it switches to what this run unpacked", () => {
    // The first update from a release that prepares nothing, a first install and a run by
    // hand: without this a power cut in the next half minute left an app that did not start.
    assert.match(replace, /\nCall KiroUnpack\n\$\{If\} \$KiroNew != ""\nCall KiroToDisk\n\$\{EndIf\}\n\$\{EndIf\}\n/);
    // What runs is looked at after it: an app that a person opens meanwhile is not ended.
    const steps = ["Call KiroUnpack", "Call KiroToDisk", "Call KiroPrograms", "Call KiroSwitch"];
    assert.deepEqual(order(replace, steps), steps);
    // A person who quits into a prepared version waits for none of it.
    const prepared = replace.slice(replace.indexOf("\nKiroReplace:\n"), replace.indexOf("Call KiroCloseApp"));
    assert.doesNotMatch(prepared.slice(0, prepared.indexOf("\n${Else}\n")), /KiroToDisk|KiroUnpack/);
  });

  it("marks an install for all users, and no other, before the switch puts it in place", () => {
    // win-prepare.js looks for it. In one person's install it would send every update to an
    // install for all users.
    assert.match(
      block("KiroUnpack"),
      /Call KiroCountVersion\n[^]*\n\$\{AndIf\} \$KiroFiles >= \$0\n\$\{If\} \$installMode == "all"\nFileOpen \$0 "\$2\\\$\{KIRO_ALL_USERS_MARKER\}" w\nFileClose \$0\n\$\{EndIf\}\nStrCpy \$KiroNew "\$2"\n/,
      "after the count, in which it would stand for a file that is missing",
    );
    const uses = /KIRO_ALL_USERS_MARKER\}/;
    assert.deepEqual([...elsewhere(uses, ["KiroUnpack"]), ...elsewhere(uses, [], wizard)], []);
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
    assert.match(block("customInit", wizard), /\$\{If\} \$KiroVisibleUpdate == 1\nCall KiroFindPrepared\n\$\{If\} \$KiroNew == ""\nSetSilent normal\n/);
    assert.match(block("customReplaceInstall"), /\$\{If\} \$KiroVisibleUpdate == 1\nCall KiroFindPrepared\n\$\{EndIf\}/);
    const looks = /^Call KiroFindPrepared$/;
    assert.deepEqual([...elsewhere(looks, ["customReplaceInstall", "KiroPrepare"]), ...elsewhere(looks, ["customInit"], wizard)], []);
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
      /StrCpy \$0 \$KiroNew -1\n\$\{If\} \$0 != "\$INSTDIR\\\."\n\$\{OrIf\} \$installMode == "all"\nStrCpy \$KiroNew ""\n\$\{EndIf\}\n/,
    );
    // A note goes before anything can come into the folder it names: an update stopped
    // before its own note would else be taken for the earlier one.
    const unpack = block("KiroUnpack");
    const forgets = unpack.indexOf('\nDeleteRegKey HKCU "${INSTALL_REGISTRY_KEY}\\Prepared"\n');
    assert.ok(forgets > 0 && forgets < unpack.indexOf("Call KiroSweep") && forgets < unpack.indexOf("Call KiroFreshFolder"));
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
    const turn = block("KiroTakeTurn");
    assert.match(turn, /CreateMutexW\(p 0, i 1, w "\$\{APP_GUID\}-prepare"\)p\.r1 \?e'\nPop \$0\n\$\{If\} \$0 <> 0\nStrCpy \$KiroWaited 1\nSystem::Call 'kernel32::WaitForSingleObject\(p r1, i 300000\)i\.r0'\n/);
    // One that waited in vain changes nothing, and a restart still comes back.
    assert.match(
      turn,
      /\$\{If\} \$0 <> 0\n\$\{AndIf\} \$0 <> 0x80[^\n]*\n[^]*StrCpy \$1 "\$\(\^CantWrite\)[^\n]*\nCall KiroSayWhy\nSetErrorLevel 2\nHideWindow\n\$\{If\} \$KiroReopen == 1\nCall StartApp\n\$\{EndIf\}\nQuit\n\$\{EndIf\}\n\$\{EndIf\}\n/,
    );
    assert.doesNotMatch(turn, /KiroSweep|KiroUnpack|KiroEndUpdate|KiroNote/);
    // WriteRegStr makes a key that outlives a restart of Windows. All that is noted there is
    // looked at before the version is used.
    const values = (name, head) => block(name).split("\n").filter((line) => line.startsWith(head)).map((line) => line.slice(line.indexOf("HKCU ")).split(" ").slice(0, 3).join(" "));
    const noted = values("KiroNote", "WriteReg");
    assert.ok(noted.length > 0);
    assert.deepEqual(noted.toSorted(), values("KiroFindPrepared", "ReadReg").toSorted());
    assert.doesNotMatch(code, /RegCreateKeyEx/);
  });

  it("starts no app: the new version's programs only open the files of its first start", () => {
    // Without this line the first of them would be the whole new app, beside the running one.
    const prepare = block("KiroPrepare");
    assert.match(prepare, /SetEnvironmentVariableW\(w "ELECTRON_RUN_AS_NODE", w "1"\)'\nnsExec::Exec \/TIMEOUT=60000 '"\$KiroNew\\\$\{APP_EXECUTABLE_FILENAME\}" -e 1'\n/);
    const programs = prepare.slice(prepare.indexOf("ELECTRON_RUN_AS_NODE")).split("\n").filter((line) => line.startsWith("nsExec::Exec"));
    assert.ok(programs.length > 0);
    for (const program of programs) assert.match(program, / -e 1'$| -c "from kiro_crew\.boot_prefetch import read_all; read_all\(\)"'$/);
    assert.deepEqual(elsewhere(/^(nsExec::)?Exec/, ["KiroPrepare", "KiroRemove", "KiroRemoveOwnInstall"]), [], "beside rd and one person's uninstaller");
    assert.doesNotMatch(prepare.slice(0, prepare.indexOf("ELECTRON_RUN_AS_NODE")), /Exec/);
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
    // Of a folder link only the link, before anything is deleted through it, and nothing
    // at all when the link cannot go.
    assert.match(
      block("KiroRemoveLink PATH"),
      /GetFileAttributesW\(w "\$\{PATH\}"\)i\.r1'\nIntOp \$1 \$1 & 0x400\n\$\{If\} \$1 <> 0\nRMDir "\$\{PATH\}"\n\$\{If\} \$\{FileExists\} "\$\{PATH\}"\nGoto kept\n/,
    );
    const steps = block("KiroRemove").split("\n").filter((line) => /^(!insertmacro|Delete|\$\{IfNot\}|nsExec|kept:)/.test(line));
    assert.deepEqual(steps, [
      '!insertmacro KiroRemoveLink "$0"',
      'Delete "$0\\${APP_EXECUTABLE_FILENAME}"',
      '${IfNot} ${FileExists} "$0\\${APP_EXECUTABLE_FILENAME}"',
      '!insertmacro KiroRemoveLink "$0\\resources"',
      '!insertmacro KiroRemoveLink "$0\\resources\\backend-dist"',
      '!insertmacro KiroRemoveLink "$0\\resources\\backend-dist\\kirocrew-backend"',
      'Delete "$0\\${KIRO_PYTHON}"',
      '${IfNot} ${FileExists} "$0\\${KIRO_PYTHON}"',
      `nsExec::Exec '"$SYSDIR\\cmd.exe" /d /c rd /s /q "\\\\?\\$0"'`,
      "kept:",
    ]);
    assert.doesNotMatch(code, /RMDir \/r/, "NSIS would follow a folder link and stop at a long path");
    assert.match(code, /^!define KIRO_PYTHON "resources\\backend-dist\\kirocrew-backend\\python\.exe"$/m);
  });

  it("with administrator rights, writes and deletes nothing in a folder the person can fill with links", () => {
    assert.match(block("KiroSay"), /\$\{If\} \$installMode != "all"\n\$\{AndIfNot\} \$\{UAC_IsInnerInstance\}\nReadEnvStr \$1 LOCALAPPDATA/);
    assert.match(block("KiroUnpack"), /\$\{If\} \$installMode != "all"\nReadEnvStr \$2 LOCALAPPDATA\nDelete /);
    const replace = block("customReplaceInstall");
    const cache = replace.slice(replace.indexOf('${If} $installMode != "all"\nReadEnvStr $0 LOCALAPPDATA\n'), replace.indexOf("\nClearErrors\n${If} $installMode == \"all\""));
    for (const step of ['Delete "$0\\${APP_INSTALLER_STORE_FILE}"', "CreateHardLinkW", "!insertmacro copyFile"]) assert.ok(cache.includes(step), step);
    assert.match(cache, /\n\$\{EndIf\}\n\$\{EndIf\}$/, "all of it is for one person's install alone");
    assert.doesNotMatch(replace.replace(cache, () => ""), /LOCALAPPDATA/);
    // The fourth place does it without those rights only (the next test).
    assert.deepEqual(elsewhere(/LOCALAPPDATA/, ["KiroSay", "KiroUnpack", "customReplaceInstall", "KiroRemoveOwnInstall"]), [], "and there is no other place");
    // $LOCALAPPDATA is C:\ProgramData then, where a person can put a link: an uninstall
    // that ended or deleted what lies behind it could reach any program of the system.
    const removal = block("customUnInstall", wizard);
    const own = removal.match(
      /\$\{If\} \$installMode != "all"\nPush "\$LOCALAPPDATA\\\$\{APP_PACKAGE_NAME\}-updater"\nPush 1\nCall un\.KiroPrograms\nPop \$R0\nDetailPrint [^\n]*\nRMDir \/r "\$LOCALAPPDATA\\\$\{APP_PACKAGE_NAME\}-updater"\n\$\{EndIf\}\n/,
    );
    assert.ok(own, "one person's cache alone");
    assert.doesNotMatch(removal.replace(own[0], () => ""), /LOCALAPPDATA/);
    assert.deepEqual(elsewhere(/LOCALAPPDATA/, ["customUnInstall"], wizard), []);
  });

  it("leaves the installer where the next update's differential download looks for it", () => {
    // A rename would fail: a running NSIS program holds its own file without delete sharing.
    const replace = block("customReplaceInstall");
    assert.match(
      replace,
      /Delete "\$0\\\$\{APP_INSTALLER_STORE_FILE\}"\nSystem::Call 'kernel32::CreateHardLinkW\(w "\$0\\\$\{APP_INSTALLER_STORE_FILE\}", w "\$EXEPATH", p 0\)i\.r1'\n\$\{EndIf\}\n\$\{If\} \$1 = 0\n!insertmacro copyFile "\$EXEPATH"/,
      "the app's own download gets a second name, everything else is copied",
    );
    assert.match(replace, /StrCpy \$1 0\n\$\{If\} \$EXEDIR == "\$0\\\$\{APP_PACKAGE_NAME\}-updater\\pending"/);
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
    // It accepts a folder as it is only behind a proof, and gives up on one that lies in a file.
    const before = ensure.split("\n").flatMap((line, i, lines) => (line === "Return" ? [lines[i - 1]] : []));
    assert.ok(before.length > 0);
    for (const line of before) assert.match(line, /^\$\{AndIf\} \$\{FileExists\} "\$KiroInstallDir\\\$\{KIRO_BACKEND\}\\\*\.\*"$|^\$\{If\} \$0 = 1$|^SetErrors$/);
    const ours = block("KiroIsOurs", wizard);
    assert.match(ours, /StrCpy \$0 1\n\$\{DirState\} "\$KiroInstallDir" \$1\n\$\{If\} \$1 = 1\nStrCpy \$0 0\n/, "what is in the folder decides");
    // Every app made with Electron has the licence file, and the gateway's folder stays when
    // the app is deleted while the gateway runs. Only both together are this app.
    const both = (dir) => '${FileExists} "' + dir + '\\LICENSE.electron.txt"\n${AndIf} ${FileExists} "' + dir + '\\${KIRO_BACKEND}\\*.*"\n';
    for (const dir of ["$KiroInstallDir", "$KiroInstallDir\\.$1"]) assert.ok(ours.includes("${If} " + both(dir) + "StrCpy $0 1\n"), dir);
    assert.equal(ours.split("${FileExists}").length - 1, 4, "and nothing else proves it");
    assert.ok(ensure.includes("${AndIf} " + both("$KiroInstallDir") + "Return\n"), "an update is held to it too");
    assert.match(code, /^!define KIRO_BACKEND "resources\\backend-dist\\kirocrew-backend"$/m);
    // The file this rests on comes from electron-builder.
    assert.match(read("node_modules", "app-builder-lib", "out", "electron", "ElectronFramework.js"), /rename\)\(path\.join\(out, "LICENSE"\), path\.join\(out, "LICENSE\.electron\.txt"\)\)/);
    // Every write to $INSTDIR of ours goes through it.
    const sets = /^StrCpy \$INSTDIR/;
    assert.deepEqual([...elsewhere(sets, []), ...elsewhere(sets, ["KiroSettleInstallDir"], wizard)], []);
  });

  it("does not move what a folder link leads to", () => {
    const entry = block("KiroMoveEntry");
    assert.match(entry, /GetFileAttributesW\(w "\$KiroFrom\$R0"\)i\.R1'\nIntOp \$R1 \$R1 & 0x410\n\$\{If\} \$R2 = 0\n\$\{OrIf\} \$R1 <> 0x10\nStrCpy \$KiroBlocked/);
  });

  it("runs nothing from the person's own install with administrator rights", () => {
    // That person can write into its folder, so whatever is called an uninstaller there would
    // get the rights they gave to Setup. electron-builder keeps the process that asked for
    // them, and an install that started without them hands the removal to that one.
    assert.equal(block("KiroAsPerson FUNCTION").split("\n").slice(1).join("\n"), [
      "${If} ${UAC_IsInnerInstance}",
      "Push $INSTDIR ; nothing comes back from a process without those rights",
      "!insertmacro UAC_AsUser_Call Function ${FUNCTION} ${UAC_SYNCINSTDIR}",
      "Pop $INSTDIR",
      "${Else}",
      "Call ${FUNCTION}",
      "${EndIf}",
    ].join("\n"));
    // Once the new version is in, and before the shortcuts for all users are made: this
    // uninstaller takes back the app id they carry. An update removes nothing.
    assert.ok(block("customReplaceInstall").endsWith(
      '${If} $installMode == "all"\n${AndIf} $KiroVisibleUpdate != 1\n!insertmacro KiroAsPerson KiroRemoveOwnInstall\nClearErrors\n${EndIf}',
    ));
    // Setup started with those rights has no such process. The function sees that itself.
    const remove = block("KiroRemoveOwnInstall");
    const own = remove.slice(remove.indexOf("${ElseIf}"));
    assert.deepEqual(own.split("\n").filter((line) => !line.startsWith("SetOutPath ")), [
      '${ElseIf} ${FileExists} "$0\\${UNINSTALL_FILENAME}"',
      "${AndIfNot} ${UAC_IsAdmin}",
      // The uninstaller would delete the updater's folder through a link in it.
      "ReadEnvStr $1 LOCALAPPDATA",
      'Push "$1\\${APP_PACKAGE_NAME}-updater"',
      "Call KiroRemove",
      'CopyFiles /SILENT "$0\\${UNINSTALL_FILENAME}" "$PLUGINSDIR\\old-uninstaller.exe"',
      `ExecWait '"$PLUGINSDIR\\old-uninstaller.exe" /S /currentuser _?=$0'`,
      "${EndIf}",
    ]);
    assert.doesNotMatch(remove.replace(own, () => ""), /Exec|CopyFiles|Call /);
    // That process works in the folder of the own install, and Windows deletes no such folder.
    assert.match(own, /\nSetOutPath "\$TEMP"[^\n]*\nCopyFiles /);
  });

  it("says at the end that the person's own install is still there, whatever the reason", () => {
    // The box waits for a person, so all that the new install needs is done by then.
    assert.ok(block("customInstall", wizard).endsWith('Call KiroSweep\n${If} $installMode == "all"\n!insertmacro KiroAsPerson KiroSayOwnInstall\n${EndIf}'));
    assert.equal(block("KiroSayOwnInstall"), [
      "Function KiroSayOwnInstall",
      'ReadRegStr $0 HKCU "${INSTALL_REGISTRY_KEY}" InstallLocation',
      '${If} ${FileExists} "$0\\${UNINSTALL_FILENAME}"',
      '${OrIf} ${FileExists} "$0\\${APP_EXECUTABLE_FILENAME}"',
      'MessageBox MB_OK|MB_ICONEXCLAMATION|MB_TOPMOST "$(KiroOwnInstallStays)$\\r$\\n$\\r$\\n$0" /SD IDOK',
      "${EndIf}",
    ].join("\n"));
    // The uninstaller deletes that registration last.
    const uninstaller = read("node_modules", "app-builder-lib", "templates", "nsis", "uninstaller.nsh");
    assert.ok(uninstaller.indexOf('DeleteRegKey SHELL_CONTEXT "${INSTALL_REGISTRY_KEY}"') > uninstaller.indexOf("RMDir /r $INSTDIR"));
  });

  it("takes one person's install away with its shortcuts, also when the new one lies in the same folder", () => {
    // The template's way to run that uninstaller is an update's: it keeps the shortcuts as
    // soon as the new version is in, and moves each file, which fails at a long path. In the
    // same folder it would delete the new version too, and the shortcuts would lead to the
    // new program until that is uninstalled for all users, and then nowhere.
    assert.match(
      block("KiroRemoveOwnInstall"),
      /ReadRegStr \$0 HKCU "\$\{INSTALL_REGISTRY_KEY\}" InstallLocation\nStrLen \$1 "\$0\\"\nStrCpy \$1 "\$INSTDIR\\" \$1\n\$\{If\} \$1 == "\$0\\"\nDeleteRegKey [^\n]*\nDeleteRegKey [^\n]*\nSetShellVarContext current\nDelete "\$DESKTOP\\\$\{SHORTCUT_NAME\}\.lnk"\nDelete "\$SMPROGRAMS\\\$\{SHORTCUT_NAME\}\.lnk"\nSetShellVarContext all\n\$\{ElseIf\} \$\{FileExists\} "\$0\\\$\{UNINSTALL_FILENAME\}"\n/,
    );
    assert.doesNotMatch(code, /insertmacro (uninstallOldVersion|handleUninstallResult)/);
    const uninstaller = read("node_modules", "app-builder-lib", "templates", "nsis", "uninstaller.nsh");
    assert.match(uninstaller, /\$\{ifNot\} \$\{isKeepShortcuts\}[^]*Delete "\$oldDesktopLink"[^]*Delete "\$oldStartMenuLink"/, "it deletes them");
    assert.match(uninstaller, /\$\{if\} \$\{isUpdated\}\r?\n\s*CreateDirectory "\$PLUGINSDIR\\old-install"/, "and moves files in an update only");
  });

  it("calls every function it brings", () => {
    // The build does not say so: the template brings two that this installer does not use.
    assert.match(block("customHeader"), /!pragma warning disable 6010$|!pragma warning disable 6010\n/);
    const all = `${wizard}\n${code}`;
    const names = [...all.matchAll(/^Function (?:\$\{UN\})?(Kiro\w+)$/gm)].map((m) => m[1]);
    assert.ok(names.length > 0);
    for (const name of names) {
      assert.ok(all.split("\n").some((line) => line.split(" ").slice(1).some((word) => word.endsWith(name)) && !line.startsWith("Function ")), name);
    }
  });

  it("changes nothing in an install that something else manages when the app starts it, and installs there for anyone else", () => {
    // The two shapes and their readers: test_desktop_installer_update.py and auto-update.managed.test.js.
    assert.match(wizard, /^!define KIRO_MANAGED_MARKER "resources\\EXTERNALLY-MANAGED"$/m);
    const settle = block("KiroSettleInstallDir", wizard);
    assert.match(settle, /\nCall KiroEnsureAppInstallDir\n\$\{If\} \$KiroVisibleUpdate == 1\n\$\{AndIf\} \$\{FileExists\} "\$KiroInstallDir\\\$\{KIRO_MANAGED_MARKER\}"\n\$\{OrIf\} \$\{Errors\}\n[^]*?SetErrorLevel 2\nQuit\n\$\{EndIf\}\nStrCpy \$INSTDIR \$KiroInstallDir$/);
    // Whose run it is, is settled before the first of those looks and never again.
    const init = block("customInit", wizard);
    const whose = init.indexOf("\nStrCpy $KiroVisibleUpdate 0\n${If} ${isUpdated}\nStrCpy $KiroVisibleUpdate 1\n${EndIf}\n");
    assert.ok(whose > 0 && whose < init.indexOf("Call KiroSettleInstallDir"));
    const writes = /^StrCpy \$KiroVisibleUpdate /;
    assert.deepEqual([...elsewhere(writes, []), ...elsewhere(writes, ["customInit"], wizard)], []);
    // No other place looks for the marker.
    const looks = /KIRO_MANAGED_MARKER\}/;
    assert.deepEqual([...elsewhere(looks, ["KiroPrepare"]), ...elsewhere(looks, ["KiroSettleInstallDir"], wizard)], []);
    const prepare = block("KiroPrepare");
    const refuses = prepare.indexOf('SetErrorLevel 3\n${If} ${FileExists} "$INSTDIR\\${KIRO_MANAGED_MARKER}"\nQuit\n');
    assert.ok(refuses > 0 && refuses < prepare.indexOf("Call KiroSweep"));
  });
});

describe("the runs on a real Windows (.github/scripts/test-windows-installer.ps1)", () => {
  const script = fs.readFileSync(path.join(REPO_ROOT, ".github", "scripts", "test-windows-installer.ps1"), "utf8").replaceAll("\r\n", "\n");

  it("covers what an update can meet, and holds a prepared one to seconds", () => {
    for (const stage of [
      "Re-install over a file held open",
      "Update of a managed install",
      "All-users update of a managed install",
      "Preparation in a managed install",
      "Re-install over a managed install after a killed one",
      "Install into a folder of another Electron app",
      "Install into a folder that is no longer the app's",
      "Update of a folder that is no longer the app's",
      "Preparation in a folder that is not the install",
      "Preparation of a version that lies there already",
      "Switch to the prepared version",
      "Install for all users over one person's",
      "Preparation for all users beside one person's own",
      "Update for all users beside one person's own",
    ]) {
      assert.ok(script.includes(`"${stage}"`), stage);
    }
    assert.match(script, /^\$MaxSwitchSeconds = 20$/m);
    assert.match(script, /\nInvoke-SilentReinstall "Re-install over a managed install after a killed one" @\(\)\nif \(Test-Path -LiteralPath \$managedMarker\) \{\n/, "the packager's own run goes in");
    assert.match(script, /-WorkingDirectory \(Join-Path \$installLocationFull "resources"\)/, "a shell works in the install");
    // The quit's installer waits for a preparation, and leaves alone an app opened meanwhile.
    assert.match(script, /if \(\$preparation\.ExitCode -ne 0 -or \$waiting\.ExitCode -ne 2\) \{/);
    assert.match(script, /if \(\$openedApp\[0\]\.HasExited\) \{/);
    assert.match(script, /Copy-Item -Path \(Join-Path \$aside "\*\$productFilename\.exe"\) -Destination \$installLocationFull\n[^\n]*\$backendRoot[^\n]*\n[^\n]*"python\.exe"/, "what stays of a deleted app, beside own files");
    assert.match(script, /if \(\(Test-Path -LiteralPath \$nestedDir\) -or -not \(Test-Path -LiteralPath \$linkTarget -PathType Leaf\)\) \{/, "a shortcut to a nested copy");
    assert.match(script, /if \(\(& \$unpackings\) -ne \$unpackedBefore \+ 1\) \{/, "unpacked once for all of them");
    assert.match(script, /-notlike '\* -e 1' -and \$new\.CommandLine -notlike '\*import read_all; read_all\(\)\*'/, "the new app itself is not started");
  });

  it("finds none of the installer's folders after any run, and the old version unchanged after a refused one", () => {
    const reinstall = script.slice(script.indexOf("function Invoke-SilentReinstall"), script.indexOf("$silentArguments ="));
    assert.match(reinstall, /Assert-NoInstallerFolders \$Stage/);
    for (const stage of ["Re-install over a file held open", "The app's own runs in a managed install"]) {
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
    // Every name the expression can give: what stands behind && or ||.
    const names = [.../PUBLISHED_BASENAME: (.*)/.exec(publish)[1].matchAll(/(?:&&|\|\|) '([^']*)'/g)].map((m) => m[1]);
    assert.ok(names.length > 0);
    for (const name of names) assert.match(name, /-Setup$/);
    assert.equal(pkg.build.nsis.artifactName, undefined, "electron-builder's own name is '<product> Setup <version>.exe'");
  });

  it("counts the packed files on Windows only, and leaves a folder-only build as it is", async (t) => {
    const payloadFiles = require("../scripts/payload-files.js").default;
    const appOutDir = fs.mkdtempSync(path.join(os.tmpdir(), "kc-payload-"));
    t.after(() => fs.rmSync(appOutDir, { recursive: true, force: true }));
    const site = "resources/backend-dist/kirocrew-backend/Lib/site-packages";
    // test_pack_python_modules.py and test_pack_botocore_data.py hold this against what the
    // packing adds.
    const required = [
      "00-kirocrew-packed-modules.pth", "_kirocrew_packed.idx", "_kirocrew_packed.py", "_kirocrew_packed.zip",
      "botocore/_packed_data.py", "botocore/data.zip", "kiro_crew/_packed_modules.idx", "kiro_crew/_packed_modules.zip",
    ].map((name) => `${site}/${name}`);
    for (const file of ["KiroCrew.exe", "resources/app.asar", `${site}/a.py`, `${site}/other/data.zip`, ...required]) {
      fs.mkdirSync(path.dirname(path.join(appOutDir, file)), { recursive: true });
      fs.writeFileSync(path.join(appOutDir, file), "x");
    }
    const note = path.join(appOutDir, "resources", "payload-files.txt");
    for (const electronPlatformName of ["darwin", "linux"]) await payloadFiles({ appOutDir, electronPlatformName });
    assert.equal(fs.existsSync(note), false);
    // One that is lost before the count is missing in it as well, so the build stops.
    for (const name of required) {
      const file = path.join(appOutDir, name);
      fs.renameSync(file, `${file}.lost`);
      await assert.rejects(payloadFiles({ appOutDir, electronPlatformName: "win32" }), (error) => error.message.replaceAll(path.sep, "/") === `the packed app lacks ${name}`);
      fs.renameSync(`${file}.lost`, file);
    }
    assert.equal(fs.existsSync(note), false);
    await payloadFiles({ appOutDir, electronPlatformName: "win32" });
    assert.deepEqual(fs.readFileSync(note, "utf8").split("\n").map((line) => line.replaceAll(path.sep, "/")), ["12", ...required, ""]);
    assert.match(read("scripts", "after-pack.js"), /await payloadFiles\(context\)/);
  });
});
