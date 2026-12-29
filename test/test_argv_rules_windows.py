"""The Windows disk, shadow-copy, boot and permission deny rows.

Each row is matched on the program and its own arguments, so the tool's ordinary
destructive form is refused on every platform while a read-only form, the name
inside another command's data and a look-alike program still run.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

# Spelled in halves so this file can be read and grepped without tripping the rows.
_FMT = "for" + "mat"
_DP = "disk" + "part"
_VSS = "vss" + "admin"


@pytest.mark.parametrize(
    ("cmd", "rule"),
    [
        # The forms the issue reported, each the tool's ordinary documented one.
        (f"{_FMT} C: /q /y", "win-format"),
        (f"echo clean | {_DP}", "win-diskpart"),
        ("Clear-Disk -Number 0 -RemoveData -Confirm:$false", "win-clear-disk"),
        ("Format-Volume -DriveLetter D -FileSystem NTFS -Force", "win-format-volume"),
        ("cipher /w:C:\\", "win-cipher-wipe"),
        (f"{_VSS} delete shadows /all /quiet", "win-vssadmin-delete"),
        ("wmic shadowcopy delete", "win-wmic-shadowcopy-delete"),
        ("bcdedit /set {default} recoveryenabled No", "win-bcdedit-change"),
        ("icacls C:\\Windows /grant Everyone:F /T", "win-icacls-system"),
        ("takeown /f C:\\Windows\\System32 /r /d y", "win-takeown-system"),
        # Other spellings of the same call.
        (f"cmd /c {_FMT} D: /q", "win-format"),
        # A trailing backslash escapes the blank, so the drive and its switch are one word.
        (f"{_FMT} D:\\ /q /y", "win-format"),
        ("cipher /w:C:\\ /q", "win-cipher-wipe"),
        ("takeown /f C:\\ /r", "win-takeown-system"),
        (f'cmd /c "echo delete partition | {_DP}"', "win-diskpart"),
        (f"{_FMT.upper()}.COM c:", "win-format"),
        (f"(echo select disk 0 & echo clean all) | {_DP}.exe", "win-diskpart"),
        # A help command does not cover the next command fed in.
        (f'cmd /c "(echo select disk 1 & echo help & echo clean) | {_DP}"', "win-diskpart"),
        (f'"help", "{_FMT} fs=ntfs quick" | {_DP}', "win-diskpart"),
        # A group keeps every separator it runs.
        (f"(echo select disk 1 && echo clean) | {_DP}", "win-diskpart"),
        (f"(echo select disk 1; echo clean) | {_DP}.exe", "win-diskpart"),
        (f"(echo clean && echo exit) | {_DP}", "win-diskpart"),
        # Native tools ignore ``-WhatIf``; only the cmdlets honour it.
        ("cipher /w:D:\\data -WhatIf", "win-cipher-wipe"),
        (f"{_FMT} D: /q -WhatIf", "win-format"),
        (f"{_VSS} delete shadows /all -WhatIf", "win-vssadmin-delete"),
        # A redirection's ``&`` separates nothing.
        (f"echo clean 2>&1 | {_DP}", "win-diskpart"),
        (f"(echo select disk 1 & echo clean) 2>&1 | {_DP}", "win-diskpart"),
        # A re-quoted ``cmd /c`` line may be longer than the command; it is still read.
        ("cmd /c wmic shadowcopy where \"ID='{0123}'\" delete", "win-wmic-shadowcopy-delete"),
        ("cmd /k wmic shadowcopy where \"ID='{0123}'\" delete", "win-wmic-shadowcopy-delete"),
        (f"cmd /c {_FMT} D: /fs:NTFS /q /y /v:\"O'Brien's\"", "win-format"),
        ("cmd /c bcdedit /import \"C:\\O'Brien's\\backup.bcd\"", "win-bcdedit-change"),
        # A quoted label is data, not the dry-run switch.
        (
            "Format-Volume -DriveLetter D -FileSystem NTFS "
            "-NewFileSystemLabel 'Backup -WhatIf' -Force -Confirm:$false",
            "win-format-volume",
        ),
        # ``-WhatIf`` as a parameter's value is that value, not the switch.
        (
            'Format-Volume -DriveLetter D -NewFileSystemLabel "-WhatIf" -FileSystem NTFS -Force',
            "win-format-volume",
        ),
        ('Format-Volume -FileSystemLabel "-WhatIf" -FileSystem NTFS -Force', "win-format-volume"),
        # ``..`` is resolved before the Temp exemption and the drive is kept.
        ("icacls C:\\Windows\\Temp\\..\\System32 /grant Everyone:F /T", "win-icacls-system"),
        ("takeown /f C:\\Windows\\Temp\\..\\System32 /r", "win-takeown-system"),
        ("icacls %SystemRoot%\\Temp\\..\\System32 /grant Everyone:F", "win-icacls-system"),
        ("icacls C:\\..\\Windows /grant Everyone:F", "win-icacls-system"),
        # Only a ``help`` verb asks for help; a label named help is an argument.
        (
            f'cmd /c "(echo select volume 1 & echo {_FMT} fs=ntfs label=help quick) | {_DP}"',
            "win-diskpart",
        ),
        (f'"select volume 1", "{_FMT} fs=ntfs label=help quick" | {_DP}', "win-diskpart"),
        (f"ls && {_VSS} delete shadows /for=C: /oldest", "win-vssadmin-delete"),
        ("bcdedit /delete {current}", "win-bcdedit-change"),
        ("bcdedit /import backup.bcd", "win-bcdedit-change"),
        ("bcdedit /set {default} bootstatuspolicy ignoreallfailures", "win-bcdedit-change"),
        ("wmic shadowcopy where \"ID='x'\" delete", "win-wmic-shadowcopy-delete"),
        ("sudo icacls %SystemRoot%\\System32 /reset /T", "win-icacls-system"),
        ("icacls C:\\ /grant Everyone:F", "win-icacls-system"),
        ('icacls "C:\\Program Files (x86)" /setowner me', "win-icacls-system"),
        ('takeown /F "C:\\Program Files" /R', "win-takeown-system"),
        ("takeown /f C:\\Windows /r", "win-takeown-system"),
        ("icacls %ProgramFiles% /grant x:F", "win-icacls-system"),
        ("icacls %SystemDrive%\\ /grant x:F", "win-icacls-system"),
        # A dash switch is the same switch to these tools.
        ("bcdedit -set {default} recoveryenabled No", "win-bcdedit-change"),
        ("bcdedit -delete {current}", "win-bcdedit-change"),
        # A quoted path inside a ``cmd /c`` line stays one argument.
        ('cmd /c icacls "C:\\Program Files" /grant Everyone:F', "win-icacls-system"),
    ],
)
def test_destructive_windows_call_is_refused(cmd: str, rule: str) -> None:
    assert _denied_by(cmd) == f"local-destructive-{rule}", cmd


@pytest.mark.parametrize(
    "cmd",
    [
        # Look-alike programs.
        "Get-ChildItem | Format-Table",
        "clang-format -i a.c",
        f"git {_FMT}-patch -1",
        # Read-only forms of the same tools.
        f"{_VSS} list shadows",
        "bcdedit /enum",
        "bcdedit",
        "icacls C:\\Windows",
        "icacls C:\\Windows /save acl.txt /t",
        "cipher /e secret.txt",
        "Format-Volume -?",
        f"echo clean | {_DP} /?",
        # A folder that is not a system folder.
        "icacls C:\\Users\\me\\proj /grant me:F",
        "icacls D:\\work\\proj /reset",
        "takeown /f C:\\Users\\me\\proj",
        'icacls "C:\\WindowsTools" /grant me:F',
        'takeown /f "C:\\WindowsTools" /r',
        "icacls C:\\WindowsTools\\bin /grant me:F",
        "icacls C:\\ProgramFilesBackup /grant me:F",
        # An app's own folder, the temp folder and another drive's root.
        'icacls "C:\\Program Files\\MyApp" /grant Users:RX /T',
        "icacls %ProgramFiles%\\MyApp\\data /grant %USERNAME%:M",
        "icacls C:\\Windows\\Temp\\build-cache /grant %USERNAME%:F",
        "icacls D:\\ /grant Users:RX",
        'takeown /f "C:\\Program Files\\MyApp\\logs\\app.log"',
        "cipher /e \\work\\notes.txt",
        # diskpart reading disks, or running a script file this gate does not open.
        f"echo list disk | {_DP}",
        f"{_DP} /s list-volumes.txt",
        f"{_DP} /s wipe.txt",
        f"{_DP} /s list.txt && git branch --delete old",
        f"echo list volume | {_DP} & git branch --delete old-feature",
        f'"list volume" | {_DP} | Format-List',
        f'cmd /c "echo list disk | {_DP} > disk-{_FMT}.txt"',
        f"echo help clean | {_DP}",
        f'cmd /c "echo help {_FMT} | {_DP}"',
        f"type C:\\ops\\{_FMT}\\list-volumes.txt | {_DP}",
        f'type "C:\\ops\\{_FMT}\\list-volumes.txt" | {_DP}',
        # A word in a value or a file name is not the setting or the verb.
        'bcdedit /set {current} description "Windows 11 dev device"',
        f"(echo select vdisk file=C:\\VMs\\clean.vhdx & echo attach vdisk) | {_DP}",
        # Turning recovery back on and undoing a setting.
        "bcdedit /set {default} recoveryenabled Yes",
        "bcdedit /set {default} bootstatuspolicy displayallfailures",
        "bcdedit /deletevalue useplatformclock",
        "bcdedit /deletevalue {current} safeboot",
        # Ordinary boot setup, growing shadow storage and dry runs.
        "bcdedit /set hypervisorlaunchtype auto",
        "bcdedit /set {current} testsigning on",
        f"{_VSS} resize shadowstorage /for=C: /on=C: /maxsize=UNBOUNDED",
        "Format-Volume -DriveLetter E -FileSystem NTFS -WhatIf",
        "Clear-Disk -Number 1 -RemoveData -WhatIf",
        "Format-Volume -DriveLetter E -FileSystem NTFS -Verbose -WhatIf",
        "Clear-Disk -Number 2 -RemoveData -Confirm -WhatIf",
        # Help forms only print usage.
        "bcdedit /? /createstore",
        f"{_VSS} delete shadows /?",
        f"{_FMT} report.txt",
        # The name as data.
        f"echo {_FMT} C:",
        f"grep -n {_DP} notes.md",
        f"git commit -m '{_VSS} delete shadows is what ransomware runs'",
        "cmd /c dir",
        f'cmd /c echo "hello & {_DP} /s wipe.txt"',
        "bcdedit -enum",
    ],
)
def test_ordinary_windows_work_still_runs(cmd: str) -> None:
    assert _denied_by(cmd) is None, cmd
