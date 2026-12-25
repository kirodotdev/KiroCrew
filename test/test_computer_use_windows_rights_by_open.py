"""``windows_rights_by_open``: the rights a security descriptor would grant, asked by opening.

Some folders on a program's path do not let this account read their security descriptor:
``C:\\Program Files\\WindowsApps`` grants ``BUILTIN\\Users`` access only through a
conditional entry that matches packaged processes, so a standard user's desktop process
is refused even the read. The kernel still answers the question the descriptor would have,
one right at a time, when the path is opened with that right alone.

These tests run the reader against a scripted Windows (``computer_use_scripted_win32``) on
every host, and on Windows against files and folders the test makes and whose owner and
DACL it sets (``windows_descriptor_paths``). The module is imported inside a fixture, so a
tree without it fails each test here rather than the collection of the whole file.
"""

from __future__ import annotations

import importlib
import struct
from types import ModuleType

import pytest
from computer_use_scripted_win32 import (
    SE_CHANGE_NOTIFY,
    SE_PRIVILEGE_ENABLED,
    ScriptedFileSecurity,
    token_privileges,
)
from windows_descriptor_paths import OWNER_FULL_CONTROL, UNREADABLE, descriptor_folder
from windows_token_privileges import (
    BACKUP_OR_RESTORE,
    CHANGES_ANY_FILE,
    GRANTS_WRITE_OWNER,
    enabled_privilege_names,
    held_privilege_names,
)

from kiro_crew.computer_use import launch_windows
from kiro_crew.platform_compat import IS_WINDOWS

#: Access-mask bits from ``winnt.h``, written out here rather than read from the module
#: under test, so a right left out of a mask fails a test instead of agreeing with it.
FILE_ADD_FILE = 0x00000002
FILE_ADD_SUBDIRECTORY = 0x00000004
FILE_DELETE_CHILD = 0x00000040
DELETE = 0x00010000
WRITE_DAC = 0x00040000
WRITE_OWNER = 0x00080000
FILE_WRITE_DATA = 0x00000002
FILE_APPEND_DATA = 0x00000004
FOLDER_RIGHTS = (
    FILE_ADD_FILE | FILE_ADD_SUBDIRECTORY | FILE_DELETE_CHILD | DELETE | WRITE_DAC | WRITE_OWNER
)
FILE_RIGHTS = FILE_WRITE_DATA | FILE_APPEND_DATA | DELETE | WRITE_DAC | WRITE_OWNER

#: ``NTSTATUS`` values from ``ntstatus.h``.
STATUS_SUCCESS = 0x00000000
STATUS_SHARING_VIOLATION = 0xC0000043
STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
STATUS_DELETE_PENDING = 0xC0000056
STATUS_CANNOT_DELETE = 0xC0000121
STATUS_OBJECT_PATH_SYNTAX_BAD = 0xC000003B

#: ``FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE``, and the open options the
#: reader passes: ``FILE_OPEN_FOR_BACKUP_INTENT | FILE_OPEN_REPARSE_POINT``.
SHARE_ALL = 0x7
OPEN_OPTIONS = 0x00004000 | 0x00200000
#: ``SeBackupPrivilege`` and ``SeRestorePrivilege`` (their fixed LUIDs), and
#: ``SE_PRIVILEGE_ENABLED_BY_DEFAULT``.
SE_BACKUP = 17
SE_RESTORE = 18
ENABLED_BY_DEFAULT = 0x1

_PATH = "C:\\Program Files\\WindowsApps"


@pytest.fixture
def by_open() -> ModuleType:
    return importlib.import_module("kiro_crew.computer_use.windows_rights_by_open")


def _bits(mask: int) -> "list[int]":
    return [1 << bit for bit in range(32) if mask & (1 << bit)]


def _kernel(monkeypatch, opens: "dict[int, int] | None" = None, **options) -> ScriptedFileSecurity:
    kernel = ScriptedFileSecurity(**options)
    kernel.opens[_PATH] = opens or {}
    return kernel.install(monkeypatch)


class TestEachRightIsAskedByItsOwnOpen:
    @pytest.mark.parametrize("mask", [FOLDER_RIGHTS, FILE_RIGHTS], ids=["folder", "file"])
    def test_every_right_denied_is_not_granted(self, monkeypatch, by_open, mask: int) -> None:
        """Each right in the mask opened alone, with the share mode and options."""
        kernel = _kernel(monkeypatch)
        assert by_open.rights_granted_by_open(_PATH, mask) is False
        assert kernel.asked_of(_PATH) == _bits(mask)
        assert kernel.options == {(SHARE_ALL, OPEN_OPTIONS)}
        assert len(kernel.names) == 1
        kernel.assert_released()

    @pytest.mark.parametrize(
        "right",
        _bits(FOLDER_RIGHTS),
        ids=["add-file", "add-subdirectory", "delete-child", "delete", "write-dac", "write-owner"],
    )
    def test_one_granted_right_is_granted_and_its_handle_closed(
        self, monkeypatch, by_open, right: int
    ) -> None:
        kernel = _kernel(monkeypatch, {right: STATUS_SUCCESS})
        assert by_open.rights_granted_by_open(_PATH, FOLDER_RIGHTS) is True
        assert kernel.asked_of(_PATH)[-1] == right
        kernel.assert_released()

    @pytest.mark.parametrize(
        "right",
        _bits(FILE_RIGHTS),
        ids=["write-data", "append-data", "delete", "write-dac", "write-owner"],
    )
    def test_each_file_right_counts_alone(self, monkeypatch, by_open, right: int) -> None:
        kernel = _kernel(monkeypatch, {right: STATUS_SUCCESS})
        assert by_open.rights_granted_by_open(_PATH, FILE_RIGHTS) is True
        kernel.assert_released()

    def test_a_sharing_violation_is_a_granted_right(self, monkeypatch, by_open) -> None:
        """The access check passes before the share check, so the right is held."""
        kernel = _kernel(monkeypatch, {DELETE: STATUS_SHARING_VIOLATION})
        assert by_open.rights_granted_by_open(_PATH, FOLDER_RIGHTS) is True
        assert kernel.asked_of(_PATH)[-1] == DELETE
        kernel.assert_released()

    @pytest.mark.parametrize(
        "status",
        [
            STATUS_OBJECT_NAME_NOT_FOUND,
            STATUS_DELETE_PENDING,
            STATUS_CANNOT_DELETE,
            STATUS_OBJECT_PATH_SYNTAX_BAD,
        ],
        ids=["not-found", "delete-pending", "cannot-delete", "bad-syntax"],
    )
    def test_any_other_answer_is_unknown(self, monkeypatch, by_open, status: int) -> None:
        kernel = _kernel(monkeypatch, {WRITE_DAC: status})
        assert by_open.rights_granted_by_open(_PATH, FOLDER_RIGHTS) is None
        kernel.assert_released()

    def test_an_open_that_faults_is_unknown_and_frees_the_name(self, monkeypatch, by_open) -> None:
        kernel = _kernel(monkeypatch)

        def faults(*_args: object) -> int:
            raise OSError("the call faulted")

        kernel.win32.script["NtOpenFile"] = faults
        assert by_open.rights_granted_by_open(_PATH, FOLDER_RIGHTS) is None
        kernel.assert_released()

    def test_a_path_that_cannot_be_converted_is_unknown_and_opens_nothing(
        self, monkeypatch, by_open
    ) -> None:
        kernel = _kernel(monkeypatch)
        kernel.win32.script["RtlDosPathNameToNtPathName_U_WithStatus"] = (
            lambda *_a: STATUS_OBJECT_PATH_SYNTAX_BAD
        )
        assert by_open.rights_granted_by_open(_PATH, FOLDER_RIGHTS) is None
        assert kernel.asked == []
        kernel.assert_released()

    def test_off_windows_the_answer_is_unknown(self, monkeypatch, by_open) -> None:
        monkeypatch.setattr(by_open.platform_compat, "IS_WINDOWS", False)
        assert by_open.rights_granted_by_open(_PATH, FOLDER_RIGHTS) is None


class TestABackupOrRestorePrivilegeLeavesTheAnswerUnknown:
    """With either privilege enabled an open does not answer what the ACL grants."""

    @pytest.mark.parametrize("privilege", [SE_BACKUP, SE_RESTORE], ids=["backup", "restore"])
    def test_an_enabled_privilege_is_unknown_and_opens_nothing(
        self, monkeypatch, by_open, privilege: int
    ) -> None:
        held = token_privileges(
            (SE_CHANGE_NOTIFY, SE_PRIVILEGE_ENABLED), (privilege, SE_PRIVILEGE_ENABLED)
        )
        kernel = _kernel(monkeypatch, privileges=held)
        assert by_open.rights_granted_by_open(_PATH, FOLDER_RIGHTS) is None
        assert kernel.asked == []
        kernel.assert_released()

    @pytest.mark.parametrize("attributes", [0, ENABLED_BY_DEFAULT], ids=["off", "default-off"])
    def test_a_privilege_held_but_not_enabled_still_lets_the_open_answer(
        self, monkeypatch, by_open, attributes: int
    ) -> None:
        held = token_privileges((SE_BACKUP, attributes), (SE_RESTORE, attributes))
        kernel = _kernel(monkeypatch, privileges=held)
        assert by_open.rights_granted_by_open(_PATH, FOLDER_RIGHTS) is False
        assert kernel.asked_of(_PATH) == _bits(FOLDER_RIGHTS)
        kernel.assert_released()

    def test_a_privilege_with_another_luid_high_part_is_not_the_backup_privilege(
        self, monkeypatch, by_open
    ) -> None:
        held = struct.pack("<I", 1) + struct.pack("<IiI", SE_BACKUP, 1, SE_PRIVILEGE_ENABLED)
        kernel = _kernel(monkeypatch, privileges=held)
        assert by_open.rights_granted_by_open(_PATH, FOLDER_RIGHTS) is False
        kernel.assert_released()

    @pytest.mark.parametrize(
        "case", ["token-unopened", "list-unread", "list-cut-short", "list-empty"]
    )
    def test_privileges_that_cannot_be_read_are_unknown(
        self, monkeypatch, by_open, case: str
    ) -> None:
        privileges = {
            "list-cut-short": struct.pack("<I", 3) + struct.pack("<IiI", SE_CHANGE_NOTIFY, 0, 0),
            "list-empty": b"",
        }
        kernel = ScriptedFileSecurity(
            **({"privileges": privileges[case]} if case in privileges else {})
        )
        if case == "token-unopened":
            kernel.win32.script["OpenProcessToken"] = lambda *_a: 0
        elif case == "list-unread":
            kernel.win32.script["GetTokenInformation"] = lambda *_a: 0
        kernel.install(monkeypatch)
        assert by_open.rights_granted_by_open(_PATH, FOLDER_RIGHTS) is None
        assert kernel.asked == []
        kernel.assert_released()


@pytest.mark.skipif(not IS_WINDOWS, reason="opens real folders and files")
class TestOnWindows:
    """Files and folders this test makes, as the account running the tests.

    An unreadable path's DACL grants everyone synchronize only
    (``windows_descriptor_paths.UNREADABLE``), so this account may not read its descriptor,
    as a standard user may not read ``WindowsApps``'. It sits in a folder that grants no
    one the right to remove an entry, which would grant ``DELETE`` on it. Every open is then
    denied unless a privilege grants its right: an enabled take-ownership or relabel
    privilege grants ``WRITE_OWNER`` to an open that asks for it, and with backup or restore
    enabled the reader does not answer (``windows_token_privileges``). Under a token with
    backup or restore enabled, as a CI container's administrator holds them, the reader
    opens nothing and these tests check only that; under any other token they check that
    every open a privilege does not grant is denied.
    """

    @staticmethod
    def _why(by_open: ModuleType, path: str, rights: int, held: "frozenset[str]") -> str:
        each = {
            f"{right:#x}": by_open.rights_granted_by_open(path, right) for right in _bits(rights)
        }
        return f"each right by open {each}, enabled {sorted(held)}"

    def test_the_privilege_read_agrees_with_the_token(self, by_open) -> None:
        held = enabled_privilege_names()
        assert by_open._backup_or_restore_enabled() is bool(held & BACKUP_OR_RESTORE), sorted(held)

    def test_the_held_privilege_read_agrees_with_the_token(self, by_open) -> None:
        """The installed-program verdict's fixed LUIDs name the privileges they mean."""
        held = held_privilege_names()
        luids = by_open.held_privileges()
        assert len(luids) == len(held), sorted(held)
        changes = bool(luids & launch_windows._PRIVILEGES_THAT_CHANGE_ANY_FILE)
        assert changes is bool(held & CHANGES_ANY_FILE), sorted(held)

    def test_an_unreadable_folder_is_changeable_only_through_a_privilege(
        self, by_open, tmp_path
    ) -> None:
        with descriptor_folder(
            tmp_path / "Root", sealed=True, folders={"Store": UNREADABLE}
        ) as root:
            store = str(root / "Store")
            rights = launch_windows._DIRECTORY_CHANGE_RIGHTS
            held = enabled_privilege_names()
            why = self._why(by_open, store, rights | launch_windows._FILE_WRITE_ATTRIBUTES, held)
            if held & BACKUP_OR_RESTORE:
                assert by_open.rights_granted_by_open(store, rights) is None, why
                # Backup lets the descriptor be read, and it grants no change right; with
                # restore alone the read is refused and the opens do not answer.
                assert launch_windows._change_rights_granted(store, rights) is not True, why
                # Either way the owner read finds this account, or the rights are unknown.
                assert launch_windows._directory_is_changeable(store) is True, why
            else:
                owner = launch_windows._owned_by_current_user(store)
                assert owner is launch_windows._OwnerRead.DENIED, why
                expected = bool(held & GRANTS_WRITE_OWNER)
                assert by_open.rights_granted_by_open(store, rights) is expected, why
                assert launch_windows._change_rights_granted(store, rights) is expected, why
                assert launch_windows._directory_is_changeable(store) is expected, why
            assert launch_windows._directory_is_writable(store) is False, why

    def test_an_unreadable_file_is_changeable_only_through_a_privilege(
        self, by_open, tmp_path
    ) -> None:
        with descriptor_folder(
            tmp_path / "Package", sealed=True, files={"App.exe": UNREADABLE}
        ) as package:
            app = str(package / "App.exe")
            rights = launch_windows._FILE_CHANGE_RIGHTS
            held = enabled_privilege_names()
            why = self._why(by_open, app, rights | launch_windows._FILE_WRITE_ATTRIBUTES, held)
            answer = by_open.rights_granted_by_open(app, rights)
            if held & BACKUP_OR_RESTORE:
                assert answer is None, why
                # The owner read either succeeds (backup grants read-control) and finds this
                # account, or is refused and the rights are asked by opening, which does not
                # answer. Both count as replaceable.
                assert launch_windows._file_is_replaceable(app) is True, why
            else:
                owner = launch_windows._owned_by_current_user(app)
                assert owner is launch_windows._OwnerRead.DENIED, why
                expected = bool(held & GRANTS_WRITE_OWNER)
                assert answer is expected, why
                assert launch_windows._file_is_replaceable(app) is expected, why

    def test_a_folder_whose_dacl_grants_its_owner_full_control_grants_each_right_when_opened(
        self, by_open, tmp_path
    ) -> None:
        with descriptor_folder(
            tmp_path / "Root", sealed=False, folders={"Vendor": OWNER_FULL_CONTROL}
        ) as root:
            folder = root / "Vendor"
            held = enabled_privilege_names()
            expected = None if held & BACKUP_OR_RESTORE else True
            for right in _bits(FOLDER_RIGHTS):
                answer = by_open.rights_granted_by_open(str(folder), right)
                assert answer is expected, (hex(right), sorted(held))
            assert folder.is_dir()
            assert list(folder.iterdir()) == []
