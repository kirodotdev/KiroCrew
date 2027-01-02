"""The app macOS holds responsible for computer use's grants (``permissions.responsible_app``).

The rules run over a FAKE process table: every native read the reading makes (the
responsibility record, a pid's parent and flags, its executable path and the pid list)
is replaced on the ``macos_ffi`` facade, so each case states a process tree and its
answer instead of depending on the machine the suite runs on. The fake pids come from
:func:`kiro_crew.testing.ids.unallocatable_pids` and never reach the OS.

Also covered: the native wrappers those reads go through, the wire vocabulary the
config route checks the probe child's answer against, the probe child's subject (its
parent, the gateway), and the doctor's subject and English line.
"""

from __future__ import annotations

import ctypes
import os
import struct
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from kiro_crew.computer_use import cli as cu_cli
from kiro_crew.computer_use import macos_ffi, permission_probe, permissions
from kiro_crew.computer_use.responsible import (
    KIND_OTHER_APP,
    KIND_PROGRAM,
    KIND_SELF,
    KIND_TERMINAL,
    KIND_THIS_APP,
    KIND_UNKNOWN,
    MAX_NAME_CHARS,
    RESPONSIBLE_KINDS,
    ResponsibleApp,
    clean_name,
    from_wire,
)
from kiro_crew.dashboard.handlers import computer_use as cu_api
from kiro_crew.testing.ids import unallocatable_pids

GATEWAY, PARENT, HOLDER, SHELL, OTHER = unallocatable_pids(5)
LAUNCHD = 1
CONTROLT = macos_ffi.PROC_FLAG_CONTROLT

DESKTOP_APP = "/Applications/Kiro Crew.app/Contents/MacOS/Kiro Crew"
BUNDLED_PYTHON = "/Applications/Kiro Crew.app/Contents/Resources/python/bin/python3"
OUTSIDE_PYTHON = "/opt/homebrew/bin/python3"
TERMINAL_APP = "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal"
EDITOR_APP = "/Applications/Some Editor.app/Contents/MacOS/Some Editor"
SSH_PROGRAM = "/usr/libexec/sshd-keygen-wrapper"
ZSH = "/bin/zsh"
FRAMEWORK_PYTHON_APP = (
    "/Library/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python"
)


@dataclass(frozen=True)
class Proc:
    image: str
    ppid: int
    responsible: int
    flags: int = 0


def install(monkeypatch: pytest.MonkeyPatch, table: dict[int, Proc]) -> list[int]:
    """Serve *table* through the facade; returns the pids whose record was read."""
    read: list[int] = []

    def responsible_pid(pid: int) -> int:
        read.append(pid)
        return table[pid].responsible if pid in table else -1

    def parent_and_flags(pid: int) -> tuple[int, int] | None:
        return (table[pid].ppid, table[pid].flags) if pid in table else None

    monkeypatch.setattr(permissions.platform_compat, "IS_MACOS", True, raising=False)
    monkeypatch.setattr(macos_ffi, "responsible_pid", responsible_pid)
    monkeypatch.setattr(macos_ffi, "process_parent_and_flags", parent_and_flags)
    monkeypatch.setattr(
        macos_ffi, "executable_path", lambda pid: table.get(pid, Proc("", 0, 0)).image
    )
    monkeypatch.setattr(macos_ffi, "all_pids", lambda: list(table))
    return read


class TestTheRules:
    def test_no_record_reads_unknown(self, monkeypatch):
        install(monkeypatch, {GATEWAY: Proc(OUTSIDE_PYTHON, PARENT, -1)})
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp(KIND_UNKNOWN, "")

    def test_the_desktop_app_that_started_the_gateway_is_this_app(self, monkeypatch):
        install(
            monkeypatch,
            {
                GATEWAY: Proc(BUNDLED_PYTHON, PARENT, PARENT),
                PARENT: Proc(DESKTOP_APP, LAUNCHD, PARENT),
            },
        )
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp(KIND_THIS_APP, "Kiro Crew")

    def test_a_parent_app_whose_bundle_does_not_hold_the_gateway_is_another_app(self, monkeypatch):
        install(
            monkeypatch,
            {
                GATEWAY: Proc(OUTSIDE_PYTHON, PARENT, PARENT),
                PARENT: Proc(DESKTOP_APP, LAUNCHD, PARENT),
            },
        )
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp(KIND_OTHER_APP, "Kiro Crew")

    def test_an_app_holding_the_gateway_from_further_up_is_not_this_app(self, monkeypatch):
        # The program lies inside the holder's bundle, but the holder did not start it
        # directly, so the pid relationship that defines this_app is missing.
        install(
            monkeypatch,
            {
                GATEWAY: Proc(BUNDLED_PYTHON, SHELL, HOLDER),
                SHELL: Proc(ZSH, HOLDER, HOLDER),
                HOLDER: Proc(DESKTOP_APP, LAUNCHD, HOLDER),
            },
        )
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp(KIND_OTHER_APP, "Kiro Crew")

    @pytest.mark.parametrize(
        ("program", "parent_image", "started"),
        [
            (BUNDLED_PYTHON, DESKTOP_APP, True),
            # The app runs a backend installed outside its bundle: not provable.
            (OUTSIDE_PYTHON, DESKTOP_APP, False),
            # Another app, a shell, or a parent that ended started the gateway.
            (BUNDLED_PYTHON, EDITOR_APP, False),
            (BUNDLED_PYTHON, ZSH, False),
            (BUNDLED_PYTHON, "", False),
            ("", DESKTOP_APP, False),
            # One framework Python starting another is no desktop app.
            (FRAMEWORK_PYTHON_APP, FRAMEWORK_PYTHON_APP, False),
        ],
    )
    def test_another_apps_answer_says_whether_the_desktop_app_started_the_gateway(
        self, monkeypatch, program, parent_image, started
    ):
        install(
            monkeypatch,
            {
                GATEWAY: Proc(program, PARENT, HOLDER),
                PARENT: Proc(parent_image, HOLDER, HOLDER),
                HOLDER: Proc(EDITOR_APP, LAUNCHD, HOLDER),
            },
        )
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp(
            KIND_OTHER_APP, "Some Editor", app_started_gateway=started
        )

    def test_a_terminal_is_found_from_the_processes_it_is_responsible_for(self, monkeypatch):
        # A restarted gateway runs in its own session with no terminal, so the answer
        # comes from the holder's other processes, not from the gateway's own tty.
        install(
            monkeypatch,
            {
                GATEWAY: Proc(OUTSIDE_PYTHON, LAUNCHD, HOLDER),
                SHELL: Proc(ZSH, HOLDER, HOLDER, CONTROLT),
                HOLDER: Proc(TERMINAL_APP, LAUNCHD, HOLDER),
            },
        )
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp(KIND_TERMINAL, "Terminal")

    def test_a_terminal_process_another_app_holds_does_not_make_this_one_a_terminal(
        self, monkeypatch
    ):
        install(
            monkeypatch,
            {
                GATEWAY: Proc(OUTSIDE_PYTHON, LAUNCHD, HOLDER),
                SHELL: Proc(ZSH, OTHER, OTHER, CONTROLT),
                OTHER: Proc(TERMINAL_APP, LAUNCHD, OTHER),
                HOLDER: Proc(EDITOR_APP, LAUNCHD, HOLDER),
            },
        )
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp(KIND_OTHER_APP, "Some Editor")

    def test_the_holders_own_terminal_does_not_count(self, monkeypatch):
        install(
            monkeypatch,
            {
                GATEWAY: Proc(OUTSIDE_PYTHON, LAUNCHD, HOLDER),
                HOLDER: Proc(EDITOR_APP, LAUNCHD, HOLDER, CONTROLT),
            },
        )
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp(KIND_OTHER_APP, "Some Editor")

    def test_a_process_without_a_terminal_is_not_read_for_its_record(self, monkeypatch):
        read = install(
            monkeypatch,
            {
                GATEWAY: Proc(OUTSIDE_PYTHON, LAUNCHD, HOLDER),
                SHELL: Proc(ZSH, HOLDER, HOLDER),
                HOLDER: Proc(EDITOR_APP, LAUNCHD, HOLDER),
            },
        )
        # The gateway itself has no terminal either, so nothing makes this a terminal.
        assert permissions.responsible_app(GATEWAY).kind == KIND_OTHER_APP
        assert read == [GATEWAY]

    def test_a_holder_that_is_no_app_is_a_program_named_by_its_file(self, monkeypatch):
        install(
            monkeypatch,
            {
                GATEWAY: Proc(OUTSIDE_PYTHON, SHELL, HOLDER),
                HOLDER: Proc(SSH_PROGRAM, LAUNCHD, HOLDER),
            },
        )
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp(
            KIND_PROGRAM, "sshd-keygen-wrapper"
        )

    @pytest.mark.parametrize(
        "image",
        [
            "/Applications/Kiro Crew.app/Contents/Frameworks/Helper.app/Contents/Helper",
            "/Applications/Kiro Crew.app/Contents/Resources/helper",
            "/Applications/.app/Contents/MacOS/x",
            "apps/relative.app/Contents/MacOS/x",
        ],
    )
    def test_only_an_apps_main_executable_is_an_app(self, monkeypatch, image):
        install(
            monkeypatch,
            {GATEWAY: Proc(OUTSIDE_PYTHON, HOLDER, HOLDER), HOLDER: Proc(image, LAUNCHD, HOLDER)},
        )
        assert permissions.responsible_app(GATEWAY).kind == KIND_PROGRAM

    def test_a_holder_whose_image_cannot_be_read_is_unknown(self, monkeypatch):
        install(
            monkeypatch,
            {GATEWAY: Proc(OUTSIDE_PYTHON, HOLDER, HOLDER), HOLDER: Proc("", LAUNCHD, HOLDER)},
        )
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp(KIND_UNKNOWN, "")


class TestASelfAnswerNamesNoHolder:
    """macOS answers "itself" for a launchd child and for an orphan alike.

    No app holds the grants then, so the answer names none, even when the live parent
    is an app: quitting that parent cannot move the grants anywhere.
    """

    @pytest.mark.parametrize("parent_image", [DESKTOP_APP, FRAMEWORK_PYTHON_APP])
    def test_a_live_app_parent_is_not_named(self, monkeypatch, parent_image):
        install(
            monkeypatch,
            {
                GATEWAY: Proc(BUNDLED_PYTHON, PARENT, GATEWAY),
                PARENT: Proc(parent_image, LAUNCHD, PARENT),
            },
        )
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp(KIND_SELF, "")

    def test_a_launchd_child_is_unnamed(self, monkeypatch):
        install(monkeypatch, {GATEWAY: Proc(BUNDLED_PYTHON, LAUNCHD, GATEWAY)})
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp(KIND_SELF, "")

    def test_a_parent_that_is_no_app_is_unnamed(self, monkeypatch):
        install(
            monkeypatch,
            {GATEWAY: Proc(OUTSIDE_PYTHON, SHELL, GATEWAY), SHELL: Proc(ZSH, LAUNCHD, SHELL)},
        )
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp(KIND_SELF, "")


class TestTheHolderIdentity:
    """What a desktop check is recorded for: the holder's kind and path, from two reads."""

    def _no_wider_reads(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _refuse(*_args):
            raise AssertionError("the holder identity reads only the record and one image")

        monkeypatch.setattr(macos_ffi, "process_parent_and_flags", _refuse)
        monkeypatch.setattr(macos_ffi, "all_pids", _refuse)

    @pytest.mark.parametrize(
        ("image", "bundle"),
        [
            (TERMINAL_APP, "/System/Applications/Utilities/Terminal.app"),
            (EDITOR_APP, "/Applications/Some Editor.app"),
            # A program that is no app's main executable is keyed by its own path.
            (SSH_PROGRAM, ""),
        ],
    )
    def test_a_named_holder_is_its_kind_and_path(self, monkeypatch, image, bundle):
        install(
            monkeypatch,
            {GATEWAY: Proc(OUTSIDE_PYTHON, SHELL, HOLDER), HOLDER: Proc(image, LAUNCHD, HOLDER)},
        )
        self._no_wider_reads(monkeypatch)
        expected = (permissions.HOLDER_APP, bundle) if bundle else (KIND_PROGRAM, image)
        assert permissions.holder_identity(GATEWAY) == expected

    def test_two_terminals_are_two_holders(self, monkeypatch):
        table = {GATEWAY: Proc(OUTSIDE_PYTHON, SHELL, HOLDER)}
        install(monkeypatch, table)
        table[HOLDER] = Proc(TERMINAL_APP, LAUNCHD, HOLDER)
        under_terminal = permissions.holder_identity(GATEWAY)
        table[HOLDER] = Proc("/Applications/iTerm.app/Contents/MacOS/iTerm2", LAUNCHD, HOLDER)
        assert permissions.holder_identity(GATEWAY) != under_terminal

    def test_a_self_record_is_self_with_no_path(self, monkeypatch):
        install(
            monkeypatch,
            {
                GATEWAY: Proc(BUNDLED_PYTHON, PARENT, GATEWAY),
                PARENT: Proc(DESKTOP_APP, LAUNCHD, PARENT),
            },
        )
        self._no_wider_reads(monkeypatch)
        assert permissions.holder_identity(GATEWAY) == (KIND_SELF, "")

    def test_no_record_is_unknown(self, monkeypatch):
        install(monkeypatch, {GATEWAY: Proc(OUTSIDE_PYTHON, PARENT, -1)})
        assert permissions.holder_identity(GATEWAY) == (KIND_UNKNOWN, "")

    def test_a_holder_whose_image_cannot_be_read_is_unknown(self, monkeypatch):
        install(
            monkeypatch,
            {GATEWAY: Proc(OUTSIDE_PYTHON, HOLDER, HOLDER), HOLDER: Proc("", LAUNCHD, HOLDER)},
        )
        assert permissions.holder_identity(GATEWAY) == (KIND_UNKNOWN, "")

    def test_off_macos_or_with_no_pid_it_reads_nothing(self, monkeypatch):
        read = install(monkeypatch, {GATEWAY: Proc(OUTSIDE_PYTHON, SHELL, GATEWAY)})
        assert permissions.holder_identity(0) == (KIND_UNKNOWN, "")
        monkeypatch.setattr(permissions.platform_compat, "IS_MACOS", False, raising=False)
        assert permissions.holder_identity(GATEWAY) == (KIND_UNKNOWN, "")
        assert read == []

    def test_a_native_fault_is_unknown(self, monkeypatch):
        def _fault(_pid):
            raise OSError("libproc is unavailable")

        install(monkeypatch, {})
        monkeypatch.setattr(macos_ffi, "responsible_pid", _fault)
        assert permissions.holder_identity(GATEWAY) == (KIND_UNKNOWN, "")


class TestItNeverRaises:
    def test_off_macos_it_reads_nothing(self, monkeypatch):
        read = install(monkeypatch, {GATEWAY: Proc(OUTSIDE_PYTHON, LAUNCHD, GATEWAY)})
        monkeypatch.setattr(permissions.platform_compat, "IS_MACOS", False, raising=False)
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp()
        assert read == []

    def test_a_native_fault_reads_unknown(self, monkeypatch):
        def _fault(_pid):
            raise OSError("libproc is unavailable")

        install(monkeypatch, {})
        monkeypatch.setattr(macos_ffi, "responsible_pid", _fault)
        assert permissions.responsible_app(GATEWAY) == ResponsibleApp()

    def test_a_pid_below_one_reads_unknown(self, monkeypatch):
        install(monkeypatch, {})
        assert permissions.responsible_app(0) == ResponsibleApp()


class TestTheNameIsCleanAndShort:
    def test_control_and_format_characters_are_dropped(self):
        assert clean_name("\u202eTerm\ninal\u200b") == "Terminal"

    def test_the_name_is_capped(self):
        assert clean_name("x" * (MAX_NAME_CHARS + 10)) == "x" * MAX_NAME_CHARS

    def test_a_bundle_name_is_cleaned_before_it_is_sent(self, monkeypatch):
        image = "/Applications/Odd\u202e\nName.app/Contents/MacOS/odd"
        install(
            monkeypatch,
            {GATEWAY: Proc(OUTSIDE_PYTHON, LAUNCHD, HOLDER), HOLDER: Proc(image, LAUNCHD, HOLDER)},
        )
        assert permissions.responsible_app(GATEWAY).name == "OddName"


class TestTheWireIsClosed:
    @pytest.mark.parametrize("kind", sorted(RESPONSIBLE_KINDS))
    def test_every_kind_round_trips(self, kind):
        assert from_wire({"kind": kind, "name": "App"}) == ResponsibleApp(kind, "App")

    @pytest.mark.parametrize(
        "raw",
        [
            None,
            "terminal",
            {"kind": "admin", "name": "App"},
            {"kind": "terminal", "name": 7},
            {"kind": "terminal"},
            {"name": "App"},
        ],
    )
    def test_anything_else_reads_unknown(self, raw):
        assert from_wire(raw) == ResponsibleApp()

    @pytest.mark.parametrize(
        ("kind", "raw", "kept"),
        [
            (KIND_OTHER_APP, True, True),
            (KIND_OTHER_APP, 1, False),
            (KIND_OTHER_APP, "true", False),
            (KIND_OTHER_APP, None, False),
            (KIND_TERMINAL, True, False),
        ],
    )
    def test_the_page_hears_of_the_apps_own_gateway_only_when_true(self, kind, raw, kept):
        sent = {"kind": kind, "name": "App", "app_started_gateway": raw}
        block = cu_api._normalize_permissions({"responsible": sent})
        want = {"kind": kind, "name": "App"} | ({"app_started_gateway": True} if kept else {})
        assert block["responsible"] == want

    def test_the_config_route_cleans_what_the_child_printed(self):
        block = cu_api._normalize_permissions(
            {
                "accessibility": "granted",
                "screen_recording": "missing",
                "responsible": {"kind": "terminal", "name": "\u202e" + "T" * 100},
                "responsible_hint": "an English sentence from the child",
            }
        )
        assert block["responsible"] == {"kind": "terminal", "name": "T" * MAX_NAME_CHARS}
        assert block["responsible_hint"] == ""

    def test_a_kind_outside_the_set_never_reaches_the_page(self):
        block = cu_api._normalize_permissions({"responsible": {"kind": "admin", "name": "x"}})
        assert block["responsible"] == {"kind": KIND_UNKNOWN, "name": ""}


def test_the_probe_child_reads_the_app_responsible_for_its_parent(monkeypatch):
    """The child's parent is the gateway, whose grants are the ones that matter."""
    asked: list[int] = []

    def _reading(pid: int) -> ResponsibleApp:
        asked.append(pid)
        return ResponsibleApp(KIND_TERMINAL, "Terminal")

    monkeypatch.setattr(permission_probe, "responsible_app", _reading)
    payload = permission_probe.probe_payload()
    assert asked == [os.getppid()]
    assert payload["responsible"] == {"kind": KIND_TERMINAL, "name": "Terminal"}
    assert payload["responsible_hint"] == ""


class TestTheDoctor:
    @staticmethod
    def _lock(monkeypatch, pid):
        from kiro_crew import gateway_lock

        monkeypatch.setattr(gateway_lock, "lock_holder", lambda _home: SimpleNamespace(pid=pid))

    def test_it_reads_the_running_gateway(self, monkeypatch):
        asked: list[int] = []
        self._lock(monkeypatch, GATEWAY)
        monkeypatch.setattr(
            permissions,
            "responsible_app",
            lambda pid: asked.append(pid) or ResponsibleApp(KIND_TERMINAL, "Terminal"),
        )
        assert cu_cli._responsible_reading() == {
            "kind": KIND_TERMINAL,
            "name": "Terminal",
            "subject": cu_cli.SUBJECT_GATEWAY,
        }
        assert asked == [GATEWAY]

    def test_its_json_keeps_its_three_keys(self, monkeypatch):
        self._lock(monkeypatch, GATEWAY)
        reading = ResponsibleApp(KIND_OTHER_APP, "Editor", app_started_gateway=True)
        monkeypatch.setattr(permissions, "responsible_app", lambda _pid: reading)
        assert cu_cli._responsible_reading() == {
            "kind": KIND_OTHER_APP,
            "name": "Editor",
            "subject": cu_cli.SUBJECT_GATEWAY,
        }

    def test_with_no_gateway_it_reads_itself(self, monkeypatch):
        asked: list[int] = []
        self._lock(monkeypatch, None)
        monkeypatch.setattr(
            permissions, "responsible_app", lambda pid: asked.append(pid) or ResponsibleApp()
        )
        assert cu_cli._responsible_reading()["subject"] == cu_cli.SUBJECT_COMMAND
        assert asked == [os.getpid()]

    def test_a_lock_that_cannot_be_read_falls_back_to_itself(self, monkeypatch):
        from kiro_crew import gateway_lock

        def _unreadable(_home):
            raise OSError("the lock file is not a regular file")

        asked: list[int] = []
        monkeypatch.setattr(gateway_lock, "lock_holder", _unreadable)
        monkeypatch.setattr(
            permissions, "responsible_app", lambda pid: asked.append(pid) or ResponsibleApp()
        )
        assert cu_cli._responsible_reading()["subject"] == cu_cli.SUBJECT_COMMAND
        assert asked == [os.getpid()]

    @pytest.mark.parametrize(
        ("app", "line"),
        [
            (
                ResponsibleApp(KIND_THIS_APP, "Kiro Crew"),
                "Kiro Crew, the app that started Kiro Crew",
            ),
            (
                ResponsibleApp(KIND_TERMINAL, "iTerm"),
                "iTerm, the terminal Kiro Crew was started from",
            ),
            (ResponsibleApp(KIND_OTHER_APP, "Editor"), "Editor, the app that started Kiro Crew"),
            (
                ResponsibleApp(KIND_PROGRAM, "sshd-keygen-wrapper"),
                "sshd-keygen-wrapper, the program that started Kiro Crew",
            ),
            (
                ResponsibleApp(KIND_UNKNOWN, ""),
                "the app that started Kiro Crew (macOS did not say which)",
            ),
            # A named kind with no name names no one.
            (
                ResponsibleApp(KIND_TERMINAL, ""),
                "the app that started Kiro Crew (macOS did not say which)",
            ),
        ],
    )
    def test_the_grant_line_is_rendered_from_the_kind(self, app, line):
        assert cu_cli.grant_to_line(app) == line

    @pytest.mark.parametrize("name", ["Kiro Crew", "Python", ""])
    def test_a_self_answer_gives_the_start_remedy_whatever_it_names(self, name):
        line = cu_cli.grant_to_line(ResponsibleApp(KIND_SELF, name))
        assert line.startswith("macOS holds Kiro Crew's own program responsible")
        assert line.endswith("Start it from the desktop app or a terminal you keep open.")
        assert "reopen" not in line

    def test_off_macos_the_report_reads_no_responsible_app(self, monkeypatch):
        def _no_reading():
            raise AssertionError("the responsible app was read off macOS")

        fake = SimpleNamespace(
            status=lambda: SimpleNamespace(supported=True, reason="", platform_id="linux"),
            probe_permissions=lambda: SimpleNamespace(
                accessibility="unsupported", screen_recording="unsupported"
            ),
        )
        monkeypatch.setattr(cu_cli.service, "get_shared_service", lambda: fake)
        monkeypatch.setattr(cu_cli, "_responsible_reading", _no_reading)
        report = cu_cli.build_doctor_report()
        assert report["permissions"]["responsible"]["kind"] == KIND_UNKNOWN


class TestTheNativeReads:
    """The three wrappers over libproc, against a fake library."""

    @staticmethod
    def _proc(monkeypatch, **functions):
        monkeypatch.setattr(
            macos_ffi, "_frameworks", lambda: SimpleNamespace(proc=SimpleNamespace(**functions))
        )

    def test_the_pid_list_is_read_into_a_buffer_sized_from_the_count(self, monkeypatch):
        # Above every pid an OS allocates, and inside a C int.
        fake_pids = [2_000_000_001, 2_000_000_002, 0]

        def listallpids(buf, size):
            if buf is None:
                return len(fake_pids)
            for i, pid in enumerate(fake_pids):
                buf[i] = pid
            return len(fake_pids)

        self._proc(monkeypatch, proc_listallpids=listallpids)
        assert macos_ffi.all_pids() == [2_000_000_001, 2_000_000_002]

    def test_the_pid_list_buffer_is_capped(self, monkeypatch):
        sizes: list[int] = []

        def listallpids(buf, size):
            if buf is None:
                return 10 * macos_ffi.MAX_LISTED_PIDS
            sizes.append(size)
            return 10 * macos_ffi.MAX_LISTED_PIDS

        self._proc(monkeypatch, proc_listallpids=listallpids)
        assert macos_ffi.all_pids() == []
        assert sizes == [macos_ffi.MAX_LISTED_PIDS * ctypes.sizeof(ctypes.c_int)]

    def test_a_failed_count_lists_nothing(self, monkeypatch):
        self._proc(monkeypatch, proc_listallpids=lambda buf, size: -1)
        assert macos_ffi.all_pids() == []

    def test_the_short_bsd_info_is_decoded_at_its_offsets(self, monkeypatch):
        def pidinfo(pid, flavor, arg, buf, size):
            assert flavor == macos_ffi.PROC_PIDT_SHORTBSDINFO
            raw = bytearray(size)
            struct.pack_into("<I", raw, macos_ffi.PROC_BSDSHORTINFO_PPID_OFFSET, 4242)
            struct.pack_into("<I", raw, macos_ffi.PROC_BSDSHORTINFO_FLAGS_OFFSET, CONTROLT | 0x10)
            ctypes.memmove(buf, bytes(raw), size)
            return size

        self._proc(monkeypatch, proc_pidinfo=pidinfo)
        assert macos_ffi.process_parent_and_flags(GATEWAY) == (4242, CONTROLT | 0x10)

    def test_a_short_read_is_no_answer(self, monkeypatch):
        self._proc(monkeypatch, proc_pidinfo=lambda pid, flavor, arg, buf, size: size - 1)
        assert macos_ffi.process_parent_and_flags(GATEWAY) is None

    @pytest.mark.parametrize(("answer", "expected"), [(4242, 4242), (0, -1), (-1, -1)])
    def test_the_record_answer_is_a_pid_or_minus_one(self, monkeypatch, answer, expected):
        self._proc(monkeypatch, responsibility_get_pid_responsible_for_pid=lambda pid: answer)
        assert macos_ffi.responsible_pid(GATEWAY) == expected

    def test_a_macos_without_the_record_reads_minus_one(self, monkeypatch):
        self._proc(monkeypatch)
        assert macos_ffi.responsible_pid(GATEWAY) == -1
