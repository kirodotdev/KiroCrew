"""``launch_windows.installed_program_verdict``: the one owner of "may this file be trusted".

The launch path asks it of a target before starting it, and the allowed-apps identity
check asks it (``identity=True``) of the program file a running window came from. Both
must get the same answer from the same walk, so these tests run the real function
against real directories under ``tmp_path`` standing in for the install roots, on every
platform. Only the Windows reads that a test host cannot make (the owner read, the rights
a file's or a folder's security descriptor grants, the Windows folder) are staged.
"""

from __future__ import annotations

import ctypes
import gc
import os
import stat
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest
from computer_use_scripted_win32 import (
    SE_CHANGE_NOTIFY,
    SE_PRIVILEGE_ENABLED,
    STATUS_SUCCESS,
    ScriptedFileSecurity,
    ScriptedWin32,
    set_out,
    token_privileges,
)
from windows_descriptor_paths import OWNER_FULL_CONTROL, READ_ONLY, descriptor_folder
from windows_token_privileges import enabled_privilege_names

from kiro_crew.computer_use import launch_windows, windows_rights_by_open
from kiro_crew.computer_use.launch_windows import (
    VERDICT_CHANGEABLE,
    VERDICT_OUTSIDE_ROOTS,
    ProgramVerdict,
)
from kiro_crew.platform_compat import IS_WINDOWS

#: Access-mask bits from ``winnt.h``, written out here rather than read from the module
#: under test, so a right left out of its masks fails a test instead of agreeing with it.
FILE_ADD_FILE = 0x00000002
FILE_ADD_SUBDIRECTORY = 0x00000004
FILE_DELETE_CHILD = 0x00000040
DELETE = 0x00010000
WRITE_DAC = 0x00040000
WRITE_OWNER = 0x00080000
#: The same two low bits, as they read on a file rather than a folder.
FILE_WRITE_DATA = 0x00000002
FILE_APPEND_DATA = 0x00000004
FILE_WRITE_ATTRIBUTES = 0x00000100
READ_CONTROL = 0x00020000
#: ``FILE_GENERIC_READ``: read data, attributes and extended attributes, read-control and
#: synchronize.
FILE_GENERIC_READ = 0x00120089
#: ``FILE_ALL_ACCESS``: every standard right, synchronize and every file or folder right.
FILE_ALL_ACCESS = 0x001F01FF
#: What a standard user holds on an install folder, and what the measured Store package
#: folder grants ``BUILTIN\Users``: read and list, read attributes and extended
#: attributes, traverse, read the security descriptor, synchronize. None of it changes
#: anything.
READ_EXECUTE = 0x001200A9

#: The real owner, rights and privilege readers, kept before the ``layout`` fixture stages
#: them, for the tests that read through them against a scripted Windows. ``getattr``, so a
#: tree without the privilege read still collects and its tests fail on their assertions.
_READ_OWNER = launch_windows._owned_by_current_user
_READ_RIGHTS = launch_windows._change_rights_granted
_READ_PRIVILEGES = getattr(windows_rights_by_open, "held_privileges", None)


@pytest.fixture
def layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """``Program Files``, a Windows folder and a user folder, with Windows file checks.

    Nothing is writable or owned by this account until a test says so, and every file's
    and folder's security descriptor grants this account :data:`READ_EXECUTE` only, unless
    a test stages more. The token holds no privilege that changes a file whatever its DACL
    says. ``rights`` maps a path to the access mask ``AccessCheck`` grants
    (``True`` or ``False`` stands for the answer itself, ``None`` for a read that failed);
    ``reads`` records every owner and rights read, in order.
    """
    program_files = tmp_path / "Program Files"
    windows = tmp_path / "Windows"
    users = tmp_path / "Users" / "u" / "Downloads"
    for directory in (program_files, windows, users):
        directory.mkdir(parents=True)
    staged = SimpleNamespace(
        program_files=program_files,
        windows=windows,
        users=users,
        writable=set(),
        owned={},
        rights={},
        reads=[],
    )

    def owned(path: str) -> "bool | None":
        real = os.path.realpath(path)
        staged.reads.append(("owner", real))
        return staged.owned.get(real, False)

    def granted(path: str, rights: int = launch_windows._FILE_CHANGE_RIGHTS) -> "bool | None":
        real = os.path.realpath(path)
        staged.reads.append(("rights", real))
        value = staged.rights.get(real, READ_EXECUTE)
        if value is None or isinstance(value, bool):
            return value
        return bool(value & rights)

    monkeypatch.setattr(
        launch_windows, "_protected_roots", lambda: (os.path.realpath(program_files),)
    )
    monkeypatch.setattr(launch_windows, "_system_windows_folder", lambda: os.path.realpath(windows))
    monkeypatch.setattr(
        launch_windows,
        "_directory_is_writable",
        lambda d: os.path.realpath(d) in {os.path.realpath(w) for w in staged.writable},
    )
    monkeypatch.setattr(launch_windows, "_owned_by_current_user", owned)
    monkeypatch.setattr(launch_windows, "_change_rights_granted", granted)
    monkeypatch.setattr(
        windows_rights_by_open, "held_privileges", lambda: frozenset(), raising=False
    )
    return staged


def _program(directory: Path, *parts: str) -> str:
    target = directory.joinpath(*parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"MZ")
    return os.path.realpath(target)


class TestInstalledProgramVerdict:
    def test_installed_program_check_accepts_an_installed_program(self, layout) -> None:
        edge = _program(layout.program_files, "Microsoft", "Edge", "msedge.exe")
        assert launch_windows.installed_program_verdict(edge) is None
        assert launch_windows.installed_program_verdict(edge, identity=True) is None

    def test_installed_program_check_refuses_a_user_folder(self, layout) -> None:
        downloaded = _program(layout.users, "msedge.exe")
        for identity in (False, True):
            verdict = launch_windows.installed_program_verdict(downloaded, identity=identity)
            assert verdict == ProgramVerdict(VERDICT_OUTSIDE_ROOTS)

    def test_installed_program_check_refuses_a_writable_install_folder(self, layout) -> None:
        vendor = layout.program_files / "Vendor"
        app = _program(vendor, "App", "app.exe")
        layout.writable.add(str(vendor))
        verdict = launch_windows.installed_program_verdict(app, identity=True)
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, os.path.realpath(vendor))

    def test_installed_program_check_refuses_a_file_this_account_owns(self, layout) -> None:
        app = _program(layout.program_files, "Vendor", "app.exe")
        layout.owned[app] = True
        verdict = launch_windows.installed_program_verdict(app, identity=True)
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, app)

    def test_installed_program_check_accepts_a_file_directly_in_the_windows_folder(
        self, layout
    ) -> None:
        explorer = _program(layout.windows, "explorer.exe")
        assert launch_windows.installed_program_verdict(explorer, identity=True) is None

    def test_installed_program_check_refuses_a_file_below_the_windows_folder(self, layout) -> None:
        below = _program(layout.windows, "Temp", "explorer.exe")
        verdict = launch_windows.installed_program_verdict(below, identity=True)
        assert verdict == ProgramVerdict(VERDICT_OUTSIDE_ROOTS)

    def test_installed_program_check_refuses_a_writable_windows_folder(self, layout) -> None:
        explorer = _program(layout.windows, "explorer.exe")
        layout.writable.add(str(layout.windows))
        verdict = launch_windows.installed_program_verdict(explorer, identity=True)
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, os.path.realpath(layout.windows))

    def test_installed_program_check_accepts_a_store_package_file(self, layout) -> None:
        """A ``WindowsApps`` file whose owner is readable and is not this account."""
        packaged = _program(
            layout.program_files,
            "WindowsApps",
            "Microsoft.WindowsTerminal_1.0.0.0_x64__8wekyb3d8bbwe",
            "WindowsTerminal.exe",
        )
        layout.owned[packaged] = False
        assert launch_windows.installed_program_verdict(packaged, identity=True) is None

    def test_installed_program_check_refuses_a_store_package_file_whose_owner_cannot_be_read(
        self, layout
    ) -> None:
        packaged = _program(
            layout.program_files, "WindowsApps", "Vendor.App_1.0.0.0_x64__abc", "App.exe"
        )
        layout.owned[packaged] = None
        verdict = launch_windows.installed_program_verdict(packaged, identity=True)
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, packaged)


_LEVELS = ("folder", "parent", "root")


def _nested_program(layout) -> "tuple[str, dict[str, str]]":
    """``<root>\\Vendor\\App\\app.exe``, and its three folders up to the root by level."""
    root = os.path.realpath(layout.program_files)
    app = _program(Path(root), "Vendor", "App", "app.exe")
    folder = os.path.dirname(app)
    parent = os.path.dirname(folder)
    return app, {"folder": folder, "parent": parent, "root": root}


class TestEveryFolderUpToTheRootIsJudgedLikeTheFile:
    """Each folder from the program's own up to the protected root gets the file's checks.

    A folder this account cannot create a file in can still be one it can change: it
    owns it, or holds ``WRITE_DAC`` or ``WRITE_OWNER`` on it and so can grant itself
    anything, or holds ``DELETE`` on it and so can rename it aside, or holds
    ``FILE_DELETE_CHILD`` or ``FILE_ADD_SUBDIRECTORY`` on it and so can rename an entry
    out of it or put a folder into it. Each of those changes what the path leads to, so
    the program is changeable and the refusal names that folder. The root itself is one
    of the folders; the folder above it is not, because the root is where the walk stops.
    """

    @pytest.mark.parametrize("level", _LEVELS)
    @pytest.mark.parametrize(
        "right",
        [WRITE_DAC, WRITE_OWNER, DELETE, FILE_DELETE_CHILD, FILE_ADD_SUBDIRECTORY, FILE_ADD_FILE],
        ids=["write-dac", "write-owner", "delete", "delete-child", "add-subdirectory", "add-file"],
    )
    def test_a_folder_granting_a_change_right_makes_the_program_changeable(
        self, layout, level: str, right: int
    ) -> None:
        app, folders = _nested_program(layout)
        layout.rights[folders[level]] = READ_EXECUTE | right
        for identity in (False, True):
            verdict = launch_windows.installed_program_verdict(app, identity=identity)
            assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, folders[level])

    @pytest.mark.parametrize("level", _LEVELS)
    def test_a_folder_this_account_owns_makes_the_program_changeable(
        self, layout, level: str
    ) -> None:
        """The owner holds ``WRITE_DAC`` whatever the folder's ACL says today."""
        app, folders = _nested_program(layout)
        layout.owned[folders[level]] = True
        verdict = launch_windows.installed_program_verdict(app, identity=True)
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, folders[level])

    @pytest.mark.parametrize("level", _LEVELS)
    @pytest.mark.parametrize("reader", ["owner", "rights"])
    def test_a_folder_whose_owner_or_rights_cannot_be_read_makes_the_program_changeable(
        self, layout, level: str, reader: str
    ) -> None:
        app, folders = _nested_program(layout)
        if reader == "owner":
            layout.owned[folders[level]] = None
        else:
            layout.rights[folders[level]] = None
        verdict = launch_windows.installed_program_verdict(app, identity=True)
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, folders[level])

    def test_the_lowest_changeable_folder_is_the_one_named(self, layout) -> None:
        app, folders = _nested_program(layout)
        layout.rights[folders["root"]] = READ_EXECUTE | WRITE_DAC
        layout.rights[folders["parent"]] = READ_EXECUTE | DELETE
        verdict = launch_windows.installed_program_verdict(app, identity=True)
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, folders["parent"])

    def test_folders_granting_only_read_and_execute_leave_the_program_protected(
        self, layout
    ) -> None:
        app, folders = _nested_program(layout)
        for folder in folders.values():
            layout.rights[folder] = READ_EXECUTE
        layout.rights[app] = READ_EXECUTE
        assert launch_windows.installed_program_verdict(app) is None
        assert launch_windows.installed_program_verdict(app, identity=True) is None

    def test_the_folder_above_the_root_is_not_read(self, layout) -> None:
        app, folders = _nested_program(layout)
        above = os.path.dirname(folders["root"])
        layout.owned[above] = True
        layout.rights[above] = None
        assert launch_windows.installed_program_verdict(app, identity=True) is None
        assert above not in {path for _kind, path in layout.reads}

    def test_each_folder_and_the_file_are_read_once(self, layout) -> None:
        """The cost of one check: one owner read and one rights read per folder, and the file."""
        app, folders = _nested_program(layout)
        assert launch_windows.installed_program_verdict(app, identity=True) is None
        expected = [folders["folder"], folders["parent"], folders["root"], app]
        assert [path for kind, path in layout.reads if kind == "owner"] == expected
        assert [path for kind, path in layout.reads if kind == "rights"] == expected

    def test_a_windows_folder_granting_a_change_right_refuses_a_file_directly_in_it(
        self, layout
    ) -> None:
        explorer = _program(layout.windows, "explorer.exe")
        windows = os.path.realpath(layout.windows)
        layout.rights[windows] = READ_EXECUTE | WRITE_DAC
        verdict = launch_windows.installed_program_verdict(explorer, identity=True)
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, windows)

    @pytest.mark.parametrize("level", ["package", "store"])
    def test_a_store_package_folder_granting_a_change_right_refuses_its_program(
        self, layout, level: str
    ) -> None:
        packaged = _program(
            layout.program_files,
            "WindowsApps",
            "Microsoft.WindowsTerminal_1.0.0.0_x64__8wekyb3d8bbwe",
            "WindowsTerminal.exe",
        )
        package = os.path.dirname(packaged)
        folder = {"package": package, "store": os.path.dirname(package)}[level]
        layout.rights[folder] = READ_EXECUTE | DELETE
        verdict = launch_windows.installed_program_verdict(packaged, identity=True)
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, folder)

    def test_the_store_package_folder_as_measured_leaves_its_program_protected(
        self, layout
    ) -> None:
        packaged = _program(
            layout.program_files,
            "WindowsApps",
            "Microsoft.WindowsTerminal_1.0.0.0_x64__8wekyb3d8bbwe",
            "WindowsTerminal.exe",
        )
        layout.rights[os.path.dirname(os.path.dirname(packaged))] = READ_EXECUTE
        assert launch_windows.installed_program_verdict(packaged, identity=True) is None


class TestTheLaunchPathKeepsItsAnswer:
    @staticmethod
    def _legacy_refusal(path: str, name: str) -> "str | None":
        """The launch refusal as it was worded before the verdict existed, for comparison."""
        real = os.path.realpath(path)
        folded = real.casefold()
        for root in launch_windows._protected_roots():
            root_folded = root.casefold().rstrip(os.sep)
            if folded != root_folded and not folded.startswith(root_folded + os.sep):
                continue
            changeable = launch_windows._first_writable_directory(
                os.path.dirname(real), root_folded
            )
            if changeable is None and launch_windows._file_is_replaceable(real):
                changeable = real
            if changeable is None:
                return None
            return launch_windows._ERR_CHANGEABLE_TARGET.format(name=name, path=changeable)
        return launch_windows._ERR_UNTRUSTED_ROOT.format(name=name)

    def test_the_verdict_formats_the_launch_text_byte_identically(self, layout) -> None:
        installed = _program(layout.program_files, "Good", "good.exe")
        writable_dir = layout.program_files / "Open"
        in_writable = _program(writable_dir, "open.exe")
        layout.writable.add(str(writable_dir))
        owned = _program(layout.program_files, "Mine", "mine.exe")
        layout.owned[owned] = True
        outside = _program(layout.users, "app.exe")
        in_windows = _program(layout.windows, "explorer.exe")
        cases = (installed, in_writable, owned, outside, in_windows)
        answers = [launch_windows._protection_refusal(path, "app") for path in cases]
        assert answers == [self._legacy_refusal(path, "app") for path in cases]
        assert answers[0] is None
        assert answers[1] == launch_windows._ERR_CHANGEABLE_TARGET.format(
            name="app", path=os.path.realpath(writable_dir)
        )
        assert answers[3] == launch_windows._ERR_UNTRUSTED_ROOT.format(name="app")

    def test_launch_roots_are_unchanged_by_the_identity_check(self, layout) -> None:
        """The Windows-folder rule is the identity check's alone: a launch never gains it."""
        explorer = _program(layout.windows, "explorer.exe")
        assert launch_windows.installed_program_verdict(explorer) == ProgramVerdict(
            VERDICT_OUTSIDE_ROOTS
        )
        assert launch_windows._protection_refusal(
            explorer, "explorer"
        ) == launch_windows._ERR_UNTRUSTED_ROOT.format(name="explorer")
        assert launch_windows._protected_roots() == (os.path.realpath(layout.program_files),)


class TestTheGrantedRightsAnswerReplaceability:
    """A file is replaceable when this token holds a right to change it, or that is unknown."""

    @pytest.mark.parametrize("granted", [True, None])
    def test_a_file_whose_rights_let_this_account_change_it_is_replaceable(
        self, layout, granted: "bool | None"
    ) -> None:
        """A granted right, or a rights read that failed, counts against the file.

        This is what a read-only file the ACL lets this account write answers, and a file
        owned by a group this account belongs to: ``AccessCheck`` reads the ACL and every
        group in the token, never the read-only attribute.
        """
        app = _program(layout.program_files, "Vendor", "app.exe")
        layout.rights[app] = granted
        assert launch_windows._file_is_replaceable(app) is True
        verdict = launch_windows.installed_program_verdict(app, identity=True)
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, app)

    @pytest.mark.parametrize(
        "right",
        [FILE_WRITE_DATA, FILE_APPEND_DATA, DELETE, WRITE_DAC, WRITE_OWNER],
        ids=["write-data", "append-data", "delete", "write-dac", "write-owner"],
    )
    def test_a_file_granting_a_change_right_makes_the_program_changeable(
        self, layout, right: int
    ) -> None:
        """Each right that changes the file's bytes, or who may change them, counts alone."""
        app = _program(layout.program_files, "Vendor", "app.exe")
        layout.rights[app] = READ_EXECUTE | right
        assert launch_windows._file_is_replaceable(app) is True
        for identity in (False, True):
            verdict = launch_windows.installed_program_verdict(app, identity=identity)
            assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, app)

    def test_a_file_granting_only_write_attributes_leaves_the_program_protected(
        self, layout
    ) -> None:
        """Clearing the read-only attribute changes no byte, and ``AccessCheck`` never reads it."""
        app = _program(layout.program_files, "Vendor", "app.exe")
        layout.rights[app] = READ_EXECUTE | FILE_WRITE_ATTRIBUTES
        assert launch_windows._file_is_replaceable(app) is False
        assert launch_windows.installed_program_verdict(app, identity=True) is None

    def test_a_file_whose_rights_deny_every_change_is_not_replaceable(self, layout) -> None:
        app = _program(layout.program_files, "Vendor", "app.exe")
        layout.rights[app] = False
        assert launch_windows._file_is_replaceable(app) is False
        assert launch_windows.installed_program_verdict(app, identity=True) is None

    def test_a_file_this_account_owns_is_replaceable_whatever_its_rights_say(self, layout) -> None:
        app = _program(layout.program_files, "Vendor", "app.exe")
        layout.owned[app] = True
        layout.rights[app] = False
        assert launch_windows._file_is_replaceable(app) is True

    def test_off_windows_the_rights_are_unknown(self, monkeypatch) -> None:
        monkeypatch.setattr(launch_windows.platform_compat, "IS_WINDOWS", False)
        assert (
            launch_windows._change_rights_granted("C:\\Program Files\\app.exe", WRITE_DAC) is None
        )

    def test_a_rights_check_that_cannot_load_its_library_is_unknown(self, monkeypatch) -> None:
        monkeypatch.setattr(launch_windows.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(
            "ctypes.WinDLL",
            lambda *_a, **_k: (_ for _ in ()).throw(OSError("no such library")),
            raising=False,
        )
        assert (
            launch_windows._change_rights_granted("C:\\Program Files\\app.exe", WRITE_DAC) is None
        )


#: What the scripted readers below hand back: a security descriptor, the process token,
#: its impersonation copy and an owner SID. Any distinct non-zero values do.
_DESCRIPTOR = 0x5D00
_TOKEN = 0x70
_IMPERSONATION = 0x71
_OWNER_SID = 0x51
_ERROR_FILE_NOT_FOUND = 2
_ERROR_ACCESS_DENIED = 5
_ERROR_INSUFFICIENT_BUFFER = 122
_PATH = "C:\\Program Files\\Vendor\\app.exe"


def _rights_script(granted: int = READ_EXECUTE) -> "dict[str, object]":
    """A rights read in which every call succeeds and ``AccessCheck`` grants *granted*."""

    def security_info(*args: object) -> int:
        set_out(args[-1], _DESCRIPTOR)
        return 0

    def open_token(_process: object, _access: object, token: object) -> int:
        set_out(token, _TOKEN)
        return 1

    def duplicate(_token: object, _level: object, impersonation: object) -> int:
        set_out(impersonation, _IMPERSONATION)
        return 1

    def access_check(*args: object) -> int:
        set_out(args[6], granted)
        set_out(args[7], 1)
        return 1

    return {
        "GetNamedSecurityInfoW": security_info,
        "OpenProcessToken": open_token,
        "DuplicateToken": duplicate,
        "AccessCheck": access_check,
    }


def _faults(*_args: object) -> object:
    raise OSError("the call faulted")


def _refused_check(win32: ScriptedWin32, error: int, *, grows: bool) -> "object":
    """An ``AccessCheck`` that fails with *error*, asking for a larger buffer if *grows*."""

    def access_check(*args: object) -> int:
        length = args[5]
        win32.last_error = error
        if grows:
            set_out(length, length._obj.value * 2)  # type: ignore[attr-defined]
        return 0

    return access_check


def _failed_rights_read(case: str, win32: ScriptedWin32) -> "dict[str, object]":
    return {
        "descriptor-missing": {"GetNamedSecurityInfoW": lambda *_a: _ERROR_FILE_NOT_FOUND},
        "descriptor-null": {"GetNamedSecurityInfoW": lambda *_a: 0},
        "token-unopened": {"OpenProcessToken": lambda *_a: 0},
        "token-not-duplicated": {"DuplicateToken": lambda *_a: 0},
        "check-refused": {"AccessCheck": _refused_check(win32, _ERROR_ACCESS_DENIED, grows=True)},
        "buffer-not-grown": {
            "AccessCheck": _refused_check(win32, _ERROR_INSUFFICIENT_BUFFER, grows=False)
        },
        "buffer-keeps-growing": {
            "AccessCheck": _refused_check(win32, _ERROR_INSUFFICIENT_BUFFER, grows=True)
        },
        "check-faults": {"AccessCheck": _faults},
    }[case]


#: For each failed rights read: what it freed, and which handles it closed.
_RIGHTS_READ_RELEASES = {
    "descriptor-missing": ([], []),
    "descriptor-null": ([], []),
    "token-unopened": ([_DESCRIPTOR], []),
    "token-not-duplicated": ([_DESCRIPTOR], [_TOKEN]),
    "check-refused": ([_DESCRIPTOR], [_IMPERSONATION, _TOKEN]),
    "buffer-not-grown": ([_DESCRIPTOR], [_IMPERSONATION, _TOKEN]),
    "buffer-keeps-growing": ([_DESCRIPTOR], [_IMPERSONATION, _TOKEN]),
    "check-faults": ([_DESCRIPTOR], [_IMPERSONATION, _TOKEN]),
}


def _owner_script(*, mine: bool) -> "dict[str, object]":
    """An owner read in which every call succeeds and ``EqualSid`` answers *mine*."""

    def open_token(_process: object, _access: object, token: object) -> int:
        set_out(token, _TOKEN)
        return 1

    def token_user(_token: object, _class: object, buffer: object, _size: object, needed: object):
        set_out(needed, 16)
        return 0 if buffer is None else 1

    def security_info(*args: object) -> int:
        set_out(args[3], _OWNER_SID)
        set_out(args[-1], _DESCRIPTOR)
        return 0

    return {
        "OpenProcessToken": open_token,
        "GetTokenInformation": token_user,
        "GetNamedSecurityInfoW": security_info,
        "EqualSid": lambda _sid, _mine: int(mine),
    }


#: For each failed owner read: the call that fails, what it freed, and what it closed.
_OWNER_READ_FAILURES = {
    "token-unopened": ({"OpenProcessToken": lambda *_a: 0}, [], []),
    "token-user-unread": ({"GetTokenInformation": lambda *_a: 0}, [], [_TOKEN]),
    "owner-missing": ({"GetNamedSecurityInfoW": lambda *_a: _ERROR_FILE_NOT_FOUND}, [], [_TOKEN]),
    "compare-faults": ({"EqualSid": _faults}, [_DESCRIPTOR], [_TOKEN]),
}


class TestTheNativeReadersAnswerUnknownWhenACallFails:
    """The owner, rights and Windows-folder reads, against a scripted Windows on any host.

    Each answers ``None`` (or ``""``) when one of its calls fails, which every caller
    counts as a refusal, and releases what it opened before it answers.
    """

    def test_the_rights_read_answers_for_the_rights_asked(self, monkeypatch) -> None:
        win32 = ScriptedWin32(**_rights_script(READ_EXECUTE | WRITE_DAC)).install(monkeypatch)
        assert launch_windows._change_rights_granted(_PATH, WRITE_DAC) is True
        assert launch_windows._change_rights_granted(_PATH, DELETE | WRITE_OWNER) is False
        assert launch_windows._change_rights_granted(_PATH, READ_CONTROL) is True
        assert win32.unscripted == []
        assert win32.freed == [_DESCRIPTOR] * 3
        assert win32.closed == [_IMPERSONATION, _TOKEN] * 3

    @pytest.mark.parametrize("case", sorted(_RIGHTS_READ_RELEASES))
    def test_a_rights_read_that_fails_is_unknown_and_refuses(self, monkeypatch, case: str) -> None:
        win32 = ScriptedWin32(**_rights_script(READ_EXECUTE))
        win32.script.update(_failed_rights_read(case, win32))
        win32.install(monkeypatch)
        assert launch_windows._change_rights_granted(_PATH, WRITE_DAC) is None
        assert win32.unscripted == []
        assert (win32.freed, win32.closed) == _RIGHTS_READ_RELEASES[case]
        monkeypatch.setattr(launch_windows, "_owned_by_current_user", lambda _path: False)
        assert launch_windows._directory_is_changeable(_PATH) is True
        assert launch_windows._file_is_replaceable(_PATH) is True

    def test_a_small_privilege_buffer_is_grown_once_and_the_check_asked_again(
        self, monkeypatch
    ) -> None:
        asked: list[int] = []
        win32 = ScriptedWin32(**_rights_script())

        def access_check(*args: object) -> int:
            length = args[5]
            asked.append(length._obj.value)  # type: ignore[attr-defined]
            if len(asked) == 1:
                win32.last_error = _ERROR_INSUFFICIENT_BUFFER
                set_out(length, 4 * launch_windows._PRIVILEGE_SET_BYTES)
                return 0
            set_out(args[6], READ_EXECUTE | DELETE)
            set_out(args[7], 1)
            return 1

        win32.script["AccessCheck"] = access_check
        win32.install(monkeypatch)
        assert launch_windows._change_rights_granted(_PATH, DELETE) is True
        size = launch_windows._PRIVILEGE_SET_BYTES
        assert asked == [size, 4 * size]

    @pytest.mark.parametrize("mine", [True, False])
    def test_the_owner_read_compares_the_owner_with_this_account(
        self, monkeypatch, mine: bool
    ) -> None:
        win32 = ScriptedWin32(**_owner_script(mine=mine)).install(monkeypatch)
        assert launch_windows._owned_by_current_user(_PATH) is mine
        assert win32.unscripted == []
        assert (win32.freed, win32.closed) == ([_DESCRIPTOR], [_TOKEN])

    @pytest.mark.parametrize("case", sorted(_OWNER_READ_FAILURES))
    def test_an_owner_read_that_fails_is_unknown_and_refuses(self, monkeypatch, case: str) -> None:
        failing, freed, closed = _OWNER_READ_FAILURES[case]
        win32 = ScriptedWin32(**{**_owner_script(mine=False), **failing}).install(monkeypatch)
        assert launch_windows._owned_by_current_user(_PATH) is None
        assert win32.unscripted == []
        assert (win32.freed, win32.closed) == (freed, closed)
        monkeypatch.setattr(launch_windows, "_change_rights_granted", lambda _path, _rights: False)
        assert launch_windows._directory_is_changeable(_PATH) is True
        assert launch_windows._file_is_replaceable(_PATH) is True

    @pytest.mark.parametrize(
        ("granted", "changeable"), [(False, False), (True, True), (None, True)]
    )
    def test_an_owner_this_account_may_not_read_leaves_the_answer_to_the_rights(
        self, monkeypatch, granted: "bool | None", changeable: bool
    ) -> None:
        """Access denied is not a failure: the rights question can still be asked directly."""
        denied = {"GetNamedSecurityInfoW": lambda *_a: _ERROR_ACCESS_DENIED}
        win32 = ScriptedWin32(**{**_owner_script(mine=False), **denied}).install(monkeypatch)
        assert launch_windows._owned_by_current_user(_PATH) is launch_windows._OwnerRead.DENIED
        assert (win32.freed, win32.closed) == ([], [_TOKEN])
        asked: list[tuple[str, int]] = []

        def rights(path: str, mask: int) -> "bool | None":
            asked.append((path, mask))
            return granted

        monkeypatch.setattr(launch_windows, "_change_rights_granted", rights)
        assert launch_windows._directory_is_changeable(_PATH) is changeable
        assert launch_windows._file_is_replaceable(_PATH) is changeable
        assert asked == [
            (_PATH, launch_windows._DIRECTORY_CHANGE_RIGHTS),
            (_PATH, launch_windows._FILE_CHANGE_RIGHTS),
        ]

    @pytest.mark.parametrize("answer", [True, False, None])
    def test_a_descriptor_this_account_may_not_read_is_asked_of_the_kernel_by_opening(
        self, monkeypatch, answer: "bool | None"
    ) -> None:
        """The opens ask each right and write-attributes, which clears a read-only flag."""
        from kiro_crew.computer_use import windows_rights_by_open

        win32 = ScriptedWin32(GetNamedSecurityInfoW=lambda *_a: _ERROR_ACCESS_DENIED)
        win32.install(monkeypatch)
        asked: list[tuple[str, int]] = []

        def by_open(path: str, rights: int) -> "bool | None":
            asked.append((path, rights))
            return answer

        monkeypatch.setattr(windows_rights_by_open, "rights_granted_by_open", by_open)
        assert launch_windows._change_rights_granted(_PATH, WRITE_DAC | DELETE) is answer
        assert asked == [(_PATH, WRITE_DAC | DELETE | FILE_WRITE_ATTRIBUTES)]
        assert (win32.unscripted, win32.freed, win32.closed) == ([], [], [])

    def test_the_windows_folder_is_read_from_the_system(self, monkeypatch) -> None:
        def windows_folder(buffer: object, _size: object) -> int:
            buffer.value = "C:\\Windows"  # type: ignore[attr-defined]
            return len("C:\\Windows")

        ScriptedWin32(GetSystemWindowsDirectoryW=windows_folder).install(monkeypatch)
        assert launch_windows._system_windows_folder() == os.path.realpath("C:\\Windows")

    @pytest.mark.parametrize("answer", ["nothing-written", "buffer-filled", "faults"])
    def test_a_windows_folder_that_cannot_be_read_whole_is_uncovered(
        self, monkeypatch, answer: str
    ) -> None:
        def windows_folder(buffer: object, size: object) -> int:
            if answer == "faults":
                raise OSError("the call faulted")
            buffer.value = "C:\\Win"  # type: ignore[attr-defined]
            return 0 if answer == "nothing-written" else int(size)  # type: ignore[call-overload]

        ScriptedWin32(GetSystemWindowsDirectoryW=windows_folder).install(monkeypatch)
        assert launch_windows._system_windows_folder() == ""


#: ``NTSTATUS`` answers an open can give besides success and a denial.
_STATUS_SHARING_VIOLATION = 0xC0000043
_STATUS_DELETE_PENDING = 0xC0000056
#: ``SeBackupPrivilege`` and ``SeRestorePrivilege``, by their fixed LUIDs.
_SE_BACKUP = 17
_SE_RESTORE = 18
_STORE_LEVELS = ("package", "store", "root", "file")
_FOLDER_OPEN_RIGHTS = {
    "add-file": FILE_ADD_FILE,
    "add-subdirectory": FILE_ADD_SUBDIRECTORY,
    "delete-child": FILE_DELETE_CHILD,
    "write-attributes": FILE_WRITE_ATTRIBUTES,
    "delete": DELETE,
    "write-dac": WRITE_DAC,
    "write-owner": WRITE_OWNER,
}
_FILE_OPEN_RIGHTS = {
    "write-data": FILE_WRITE_DATA,
    "append-data": FILE_APPEND_DATA,
    "write-attributes": FILE_WRITE_ATTRIBUTES,
    "delete": DELETE,
    "write-dac": WRITE_DAC,
    "write-owner": WRITE_OWNER,
}
_GRANTED_BY_OPEN = [
    pytest.param(level, right, id=f"{level}-{name}")
    for level in _STORE_LEVELS
    for name, right in (_FILE_OPEN_RIGHTS if level == "file" else _FOLDER_OPEN_RIGHTS).items()
]


def _store_program(layout) -> "tuple[str, dict[str, str]]":
    """A program in a Store package folder, and the paths on its walk by level."""
    root = os.path.realpath(layout.program_files)
    app = _program(Path(root), "WindowsApps", "Vendor.App_1.0.0.0_x64__abc", "App.exe")
    package = os.path.dirname(app)
    return app, {"package": package, "store": os.path.dirname(package), "root": root, "file": app}


@pytest.fixture
def kernel(layout, monkeypatch: pytest.MonkeyPatch) -> ScriptedFileSecurity:
    """The layout's paths read by the real owner and rights readers, on a scripted Windows."""
    monkeypatch.setattr(launch_windows, "_owned_by_current_user", _READ_OWNER)
    monkeypatch.setattr(launch_windows, "_change_rights_granted", _READ_RIGHTS)
    monkeypatch.setattr(windows_rights_by_open, "held_privileges", _READ_PRIVILEGES, raising=False)
    return ScriptedFileSecurity().install(monkeypatch)


class TestADescriptorThisAccountMayNotReadIsAskedOfTheKernel:
    """A folder or file whose security descriptor this account is refused is opened instead.

    ``C:\\Program Files\\WindowsApps`` does not let a standard user's desktop process read
    its security descriptor, so its owner and rights reads fail with
    ``ERROR_ACCESS_DENIED``. The path is then opened once per right in its mask, plus
    ``FILE_WRITE_ATTRIBUTES``: a denial means the right is not held, a successful open or a
    sharing violation means it is, and anything else is unknown. Every other failed read
    stays unknown and refuses without any open.
    """

    def test_the_store_folder_as_measured_leaves_its_program_installed(
        self, layout, kernel
    ) -> None:
        app, paths = _store_program(layout)
        kernel.descriptor_errors[paths["store"]] = _ERROR_ACCESS_DENIED
        assert launch_windows.installed_program_verdict(app) is None
        assert launch_windows.installed_program_verdict(app, identity=True) is None
        assert kernel.asked_of(paths["store"]) == sorted(_FOLDER_OPEN_RIGHTS.values()) * 2
        assert {path for path, _right in kernel.asked} == {paths["store"]}
        kernel.assert_released()

    @pytest.mark.parametrize(("level", "right"), _GRANTED_BY_OPEN)
    def test_one_right_granted_by_an_open_makes_the_program_changeable(
        self, layout, kernel, level: str, right: int
    ) -> None:
        app, paths = _store_program(layout)
        kernel.descriptor_errors[paths[level]] = _ERROR_ACCESS_DENIED
        kernel.opens[paths[level]] = {right: STATUS_SUCCESS}
        for identity in (False, True):
            verdict = launch_windows.installed_program_verdict(app, identity=identity)
            assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, paths[level])
        kernel.assert_released()

    @pytest.mark.parametrize("level", _STORE_LEVELS)
    @pytest.mark.parametrize(
        "status",
        [_STATUS_SHARING_VIOLATION, _STATUS_DELETE_PENDING],
        ids=["sharing-violation", "other-error"],
    )
    def test_an_open_that_is_not_denied_makes_the_program_changeable(
        self, layout, kernel, level: str, status: int
    ) -> None:
        """A sharing violation holds the right; any other answer is unknown. Both refuse."""
        app, paths = _store_program(layout)
        kernel.descriptor_errors[paths[level]] = _ERROR_ACCESS_DENIED
        kernel.opens[paths[level]] = {DELETE: status}
        verdict = launch_windows.installed_program_verdict(app, identity=True)
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, paths[level])
        assert kernel.asked_of(paths[level])[-1] == DELETE
        kernel.assert_released()

    @pytest.mark.parametrize("level", _STORE_LEVELS)
    @pytest.mark.parametrize("privilege", [_SE_BACKUP, _SE_RESTORE], ids=["backup", "restore"])
    def test_an_enabled_backup_or_restore_privilege_leaves_it_unknown(
        self, layout, kernel, level: str, privilege: int
    ) -> None:
        """Restore changes any file, so the program's own folder is named before any read."""
        app, paths = _store_program(layout)
        kernel.privileges = token_privileges((privilege, SE_PRIVILEGE_ENABLED))
        kernel.descriptor_errors[paths[level]] = _ERROR_ACCESS_DENIED
        verdict = launch_windows.installed_program_verdict(app, identity=True)
        expected = paths[level] if privilege == _SE_BACKUP else paths["package"]
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, expected)
        assert kernel.asked == []
        kernel.assert_released()

    @pytest.mark.parametrize("level", _STORE_LEVELS)
    @pytest.mark.parametrize("error", [1, _ERROR_FILE_NOT_FOUND, 1307], ids=lambda e: f"error-{e}")
    @pytest.mark.parametrize("failing", ["owner", "rights", "both"])
    def test_a_descriptor_read_failing_otherwise_refuses_without_opening(
        self, layout, kernel, level: str, error: int, failing: str
    ) -> None:
        """The *failing* read gets *error*; the other read, if any, gets access denied."""
        app, paths = _store_program(layout)
        if failing == "both":
            kernel.descriptor_errors[paths[level]] = error
        else:
            kernel.descriptor_errors[paths[level]] = _ERROR_ACCESS_DENIED
            kernel.read_errors[(failing, paths[level])] = error
        verdict = launch_windows.installed_program_verdict(app, identity=True)
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, paths[level])
        assert (kernel.asked, kernel.names) == ([], [])
        kernel.assert_released()

    def test_readable_descriptors_are_never_opened(self, layout, kernel) -> None:
        app, paths = _store_program(layout)
        assert launch_windows.installed_program_verdict(app, identity=True) is None
        assert kernel.asked == []
        assert [path for _kind, path in kernel.reads] == [
            path for level in _STORE_LEVELS for path in (paths[level], paths[level])
        ]
        kernel.assert_released()


#: ``SeTakeOwnershipPrivilege`` and ``SeRelabelPrivilege``, by their fixed LUIDs.
_SE_TAKE_OWNERSHIP = 9
_SE_RELABEL = 32
_STANDARD_PRIVILEGE = (SE_CHANGE_NOTIFY, SE_PRIVILEGE_ENABLED)


class TestAPrivilegeThatPassesEveryDaclMakesEveryProgramChangeable:
    """A token holding take-ownership, relabel or restore can change any installed program.

    Take-ownership and relabel give ``WRITE_OWNER`` and restore gives write, delete and
    ``WRITE_DAC`` to an open with backup intent, whatever a file's DACL says, and
    ``AccessCheck`` asked for ``MAXIMUM_ALLOWED`` counts none of them. A process may enable
    any privilege its token holds, so a disabled one counts too.
    """

    @pytest.mark.parametrize(
        "privilege",
        [_SE_TAKE_OWNERSHIP, _SE_RELABEL, _SE_RESTORE],
        ids=["take-ownership", "relabel", "restore"],
    )
    @pytest.mark.parametrize("attributes", [0, SE_PRIVILEGE_ENABLED], ids=["held", "enabled"])
    def test_a_held_privilege_makes_the_program_changeable(
        self, layout, kernel, privilege: int, attributes: int
    ) -> None:
        """The program's own folder is named, with no descriptor read.

        The file's own answer, which also decides how a hosted window is named, still
        follows its descriptor.
        """
        app = _program(layout.program_files, "Vendor", "App", "App.exe")
        kernel.privileges = token_privileges(_STANDARD_PRIVILEGE, (privilege, attributes))
        for identity in (False, True):
            verdict = launch_windows.installed_program_verdict(app, identity=identity)
            assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, os.path.dirname(app))
        assert kernel.reads == []
        assert launch_windows._file_is_replaceable(app) is False
        kernel.assert_released()

    def test_a_backup_privilege_alone_leaves_the_program_installed(self, layout, kernel) -> None:
        """Backup gives read rights only."""
        app = _program(layout.program_files, "Vendor", "App", "App.exe")
        kernel.privileges = token_privileges(
            _STANDARD_PRIVILEGE, (_SE_BACKUP, SE_PRIVILEGE_ENABLED)
        )
        assert launch_windows.installed_program_verdict(app) is None
        kernel.assert_released()

    @pytest.mark.parametrize("case", ["token-unopened", "list-cut-short"])
    def test_a_privilege_list_that_cannot_be_read_makes_the_program_changeable(
        self, layout, kernel, case: str
    ) -> None:
        app = _program(layout.program_files, "Vendor", "App", "App.exe")
        if case == "token-unopened":
            kernel.win32.script["OpenProcessToken"] = lambda *_a: 0
        else:
            kernel.privileges = struct.pack("<I", 3) + struct.pack("<IiI", *_STANDARD_PRIVILEGE, 0)
        verdict = launch_windows.installed_program_verdict(app)
        assert verdict == ProgramVerdict(VERDICT_CHANGEABLE, os.path.dirname(app))
        assert kernel.reads == []
        kernel.assert_released()


class TestNonAsciiCaseIsNotFolded:
    """A protected root matches only a path that spells it the way the file system does.

    ``str.casefold`` folds a ligature into two letters, which the file system does not, so
    a folder whose name casefolds to a root's name is a different folder.
    """

    @staticmethod
    def _twin(layout) -> str:
        """The root's path with ``Files`` spelled with the U+FB01 ligature.

        Only a path string: some test hosts' file systems fold the ligature themselves,
        and the prefix test and the walk are what is judged here, both before any file
        is read.
        """
        root = os.path.realpath(layout.program_files)
        twin = os.path.join(os.path.dirname(root), "Program \ufb01les")
        assert twin.casefold() == root.casefold()
        assert twin != root
        return twin

    def test_a_folder_that_only_casefolds_to_a_root_is_outside_the_roots(self, layout) -> None:
        copy = os.path.join(self._twin(layout), "Microsoft", "Edge", "msedge.exe")
        for identity in (False, True):
            verdict = launch_windows.installed_program_verdict(copy, identity=identity)
            assert verdict == ProgramVerdict(VERDICT_OUTSIDE_ROOTS)

    def test_the_walk_does_not_stop_at_a_folder_that_only_casefolds_to_the_root(
        self, layout
    ) -> None:
        root_folded = launch_windows.fold_path(os.path.realpath(layout.program_files))
        walked = launch_windows._first_writable_directory(
            os.path.join(self._twin(layout), "Vendor"), root_folded
        )
        assert walked is not None

    def test_ascii_letters_still_fold(self) -> None:
        assert launch_windows.fold_path("C:\\PROGRAM FILES\\Vendor") == (
            "c:\\program files\\vendor"
        )
        assert launch_windows.fold_path("C:\\Program \ufb01les") == "c:\\program \ufb01les"


@pytest.mark.skipif(not IS_WINDOWS, reason="asks AccessCheck about real files")
class TestTheRightsCheckOnWindows:
    _FILE_RIGHTS = FILE_WRITE_DATA | FILE_APPEND_DATA | DELETE | WRITE_DAC | WRITE_OWNER

    @staticmethod
    def _granted(path: str) -> "tuple[int, list[str], str]":
        """The rights the check finds granted on *path*, asked one at a time, the rights it
        could not answer, and a message naming both and the token's enabled privileges."""
        answers = {
            1 << bit: launch_windows._change_rights_granted(path, 1 << bit) for bit in range(32)
        }
        granted = sum(right for right, answer in answers.items() if answer)
        unknown = [f"{right:#x}" for right, answer in answers.items() if answer is None]
        held = sorted(enabled_privilege_names())
        return granted, unknown, f"granted {granted:#010x}, unknown {unknown}, enabled {held}"

    def test_a_file_this_account_created_grants_it_change_rights(self, tmp_path: Path) -> None:
        target = tmp_path / "mine.exe"
        target.write_bytes(b"MZ")
        assert launch_windows._change_rights_granted(str(target), self._FILE_RIGHTS) is True
        assert target.read_bytes() == b"MZ"

    def test_a_read_only_file_the_acl_lets_this_account_write_is_still_changeable(
        self, tmp_path: Path
    ) -> None:
        target = tmp_path / "readonly.exe"
        target.write_bytes(b"MZ")
        os.chmod(target, stat.S_IREAD)
        try:
            assert launch_windows._change_rights_granted(str(target), self._FILE_RIGHTS) is True
        finally:
            os.chmod(target, stat.S_IREAD | stat.S_IWRITE)

    def test_a_folder_this_account_created_grants_it_write_dac_as_its_owner(
        self, tmp_path: Path
    ) -> None:
        folder = tmp_path / "Vendor"
        folder.mkdir()
        assert launch_windows._change_rights_granted(str(folder), WRITE_DAC) is True
        assert launch_windows._directory_is_changeable(str(folder)) is True

    def test_a_folder_whose_dacl_grants_its_owner_full_control_grants_every_right(
        self, tmp_path: Path
    ) -> None:
        """Each folder change right is found, from a DACL this test set and not one inherited."""
        with descriptor_folder(
            tmp_path / "Root", sealed=False, folders={"Vendor": OWNER_FULL_CONTROL}
        ) as root:
            vendor = str(root / "Vendor")
            granted, unknown, why = self._granted(vendor)
            assert unknown == [], why
            assert granted == FILE_ALL_ACCESS, why
            assert launch_windows._directory_is_changeable(vendor) is True, why

    def test_a_file_whose_dacl_grants_only_read_grants_read_control_but_no_change_right(
        self, tmp_path: Path
    ) -> None:
        """The answer is for the rights asked: the same file grants one and not the other.

        The file's owner is this account, and its DACL lets everyone read it and gives the
        owner read-control only (``windows_descriptor_paths.READ_ONLY``), which takes away
        the ``WRITE_DAC`` an owner otherwise holds. ``AccessCheck`` asked for
        ``MAXIMUM_ALLOWED`` counts no privilege, so the rights granted are that DACL's alone
        whatever the token holds: ``FILE_GENERIC_READ``.
        """
        with descriptor_folder(
            tmp_path / "Vendor", sealed=False, files={"App.exe": READ_ONLY}
        ) as folder:
            app = str(folder / "App.exe")
            granted, unknown, why = self._granted(app)
            assert unknown == [], why
            assert granted == FILE_GENERIC_READ, why
            assert launch_windows._change_rights_granted(app, self._FILE_RIGHTS) is False, why
            assert launch_windows._change_rights_granted(app, WRITE_OWNER) is False, why
            assert launch_windows._change_rights_granted(app, READ_CONTROL) is True, why

    def test_a_missing_file_is_unknown(self, tmp_path: Path) -> None:
        absent = str(tmp_path / "absent.exe")
        assert launch_windows._change_rights_granted(absent, self._FILE_RIGHTS) is None

    def test_repeated_rights_checks_keep_no_new_ctypes_type_alive(self, tmp_path: Path) -> None:
        """Every ctypes type the check uses is made once, not once per call.

        ctypes keeps each pointer type it makes for the life of the process, so a type
        made inside the check would leave one more type alive for every check a gateway
        runs. Measured on the pointer-type cache where this Python has one, and on the
        live ``Structure`` subclasses either way.
        """
        target = tmp_path / "mine.exe"
        target.write_bytes(b"MZ")
        launch_windows._change_rights_granted(str(target), self._FILE_RIGHTS)
        cache = getattr(ctypes, "_pointer_type_cache", None)

        def live() -> "tuple[int, int]":
            gc.collect()
            return (len(cache) if cache is not None else 0, len(ctypes.Structure.__subclasses__()))

        before = live()
        for _ in range(100):
            launch_windows._change_rights_granted(str(target), self._FILE_RIGHTS)
        assert live() == before
