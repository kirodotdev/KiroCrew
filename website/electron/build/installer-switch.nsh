; How this installer replaces an installed version: unpack the new one beside it,
; then swap the two by renaming, then start the app. The old version stays whole
; and usable until the swap, so nothing before the swap has to be undone, and the
; previous version's uninstaller is not run.
;
; Both live inside $INSTDIR, in folders named .0 to .9. A run makes its own
; (KiroFreshFolder) and never writes to one it finds there. What a switch
; replaced is deleted afterwards: by this installer, or, when it has just started
; the app, by the app (runtime/update/win-prepare.js, which also starts --prepare).
;
;   --prepare /D=ROOT  unpack beside the running per-user install at ROOT and quit.
;   --updated          the app's updater, after a quit. It switches to a version that
;                      lies unpacked already (KiroFindPrepared). No other run does: a
;                      headless update or a double click unpacks its own archive, and
;                      so does an all-users install, whose folder is closed to the
;                      person who would have prepared it.
;
; An app that a person opens while an update unpacks is not ended (KiroLeave).
;
; Exit codes: 0 done, 2 not done, 3 --prepare at a folder that is not the
; registered per-user install, 5 not enough disk space. After 2 and 5 the version
; that was there is still there, unless open files blocked the way back too (KiroStuck).
;
; The functions sit in customHeader because a function is compiled where it
; stands, and installer.nsh is included before the template's defines and plugins.

!ifndef BUILD_UNINSTALLER
; The longest $INSTDIR for which every packed file still fits below $INSTDIR\.0:
; 259 usable characters less "\.0\" and the 174 that
; packaging/check_windows_path_budget.py allows a packed path.
!define KIRO_MAX_ROOT 81
; The free megabytes a new version needs beside the old one: the unpacked tree, its
; archive (a third of it) and 50.
!define /math KIRO_TREE_MB ${APP_64_UNPACKED_SIZE} / 768
!define /math KIRO_NEED_MB ${KIRO_TREE_MB} + 50
; The gateway's folder. No other app has one of this name (KiroIsOurs).
!define KIRO_BACKEND "resources\backend-dist\kirocrew-backend"
; The gateway and its helpers run this one. The app starts the gateway with the launcher.
!define KIRO_PYTHON "resources\backend-dist\kirocrew-backend\python.exe"
!define KIRO_LAUNCHER "resources\backend-dist\kirocrew-backend\bin\kirocrew.cmd"
; An empty file in an install for all users. It tells the app that runs there which install
; its update is for (runtime/update/win-prepare.js): the person's own can be there as well.
!define KIRO_ALL_USERS_MARKER "resources\INSTALLED-FOR-ALL-USERS"
; A progress bar that runs without an end (KiroToDisk).
!define KIRO_GWL_STYLE -16
!define KIRO_PBS_MARQUEE 0x08
!define KIRO_PBM_SETMARQUEE 0x40A
Var KiroNew       ; the folder with the complete new version, "" when there is none
Var KiroOld       ; the folder the replaced version moves to
Var KiroWhy       ; why there is no new version ("space", "path" or "files"), or the file that blocked the switch
Var KiroHas       ; free megabytes at the last look
Var KiroFiles
Var KiroFlush     ; 1: KiroCount also has each file written to the disk (KiroToDisk)
Var KiroFrom
Var KiroTo
Var KiroInside
Var KiroBlocked
Var KiroStuck     ; the folder of ours the replaced version lies in since a switch of this run could not be taken back, "?" when it is spread over two, "" when there is none
Var KiroGone      ; 1: that folder had to make room (KiroNotInstalled), and no whole version is in place yet
Var KiroWaited    ; 1: another run had the turn when this one asked for it (KiroTakeTurn)
Var KiroStarted   ; when this installer was started (KiroNoteStart)
Var KiroOpened    ; 1: at the last look the app itself ran, started after this installer: a person opened it
Var KiroReopen    ; 1: the app starts at the end. The quit asked for that, or this installer ended an app a person had just opened
!endif

!macro KiroProgramFunctions UN
; Count the programs that run from a folder, this program not included. Push the
; folder and what else to do with them, Pop the count. 0: nothing. 1: end them.
; 0x400: let them finish soon (KiroHurry), those too that have ended and are still there.
Function ${UN}KiroPrograms
  Exch $R1
  Exch
  Exch $R0
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  Push $R8
  Push $R9
  Push $0
  Push $1
  Push $2
  ; Windows names a running program by its real path, so follow a folder link on the way to ours.
  StrCpy $R3 $R0
  System::Call 'kernel32::CreateFileW(w R0, i 0, i 7, p 0, i 3, i 0x02000000, p 0)p.R2'
  ${If} $R2 <> -1
    System::Call 'kernel32::GetFinalPathNameByHandleW(p R2, w.R3, i ${NSIS_MAX_STRLEN}, i 0)'
    System::Call 'kernel32::CloseHandle(p R2)'
    StrCpy $R3 $R3 "" 4
  ${EndIf}
  ; An administrator sees and reaches other users' programs only with this privilege; for anyone else the call does nothing.
  System::Call 'advapi32::OpenProcessToken(p -1, i 0x28, *p .R4)'
  System::Call '*(i 1, i 0, i 0, i 2)p.R5'
  IntOp $R6 $R5 + 4
  System::Call 'advapi32::LookupPrivilegeValueW(p 0, w "SeDebugPrivilege", p R6)'
  System::Call 'advapi32::AdjustTokenPrivileges(p R4, i 0, p R5, i 0, p 0, p 0)'
  System::Free $R5
  System::Call 'kernel32::CloseHandle(p R4)'
  StrCpy $R9 0
  !ifndef BUILD_UNINSTALLER
    StrCpy $KiroOpened 0
  !endif
  System::Call 'kernel32::GetCurrentProcessId()i.R8'
  System::Call 'kernel32::CreateToolhelp32Snapshot(i 2, i 0)p.R2'
  System::Call '*(i 556, &v552)p.R4'
  System::Call 'kernel32::Process32FirstW(p R2, p R4)i.R5'
  ${DoWhile} $R5 <> 0
    System::Call '*$R4(i, i, i.R6)'
    ; The program that this handle names is looked at and ended. Its number alone would
    ; not do: once it has ended, Windows can give that to another one.
    IntOp $1 $R1 | 0x1000 ; $R1 is also the right that it takes
    System::Call 'kernel32::OpenProcess(i r1, i 0, i R6)p.R7'
    ${If} $R7 = 0
      System::Call 'kernel32::OpenProcess(i 0x1000, i 0, i R6)p.R7'
    ${EndIf}
    ${If} $R7 <> 0
      StrCpy $0 ""
      System::Call 'kernel32::QueryFullProcessImageNameW(p R7, i 0, w.r0, *i ${NSIS_MAX_STRLEN})'
      StrLen $1 "$R0\"
      StrCpy $1 "$0\" $1
      ${If} $1 != "$R0\"
        StrLen $1 "$R3\"
        StrCpy $1 "$0\" $1
      ${EndIf}
      ${If} $R6 <> $R8
        ${If} $1 == "$R0\"
        ${OrIf} $1 == "$R3\"
          !ifndef BUILD_UNINSTALLER
            ${If} $R1 = 0x400
              Push $R7
              Call KiroHurry
            ${EndIf}
          !endif
          ; One that has been ended can stay on the list for seconds. 259: it still runs.
          System::Call 'kernel32::GetExitCodeProcess(p R7, *i .r1)'
          ${If} $1 = 259
            IntOp $R9 $R9 + 1
            !ifndef BUILD_UNINSTALLER
              System::Call 'kernel32::GetProcessTimes(p R7, *l .r2, *l .r1, *l .r1, *l .r1)'
              System::Int64Op $2 > $KiroStarted
              Pop $2
              ${If} $2 = 1
                ${If} $0 == "$R0\${APP_EXECUTABLE_FILENAME}"
                ${OrIf} $0 == "$R3\${APP_EXECUTABLE_FILENAME}"
                  StrCpy $KiroOpened 1
                ${EndIf}
              ${EndIf}
            !endif
            ${If} $R1 = 1
              System::Call 'kernel32::TerminateProcess(p R7, i 1)'
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
      System::Call 'kernel32::CloseHandle(p R7)'
    ${EndIf}
    System::Call 'kernel32::Process32NextW(p R2, p R4)i.R5'
  ${Loop}
  System::Free $R4
  System::Call 'kernel32::CloseHandle(p R2)'
  !ifndef BUILD_UNINSTALLER
    ${If} $R1 = 1
    ${AndIf} $R9 <> 0
      Push "ended $R9 programs"
      Call KiroSay
    ${EndIf}
  !endif
  StrCpy $R0 $R9
  Pop $2
  Pop $1
  Pop $0
  Pop $R9
  Pop $R8
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Exch $R0
  Exch
  Pop $R1
FunctionEnd

; Push how many looks, 150 ms apart, to give what runs from $INSTDIR to end by
; itself; what is left then is ended. Looks and no clock: with many programs on the
; computer a look takes longer, and so does the end of a program that still saves.
; Pop how many that were. Outside an update, wait up to 7 s for them to be gone and
; pop how many still are not: an update goes on at once, because a program that runs
; does not block the renames.
Function ${UN}KiroEndPrograms
  Exch $R0
  Push $R1
  ${Do}
    Push $INSTDIR
    ${If} $R0 <= 0
      Push 1
    ${ElseIf} $R0 = 17 ; half a second was not enough
      Push 0x400
    ${Else}
      Push 0
    ${EndIf}
    Call ${UN}KiroPrograms
    Pop $R1
    ${If} $R1 = 0
    ${OrIf} $R0 < -50
      ${ExitDo}
    ${EndIf}
    ${If} $R0 <= 0
    ${AndIf} ${isUpdated}
      ${ExitDo}
    ${EndIf}
    IntOp $R0 $R0 - 1
    Sleep 100
  ${Loop}
  StrCpy $R0 $R1
  Pop $R1
  Exch $R0
FunctionEnd

; Nothing of the app runs any more afterwards: a person is asked first, a silent run
; is not. An update asks nothing and gives the programs 3 s to end by themselves; only
; the uninstaller comes here in one, started by an installer from before this file.
Function ${UN}KiroCloseApp
  Push $0
  ${If} ${isUpdated}
    Push 20
    Call ${UN}KiroEndPrograms
    Pop $0
  ${Else}
    Push $INSTDIR
    Push 0
    Call ${UN}KiroPrograms
    Pop $0
    ${If} $0 <> 0
      MessageBox MB_OKCANCEL|MB_ICONEXCLAMATION "$(appRunning)" /SD IDOK IDOK close
      cancel:
      !ifndef BUILD_UNINSTALLER
        ${If} $KiroNew != "" ; asked for the second time: what this run has unpacked goes again
          Push "$KiroNew"
          Call KiroRemove
        ${EndIf}
      !endif
      Quit
      close:
      Push 0
      Call ${UN}KiroEndPrograms
      Pop $0
      ${If} $0 <> 0
        MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(appCannotBeClosed)" /SD IDCANCEL IDRETRY close
        Goto cancel
      ${EndIf}
    ${EndIf}
  ${EndIf}
  Pop $0
FunctionEnd
!macroend

; The first of our steps in the install section, before a program is ended. An update
; ends nothing yet: what runs from the install does not hinder the unpacking.
!macro KiroBeginInstall
  Call KiroSettleInstallDir
  StrCpy $appExe "$INSTDIR\${APP_EXECUTABLE_FILENAME}"
  ${If} $KiroVisibleUpdate != 1
    Call KiroCloseApp
  ${EndIf}
!macroend

!macro customCheckAppRunning
  !ifdef BUILD_UNINSTALLER
    Call un.KiroCloseApp
  !else
    !insertmacro KiroBeginInstall
  !endif
!macroend

!macro customHeader
  !ifdef BUILD_UNINSTALLER
    !insertmacro KiroProgramFunctions "un."
  !else
    ; The app starts --prepare only on a file that carries this mark: an installer
    ; from before it would open its wizard instead.
    VIAddVersionKey /LANG=1033 "KiroPrepare" "1"
    !insertmacro KiroProgramFunctions ""
    !insertmacro KiroSwitchFunctions
    ; A function that nothing calls is an error in this build, and the template brings two:
    ; it runs a replaced version's uninstaller with them (customReplaceInstall).
    !pragma warning disable 6010
  !endif
!macroend

!macro KiroMoveAll FROM TO
  StrCpy $KiroFrom "${FROM}"
  StrCpy $KiroTo "${TO}"
  Call KiroMoveAll
!macroend

; The same renames the other way, for up to 30 s. Only a program that opened one of
; these files in this very second can block them; $KiroBlocked then names the file.
!macro KiroMoveBack FROM TO
  StrCpy $1 0
  ${Do}
    !insertmacro KiroMoveAll "${FROM}" "${TO}"
    ${If} $KiroBlocked == ""
    ${OrIf} $1 >= 120
      ${ExitDo}
    ${EndIf}
    IntOp $1 $1 + 1
    Sleep 250
  ${Loop}
!macroend

; For KiroRemove: delete PATH when it is a folder link (0x400), or end there.
!macro KiroRemoveLink PATH
  System::Call 'kernel32::GetFileAttributesW(w "${PATH}")i.r1'
  IntOp $1 $1 & 0x400
  ${If} $1 <> 0
    RMDir "${PATH}"
    ${If} ${FileExists} "${PATH}"
      Goto kept
    ${EndIf}
  ${EndIf}
!macroend

!macro KiroSwitchFunctions
; One line per step, for the case that an update did not come in. An install for all
; users writes none: it runs with administrator rights, and the person's own folder
; is one that programs without them can fill with links.
Function KiroSay
  Exch $0
  Push $1
  Push $2
  ${If} $installMode != "all"
  ${AndIfNot} ${UAC_IsInnerInstance}
    ReadEnvStr $1 LOCALAPPDATA
    CreateDirectory "$1\${APP_PACKAGE_NAME}-updater"
    FileOpen $2 "$1\${APP_PACKAGE_NAME}-updater\install.log" a
    FileSeek $2 0 END
    System::Call 'kernel32::GetTickCount()i.r1'
    FileWriteUTF16LE $2 "$1 ${VERSION} $0$\r$\n"
    FileClose $2
  ${EndIf}
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

; When the person quit the app, for KiroPrograms. An install for all users unpacks in a
; second, elevated process, which starts only when somebody has agreed to that; the app
; can have been opened meanwhile. So there the first process counts, its parent.
Function KiroNoteStart
  Push $0
  Push $1
  StrCpy $1 -1
  ${If} ${UAC_IsInnerInstance}
    System::Call '*(p 0, p 0, p 0, p 0, p 0, p 0)p.r0'
    System::Call 'ntdll::NtQueryInformationProcess(p -1, i 0, p r0, i 24, p 0)'
    System::Call '*$0(p, p, p, p, p, p.r1)'
    System::Free $0
    System::Call 'kernel32::OpenProcess(i 0x1000, i 0, i r1)p.r1'
  ${EndIf}
  System::Call 'kernel32::GetProcessTimes(p r1, *l .s, *l .r0, *l .r0, *l .r0)'
  Pop $KiroStarted
  Pop $1
  Pop $0
FunctionEnd

; Let a program of the app finish soon on a computer whose processors are all busy. One
; that has ended keeps its files open until each of its threads has run once more. Some of
; the app's have the lowest priority, and behind other programs' work each of them waits
; about 4 s for its turn: together longer than KiroSwitch tries. Push the program's handle,
; opened with 0x400. A list of all threads of the computer would do as well, but with ten
; thousand of them it takes seconds to go through.
Function KiroHurry
  Exch $0
  Push $1
  Push $2
  Push $3
  StrCpy $1 0
  ${Do}
    ; The thread that follows $1. No error (0) until there is none.
    System::Call 'ntdll::NtGetNextThread(p r0, p r1, i 0x60, i 0, i 0, *p .r2)i.r3'
    System::Call 'kernel32::CloseHandle(p r1)'
    ${If} $3 <> 0
      ${ExitDo}
    ${EndIf}
    System::Call 'kernel32::GetThreadPriority(p r2)i.r3'
    ${If} $3 < 0
      System::Call 'kernel32::SetThreadPriority(p r2, i 2)' ; just above a program at work
    ${EndIf}
    StrCpy $1 $2
  ${Loop}
  Pop $3
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

; Delete a folder of ours. Its programs go first: one that still runs cannot be
; deleted, and then the rest of what it runs from stays as well. Of a folder link, also
; of one on the way to a program, only the link goes, and nothing of what it leads to.
Function KiroRemove
  Exch $0
  Push $1
  !insertmacro KiroRemoveLink "$0"
  Delete "$0\${APP_EXECUTABLE_FILENAME}"
  ${IfNot} ${FileExists} "$0\${APP_EXECUTABLE_FILENAME}"
    !insertmacro KiroRemoveLink "$0\resources"
    !insertmacro KiroRemoveLink "$0\resources\backend-dist"
    !insertmacro KiroRemoveLink "$0\resources\backend-dist\kirocrew-backend"
    Delete "$0\${KIRO_PYTHON}"
    ${IfNot} ${FileExists} "$0\${KIRO_PYTHON}"
      ; rd does the same with the links further down, and \\?\ lifts the path limit.
      nsExec::Exec '"$SYSDIR\cmd.exe" /d /c rd /s /q "\\?\$0"'
      Pop $1
    ${EndIf}
  ${EndIf}
  kept:
  Pop $1
  Pop $0
FunctionEnd

; Delete every folder of ours in $INSTDIR (.0x: one the app had begun to delete). None
; while one of them holds files of the only version there is (KiroStuck).
Function KiroSweep
  ${If} $KiroStuck != ""
    Return
  ${EndIf}
  Push $0
  ${For} $0 0 9
    ${If} ${FileExists} "$INSTDIR\.$0\*.*"
      Push "$INSTDIR\.$0"
      Call KiroRemove
    ${EndIf}
    ${If} ${FileExists} "$INSTDIR\.$0x\*.*"
      Push "$INSTDIR\.$0x"
      Call KiroRemove
    ${EndIf}
  ${Next}
  Pop $0
FunctionEnd

; Pop a new empty folder inside $INSTDIR, "" when none could be made.
Function KiroFreshFolder
  Push $R0
  Push $R1
  ${For} $R1 0 9
    System::Call 'kernel32::CreateDirectoryW(w "$INSTDIR\.$R1", p 0)i.R0'
    ${If} $R0 <> 0
      StrCpy $R0 "$INSTDIR\.$R1"
      ${ExitFor}
    ${EndIf}
    StrCpy $R0 ""
  ${Next}
  Pop $R1
  Exch $R0
FunctionEnd

; Add the files below a folder to $KiroFiles. Names only, unless $KiroFlush is set:
; then Windows also writes out what it still holds of each file, without a wait for the
; disk's own cache (2: FLUSH_FLAGS_NO_SYNC), which KiroToDisk empties once at the end.
Function KiroCount
  Exch $R0
  Push $R1
  Push $R2
  FindFirst $R1 $R2 "$R0\*.*"
  ${DoWhile} $R2 != ""
    ${If} ${FileExists} "$R0\$R2\*.*"
      ${If} $R2 != "."
      ${AndIf} $R2 != ".."
        Push "$R0\$R2"
        Call KiroCount
      ${EndIf}
    ${Else}
      IntOp $KiroFiles $KiroFiles + 1
      ${If} $KiroFlush = 1
        StrCpy $R2 "$R0\$R2"
        System::Call 'kernel32::CreateFileW(w R2, i 0x40000000, i 7, p 0, i 3, i 0, p 0)p.R2'
        System::Call 'ntdll::NtFlushBuffersFileEx(p R2, i 2, p 0, i 0, *l R1)'
        System::Call 'kernel32::CloseHandle(p R2)'
      ${EndIf}
    ${EndIf}
    FindNext $R1 $R2
  ${Loop}
  FindClose $R1
  Pop $R2
  Pop $R1
  Pop $R0
FunctionEnd

; Set $KiroFiles to the number of files of the version unpacked in a folder, 0 when one is
; missing that the app or its gateway starts with, or that its payload-files.txt names below
; the number. Asked again at each count: a virus scanner can take a file at any time, and
; from the count that KiroNote notes it would be missing too. A file without names, or none,
; changes nothing.
Function KiroCountVersion
  Exch $0
  Push $1
  Push $2
  StrCpy $KiroFiles 0
  ${If} ${FileExists} "$0\${APP_EXECUTABLE_FILENAME}"
  ${AndIf} ${FileExists} "$0\resources\app.asar"
  ${AndIf} ${FileExists} "$0\${KIRO_PYTHON}"
  ${AndIf} ${FileExists} "$0\${KIRO_LAUNCHER}"
    Push "$0"
    Call KiroCount
    ClearErrors
    FileOpen $1 "$0\resources\payload-files.txt" r
    FileRead $1 $2 ; the number
    ${Do}
      FileRead $1 $2
      ${If} ${Errors}
        ${ExitDo}
      ${EndIf}
      StrCpy $2 $2 -1 ; the end of the line
      ${IfNot} ${FileExists} "$0\$2"
        Push "missing: $2"
        Call KiroSay
        StrCpy $KiroFiles 0
      ${EndIf}
    ${Loop}
    FileClose $1
  ${Else}
    Push "a program is missing in $0"
    Call KiroSay
  ${EndIf}
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

; Set $KiroHas to the free megabytes of the install's disk, and $KiroWhy to "space"
; when that is too little for the new version beside the old one.
Function KiroCheckSpace
  Push $0
  StrCpy $KiroWhy ""
  System::Call 'kernel32::GetDiskFreeSpaceExW(w "$INSTDIR", *l .s, p 0, p 0)i.r0'
  Pop $KiroHas
  ${If} $0 = 0
    StrCpy $KiroHas ${KIRO_NEED_MB} ; no such folder, and unpacking into it says so
  ${Else}
    System::Int64Op $KiroHas / 1048576
    Pop $KiroHas
  ${EndIf}
  ${If} $KiroHas < ${KIRO_NEED_MB}
    StrCpy $KiroWhy "space"
  ${EndIf}
  Pop $0
FunctionEnd

; Unpack the new version, its uninstaller included, into a folder of its own.
; Sets $KiroNew, or $KiroWhy when it did not work.
Function KiroUnpack
  Push $0
  Push $1
  Push $2
  StrCpy $KiroNew ""
  ; An older note (KiroNote) can name the folder that this run fills with its own version.
  DeleteRegKey HKCU "${INSTALL_REGISTRY_KEY}\Prepared"
  InitPluginsDir
  CreateDirectory "$INSTDIR"
  Call KiroCheckSpace
  ${If} $KiroWhy == "space"
    ; What earlier runs left here goes first, and the last update's installer, which
    ; only makes the next download smaller.
    Call KiroSweep
    ${If} $installMode != "all"
      ReadEnvStr $2 LOCALAPPDATA
      Delete "$2\${APP_INSTALLER_STORE_FILE}"
    ${EndIf}
    Call KiroCheckSpace
  ${EndIf}
  StrLen $2 "$INSTDIR"
  ${If} $2 > ${KIRO_MAX_ROOT}
    StrCpy $KiroWhy "path"
  ${ElseIf} $KiroWhy == ""
    StrCpy $KiroWhy "files"
    Call KiroFreshFolder
    Pop $2
    ${If} $2 != ""
      Push "unpacking into $2"
      Call KiroSay
      ClearErrors
      SetOverwrite try
      SetCompress off
      ; Not in $TEMP: whatever ends this run, the archive goes with its folder, and
      ; with administrator rights nothing comes from where the person can write.
      File "/oname=$2\app-64.7z" "${APP_64}"
      !ifdef COMPRESS
        SetCompress "${COMPRESS}"
      !endif
      SetOverwrite on
      ; The working folder also keeps anyone else from deleting this one.
      SetOutPath "$2"
      Nsis7z::Extract "$2\app-64.7z"
      ; The unpacker reports no error. A disk that is full now, before the archive
      ; goes, may have cut the last files short.
      Call KiroCheckSpace
      StrCpy $KiroWhy "files"
      Delete "$2\app-64.7z"
      ${If} ${FileExists} "$2\app-64.7z"
        Sleep 2000 ; a virus scanner reads it still
        Delete "$2\app-64.7z"
      ${EndIf}
      File "/oname=$2\${UNINSTALL_FILENAME}" "${UNINSTALLER_OUT_FILE}"
      SetOutPath "$TEMP"
      ; Count what arrived. payload-files.js wrote the number of packed files; one in
      ; a thousand may be missing (a virus scanner took it), but none that KiroCountVersion
      ; asks for.
      Push "$2"
      Call KiroCountVersion
      ClearErrors
      FileOpen $0 "$2\resources\payload-files.txt" r
      FileRead $0 $1
      StrCpy $1 $1 -1 ; the end of the line
      FileClose $0
      IntOp $0 $1 / 1000
      IntOp $0 $1 - $0
      Push "unpacked $KiroFiles files of $1, $KiroHas MB free"
      Call KiroSay
      ${If} $KiroHas <= 20
        StrCpy $KiroWhy "space"
      ${ElseIf} $1 > 0
      ${AndIf} $KiroFiles >= $0
        ; Before the switch, so that no install for all users is ever there without it.
        ${If} $installMode == "all"
          FileOpen $0 "$2\${KIRO_ALL_USERS_MARKER}" w
          FileClose $0
        ${EndIf}
        StrCpy $KiroNew "$2"
        StrCpy $KiroWhy ""
      ${EndIf}
      ${If} $KiroNew == ""
        Push "$2"
        Call KiroRemove
      ${EndIf}
    ${EndIf}
  ${EndIf}
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

; Say why an update did not go in ($1), for half a minute at most, because the night's
; restart waits for it. Only a run without a window says nothing, when it ends with the
; start of the app: that knows how to say it.
Function KiroSayWhy
  ${If} $KiroVisibleUpdate == 1
  ${AndIf} $KiroReopen != 1
  ${OrIfNot} ${Silent}
  ${OrIf} "$KiroStuck$KiroGone" != "" ; there is no app to start (KiroNotInstalled)
    ; 0x50030: OK, an exclamation mark, in front of every other window.
    StrCpy $1 "$(KiroNotUpdated)$\r$\n$\r$\n$1"
    System::Call 'user32::MessageBoxTimeoutW(p $HWNDPARENT, w r1, w "$(^SetupCaption)", i 0x50030, i 0, i 30000)'
  ${EndIf}
  ${If} $KiroBehind != ""
    StrCpy $KiroBehind " --open-behind=without-update"
  ${EndIf}
FunctionEnd

; Wait until no other run of this kind unpacks beside the install, at most 5 minutes,
; and keep the others waiting until this one ends. While the other still unpacks after
; that, this one ends without a change: the version that is there stays, and comes back,
; and the next quit's update switches to what the other unpacked.
Function KiroTakeTurn
  Push $0
  Push $1
  System::Call 'kernel32::CreateMutexW(p 0, i 1, w "${APP_GUID}-prepare")p.r1 ?e'
  Pop $0
  ${If} $0 <> 0
    StrCpy $KiroWaited 1
    System::Call 'kernel32::WaitForSingleObject(p r1, i 300000)i.r0'
    ${If} $0 <> 0
    ${AndIf} $0 <> 0x80 ; the other was ended, and the turn is ours
      Push "not installed: another run still unpacks"
      Call KiroSay
      StrCpy $1 "$(^CantWrite)$INSTDIR$\r$\n$\r$\n$(KiroTryAgain)"
      Call KiroSayWhy
      SetErrorLevel 2
      HideWindow
      ${If} $KiroReopen == 1
        Call StartApp
      ${EndIf}
      Quit
    ${EndIf}
  ${EndIf}
  Pop $1
  Pop $0
FunctionEnd

; Write every file of $KiroNew to the disk, and what NTFS notes about them. Windows does that by
; itself within about half a minute, and a power cut before it leaves a version of files with
; the right size and no content. So nothing takes a new version for complete before this: not
; the note (KiroNote), and not the switch of a run that has just unpacked. It takes about 6 s.
Function KiroToDisk
  Push $0
  Push $1
  Push $2
  ${IfNot} ${Silent}
    ; The unpacker has moved the bar. Nothing says how much of this is done, and a bar that
    ; stands still looks like a hang, so it runs through again and again meanwhile. Without
    ; a bar, or where Windows refuses the style, these calls change nothing.
    FindWindow $1 "#32770" "" $HWNDPARENT
    GetDlgItem $1 $1 1004
    System::Call 'user32::GetWindowLongW(p r1, i ${KIRO_GWL_STYLE})i.r2'
    IntOp $0 $2 | ${KIRO_PBS_MARQUEE}
    System::Call 'user32::SetWindowLongW(p r1, i ${KIRO_GWL_STYLE}, i r0)'
    SendMessage $1 ${KIRO_PBM_SETMARQUEE} 1 0
  ${EndIf}
  StrCpy $KiroFlush 1
  Push "$KiroNew"
  Call KiroCountVersion
  StrCpy $KiroFlush 0
  System::Call 'kernel32::CreateFileW(w "$KiroNew\resources\payload-files.txt", i 0x40000000, i 7, p 0, i 3, i 0, p 0)p.r0'
  System::Call 'kernel32::FlushFileBuffers(p r0)'
  System::Call 'kernel32::CloseHandle(p r0)'
  ${IfNot} ${Silent}
    SendMessage $1 ${KIRO_PBM_SETMARQUEE} 0 0
    System::Call 'user32::SetWindowLongW(p r1, i ${KIRO_GWL_STYLE}, i r2)'
  ${EndIf}
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

; Note where the new version lies, for the update that a later quit starts. The note
; outlives a restart of Windows and a power cut, so what it names is on the disk first.
Function KiroNote
  Call KiroToDisk
  WriteRegStr HKCU "${INSTALL_REGISTRY_KEY}\Prepared" Folder "$KiroNew"
  WriteRegDWORD HKCU "${INSTALL_REGISTRY_KEY}\Prepared" Files $KiroFiles
  WriteRegStr HKCU "${INSTALL_REGISTRY_KEY}\Prepared" Build "${APP_64_HASH}"
FunctionEnd

; Set $KiroNew when a version that KiroNote noted is this build and still complete.
Function KiroFindPrepared
  Push $0
  Push $1
  StrCpy $KiroNew ""
  ReadRegStr $1 HKCU "${INSTALL_REGISTRY_KEY}\Prepared" Build
  ${If} $installMode != "all"
  ${AndIf} $1 == "${APP_64_HASH}"
    ReadRegStr $1 HKCU "${INSTALL_REGISTRY_KEY}\Prepared" Folder
    StrCpy $0 $1 -1
    ${If} $0 == "$INSTDIR\."
      Push "$1"
      Call KiroCountVersion
      ReadRegDWORD $0 HKCU "${INSTALL_REGISTRY_KEY}\Prepared" Files
      ${If} $0 > 0
      ${AndIf} $KiroFiles >= $0
        StrCpy $KiroNew $1
      ${Else}
        Push "not complete: $1 has $KiroFiles files of $0"
        Call KiroSay
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $1
  Pop $0
FunctionEnd

; --prepare.
Function KiroPrepare
  SetSilent silent
  SetRegView 64
  Call KiroTakeTurn
  SetErrorLevel 3
  ${If} ${FileExists} "$INSTDIR\${KIRO_MANAGED_MARKER}"
    Quit
  ${EndIf}
  ReadRegStr $0 HKCU "${INSTALL_REGISTRY_KEY}" InstallLocation
  ${If} $0 == ""
  ${OrIf} $0 != $INSTDIR
  ${OrIfNot} ${FileExists} "$INSTDIR\${APP_EXECUTABLE_FILENAME}"
    ; The app of an install for all users hears that it is one: it has to name that when it
    ; starts the update, because a person's own install can be there as well.
    ReadRegStr $0 HKLM "${INSTALL_REGISTRY_KEY}" InstallLocation
    ${If} $0 == $INSTDIR
      SetErrorLevel 4
    ${EndIf}
    ; Looked at for that one too, so that its app can say it while it runs.
    Call KiroCheckSpace
    ${If} $KiroWhy == "space"
      SetErrorLevel 5
    ${EndIf}
    Quit
  ${EndIf}
  ; The app may have been closed without a quit after an earlier preparation: Windows
  ; was shut down. What that one left serves again.
  Call KiroFindPrepared
  ${If} $KiroNew == ""
    Call KiroSweep
    Call KiroUnpack
    ${If} $KiroNew == ""
      Push "not prepared: $KiroWhy"
      Call KiroSay
      SetErrorLevel 2
      ${If} $KiroWhy == "space"
        SetErrorLevel 5
      ${EndIf}
      Quit
    ${EndIf}
    Call KiroNote
  ${EndIf}
  Push "prepared: $KiroNew"
  Call KiroSay
  ; Defender looks at a file when a program first uses it, and remembers the
  ; answer across the renames. So let the new version's own programs open now what
  ; its first start needs, instead of having that start wait 3 s for it. Neither
  ; line starts the app: the first runs an empty script, the second reads the
  ; list of files a gateway start reads (kiro_crew/boot_prefetch.py).
  System::Call 'kernel32::SetEnvironmentVariableW(w "ELECTRON_RUN_AS_NODE", w "1")'
  nsExec::Exec /TIMEOUT=60000 '"$KiroNew\${APP_EXECUTABLE_FILENAME}" -e 1'
  Pop $0
  ; Its note that the crash handler of the app that started this is gone: the person has quit.
  Delete "$KiroNew\debug.log"
  nsExec::Exec /TIMEOUT=60000 '"$KiroNew\${KIRO_PYTHON}" -I -B -c "from kiro_crew.boot_prefetch import read_all; read_all()"'
  Pop $0
  Push "opened what the first start needs: $0"
  Call KiroSay
  SetErrorLevel 0
  Quit
FunctionEnd

; Move $KiroFrom$R0 to $KiroTo$R0 by renaming it. A folder in which something is
; open cannot be renamed: with $KiroInside set, what is in it moves and the folder
; itself stays. $KiroBlocked names what could not move.
; 0x410: only a folder of the install itself, not a link to one somewhere else.
Function KiroMoveEntry
  Exch $R0
  Push $R1
  Push $R2
  ${If} ${FileExists} "$KiroTo$R0"
    StrCpy $R2 1
  ${Else}
    StrCpy $R2 $KiroInside
    ClearErrors
    Rename "$KiroFrom$R0" "$KiroTo$R0"
    ${IfNot} ${Errors}
      Goto moved
    ${EndIf}
  ${EndIf}
  System::Call 'kernel32::GetFileAttributesW(w "$KiroFrom$R0")i.R1'
  IntOp $R1 $R1 & 0x410
  ${If} $R2 = 0
  ${OrIf} $R1 <> 0x10
    StrCpy $KiroBlocked "$KiroFrom$R0"
    Goto moved
  ${EndIf}
  CreateDirectory "$KiroTo$R0"
  FindFirst $R1 $R2 "$KiroFrom$R0\*.*"
  ${DoWhile} $R2 != ""
    ${If} $R2 != "."
    ${AndIf} $R2 != ".."
      Push "$R0\$R2"
      Call KiroMoveEntry
      ${If} $KiroBlocked != ""
        ${ExitDo}
      ${EndIf}
    ${EndIf}
    FindNext $R1 $R2
  ${Loop}
  FindClose $R1
  RMDir "$KiroFrom$R0"
  moved:
  Pop $R2
  Pop $R1
  Pop $R0
FunctionEnd

; Everything in $KiroFrom except our own folders. What an open file can block goes
; first, while nothing else has moved.
Function KiroMoveAll
  Push $R1
  Push $R2
  Push $R3
  StrCpy $KiroBlocked ""
  ${If} ${FileExists} "$KiroFrom\resources\*.*"
    Push "\resources"
    Call KiroMoveEntry
  ${EndIf}
  FindFirst $R1 $R2 "$KiroFrom\*.*"
  ${DoWhile} $R2 != ""
    ${If} $KiroBlocked != ""
      ${ExitDo}
    ${EndIf}
    StrCpy $R3 $R2 1
    ${If} $R3 != "."
      Push "\$R2"
      Call KiroMoveEntry
    ${EndIf}
    FindNext $R1 $R2
  ${Loop}
  FindClose $R1
  Pop $R3
  Pop $R2
  Pop $R1
FunctionEnd

; The install goes to $KiroOld and $KiroNew becomes the install. When anything is
; in the way, everything goes back at once and the next try comes 500 ms later,
; so the old version is whole while this waits. The error flag says that 10 s of
; tries were not enough; $KiroWhy then names the file. The clock ends the tries, not their
; number: one takes longer the more programs the computer runs (KiroPrograms).
Function KiroSwitch
  Push $0
  Push $1
  Push $2
  Call KiroFreshFolder
  Pop $KiroOld
  StrCpy $KiroInside 0
  StrCpy $KiroWhy "$INSTDIR"
  StrCpy $0 0
  System::Call 'kernel32::GetTickCount()i.r2'
  ${Do}
    ${If} $KiroOld == ""
      ${ExitDo}
    ${EndIf}
    IntOp $0 $0 + 1
    ${If} $0 = 3
      StrCpy $KiroInside 1
    ${EndIf}
    !insertmacro KiroMoveAll "$INSTDIR" "$KiroOld"
    StrCpy $KiroWhy $KiroBlocked
    ${If} $KiroBlocked == ""
      !insertmacro KiroMoveAll "$KiroNew" "$INSTDIR"
      ${If} $KiroBlocked == ""
        StrCpy $KiroStuck "" ; a whole version is in place
        StrCpy $KiroGone ""
        Push "switched at try $0"
        Call KiroSay
        RMDir "$KiroNew"
        ClearErrors
        Goto switched
      ${EndIf}
      StrCpy $KiroWhy $KiroBlocked
      !insertmacro KiroMoveBack "$INSTDIR" "$KiroNew"
    ${Else}
      StrCpy $KiroBlocked ""
    ${EndIf}
    ${If} $KiroBlocked == ""
      !insertmacro KiroMoveBack "$KiroOld" "$INSTDIR"
    ${EndIf}
    Push $INSTDIR
    Push 0x400 ; a program of the app that has ended can still hold the file
    Call KiroPrograms
    Pop $1
    ${If} $KiroBlocked != ""
      ; Not even the way back is free, so both versions are spread over two folders.
      ; $KiroWhy = $KiroBlocked tells KiroNotInstalled.
      StrCpy $KiroWhy $KiroBlocked
      ${If} $KiroStuck == ""
        StrCpy $KiroStuck $KiroOld
      ${Else}
        StrCpy $KiroStuck "?"
      ${EndIf}
      Push "$KiroNew"
      Call KiroRemove
      StrCpy $KiroNew ""
      ${ExitDo}
    ${EndIf}
    System::Call 'kernel32::GetTickCount()i.r1'
    IntOp $1 $1 - $2
    ${If} $1 >= 10000
      ${ExitDo}
    ${EndIf}
    Sleep 500
  ${Loop}
  RMDir "$KiroOld"
  SetErrors
  switched:
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

; The end of an update, without a finish page; the exit code is set. The app comes
; back when the quit asked for that, or when this run ended one that a person had just
; opened. It then deletes what is left over once its start is over (win-prepare.js). It cannot
; do that below Program Files, and nothing else can when it does not start.
Function KiroEndUpdate
  HideWindow
  ${If} $KiroReopen == 1
    Call StartApp
    ${If} $installMode != "all"
      Quit
    ${EndIf}
    Sleep 20000 ; the app starts first
  ${EndIf}
  Call KiroSweep
  Quit
FunctionEnd

; A person opened the app while this update unpacked, and may work in it by now. It is
; not ended: the new version stays where it is, and the next quit's update only
; switches to it. One for all users unpacks again then (KiroFindPrepared).
Function KiroLeave
  Push "not installed: the app was opened again"
  Call KiroSay
  SetErrorLevel 2
  ${If} $installMode == "all"
    StrCpy $KiroReopen 0
    Call KiroEndUpdate
  ${EndIf}
  HideWindow
  Call KiroNote
  Quit
FunctionEnd

; The new version is not in and the old one is in place. An update says why (KiroSayWhy)
; and ends. Anyone else may try again: returns for that.
Function KiroNotInstalled
  Push "not installed: $KiroWhy"
  Call KiroSay
  ${If} $KiroBlocked != ""
  ${AndIf} $KiroWhy == $KiroBlocked
    ; Stuck half way. Unpack once more: the files that were in the way stay behind in
    ; their folders, so they do not stop the next switch.
    Return
  ${EndIf}
  ${If} $KiroStuck != ""
    ; Nor did another new version get in. The file that blocked the way back may be free by
    ; now: then the old version is whole again.
    StrCpy $KiroBlocked $KiroStuck
    ${If} ${FileExists} "$KiroStuck\*.*"
      StrCpy $KiroInside 1
      !insertmacro KiroMoveBack "$KiroStuck" "$INSTDIR"
    ${EndIf}
    ${If} $KiroBlocked == ""
      Push "the old version is back"
      Call KiroSay
      RMDir "$KiroStuck"
      StrCpy $KiroStuck ""
    ${ElseIf} $KiroWhy == "space"
      ; It cannot come back, and its folder has the room the new version needs. No app
      ; starts until one of them is in, so the folder goes (KiroUnpack) for one more try.
      StrCpy $KiroStuck ""
      StrCpy $KiroGone 1
      Return
    ${EndIf}
  ${EndIf}
  StrCpy $0 2
  ${If} $KiroWhy == "space"
    StrCpy $0 5
    StrCpy $1 "$(^SpaceRequired)${KIRO_NEED_MB} MB$\r$\n$(^SpaceAvailable)$KiroHas MB"
  ${ElseIf} $KiroWhy == "path"
    StrCpy $1 "$(KiroPathTooLong)$\r$\n$INSTDIR"
    ${If} ${FileExists} "$INSTDIR\${APP_EXECUTABLE_FILENAME}"
      StrCpy $1 "$1$\r$\n$\r$\n$(KiroInstallAgain)" ; into the shorter default folder
    ${EndIf}
  ${ElseIf} $KiroWhy == "files"
    StrCpy $1 "$(^CantWrite)$INSTDIR$\r$\n$\r$\n$(KiroTryAgain)"
  ${Else}
    StrCpy $1 "$(^CantWrite)$KiroWhy$\r$\n$\r$\n$(KiroTryAgain)"
  ${EndIf}
  ${If} $KiroVisibleUpdate == 1
    ${If} $installMode != "all"
      ; The app can be opened while the box is there, and prepare the next try. That waits
      ; until this run has deleted what it leaves.
      Call KiroTakeTurn
    ${EndIf}
    Call KiroSayWhy
    SetErrorLevel $0
    ${If} $KiroStuck == ""
    ${AndIf} $KiroGone == ""
      Call KiroEndUpdate
    ${EndIf}
    ; Stuck half way, and no second new version either. Start and delete nothing:
    ; the next run of an installer puts a whole version in place.
    Quit
  ${EndIf}
  ${If} $KiroWhy == "path"
    MessageBox MB_OK|MB_ICONEXCLAMATION "$1" /SD IDOK ; no other try would find a shorter one
  ${Else}
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$1" /SD IDCANCEL IDRETRY again
  ${EndIf}
  ${If} $KiroStuck == ""
    Call KiroSweep
    RMDir "$INSTDIR"
  ${EndIf}
  SetErrorLevel $0
  Quit
  again:
FunctionEnd

; Remove the person's own install, whose place one for all users in $INSTDIR has taken. The
; person can write into the folder of their own one, so what lies there never runs with
; administrator rights: this runs in the process without them that waits for the elevated
; one (KiroAsPerson). When Setup was started with them there is no such process, and the
; own install stays.
Function KiroRemoveOwnInstall
  ReadRegStr $0 HKCU "${INSTALL_REGISTRY_KEY}" InstallLocation
  StrLen $1 "$0\"
  StrCpy $1 "$INSTDIR\" $1
  ${If} $1 == "$0\"
    ; Its uninstaller deletes its whole folder, and the new install lies in that one. So
    ; only its registration and its shortcuts go.
    DeleteRegKey HKCU "${UNINSTALL_REGISTRY_KEY}"
    DeleteRegKey HKCU "${INSTALL_REGISTRY_KEY}"
    SetShellVarContext current
    Delete "$DESKTOP\${SHORTCUT_NAME}.lnk"
    Delete "$SMPROGRAMS\${SHORTCUT_NAME}.lnk"
    SetShellVarContext all
  ${ElseIf} ${FileExists} "$0\${UNINSTALL_FILENAME}"
  ${AndIfNot} ${UAC_IsAdmin}
    ; Its own uninstaller, as the person would run it, so that its shortcuts go too. The
    ; template would run it as an update does: that keeps the shortcuts, moves every
    ; file before it deletes them, and gives up at a path that is too long to move.
    ; It also deletes the updater's folder, and follows a folder link in there. So that
    ; folder goes first, without what a link leads to.
    ReadEnvStr $1 LOCALAPPDATA
    Push "$1\${APP_PACKAGE_NAME}-updater"
    Call KiroRemove
    SetOutPath "$TEMP" ; .onInit works in the folder that is to go
    ; From a copy, because with _?=, which makes it wait for the end, it cannot delete itself.
    CopyFiles /SILENT "$0\${UNINSTALL_FILENAME}" "$PLUGINSDIR\old-uninstaller.exe"
    ExecWait '"$PLUGINSDIR\old-uninstaller.exe" /S /currentuser _?=$0'
  ${EndIf}
FunctionEnd

; At the end of an install for all users: say that the person's own install is still there,
; whatever the reason. Its registration is the last thing its uninstaller deletes.
Function KiroSayOwnInstall
  ReadRegStr $0 HKCU "${INSTALL_REGISTRY_KEY}" InstallLocation
  ${If} ${FileExists} "$0\${UNINSTALL_FILENAME}"
  ${OrIf} ${FileExists} "$0\${APP_EXECUTABLE_FILENAME}"
    MessageBox MB_OK|MB_ICONEXCLAMATION|MB_TOPMOST "$(KiroOwnInstallStays)$\r$\n$\r$\n$0" /SD IDOK
  ${EndIf}
FunctionEnd
!macroend

; In .onInit before the one-installer mutex: a preparation is not an install, and
; the installer a quit starts must not find itself locked out by it (it waits for it:
; KiroTakeTurn).
!macro preInit
  !ifndef BUILD_UNINSTALLER
    ${StdUtils.TestParameter} $0 "prepare"
    ${If} $0 == "true"
      Call KiroPrepare
    ${EndIf}
  !endif
!macroend

; Call a function of ours in the process without administrator rights that waits for this
; elevated one, or here when there is none.
!macro KiroAsPerson FUNCTION
  ${If} ${UAC_IsInnerInstance}
    Push $INSTDIR ; nothing comes back from a process without those rights
    !insertmacro UAC_AsUser_Call Function ${FUNCTION} ${UAC_SYNCINSTDIR}
    Pop $INSTDIR
  ${Else}
    Call ${FUNCTION}
  ${EndIf}
!macroend

; Replaces the template's "run the old uninstaller, then install the files".
!macro customReplaceInstall
  ; The template runs customCheckAppRunning only in the process a person started,
  ; never in the elevated one.
  ${If} ${UAC_IsInnerInstance}
    !insertmacro KiroBeginInstall
  ${EndIf}
  ; Before the switch, which takes a copy nested in this install away with the old version.
  !insertmacro KiroFindSiblings
  ; The scope, and with it the folder, can have changed since .onInit looked.
  StrCpy $0 $KiroNew -1
  ${If} $0 != "$INSTDIR\."
  ${OrIf} $installMode == "all"
    StrCpy $KiroNew ""
  ${EndIf}
  ${If} $KiroNew != ""
    ; Since .onInit counted its files, a preparation can have put another build into that
    ; folder. It deletes the note before it writes, and notes its own build once that is
    ; complete. None can from here on: the turn is this run's until it ends. A wait for the
    ; turn can take minutes, in which a virus scanner can take any file, so all of them are
    ; counted again then. Without one .onInit was a moment ago: the count takes 0.6 s, and
    ; the person waits for the app.
    Call KiroTakeTurn
    ReadRegStr $0 HKCU "${INSTALL_REGISTRY_KEY}\Prepared" Build
    ${If} $KiroWaited = 1
      Call KiroFindPrepared
    ${ElseIf} $0 != "${APP_64_HASH}"
    ${OrIfNot} ${FileExists} "$KiroNew\${APP_EXECUTABLE_FILENAME}"
    ${OrIfNot} ${FileExists} "$KiroNew\${KIRO_PYTHON}"
      StrCpy $KiroNew ""
    ${EndIf}
  ${EndIf}
  KiroReplace:
  ${If} $KiroNew != ""
    ; The app has just quit, and gets 3 s to end. One that a person opens in these
    ; seconds comes back as the new version.
    Push 20
    Call KiroEndPrograms
    Pop $0
    ${If} $KiroOpened = 1
      StrCpy $KiroReopen 1
      StrCpy $KiroBehind "" ; the person looks for it
    ${EndIf}
  ${Else}
    ${If} $installMode != "all"
      ; The app may still be preparing a version when the person quits it, and it can be
      ; opened and prepare one while this run is here: that would delete what this unpacks.
      Call KiroTakeTurn
    ${EndIf}
    ${If} $KiroVisibleUpdate == 1
      Call KiroFindPrepared
    ${EndIf}
    ${If} $KiroNew == ""
      Call KiroUnpack
      ${If} $KiroNew != ""
        ; Before the look at what runs, which has to be the last thing before the switch. A
        ; version the app has prepared is on the disk already, so the person waits for this
        ; only here: in a first install, a run by hand, and one update from before --prepare.
        Call KiroToDisk
      ${EndIf}
    ${EndIf}
    ${If} $KiroNew != ""
      ${If} $KiroVisibleUpdate == 1
        Push $INSTDIR
        Push 0
        Call KiroPrograms
        Pop $0
        ${If} $KiroOpened = 1
        ${AndIf} $KiroStuck == ""
          Call KiroLeave
        ${EndIf}
        Push 0
        Call KiroEndPrograms
        Pop $0
      ${Else}
        ; Asked again, for what was opened since the first time.
        Call KiroCloseApp
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${If} $KiroNew != ""
  ${AndIfNot} ${FileExists} "$KiroNew\${APP_EXECUTABLE_FILENAME}"
    ; An app that was open for minutes meanwhile has cleaned up (win-prepare.js).
    StrCpy $KiroNew ""
    Goto KiroReplace
  ${EndIf}
  ClearErrors
  ${If} $KiroNew == ""
    SetErrors
  ${Else}
    Call KiroSwitch
  ${EndIf}
  ${If} ${Errors}
    Call KiroNotInstalled
    Goto KiroReplace
  ${EndIf}
  SetOutPath $INSTDIR
  DeleteRegKey HKCU "${INSTALL_REGISTRY_KEY}\Prepared"
  ; The next update's differential download reads this installer from the app's
  ; cache. The app's own download gets a second name there: it cannot be moved, a
  ; running installer holds its file open. A file a person started is copied,
  ; because the installers from before this one write into the file they find there.
  ; An install for all users writes nothing there, as in KiroSay: its app does it
  ; (win-prepare.js, keepForNextDownload).
  ${If} $installMode != "all"
    ReadEnvStr $0 LOCALAPPDATA
    StrCpy $1 0
    ${If} $EXEDIR == "$0\${APP_PACKAGE_NAME}-updater\pending"
      Delete "$0\${APP_INSTALLER_STORE_FILE}"
      System::Call 'kernel32::CreateHardLinkW(w "$0\${APP_INSTALLER_STORE_FILE}", w "$EXEPATH", p 0)i.r1'
    ${EndIf}
    ${If} $1 = 0
      !insertmacro copyFile "$EXEPATH" "$0\${APP_INSTALLER_STORE_FILE}"
    ${EndIf}
  ${EndIf}
  ClearErrors
  ; An all-users install takes the place of a per-user one. An update removes nothing.
  ${If} $installMode == "all"
  ${AndIf} $KiroVisibleUpdate != 1
    !insertmacro KiroAsPerson KiroRemoveOwnInstall
    ClearErrors
  ${EndIf}
!macroend
