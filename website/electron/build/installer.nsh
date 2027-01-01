; Custom NSIS include, auto-discovered by electron-builder as
; <buildResourcesDir>/installer.nsh (NsisTarget.computeCommonInstallerScriptHeader
; resolves it via packager.getResource). Its macros are inserted into the
; generated script; nothing here runs unless the macro name matches a hook the
; template inserts.
;
; Keep the assisted flow on electron-builder's native MUI pages. Page boundaries
; use one short top-level Win32 cross-fade, but extraction stays on the native
; progress page: no timer-driven bitmap swaps or Sleep calls can stall its UI
; thread. Fresh installs retain the native finish page. Updates skip every
; decision page and close by themselves. One that was unpacked beside the running
; app shows no window unless it cannot go in; any other shows the progress page while
; it unpacks.
;
; SCOPE: outside the install directory, exactly one directory -- the
; electron-updater cache under $LOCALAPPDATA, which the generated uninstaller
; cannot reach (it only ever clears $APPDATA).
;
; DELETING A DIRECTORY ANOTHER INSTALL MIGHT OWN IS THE HAZARD HERE, so the only
; path removed is one derived from THIS build's own package name. Nothing is
; removed by a hardcoded historical name: the pre-rename directories were shared
; by every channel, so an uninstall of one channel would have destroyed another
; channel's pending update download, its differential baseline, and its window
; state. Orphaned bytes are a cost; reaching into a live install is a defect.
;
; The Kiro Crew data home (~/.kiro/crew) is deliberately NOT touched: it holds
; sessions, memory and the database, is outside the install tree, and survives an
; uninstall by design (`nsis.deleteAppDataOnUninstall` stays false for the same
; reason). Neither is another product's data, e.g. %LOCALAPPDATA%\Kiro-Cli, which
; has its own installer.

!include LogicLib.nsh
!include FileFunc.nsh
!include x64.nsh

!define KIRO_RUN_KEY "Software\Microsoft\Windows\CurrentVersion\Run"
!define KIRO_FILE_ATTRIBUTE_DIRECTORY 0x10
!define KIRO_INVALID_FILE_ATTRIBUTES -1
!define KIRO_SPI_GETCLIENTAREAANIMATION 0x1042
!define KIRO_WM_SETTEXT 0x000C
!define KIRO_SW_HIDE 0
!define KIRO_SW_SHOW 5
!define KIRO_AW_HIDE 0x00010000
!define KIRO_AW_ACTIVATE 0x00020000
!define KIRO_AW_BLEND 0x00080000
!define KIRO_FADE_IN_MS 180
!define KIRO_FADE_OUT_MS 120
; RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN | RDW_UPDATENOW
!define KIRO_RDW_REPAINT 0x185

; What marks an install that something else placed and updates: a file, or any
; other entry, of this name beside the app. The app's own updater stands down for it
; (readExternallyManaged in auto-update.js), and the runs that only the app starts,
; --updated and --prepare, change nothing there. Any other run is a person's or the
; packager's own, and installs there.
!define KIRO_MANAGED_MARKER "resources\EXTERNALLY-MANAGED"

!include "installer-switch.nsh"

; electron-builder ships these 26 installer languages by default. Keep the
; update-only progress contract in the same language as the native MUI chrome.
LangString KiroUpdateProgress 1033 "This can take several minutes."
LangString KiroUpdateProgress 1031 "Dies kann mehrere Minuten dauern."
LangString KiroUpdateProgress 1036 "Cela peut prendre plusieurs minutes."
LangString KiroUpdateProgress 3082 "Esto puede tardar varios minutos."
LangString KiroUpdateProgress 2052 "这可能需要几分钟。"
LangString KiroUpdateProgress 1028 "這可能需要幾分鐘。"
LangString KiroUpdateProgress 1041 "数分かかる場合があります。"
LangString KiroUpdateProgress 1042 "몇 분이 걸릴 수 있습니다."
LangString KiroUpdateProgress 1040 "L'operazione può richiedere alcuni minuti."
LangString KiroUpdateProgress 1043 "Dit kan enkele minuten duren."
LangString KiroUpdateProgress 1030 "Dette kan tage flere minutter."
LangString KiroUpdateProgress 1053 "Det här kan ta flera minuter."
LangString KiroUpdateProgress 1044 "Dette kan ta flere minutter."
LangString KiroUpdateProgress 1035 "Tämä voi kestää useita minuutteja."
LangString KiroUpdateProgress 1049 "Это может занять несколько минут."
LangString KiroUpdateProgress 2070 "Isto pode demorar vários minutos."
LangString KiroUpdateProgress 1046 "Isto pode demorar vários minutos."
LangString KiroUpdateProgress 1045 "Może to potrwać kilka minut."
LangString KiroUpdateProgress 1058 "Це може тривати кілька хвилин."
LangString KiroUpdateProgress 1029 "Může to trvat několik minut."
LangString KiroUpdateProgress 1051 "Môže to trvať niekoľko minút."
LangString KiroUpdateProgress 1038 "Ez több percet is igénybe vehet."
LangString KiroUpdateProgress 1025 "قد يستغرق هذا عدة دقائق."
LangString KiroUpdateProgress 1055 "Bu işlem birkaç dakika sürebilir."
LangString KiroUpdateProgress 1054 "อาจใช้เวลาหลายนาที"
LangString KiroUpdateProgress 1066 "Quá trình này có thể mất vài phút."

; Why a new version did not go in, and what a person can do about it (KiroNotInstalled).
; The rest of that box is NSIS's own text.
LangString KiroNotUpdated 1033 "Kiro Crew was not updated."
LangString KiroNotUpdated 1031 "Kiro Crew wurde nicht aktualisiert."
LangString KiroNotUpdated 1036 "Kiro Crew n'a pas été mis à jour."
LangString KiroNotUpdated 3082 "Kiro Crew no se ha actualizado."
LangString KiroNotUpdated 2052 "Kiro Crew 未更新。"
LangString KiroNotUpdated 1028 "Kiro Crew 未更新。"
LangString KiroNotUpdated 1041 "Kiro Crew は更新されませんでした。"
LangString KiroNotUpdated 1042 "Kiro Crew가 업데이트되지 않았습니다."
LangString KiroNotUpdated 1040 "Kiro Crew non è stato aggiornato."
LangString KiroNotUpdated 1043 "Kiro Crew is niet bijgewerkt."
LangString KiroNotUpdated 1030 "Kiro Crew blev ikke opdateret."
LangString KiroNotUpdated 1053 "Kiro Crew uppdaterades inte."
LangString KiroNotUpdated 1044 "Kiro Crew ble ikke oppdatert."
LangString KiroNotUpdated 1035 "Kiro Crew ei päivittynyt."
LangString KiroNotUpdated 1049 "Приложение Kiro Crew не обновлено."
LangString KiroNotUpdated 2070 "Kiro Crew não foi atualizado."
LangString KiroNotUpdated 1046 "Kiro Crew não foi atualizado."
LangString KiroNotUpdated 1045 "Nie zaktualizowano aplikacji Kiro Crew."
LangString KiroNotUpdated 1058 "Програму Kiro Crew не оновлено."
LangString KiroNotUpdated 1029 "Aplikace Kiro Crew nebyla aktualizována."
LangString KiroNotUpdated 1051 "Aplikácia Kiro Crew nebola aktualizovaná."
LangString KiroNotUpdated 1038 "A Kiro Crew nem frissült."
LangString KiroNotUpdated 1025 "لم يتم تحديث Kiro Crew."
LangString KiroNotUpdated 1055 "Kiro Crew güncellenmedi."
LangString KiroNotUpdated 1054 "Kiro Crew ไม่ได้รับการอัปเดต"
LangString KiroNotUpdated 1066 "Kiro Crew chưa được cập nhật."

LangString KiroPathTooLong 1033 "The path of the install folder is too long:"
LangString KiroPathTooLong 1031 "Der Pfad des Installationsordners ist zu lang:"
LangString KiroPathTooLong 1036 "Le chemin du dossier d'installation est trop long :"
LangString KiroPathTooLong 3082 "La ruta de la carpeta de instalación es demasiado larga:"
LangString KiroPathTooLong 2052 "安装文件夹的路径太长："
LangString KiroPathTooLong 1028 "安裝資料夾的路徑太長："
LangString KiroPathTooLong 1041 "インストール先フォルダーのパスが長すぎます:"
LangString KiroPathTooLong 1042 "설치 폴더의 경로가 너무 깁니다:"
LangString KiroPathTooLong 1040 "Il percorso della cartella di installazione è troppo lungo:"
LangString KiroPathTooLong 1043 "Het pad van de installatiemap is te lang:"
LangString KiroPathTooLong 1030 "Stien til installationsmappen er for lang:"
LangString KiroPathTooLong 1053 "Sökvägen till installationsmappen är för lång:"
LangString KiroPathTooLong 1044 "Banen til installasjonsmappen er for lang:"
LangString KiroPathTooLong 1035 "Asennuskansion polku on liian pitkä:"
LangString KiroPathTooLong 1049 "Путь к папке установки слишком длинный:"
LangString KiroPathTooLong 2070 "O caminho da pasta de instalação é demasiado longo:"
LangString KiroPathTooLong 1046 "O caminho da pasta de instalação é longo demais:"
LangString KiroPathTooLong 1045 "Ścieżka folderu instalacji jest za długa:"
LangString KiroPathTooLong 1058 "Шлях до папки встановлення надто довгий:"
LangString KiroPathTooLong 1029 "Cesta ke složce instalace je příliš dlouhá:"
LangString KiroPathTooLong 1051 "Cesta k priečinku inštalácie je príliš dlhá:"
LangString KiroPathTooLong 1038 "A telepítési mappa elérési útja túl hosszú:"
LangString KiroPathTooLong 1025 "مسار مجلد التثبيت طويل جدًا:"
LangString KiroPathTooLong 1055 "Kurulum klasörünün yolu çok uzun:"
LangString KiroPathTooLong 1054 "เส้นทางของโฟลเดอร์ติดตั้งยาวเกินไป:"
LangString KiroPathTooLong 1066 "Đường dẫn của thư mục cài đặt quá dài:"

LangString KiroInstallAgain 1033 "Uninstall Kiro Crew, then install it again. Your sessions and settings are kept."
LangString KiroInstallAgain 1031 "Deinstallieren Sie Kiro Crew und installieren Sie es dann erneut. Ihre Sitzungen und Einstellungen bleiben erhalten."
LangString KiroInstallAgain 1036 "Désinstallez Kiro Crew, puis réinstallez-le. Vos sessions et paramètres sont conservés."
LangString KiroInstallAgain 3082 "Desinstala Kiro Crew y vuelve a instalarlo. Tus sesiones y tu configuración se conservan."
LangString KiroInstallAgain 2052 "请卸载 Kiro Crew，然后重新安装。您的会话和设置会保留。"
LangString KiroInstallAgain 1028 "請解除安裝 Kiro Crew，然後重新安裝。您的工作階段與設定會保留。"
LangString KiroInstallAgain 1041 "Kiro Crew をアンインストールしてから、もう一度インストールしてください。セッションと設定は保持されます。"
LangString KiroInstallAgain 1042 "Kiro Crew를 제거한 다음 다시 설치하세요. 세션과 설정은 유지됩니다."
LangString KiroInstallAgain 1040 "Disinstalla Kiro Crew e poi installalo di nuovo. Le sessioni e le impostazioni vengono mantenute."
LangString KiroInstallAgain 1043 "Verwijder Kiro Crew en installeer het daarna opnieuw. Uw sessies en instellingen blijven behouden."
LangString KiroInstallAgain 1030 "Afinstaller Kiro Crew, og installer det derefter igen. Dine sessioner og indstillinger bevares."
LangString KiroInstallAgain 1053 "Avinstallera Kiro Crew och installera det sedan igen. Dina sessioner och inställningar behålls."
LangString KiroInstallAgain 1044 "Avinstaller Kiro Crew, og installer det deretter på nytt. Øktene og innstillingene dine beholdes."
LangString KiroInstallAgain 1035 "Poista Kiro Crew ja asenna se sitten uudelleen. Istuntosi ja asetuksesi säilyvät."
LangString KiroInstallAgain 1049 "Удалите Kiro Crew, а затем установите снова. Ваши сеансы и настройки сохранятся."
LangString KiroInstallAgain 2070 "Desinstale o Kiro Crew e volte a instalá-lo. As suas sessões e definições são mantidas."
LangString KiroInstallAgain 1046 "Desinstale o Kiro Crew e instale-o novamente. Suas sessões e configurações são mantidas."
LangString KiroInstallAgain 1045 "Odinstaluj Kiro Crew, a następnie zainstaluj ponownie. Twoje sesje i ustawienia zostaną zachowane."
LangString KiroInstallAgain 1058 "Видаліть Kiro Crew, а потім установіть знову. Ваші сеанси й налаштування збережуться."
LangString KiroInstallAgain 1029 "Odinstalujte Kiro Crew a potom ho znovu nainstalujte. Vaše relace a nastavení zůstanou zachovány."
LangString KiroInstallAgain 1051 "Odinštalujte Kiro Crew a potom ho znova nainštalujte. Vaše relácie a nastavenia zostanú zachované."
LangString KiroInstallAgain 1038 "Távolítsa el a Kiro Crew alkalmazást, majd telepítse újra. A munkamenetek és a beállítások megmaradnak."
LangString KiroInstallAgain 1025 "أزل تثبيت Kiro Crew ثم ثبّته مرة أخرى. سيتم الاحتفاظ بجلساتك وإعداداتك."
LangString KiroInstallAgain 1055 "Kiro Crew uygulamasını kaldırın, ardından yeniden yükleyin. Oturumlarınız ve ayarlarınız korunur."
LangString KiroInstallAgain 1054 "ถอนการติดตั้ง Kiro Crew แล้วติดตั้งอีกครั้ง เซสชันและการตั้งค่าของคุณจะยังคงอยู่"
LangString KiroInstallAgain 1066 "Gỡ cài đặt Kiro Crew, rồi cài đặt lại. Phiên làm việc và cài đặt của bạn được giữ lại."

LangString KiroTryAgain 1033 "Close the programs that use it, then try again."
LangString KiroTryAgain 1031 "Schließen Sie die Programme, die darauf zugreifen, und versuchen Sie es dann erneut."
LangString KiroTryAgain 1036 "Fermez les programmes qui l'utilisent, puis réessayez."
LangString KiroTryAgain 3082 "Cierra los programas que lo usan y vuelve a intentarlo."
LangString KiroTryAgain 2052 "请关闭正在使用它的程序，然后重试。"
LangString KiroTryAgain 1028 "請關閉正在使用它的程式，然後再試一次。"
LangString KiroTryAgain 1041 "これを使用しているプログラムを閉じてから、もう一度お試しください。"
LangString KiroTryAgain 1042 "이 항목을 사용하는 프로그램을 닫은 다음 다시 시도하세요."
LangString KiroTryAgain 1040 "Chiudi i programmi che lo usano, quindi riprova."
LangString KiroTryAgain 1043 "Sluit de programma's die dit gebruiken en probeer het opnieuw."
LangString KiroTryAgain 1030 "Luk de programmer, der bruger den, og prøv igen."
LangString KiroTryAgain 1053 "Stäng de program som använder den och försök sedan igen."
LangString KiroTryAgain 1044 "Lukk programmene som bruker den, og prøv på nytt."
LangString KiroTryAgain 1035 "Sulje sitä käyttävät ohjelmat ja yritä sitten uudelleen."
LangString KiroTryAgain 1049 "Закройте программы, которые его используют, и повторите попытку."
LangString KiroTryAgain 2070 "Feche os programas que o utilizam e tente novamente."
LangString KiroTryAgain 1046 "Feche os programas que o utilizam e tente novamente."
LangString KiroTryAgain 1045 "Zamknij programy, które go używają, i spróbuj ponownie."
LangString KiroTryAgain 1058 "Закрийте програми, які його використовують, і спробуйте ще раз."
LangString KiroTryAgain 1029 "Zavřete programy, které ho používají, a zkuste to znovu."
LangString KiroTryAgain 1051 "Zatvorte programy, ktoré ho používajú, a skúste to znova."
LangString KiroTryAgain 1038 "Zárja be az ezt használó programokat, majd próbálja újra."
LangString KiroTryAgain 1025 "أغلق البرامج التي تستخدمه، ثم حاول مرة أخرى."
LangString KiroTryAgain 1055 "Bunu kullanan programları kapatın, ardından yeniden deneyin."
LangString KiroTryAgain 1054 "ปิดโปรแกรมที่ใช้ไฟล์หรือโฟลเดอร์นี้ แล้วลองอีกครั้ง"
LangString KiroTryAgain 1066 "Đóng các chương trình đang dùng mục này, rồi thử lại."

; After an install for all users (KiroSayOwnInstall).
LangString KiroOwnInstallStays 1033 "Your own copy of Kiro Crew is still installed. You can uninstall it in the Windows settings."
LangString KiroOwnInstallStays 1031 "Ihre eigene Kopie von Kiro Crew ist noch installiert. Sie können sie in den Windows-Einstellungen deinstallieren."
LangString KiroOwnInstallStays 1036 "Votre propre copie de Kiro Crew est toujours installée. Vous pouvez la désinstaller dans les paramètres Windows."
LangString KiroOwnInstallStays 3082 "Tu propia copia de Kiro Crew sigue instalada. Puedes desinstalarla en la configuración de Windows."
LangString KiroOwnInstallStays 2052 "您自己的 Kiro Crew 副本仍处于安装状态。您可以在 Windows 设置中卸载它。"
LangString KiroOwnInstallStays 1028 "您自己的 Kiro Crew 副本仍處於安裝狀態。您可以在 Windows 設定中解除安裝。"
LangString KiroOwnInstallStays 1041 "ご自身用の Kiro Crew はインストールされたままです。Windows の設定からアンインストールできます。"
LangString KiroOwnInstallStays 1042 "본인용 Kiro Crew가 아직 설치되어 있습니다. Windows 설정에서 제거할 수 있습니다."
LangString KiroOwnInstallStays 1040 "La tua copia personale di Kiro Crew è ancora installata. Puoi disinstallarla nelle impostazioni di Windows."
LangString KiroOwnInstallStays 1043 "Uw eigen exemplaar van Kiro Crew is nog geïnstalleerd. U kunt het verwijderen in de Windows-instellingen."
LangString KiroOwnInstallStays 1030 "Din egen kopi af Kiro Crew er stadig installeret. Du kan afinstallere den i Windows-indstillingerne."
LangString KiroOwnInstallStays 1053 "Din egen kopia av Kiro Crew är fortfarande installerad. Du kan avinstallera den i Windows-inställningarna."
LangString KiroOwnInstallStays 1044 "Din egen kopi av Kiro Crew er fortsatt installert. Du kan avinstallere den i Windows-innstillingene."
LangString KiroOwnInstallStays 1035 "Oma Kiro Crew -kopiosi on edelleen asennettuna. Voit poistaa sen Windowsin asetuksissa."
LangString KiroOwnInstallStays 1049 "Ваша собственная копия Kiro Crew всё ещё установлена. Её можно удалить в параметрах Windows."
LangString KiroOwnInstallStays 2070 "A sua própria cópia do Kiro Crew continua instalada. Pode desinstalá-la nas definições do Windows."
LangString KiroOwnInstallStays 1046 "Sua própria cópia do Kiro Crew continua instalada. Você pode desinstalá-la nas configurações do Windows."
LangString KiroOwnInstallStays 1045 "Twoja własna kopia Kiro Crew jest nadal zainstalowana. Możesz ją odinstalować w ustawieniach systemu Windows."
LangString KiroOwnInstallStays 1058 "Вашу власну копію Kiro Crew досі встановлено. Її можна видалити в параметрах Windows."
LangString KiroOwnInstallStays 1029 "Vaše vlastní kopie Kiro Crew je stále nainstalovaná. Můžete ji odinstalovat v nastavení Windows."
LangString KiroOwnInstallStays 1051 "Vaša vlastná kópia Kiro Crew je stále nainštalovaná. Môžete ju odinštalovať v nastaveniach systému Windows."
LangString KiroOwnInstallStays 1038 "Az Ön saját Kiro Crew-példánya továbbra is telepítve van. A Windows beállításaiban távolíthatja el."
LangString KiroOwnInstallStays 1025 "لا تزال نسختك الخاصة من Kiro Crew مثبّتة. يمكنك إزالة تثبيتها من إعدادات Windows."
LangString KiroOwnInstallStays 1055 "Kendi Kiro Crew kopyanız hâlâ yüklü. Windows ayarlarından kaldırabilirsiniz."
LangString KiroOwnInstallStays 1054 "Kiro Crew ที่ติดตั้งไว้สำหรับคุณคนเดียวยังอยู่ คุณถอนการติดตั้งได้ในการตั้งค่า Windows"
LangString KiroOwnInstallStays 1066 "Bản Kiro Crew của riêng bạn vẫn được cài đặt. Bạn có thể gỡ cài đặt bản đó trong phần cài đặt Windows."

!ifndef BUILD_UNINSTALLER

Var KiroInstallDir
Var KiroHasPerUserInstallation
Var KiroHasPerMachineInstallation
Var KiroScope
Var KiroAnimationsEnabled
Var KiroWindowVisible
Var KiroVisibleUpdate
; What the app is told when this installer starts it after a plain quit: nobody waits for it,
; so it opens behind the other windows (opened-behind.js). "" when it opens in front.
Var KiroBehind
; The app executable's filename, carried as a VARIABLE rather than referenced as
; ${APP_EXECUTABLE_FILENAME} where it is used. That define comes from the
; template's common.nsh, which is included AFTER this file, so a Function body --
; compiled at !include time -- cannot see it: NSIS emits `warning 6000: unknown
; variable/constant "{APP_EXECUTABLE_FILENAME}"` and silently drops it, which
; would reduce an ownership test to a bare directory path. A !macro body is
; expanded at its !insertmacro site and CAN see it, so customInit assigns this
; variable and the Function reads it. (${APP_FILENAME} is fine at include time --
; it comes from the generated header, not common.nsh.)
Var KiroAppExeName
; Bifurcation evidence for the shortcut heal in customInstall: whether a
; sibling install root (the shape the former collision-nesting produced)
; physically exists beside the root this update writes.
Var KiroStaleSibling
Var KiroStaleSiblingProbe

; The fade operates on the top-level dialog, the only window type for which
; AW_BLEND is supported. It runs once per page boundary and leaves the native
; extraction page untouched while files are being installed.
Function KiroDetectAnimations
  Push $0
  Push $1
  StrCpy $KiroAnimationsEnabled 1
  System::Call "user32::SystemParametersInfoW(i ${KIRO_SPI_GETCLIENTAREAANIMATION}, i 0, *i .r0, i 0)i.r1"
  ${If} $1 != 0
    StrCpy $KiroAnimationsEnabled $0
  ${EndIf}
  Pop $1
  Pop $0
FunctionEnd

Function KiroFadeInPage
  ${If} ${Silent}
    Return
  ${EndIf}
  ${If} $KiroAnimationsEnabled == 0
    ShowWindow $HWNDPARENT ${KIRO_SW_SHOW}
    StrCpy $KiroWindowVisible 1
    Return
  ${EndIf}

  Push $0
  IntOp $0 ${KIRO_AW_ACTIVATE} | ${KIRO_AW_BLEND}
  ShowWindow $HWNDPARENT ${KIRO_SW_HIDE}
  System::Call "user32::AnimateWindow(p $HWNDPARENT, i ${KIRO_FADE_IN_MS}, i $0)i.r0"
  ${If} $0 == 0
    ShowWindow $HWNDPARENT ${KIRO_SW_SHOW}
  ${EndIf}
  ; The blend shows a WM_PRINT capture, which draws MUI's divider line through
  ; the version text; end on the window's own paint so the text sits above it.
  System::Call "user32::RedrawWindow(p $HWNDPARENT, p 0, p 0, i ${KIRO_RDW_REPAINT})"
  StrCpy $KiroWindowVisible 1
  Pop $0
FunctionEnd

Function KiroFadeOutPage
  ${If} ${Silent}
    Return
  ${EndIf}
  ${If} $KiroAnimationsEnabled == 0
    Return
  ${EndIf}
  ${If} $KiroWindowVisible != 1
    Return
  ${EndIf}

  Push $0
  Push $1
  IntOp $0 ${KIRO_AW_HIDE} | ${KIRO_AW_BLEND}
  System::Call "user32::AnimateWindow(p $HWNDPARENT, i ${KIRO_FADE_OUT_MS}, i $0)i.r1"
  ${If} $1 == 0
    ShowWindow $HWNDPARENT ${KIRO_SW_HIDE}
  ${EndIf}
  StrCpy $KiroWindowVisible 0
  Pop $1
  Pop $0
FunctionEnd

; Cancel closes the wizard without leaving a page, so the normal page callback
; cannot observe it. The GUI lifecycle hook gives that path the same fade-out;
; the visibility guard makes it a no-op after a finish-page leave already hid it.
Function .onGUIEnd
  Call KiroFadeOutPage
FunctionEnd

; electron-builder's generated uninstaller removes $INSTDIR recursively. A
; fresh install must therefore own a directory that did not exist beforehand,
; or one that already holds this app's files. Normalize a /D override to a
; product-name leaf and keep nesting past any other collision. A registered
; install root is kept while it still holds the app, or nothing.
;
; AN UPDATE NEVER RELOCATES THE INSTALL, and that is checked FIRST -- before the
; registry-derived guards below, not through them. electron-updater re-runs this
; installer with `--updated` against an install that by definition already
; exists, so the collision-nesting further down would resolve $INSTDIR to a
; FRESH subdirectory and install the new version beside the running one instead
; of over it. The result is two parallel installs: the update lands in one, the
; shortcuts and the post-install relaunch keep pointing at the other, and the
; stale copy re-discovers the very same update on its next feed check -- an
; update loop the user cannot escape except by launching the new path by hand.
;
; The two guards below cannot carry this, because both are downstream of ONE
; registry value: upstream's initMultiUser reads `InstallLocation` from
; ${INSTALL_REGISTRY_KEY} into $perUserInstallationFolder /
; $perMachineInstallationFolder, and customInit turns those into
; $KiroHasPerUserInstallation / $KiroHasPerMachineInstallation. When that value
; is missing both flags read 0, the guards fall through, and the update nests.
; That is not hypothetical: on a machine that hit this loop the uninstall key
; carried DisplayVersion, UninstallString and DisplayIcon all pointing at the
; real install root while `InstallLocation` itself was absent from it. Note
; which key that observation is about: registryAddInstallInfo writes
; `InstallLocation` under ${INSTALL_REGISTRY_KEY} (Software\<GUID>) and never
; under the Uninstall entry, so an Uninstall entry WITHOUT it is what every
; healthy install looks like, and that reading proves nothing about the value
; initMultiUser actually consults (scripts/smoke-windows-install.ps1 failed its
; first run on the same misread). Whether the install-info key itself was
; missing on that machine is not established -- which is exactly why the update
; path must not depend on it being there.
;
; The guard tests $KiroVisibleUpdate rather than ${isUpdated}, and that is NOT
; interchangeable here. ${isUpdated} expands to a StdUtils::TestParameter plugin
; call, and this is a Function, so its body is compiled when this file is
; !included -- before the generated script runs !addplugindir. Writing
; ${isUpdated} here fails the build at compile time with "Plugin not found,
; cannot call StdUtils::TestParameter". customInit gets away with it because a
; !macro body is only expanded at its !insertmacro site, which is late enough.
; customInit sets $KiroVisibleUpdate from ${isUpdated} before it calls this
; function, and the install-mode page's leave callback runs later still, so the
; variable is populated on both call paths.
;
; The update bypass is NOT unconditional, and must not be made so. `--updated` is
; a command-line flag on a user-runnable installer, so it can arrive alongside
; `/D=<any existing directory>`; an unconditional bypass would then adopt a
; directory this installer never created, record it as the install root, and the
; generated uninstaller -- which removes $INSTDIR recursively -- would delete the
; user's pre-existing contents there on uninstall. So the bypass requires proof
; that the target IS one of our install roots, and the proof is the presence of
; this app's own executable in it, and of what KiroIsOurs asks for, part of which a
; person who deletes the app while it runs does take. Path equality against the
; canonical default is deliberately not used as the test: a path can match while the
; directory belongs to something else, whereas all of it being there cannot. The registry is no
; proof either: a person can delete the app's folder by hand and later keep files of
; their own in one of the same name, so a registered root is held to KiroIsOurs.
;
; $KiroAppExeName, not ${APP_EXECUTABLE_FILENAME}: that define is unavailable at
; !include time, and NSIS drops it with `warning 6000` instead of failing loudly,
; which would silently reduce this test to a bare directory path and let the
; bypass fire for a directory we do not own. See the Var declaration.
;
; What remains covered: the loop this fixes needs an update whose install root is
; already a Kiro Crew install, which is exactly the case the executable check
; admits. An update that cannot prove ownership falls through to the ordinary
; fresh-install ownership path instead of adopting the directory.
;
; $KiroAppExeName is also tested for non-emptiness, BEFORE it is appended.
; FileExists matches a directory as readily as a file, so an empty name collapses
; the ownership proof into `FileExists "$KiroInstallDir\"` -- a bare directory
; test, which is the same "reduce this test to a bare directory path and let the
; bypass fire for a directory we do not own" outcome the Var declaration warns
; about, reached by a different route. That warning covers the
; ${APP_EXECUTABLE_FILENAME} include-time hazard; this covers the variable simply
; never having been assigned, since only customInit assigns it. Without the test,
; every safety property here rests on customInit having run first -- true on both
; call paths today, and not something a page callback inserted ahead of it should
; be able to quietly invalidate. The cost of being wrong is not a failed update:
; the generated uninstaller removes $INSTDIR recursively, so adopting a directory
; we did not create deletes whatever the user already had there.

; Set $0 to 1 when this installer may replace what is in $KiroInstallDir: nothing is
; in it (the template makes /D= itself before customInit runs, with SetOutPath in
; .onInit), or this app is, there or in one of the installer's own folders (.0 to .9,
; KiroUnpack), which stay when an installer is ended. LICENSE.electron.txt and the
; gateway's folder prove it together. No program holds that file open, so whoever deletes
; or uninstalls the app takes it, and a virus scanner leaves it; but every app made with
; Electron has it. The gateway's folder is Kiro Crew's alone. By itself it proves nothing,
; nor do the executable and the uninstaller: a deletion leaves those that run, and a person
; can keep files of their own beside them.
Function KiroIsOurs
  Push $1
  StrCpy $0 1
  ${DirState} "$KiroInstallDir" $1
  ${If} $1 = 1
    StrCpy $0 0
    ${If} ${FileExists} "$KiroInstallDir\LICENSE.electron.txt"
    ${AndIf} ${FileExists} "$KiroInstallDir\${KIRO_BACKEND}\*.*"
      StrCpy $0 1
    ${EndIf}
    ${For} $1 0 9
      ${If} ${FileExists} "$KiroInstallDir\.$1\LICENSE.electron.txt"
      ${AndIf} ${FileExists} "$KiroInstallDir\.$1\${KIRO_BACKEND}\*.*"
        StrCpy $0 1
      ${EndIf}
    ${Next}
  ${EndIf}
  Pop $1
FunctionEnd

Function KiroEnsureAppInstallDir
  ${If} $KiroVisibleUpdate == 1
  ${AndIf} $KiroAppExeName != ""
  ${AndIf} ${FileExists} "$KiroInstallDir\$KiroAppExeName"
  ${AndIf} ${FileExists} "$KiroInstallDir\LICENSE.electron.txt"
  ${AndIf} ${FileExists} "$KiroInstallDir\${KIRO_BACKEND}\*.*"
    Return
  ${EndIf}
  StrCpy $1 $KiroHasPerUserInstallation
  ${If} $KiroScope == "all"
    StrCpy $1 $KiroHasPerMachineInstallation
  ${EndIf}
  ${If} $1 == 1
    Call KiroIsOurs
    ${If} $0 = 1
      Return
    ${EndIf}
  ${EndIf}

  ; Reject a direct file destination or a missing child below a file.
  StrCpy $2 $KiroInstallDir
  KiroCheckExistingInstallParent:
  System::Call 'kernel32::GetFileAttributesW(w "$2")i.r0'
  ${If} $0 != ${KIRO_INVALID_FILE_ATTRIBUTES}
    IntOp $1 $0 & ${KIRO_FILE_ATTRIBUTE_DIRECTORY}
    ${If} $1 == 0
      SetErrors
      Return
    ${EndIf}
    Goto KiroExistingInstallParentReady
  ${EndIf}
  ${GetParent} "$2" $3
  ${If} $3 == ""
  ${OrIf} $3 == $2
    Goto KiroExistingInstallParentReady
  ${EndIf}
  StrCpy $2 $3
  Goto KiroCheckExistingInstallParent

  KiroExistingInstallParentReady:
  ${GetFileName} "$KiroInstallDir" $0
  ${If} $0 != "${APP_FILENAME}"
    StrCpy $KiroInstallDir "$KiroInstallDir\${APP_FILENAME}"
  ${EndIf}

  ; A product-name folder that is ours is no collision: an update by an earlier
  ; installer that was cut short after it had removed the registration leaves one, and
  ; installing over it repairs it instead of nesting a second copy below it.
  KiroCheckFreshInstallDir:
  Call KiroIsOurs
  ${If} $0 <> 1
    StrCpy $KiroInstallDir "$KiroInstallDir\${APP_FILENAME}"
    Goto KiroCheckFreshInstallDir
  ${EndIf}
FunctionEnd

; Updates need progress, not another decision: skip the welcome page while
; preserving the native assisted flow for a first install.
Function KiroWelcomePre
  ${If} $KiroVisibleUpdate == 1
    Abort
  ${EndIf}
FunctionEnd

; A visible update must stay non-interactive while files are being replaced.
; Hide the native Cancel button and reject window-close/Alt+F4 aborts; cancelling
; midway can leave the installed app only partially replaced.
Function KiroInstFilesShow
  Call KiroFadeInPage
  ${If} $KiroVisibleUpdate == 1
    ; The native progress page is the only surface that is guaranteed to remain
    ; visible throughout the handoff. Put the timing contract on that
    ; page itself instead of relying on a toast that Focus Assist may suppress.
    GetDlgItem $0 $HWNDPARENT 1038
    SendMessage $0 ${KIRO_WM_SETTEXT} 0 "STR:$(KiroUpdateProgress)"
    GetDlgItem $0 $HWNDPARENT 2
    EnableWindow $0 0
    ShowWindow $0 ${KIRO_SW_HIDE}
  ${EndIf}
FunctionEnd

; MUI owns .onUserAbort, so use its pre-warning hook instead of replacing the
; generated callback. Returning preserves the normal confirmation on a fresh
; install; Abort suppresses both the warning and the close during an update.
Function KiroAbortPre
  ${If} $KiroVisibleUpdate == 1
    Abort
  ${EndIf}
FunctionEnd
!define MUI_PAGE_FUNCTION_ABORTWARNING KiroAbortPre

; electron-builder exposes the welcome-page macro hook directly. Reinsert the
; same native MUI page with show/leave callbacks so startup and the first Next
; transition do not blink before the rest of the fade sequence begins.
!macro customWelcomePage
  !define MUI_PAGE_CUSTOMFUNCTION_PRE KiroWelcomePre
  !define MUI_PAGE_CUSTOMFUNCTION_SHOW KiroFadeInPage
  !define MUI_PAGE_CUSTOMFUNCTION_LEAVE KiroFadeOutPage
  !insertmacro MUI_PAGE_WELCOME
!macroend

!macro customPageAfterChangeDir
  ; Decide $INSTDIR for the scope in $installMode, and prove that this installer may
  ; replace what is in it: a switch moves everything there out and deletes it. The
  ; template sets $INSTDIR anew, from the registry or from /D=, not only in .onInit
  ; but also on its install-mode page and, in a silent all-users run, as the install
  ; section begins, so this runs after each of them.
  ; Defined inside the installer-only post-directory hook, where the template's
  ; variables exist and none leaks into the separately compiled uninstaller.
  Function KiroSettleInstallDir
    StrCpy $KiroInstallDir $INSTDIR
    ${If} $installMode == "all"
      StrCpy $KiroScope "all"
      ${If} $KiroHasPerMachineInstallation == 1
        StrCpy $KiroInstallDir $perMachineInstallationFolder
      ${EndIf}
    ${Else}
      StrCpy $KiroScope "current"
      ${If} $KiroHasPerUserInstallation == 1
        StrCpy $KiroInstallDir $perUserInstallationFolder
      ${EndIf}
    ${EndIf}
    ClearErrors
    Call KiroEnsureAppInstallDir
    ${If} $KiroVisibleUpdate == 1
    ${AndIf} ${FileExists} "$KiroInstallDir\${KIRO_MANAGED_MARKER}"
    ${OrIf} ${Errors}
      ${IfNot} ${Silent}
        MessageBox MB_OK|MB_ICONSTOP "$(^CantWrite)$KiroInstallDir"
      ${EndIf}
      SetErrorLevel 2
      Quit
    ${EndIf}
    StrCpy $INSTDIR $KiroInstallDir
  FunctionEnd

  Function KiroInstallModeLeave
    Call KiroSettleInstallDir
    Call KiroFadeOutPage
  FunctionEnd

  ; These hooks apply to the immediately following native instfiles page.
  !define MUI_PAGE_CUSTOMFUNCTION_SHOW KiroInstFilesShow
  !define MUI_PAGE_CUSTOMFUNCTION_LEAVE KiroFadeOutPage
!macroend

; Attach the validator to the native install-mode page's own leave callback.
; It therefore runs after the scope macro resets $INSTDIR without adding a page
; or changing the native Install button into a misleading Next button.
!macro customInstallMode
  !ifndef BUILD_UNINSTALLER
    ; Preserve the registered install scope without asking the user to choose it
    ; again. multiUserUi consumes these flags in its page-pre callback, performs
    ; elevation when needed, and Abort-skips the page.
    ${If} $KiroVisibleUpdate == 1
      ${If} $installMode == "all"
        StrCpy $isForceMachineInstall 1
      ${Else}
        StrCpy $isForceCurrentInstall 1
      ${EndIf}
    ${EndIf}
    !define MUI_PAGE_CUSTOMFUNCTION_SHOW KiroFadeInPage
    !define MUI_PAGE_CUSTOMFUNCTION_LEAVE KiroInstallModeLeave
  !endif
!macroend

; Add callbacks around the stock MUI finish page without replacing its controls,
; localization, run-after-finish behavior, or automatic progress handoff.
;
; StartApp DELIBERATELY DIVERGES from electron-builder's template in exactly two
; expressions, and the packaging contract asserts them instead of
; equality so a dependency upgrade still cannot change it silently. One is what
; the app is told after a plain quit ($KiroBehind). The other is the target. Upstream
; launches "$launchLink", which installSection.nsh resolves to $newStartMenuLink
; whenever that shortcut exists and only falls back to the installed executable
; when it does not. A shortcut is a POINTER, and on an update it is not
; necessarily repointed: registryAddInstallInfo records KeepShortcuts="true", so
; addStartMenuLink keeps whatever the previous install left behind. When that
; shortcut names a different install root than the one this run just wrote --
; exactly what the nesting bug guarded against above produces -- the relaunch
; starts the OLD executable. The user then lands back on the version they just
; updated away from, the app re-discovers the same update on its next feed check,
; and every subsequent attempt repeats it. Launching
; $INSTDIR\${APP_EXECUTABLE_FILENAME} names the bytes this installer just
; installed, which is the one target that cannot be stale -- and it is not an
; invented target: installSection.nsh assigns $launchLink exactly this path
; whenever no Start Menu shortcut exists, so this promotes upstream's own
; fallback to the only case. ${APP_EXECUTABLE_FILENAME} is defined globally in
; the template's common.nsh, so it resolves wherever this macro is inserted.
;
; Losing the shortcut's AppUserModelID with it costs nothing here: main.js calls
; app.setAppUserModelId() on win32 during startup, so taskbar grouping and
; notification identity are established by the app itself either way.
!macro customFinishPage
  !ifndef HIDE_RUN_AFTER_FINISH
    Function StartApp
      ${if} ${isUpdated}
        StrCpy $1 "--updated$KiroBehind"
      ${else}
        StrCpy $1 ""
      ${endif}
      ${StdUtils.ExecShellAsUser} $0 "$INSTDIR\${APP_EXECUTABLE_FILENAME}" "open" "$1"
    FunctionEnd

    !define MUI_FINISHPAGE_RUN
    !define MUI_FINISHPAGE_RUN_FUNCTION "StartApp"
  !endif
  !define MUI_PAGE_CUSTOMFUNCTION_SHOW KiroFadeInPage
  !define MUI_PAGE_CUSTOMFUNCTION_LEAVE KiroFadeOutPage
  !insertmacro MUI_PAGE_FINISH
!macroend

; Whether a stale sibling install root is there (customInstall). Default-deny: only the
; two probes below may arm the heal. Probe 1 catches a stale PARENT root (this update
; runs in the nested child); probe 2 catches a stale NESTED child (this update runs in
; the parent). Both are the executable-presence test, the same evidence standard as the
; update bypass in KiroEnsureAppInstallDir.
!macro KiroFindSiblings
  StrCpy $KiroStaleSibling 0
  ${GetParent} "$INSTDIR" $KiroStaleSiblingProbe
  ${If} $KiroStaleSiblingProbe != ""
  ${AndIf} $KiroStaleSiblingProbe != "$INSTDIR"
  ${AndIf} ${FileExists} "$KiroStaleSiblingProbe\${APP_EXECUTABLE_FILENAME}"
    StrCpy $KiroStaleSibling 1
  ${EndIf}
  ${If} ${FileExists} "$INSTDIR\${APP_FILENAME}\${APP_EXECUTABLE_FILENAME}"
    StrCpy $KiroStaleSibling 1
  ${EndIf}
!macroend

; Heal a PERSISTED shortcut left naming a stale sibling install root.
;
; The relaunch half of that staleness is already handled: StartApp launches
; $INSTDIR\${APP_EXECUTABLE_FILENAME} directly (see customFinishPage). What that
; cannot reach is the shortcut a user clicks by hand later: with
; KeepShortcuts="true", addStartMenuLink / addDesktopLink preserve whatever .lnk
; a previous install left behind, so on a machine carrying two sibling install
; roots both links can still name the stale one. Launching it lands on the
; frozen copy, which re-discovers the update and re-runs a full download +
; install on every launch.
;
; GATE. $keepShortcuts, not another FileExists probe, carries the ownership
; proof here: this macro expands after customReplaceInstall, where
; "$INSTDIR\${APP_EXECUTABLE_FILENAME}" exists unconditionally because this run
; just put it there. installSection.nsh sets $keepShortcuts to "true" only after
; testing ${FileExists} "$appExe" BEFORE extraction -- the same
; executable-presence proof KiroEnsureAppInstallDir's update bypass requires --
; so ($KiroVisibleUpdate == 1) AND ($keepShortcuts == "true") is exactly "an
; update whose install root was proven ours pre-extraction, and whose shortcuts
; were preserved rather than recreated". A fresh install never reaches this,
; and the $keepShortcuts == "false" branch needs no healing: the template
; itself just re-created both links at $appExe there.
;
; REWRITE, NOT READ-AND-COMPARE. Reading a .lnk target needs the ShellLink
; plugin, which this build does not bundle (the template ships only WinShell /
; StdUtils / UAC), so an existing link is re-created at the root this run just
; wrote without reading its current target. CreateShortCut resets any
; arguments, icon or working directory a user edited onto a link, so the
; rewrite must never touch a healthy machine: it additionally requires
; PHYSICAL EVIDENCE OF BIFURCATION -- a sibling Kiro Crew install root in one
; of the two shapes the former collision-nesting produced (this app's
; executable directly in $INSTDIR's parent, or in an ${APP_FILENAME} child of
; $INSTDIR). $KiroStaleSibling defaults to 0 and only KiroFindSiblings' two probes
; can set it, so a machine with a single install root keeps its customized
; shortcuts untouched on every update. On a bifurcated machine the rewrite
; discards customization on the two links it heals; a customized link naming a
; frozen copy is already broken, and that loss is the accepted cost of not
; bundling ShellLink. The ${FileExists} link gates keep a shortcut the user
; deleted deleted. Arguments mirror the template's own CreateShortCut calls
; ($appExe is "$INSTDIR\${APP_EXECUTABLE_FILENAME}"), and $newStartMenuLink /
; $newDesktopLink are the template's own resolved names (setLinkVars), so a
; template upgrade that renames a link moves this code with it.
;
; The AppUserModelID is re-stamped because CreateShortCut writes a fresh .lnk
; without one. This does not contradict customFinishPage's "costs nothing"
; note: main.js's app.setAppUserModelId() covers the running PROCESS identity,
; which is why the relaunch can name the executable directly, while the stamp
; here keeps the persisted .lnk itself carrying the id the shell groups and
; pins by. The two cover different surfaces; neither substitutes for the other.
;
; KNOWN UNCOVERED SURFACE: a taskbar PIN is the shell's own .lnk copy under
; the user's "User Pinned\TaskBar" tree, not either link rewritten here, so a
; pin created before the machine bifurcated keeps naming the stale root.
; Healing it would mean writing a literal shell path this template does not
; manage; that is a deliberate follow-up, not part of this change.
;
; A failed rewrite is surfaced, not swallowed: the details pane is muted on
; this path (installSection.nsh runs SetDetailsPrint none), and a silent
; failure here would mean the update reports success while the shortcut still
; names the stale root, with no trace to diagnose. The template's own
; unconditional ClearErrors covers a cosmetic "already exists" create; here
; the write IS the fix, so failure gets a breadcrumb first.
;
; A stale child lies inside $INSTDIR and goes with the version the switch replaced.
; A STALE PARENT DIRECTORY IS DELIBERATELY LEFT IN PLACE. Removing it would
; be a recursive delete under %LOCALAPPDATA%\Programs keyed off a path this run
; did not write; a wrong deletion there is unrecoverable for the user, and an
; ownership proof for a DELETE would have to be at least as strong as the one
; guarding the update bypass -- no such proof exists for the sibling. An
; unreferenced directory costs disk only.
!macro customInstall
  ${If} $KiroVisibleUpdate == 1
  ${AndIf} $keepShortcuts == "true"
  ${AndIf} $KiroStaleSibling == 1
    !ifndef DO_NOT_CREATE_START_MENU_SHORTCUT
      ${If} ${FileExists} "$newStartMenuLink"
        ClearErrors
        CreateShortCut "$newStartMenuLink" "$INSTDIR\${APP_EXECUTABLE_FILENAME}" "" "$INSTDIR\${APP_EXECUTABLE_FILENAME}" 0 "" "" "${APP_DESCRIPTION}"
        ${If} ${Errors}
          SetDetailsPrint both
          DetailPrint "Could not rewrite the Start Menu shortcut; it keeps its old target."
          SetDetailsPrint lastused
          ClearErrors
        ${EndIf}
        WinShell::SetLnkAUMI "$newStartMenuLink" "${APP_ID}"
      ${EndIf}
    !endif
    !ifndef DO_NOT_CREATE_DESKTOP_SHORTCUT
      ${If} ${FileExists} "$newDesktopLink"
        ClearErrors
        CreateShortCut "$newDesktopLink" "$INSTDIR\${APP_EXECUTABLE_FILENAME}" "" "$INSTDIR\${APP_EXECUTABLE_FILENAME}" 0 "" "" "${APP_DESCRIPTION}"
        ${If} ${Errors}
          SetDetailsPrint both
          DetailPrint "Could not rewrite the Desktop shortcut; it keeps its old target."
          SetDetailsPrint lastused
          ClearErrors
        ${EndIf}
        WinShell::SetLnkAUMI "$newDesktopLink" "${APP_ID}"
      ${EndIf}
    !endif
  ${EndIf}

  ${If} $KiroVisibleUpdate == 1
    SetErrorLevel 0
    ${If} $KiroBehind != ""
      StrCpy $KiroReopen 1 ; also asked for without --force-run: only when the update goes in
    ${EndIf}
    Call KiroEndUpdate
  ${EndIf}
  Call KiroSweep
  ${If} $installMode == "all"
    !insertmacro KiroAsPerson KiroSayOwnInstall
  ${EndIf}
!macroend

; Preserve only the install-root ownership guard from the former custom UI.
; This runs for silent installs too and does not replace or restyle any page.
!macro customInit
  StrCpy $KiroWindowVisible 0
  ; Resolved HERE, not at the use site: see the Var declaration for why a
  ; Function body cannot reference ${APP_EXECUTABLE_FILENAME} directly.
  StrCpy $KiroAppExeName "${APP_EXECUTABLE_FILENAME}"
  ${GetParameters} $0
  Push "started: $0"
  Call KiroSay
  Call KiroNoteStart
  StrCpy $KiroVisibleUpdate 0
  ${If} ${isUpdated}
    StrCpy $KiroVisibleUpdate 1
  ${EndIf}
  Call KiroDetectAnimations
  StrCpy $KiroHasPerUserInstallation 0
  StrCpy $KiroHasPerMachineInstallation 0
  ${If} $perUserInstallationFolder != ""
    StrCpy $KiroHasPerUserInstallation 1
  ${EndIf}
  ${If} $perMachineInstallationFolder != ""
    StrCpy $KiroHasPerMachineInstallation 1
  ${EndIf}
  Call KiroSettleInstallDir

  ; An update that lies unpacked already takes seconds, so it shows no window. Every
  ; other one unpacks first and shows its progress. Kiro Crew clients launch updates
  ; with and without /S, so that is not read as a wish.
  StrCpy $KiroReopen 0
  ${If} ${isForceRun}
    StrCpy $KiroReopen 1
  ${EndIf}
  StrCpy $KiroBehind ""
  ${StdUtils.TestParameter} $0 "open-behind"
  ${If} $0 == "true"
    StrCpy $KiroBehind " --open-behind"
  ${EndIf}
  StrCpy $KiroNew ""
  ${If} $KiroVisibleUpdate == 1
    Call KiroFindPrepared
    ${If} $KiroNew == ""
      SetSilent normal
    ${Else}
      SetSilent silent
      ; The install section raises a silent run to an all-users install it finds beside.
      StrCpy $hasPerMachineInstallation "0"
    ${EndIf}
  ${EndIf}
!macroend

!endif

; Remove the electron-updater download cache on uninstall.
;
; WHY THE TEMPLATE CANNOT DO THIS: the generated uninstaller only ever clears
; $APPDATA (Roaming), and only when deleteAppDataOnUninstall is set. The updater
; cache lives under $LOCALAPPDATA and is named from appInfo.updaterCacheDirName,
; so no built-in path covers it.
;
; THE NAME IS DERIVED, NOT RESTATED. electron-updater resolves its cache as
; app.baseCachePath + appInfo.updaterCacheDirName, which app-builder-lib defines
; as `sanitizedName.toLowerCase() + "-updater"` over the npm package `name` --
; the same string reaching this script as ${APP_PACKAGE_NAME}. Composing it here
; is what keeps this cleanup pointed at the cache THIS build actually uses: the
; name is per-channel (build-desktop.sh overrides extraMetadata.name for
; nightly), so a derived path deletes only the uninstalling channel's cache while
; a hardcoded one would reach into whichever channel the literal happened to
; name. The lowercase step is safe to omit only because the name is already
; lowercase (npm forbids uppercase in package names), and $LOCALAPPDATA paths are
; case-insensitive regardless.
;
; THE isUpdated GUARD IS LOAD-BEARING. This installer runs no uninstaller for an
; update, but one of an earlier release put over this version runs this very
; uninstaller and hands on the `--updated` it was started with, which the
; generated `isUpdated` flag test reads.
; The cache root holds `installer.exe`, the installer that produced the current
; install, which the NEXT update diffs against to avoid a full download
; (AppUpdater.differentialDownloadInstaller reads it as its `oldFile` baseline),
; plus a `pending/` subdirectory for an in-flight download. Deleting that on the
; update path would discard a possibly still-referenced pending download and
; force every subsequent update to transfer the whole ~420 MB installer. So this
; only fires on a real user-initiated uninstall.
;
; NOT FOR ALL USERS. There $LOCALAPPDATA is C:\ProgramData, which the updater never
; uses and where anybody may create folders and links, while this runs with
; administrator rights.
!macro customUnInstall
  ${ifNot} ${isUpdated}
    ; Custom installers from earlier releases could create this opt-in value.
    ; Preserve it during auto-update; only a real uninstall revokes the opt-in.
    DeleteRegValue SHELL_CONTEXT "${KIRO_RUN_KEY}" "${PRODUCT_NAME}"
    ; The app registers kirocrew:// for the person who runs it (deep-link-handler.js),
    ; always in HKCU. Another channel can hold it, so only a handler that starts THIS
    ; executable goes: the command is `"<exe>" ...`.
    ReadRegStr $R0 HKCU "Software\Classes\kirocrew\shell\open\command" ""
    StrCpy $R1 '"$INSTDIR\${APP_EXECUTABLE_FILENAME}"'
    StrLen $R2 $R1
    StrCpy $R0 $R0 $R2
    ${If} $R0 == $R1
      DeleteRegKey HKCU "Software\Classes\kirocrew"
    ${EndIf}
    ${If} $installMode != "all"
      ; An update that is being unpacked would go on writing into $INSTDIR.
      Push "$LOCALAPPDATA\${APP_PACKAGE_NAME}-updater"
      Push 1
      Call un.KiroPrograms
      Pop $R0
      DetailPrint "Removing update cache: $LOCALAPPDATA\${APP_PACKAGE_NAME}-updater"
      RMDir /r "$LOCALAPPDATA\${APP_PACKAGE_NAME}-updater"
    ${EndIf}
    ; The template deletes $INSTDIR in one `RMDir /r` pass right after this
    ; macro and retries nothing. A desktop shell reading the executable's icon
    ; for the shortcuts that still point at it can hold the file without delete
    ; sharing, so that pass can leave it, and $INSTDIR, behind. Delete it here
    ; first, retrying for up to 10 seconds while something holds it.
    ${For} $R0 1 20
      Delete "$INSTDIR\${APP_EXECUTABLE_FILENAME}"
      ${IfNot} ${FileExists} "$INSTDIR\${APP_EXECUTABLE_FILENAME}"
        ${ExitFor}
      ${EndIf}
      Sleep 500
    ${Next}
  ${endIf}
!macroend
