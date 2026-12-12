"""The program file Windows reports for a window, and whether this gateway can judge it.

Three readers, each tested on any host through the seams the Windows driver already
uses:

* ``windows_ffi._image_path`` asks the kernel (``QueryFullProcessImageNameW``) for the
  file a process was created from; the native library is replaced by a scripted one;
* ``windows_program_identity.read_image_path`` accepts that path only when it still
  names itself, with the long-name and resolution reads staged;
* the gateway facts (32-bit on 64-bit Windows, an elevated token) are read once per
  process and refuse every allowed-apps match before any file is examined.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from computer_use_identity_helpers import (
    DOWNLOADED_EDGE,
    INSTALLED_EDGE,
    PROGRAM_FILES,
    stage_program_files,
)
from computer_use_scripted_win32 import CURRENT_PROCESS, ScriptedWin32, set_out

from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use import windows_program_identity as identity
from kiro_crew.computer_use.app_identity import (
    ANCHOR_IMAGE_PATH,
    EMPTY_LIST_REMEDY,
    REASON_DOWNLOADED_DRIVER,
    REASON_DRIVER_CANNOT_CHECK,
    REASON_UNCHECKED,
)
from kiro_crew.computer_use.types import (
    AppRef,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.platform_compat import IS_WINDOWS


class _Kernel32:
    """A scripted ``kernel32`` for the image-path reader.

    ``QueryFullProcessImageNameW`` reports *path* when it fits the caller's buffer and
    otherwise fails with ``ERROR_INSUFFICIENT_BUFFER``, as the real call does.
    """

    def __init__(self, path: str, *, opened: int = 0x99) -> None:
        self.path = path
        self.opened = opened
        self.sizes: list[int] = []
        self.flags: list[int] = []
        self.closed: list[int] = []
        self.last_error = 0

    def OpenProcess(self, access, inherit, pid):  # noqa: N802 - the Win32 name
        return self.opened

    def QueryFullProcessImageNameW(self, handle, flags, buf, size):  # noqa: N802
        capacity = size._obj.value
        self.sizes.append(capacity)
        self.flags.append(flags)
        if len(self.path) + 1 > capacity:
            self.last_error = ffi.ERROR_INSUFFICIENT_BUFFER
            return 0
        buf.value = self.path
        size._obj.value = len(self.path)
        return 1

    def CloseHandle(self, handle):  # noqa: N802
        self.closed.append(handle)
        return 1


def _stage_kernel(monkeypatch, kernel: _Kernel32) -> None:
    monkeypatch.setattr(ffi, "_libraries", lambda: {"kernel32": kernel})
    # The owner modules' ``_ct`` binding, never the stdlib ``ctypes`` it names.
    last_error = SimpleNamespace(
        set_last_error=lambda code: None, get_last_error=lambda: kernel.last_error
    )
    monkeypatch.setattr(ffi, "_ct", last_error)


class TestTheKernelImageReader:
    def test_image_path_comes_from_the_kernel_image_name_reader(self, monkeypatch) -> None:
        kernel = _Kernel32(INSTALLED_EDGE)
        _stage_kernel(monkeypatch, kernel)
        assert ffi._image_path(42) == INSTALLED_EDGE
        assert kernel.flags == [0]  # the Win32 path form
        assert kernel.sizes == [ffi.IMAGE_PATH_CHARS]
        assert kernel.closed == [0x99]

    def test_a_long_image_path_grows_the_buffer(self, monkeypatch) -> None:
        deep = PROGRAM_FILES + "\\" + "\\".join(["folder"] * 300) + "\\app.exe"
        assert len(deep) > ffi.IMAGE_PATH_CHARS
        kernel = _Kernel32(deep)
        _stage_kernel(monkeypatch, kernel)
        assert ffi._image_path(42) == deep
        assert kernel.sizes == [ffi.IMAGE_PATH_CHARS, ffi.IMAGE_PATH_MAX_CHARS]
        assert kernel.closed == [0x99]

    def test_a_path_longer_than_windows_allows_is_never_returned_cut_off(self, monkeypatch) -> None:
        kernel = _Kernel32("C:\\" + "a" * ffi.IMAGE_PATH_MAX_CHARS)
        _stage_kernel(monkeypatch, kernel)
        assert ffi._image_path(42) == ""
        assert kernel.closed == [0x99]

        class _FillsTheBuffer(_Kernel32):
            """Reports success with a length that fills the whole buffer."""

            def QueryFullProcessImageNameW(self, handle, flags, buf, size):  # noqa: N802
                # The written length is left at the buffer's size.
                buf.value = self.path[: size._obj.value - 1]
                return 1

        _stage_kernel(monkeypatch, _FillsTheBuffer(INSTALLED_EDGE))
        assert ffi._image_path(42) == ""

    def test_an_unreadable_image_path_leaves_the_listing_intact(self, monkeypatch) -> None:
        """A process that cannot be opened, or a reader that faults, reads as ``""``."""
        _stage_kernel(monkeypatch, _Kernel32(INSTALLED_EDGE, opened=0))
        assert ffi._image_path(4) == ""

        class _Faulting(_Kernel32):
            def QueryFullProcessImageNameW(self, *args):  # noqa: N802
                raise OSError("access violation reading the process")

        faulting = _Faulting(INSTALLED_EDGE)
        _stage_kernel(monkeypatch, faulting)
        assert ffi._image_path(4) == ""
        assert faulting.closed == [0x99]

        from kiro_crew.computer_use import apps_windows

        unread = ffi.WindowInfo(
            hwnd=0x10,
            root_hwnd=0x10,
            pid=4,
            title="Editor",
            class_name="Cls",
            exe_name="editor.exe",
            bounds=(0.0, 0.0, 10.0, 10.0),
            image_path="",
        )
        monkeypatch.setattr(ffi, "window_list", lambda: [unread])
        monkeypatch.setattr(apps_windows.enable_state, "dashboard_bot_name", lambda: "")
        (ref,) = apps_windows.list_apps()
        assert (ref.name, ref.bundle_id, ref.image_path) == ("editor", "editor.exe", "")
        assert ref.anchor == ANCHOR_IMAGE_PATH


class TestAReportedPathMustNameItself:
    def test_short_names_resolve_to_the_long_name(self, monkeypatch) -> None:
        short = "C:\\PROGRA~2\\MICROS~1\\Edge\\APPLIC~1\\msedge.exe"
        stage_program_files(monkeypatch, links={short: INSTALLED_EDGE})
        monkeypatch.setattr(identity, "_long_path", lambda p: INSTALLED_EDGE if p == short else p)
        reading = identity.read_image_path(short)
        assert reading.issue == ""
        assert reading.canonical == INSTALLED_EDGE

    def test_the_win32_prefix_and_case_are_not_a_difference(self, monkeypatch) -> None:
        stage_program_files(monkeypatch, links={INSTALLED_EDGE: INSTALLED_EDGE.upper()})
        reading = identity.read_image_path("\\\\?\\" + INSTALLED_EDGE)
        assert reading.issue == ""
        assert reading.canonical == INSTALLED_EDGE.upper()

    def test_a_path_that_now_resolves_elsewhere_names_another_file(self, monkeypatch) -> None:
        stage_program_files(monkeypatch, links={INSTALLED_EDGE: DOWNLOADED_EDGE})
        reading = identity.read_image_path(INSTALLED_EDGE)
        assert reading.issue == identity.ISSUE_ELSEWHERE
        assert identity.image_anchor_refusal(INSTALLED_EDGE) == (
            identity.REASON_RESOLVES_ELSEWHERE.format(path=INSTALLED_EDGE)
        )

    @pytest.mark.parametrize(
        "reported",
        [
            "\\\\server\\share\\msedge.exe",
            "\\\\?\\UNC\\server\\share\\msedge.exe",
            "\\\\.\\C:\\Windows\\System32\\notepad.exe",
            "\\\\?\\GLOBALROOT\\Device\\HarddiskVolume3\\Windows\\notepad.exe",
            "msedge.exe",
            "C:msedge.exe",
        ],
    )
    def test_installed_program_check_refuses_unc_and_device_paths(
        self, monkeypatch, reported: str
    ) -> None:
        staged = stage_program_files(monkeypatch)
        assert identity.read_image_path(reported).issue == identity.ISSUE_UNSUPPORTED_FORM
        refusal = identity.image_anchor_refusal(reported)
        assert refusal is not None
        assert "is not installed for all users" in refusal
        assert staged.resolved == []

    def test_installed_program_check_refuses_a_mapped_network_drive(self, monkeypatch) -> None:
        mapped = "Z:\\Tools\\msedge.exe"
        stage_program_files(monkeypatch, links={mapped: "\\\\server\\share\\Tools\\msedge.exe"})
        assert identity.read_image_path(mapped).issue == identity.ISSUE_UNSUPPORTED_FORM

    def test_installed_program_check_refuses_a_stream_name(self, monkeypatch) -> None:
        streamed = INSTALLED_EDGE + ":payload"
        stage_program_files(monkeypatch)
        assert identity.read_image_path(streamed).issue == identity.ISSUE_UNSUPPORTED_FORM
        assert identity.image_anchor_refusal(streamed) == (
            identity.REASON_NOT_INSTALLED_FOR_ALL.format(path=streamed)
        )

    def test_an_unreported_or_unresolvable_path_is_unreported(self, monkeypatch) -> None:
        stage_program_files(monkeypatch, unresolvable=[INSTALLED_EDGE])
        assert identity.read_image_path("").issue == identity.ISSUE_UNREPORTED
        assert identity.read_image_path(INSTALLED_EDGE).issue == identity.ISSUE_UNRESOLVED
        assert identity.image_anchor_refusal("") == identity.REASON_UNREPORTED
        assert identity.image_anchor_refusal(INSTALLED_EDGE) == (
            identity.REASON_UNRESOLVED.format(path=INSTALLED_EDGE)
        )

    def test_a_program_on_a_network_drive_is_refused_before_it_is_read(self, monkeypatch) -> None:
        mapped = "Z:\\Tools\\msedge.exe"
        staged = stage_program_files(monkeypatch, remote_drives=["Z"])
        assert identity.read_image_path(mapped).issue == identity.ISSUE_UNSUPPORTED_FORM
        assert staged.drives == ["Z:"]
        assert staged.resolved == []

    @pytest.mark.parametrize("drive_type", [None, 0, 1, 4])
    def test_a_drive_that_is_not_local_or_cannot_be_read_anchors_nothing(
        self, monkeypatch, drive_type: "int | None"
    ) -> None:
        staged = stage_program_files(monkeypatch)
        monkeypatch.setattr(identity, "_drive_type", lambda _p: drive_type)
        assert identity.read_image_path(INSTALLED_EDGE).issue == identity.ISSUE_UNSUPPORTED_FORM
        assert staged.resolved == []

    def test_a_reported_path_that_only_casefolds_to_where_it_resolves_names_another_file(
        self, monkeypatch
    ) -> None:
        """A ligature folder is not the folder its casefold spells, so the path moved."""
        twin = INSTALLED_EDGE.replace("Program Files", "Program \ufb01les")
        assert twin.casefold() == INSTALLED_EDGE.casefold()
        stage_program_files(monkeypatch, links={twin: INSTALLED_EDGE})
        assert identity.read_image_path(twin).issue == identity.ISSUE_ELSEWHERE


#: Every refusal the Windows identity module exports, by name, so one it adds is covered.
_IDENTITY_REASONS = sorted(name for name in identity.__all__ if name.startswith("REASON_"))


class TestEveryRefusalNamesARemedy:
    def test_the_identity_reasons_are_all_swept(self) -> None:
        assert len(_IDENTITY_REASONS) >= 7
        assert {"REASON_CHANGEABLE", "REASON_ELEVATED", "REASON_WOW64"} <= set(_IDENTITY_REASONS)

    @pytest.mark.parametrize(
        "reason",
        [getattr(identity, name) for name in _IDENTITY_REASONS]
        + [REASON_UNCHECKED, REASON_DRIVER_CANNOT_CHECK, REASON_DOWNLOADED_DRIVER],
        ids=_IDENTITY_REASONS
        + ["REASON_UNCHECKED", "REASON_DRIVER_CANNOT_CHECK", "REASON_DOWNLOADED_DRIVER"],
    )
    def test_every_allowed_apps_refusal_names_the_empty_list_remedy(self, reason: str) -> None:
        assert reason.endswith(EMPTY_LIST_REMEDY)

    def test_a_path_that_could_not_be_opened_is_not_called_unreported(self) -> None:
        assert "did not report" not in identity.REASON_UNRESOLVED
        assert "{path}" in identity.REASON_UNRESOLVED


def _image_ref(path: str) -> AppRef:
    return AppRef(
        name="msedge", pid=7, bundle_id="msedge.exe", anchor=ANCHOR_IMAGE_PATH, image_path=path
    )


class TestTheGatewayMustBeAbleToJudge:
    def test_an_elevated_gateway_refuses_without_probing(self, monkeypatch) -> None:
        staged = stage_program_files(monkeypatch, elevated=True)
        answer = WindowsBackend().verify_anchor(_image_ref(INSTALLED_EDGE))
        assert answer == identity.REASON_ELEVATED
        assert staged.resolved == []
        assert staged.judged == []

    def test_a_32_bit_gateway_on_64_bit_windows_refuses_with_a_named_reason(
        self, monkeypatch
    ) -> None:
        staged = stage_program_files(monkeypatch, wow64=True)
        asked: list[str] = []
        monkeypatch.setattr(
            identity, "is_elevated_gateway", lambda: asked.append("elevated") or False
        )
        answer = WindowsBackend().verify_anchor(_image_ref(INSTALLED_EDGE))
        assert answer == identity.REASON_WOW64
        assert asked == []
        assert staged.resolved == []

    @pytest.mark.parametrize("wow64, elevated", [(None, False), (False, None)])
    def test_an_unreadable_gateway_fact_refuses(self, monkeypatch, wow64, elevated) -> None:
        stage_program_files(monkeypatch, wow64=wow64, elevated=elevated)
        assert WindowsBackend().verify_anchor(_image_ref(INSTALLED_EDGE)) == REASON_UNCHECKED

    def test_a_standard_64_bit_gateway_judges_the_file(self, monkeypatch) -> None:
        staged = stage_program_files(monkeypatch)
        backend = WindowsBackend()
        assert backend.verify_anchor(_image_ref(INSTALLED_EDGE)) is None
        refusal = backend.verify_anchor(_image_ref(DOWNLOADED_EDGE))
        assert refusal == identity.REASON_NOT_INSTALLED_FOR_ALL.format(path=DOWNLOADED_EDGE)
        assert staged.judged == [INSTALLED_EDGE, DOWNLOADED_EDGE]

    def test_a_ref_the_driver_did_not_anchor_is_refused(self, monkeypatch) -> None:
        stage_program_files(monkeypatch)
        plain = AppRef(name="msedge", pid=7, bundle_id="msedge.exe")
        assert WindowsBackend().verify_anchor(plain) == REASON_UNCHECKED

    def test_a_gateway_fact_is_read_once_and_a_failed_read_is_retried(self, monkeypatch) -> None:
        reads: list[str] = []
        answers = iter([None, True])

        def read_wow64() -> "bool | None":
            reads.append("wow64")
            return next(answers)

        monkeypatch.setattr(identity, "_read_is_wow64", read_wow64)
        assert identity.is_wow64_gateway() is None
        assert identity.is_wow64_gateway() is True
        assert identity.is_wow64_gateway() is True
        assert reads == ["wow64", "wow64"]

    @pytest.mark.skipif(IS_WINDOWS, reason="off Windows the readers have nothing to read")
    def test_off_windows_every_gateway_fact_is_unknown(self) -> None:
        assert identity.is_wow64_gateway() is None
        assert identity.is_elevated_gateway() is None
        assert identity.gateway_refusal() == REASON_UNCHECKED

    @pytest.mark.skipif(not IS_WINDOWS, reason="reads this process's own token")
    def test_on_windows_both_gateway_facts_are_readable(self) -> None:
        assert identity.is_wow64_gateway() in (True, False)
        assert identity.is_elevated_gateway() in (True, False)


_TOKEN = 0x70
#: A long path and the 8.3 spelling the scripted ``GetLongPathNameW`` expands.
_SHORT_EDGE = "C:\\PROGRA~2\\MICROS~1\\Edge\\APPLIC~1\\msedge.exe"


def _faults(*_args: object) -> object:
    raise OSError("the call faulted")


class TestTheIdentityReadersAnswerUnknownWhenACallFails:
    """The drive, long-name and gateway reads, against a scripted Windows on any host.

    Each answers ``None`` when its call fails, which the check turns into a refusal.
    """

    def test_the_drive_type_is_read_for_the_drive_root(self, monkeypatch) -> None:
        roots: list[object] = []
        win32 = ScriptedWin32(GetDriveTypeW=lambda root: roots.append(root) or 3)
        win32.install(monkeypatch)
        assert identity._drive_type(INSTALLED_EDGE) == 3
        assert roots == ["C:\\"]

    def test_a_drive_type_that_cannot_be_read_refuses_the_path(self, monkeypatch) -> None:
        win32 = ScriptedWin32(GetDriveTypeW=_faults).install(monkeypatch)
        assert identity._drive_type(INSTALLED_EDGE) is None
        assert identity.read_image_path(INSTALLED_EDGE).issue == identity.ISSUE_UNSUPPORTED_FORM
        assert win32.unscripted == []

    def test_the_long_name_is_read_in_full(self, monkeypatch) -> None:
        def long_path(_path: object, buffer: object, _size: object) -> int:
            if buffer is None:
                return len(INSTALLED_EDGE) + 1
            buffer.value = INSTALLED_EDGE  # type: ignore[attr-defined]
            return len(INSTALLED_EDGE)

        ScriptedWin32(GetLongPathNameW=long_path).install(monkeypatch)
        assert identity._long_path(_SHORT_EDGE) == INSTALLED_EDGE

    @pytest.mark.parametrize("answer", ["no-length", "nothing-written", "buffer-filled", "faults"])
    def test_a_long_name_that_cannot_be_read_in_full_is_unknown(
        self, monkeypatch, answer: str
    ) -> None:
        def long_path(_path: object, buffer: object, size: object) -> int:
            if answer == "faults":
                raise OSError("the call faulted")
            if buffer is None:
                return 0 if answer == "no-length" else len(INSTALLED_EDGE) + 1
            buffer.value = INSTALLED_EDGE[:-4]  # type: ignore[attr-defined]
            return 0 if answer == "nothing-written" else int(size)  # type: ignore[call-overload]

        win32 = ScriptedWin32(GetLongPathNameW=long_path).install(monkeypatch)
        assert identity._long_path(_SHORT_EDGE) is None
        assert win32.unscripted == []

    @pytest.mark.parametrize("flag", [True, False])
    def test_the_wow64_flag_is_read_from_this_process(self, monkeypatch, flag: bool) -> None:
        def is_wow64(process: object, answer: object) -> int:
            assert process == CURRENT_PROCESS
            set_out(answer, int(flag))
            return 1

        ScriptedWin32(IsWow64Process=is_wow64).install(monkeypatch)
        assert identity._read_is_wow64() is flag

    @pytest.mark.parametrize("failing", [lambda *_a: 0, _faults], ids=["refused", "faults"])
    def test_a_wow64_read_that_fails_is_unknown_and_refuses(self, monkeypatch, failing) -> None:
        win32 = ScriptedWin32(IsWow64Process=failing).install(monkeypatch)
        assert identity._read_is_wow64() is None
        assert identity.gateway_refusal() == REASON_UNCHECKED
        assert win32.unscripted == []

    @staticmethod
    def _elevation(elevated: int) -> "dict[str, object]":
        def open_token(_process: object, _access: object, token: object) -> int:
            set_out(token, _TOKEN)
            return 1

        def token_elevation(*args: object) -> int:
            set_out(args[2], elevated)
            return 1

        return {"OpenProcessToken": open_token, "GetTokenInformation": token_elevation}

    @pytest.mark.parametrize("elevated", [True, False])
    def test_the_elevation_is_read_from_this_process_token(
        self, monkeypatch, elevated: bool
    ) -> None:
        win32 = ScriptedWin32(**self._elevation(int(elevated))).install(monkeypatch)
        assert identity._read_is_elevated() is elevated
        assert win32.closed == [_TOKEN]

    @pytest.mark.parametrize(
        "failing, closed",
        [
            ({"OpenProcessToken": lambda *_a: 0}, []),
            ({"GetTokenInformation": lambda *_a: 0}, [_TOKEN]),
            ({"GetTokenInformation": _faults}, [_TOKEN]),
        ],
        ids=["token-unopened", "elevation-unread", "faults"],
    )
    def test_an_elevation_read_that_fails_is_unknown_and_refuses(
        self, monkeypatch, failing: dict, closed: list
    ) -> None:
        win32 = ScriptedWin32(**{**self._elevation(0), **failing})
        win32.script["IsWow64Process"] = lambda _process, answer: set_out(answer, 0) or 1
        win32.install(monkeypatch)
        assert identity._read_is_elevated() is None
        assert win32.closed == closed
        assert identity.gateway_refusal() == REASON_UNCHECKED
        assert win32.unscripted == []
