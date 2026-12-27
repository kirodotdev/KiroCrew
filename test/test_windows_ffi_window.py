"""``computer_use.windows_ffi_window`` — the per-window reads and the hit test, on every platform.

Each read reaches ``user32``, ``kernel32`` and ``psapi`` only through
``windows_ffi._libraries``, so a fake library patched on the facade drives the real
body on a Linux or macOS shard. These pin what each read returns when the API succeeds
and for each failure it reports: an empty answer, never a raised error, and never a
handle left open. :func:`window_list` builds a ``WINFUNCTYPE`` callback and is covered
on Windows by ``test_computer_use_windows_ffi.py``; here only the title flag it carries,
with the callback type replaced by the plain function, as
``test_computer_use_windows_launch_parked.py`` does.
"""

from __future__ import annotations

import ctypes
from contextlib import contextmanager

import pytest

from kiro_crew.computer_use import windows_ffi as ffi


class _Lib:
    """A fake DLL whose attributes are the functions it was built with."""

    def __init__(self, **functions: object) -> None:
        self.__dict__.update(functions)


def _install(monkeypatch: pytest.MonkeyPatch, **libs: _Lib) -> None:
    monkeypatch.setattr(ffi, "_libraries", lambda: libs)


class TestWindowText:
    def test_a_titled_window_returns_its_title(self, monkeypatch) -> None:
        seen: dict[str, int] = {}

        def get_text(handle, buf, size):
            seen["handle"], seen["size"] = handle.value, size
            buf.value = "Notes"
            return 5

        _install(
            monkeypatch, user32=_Lib(GetWindowTextLengthW=lambda h: 5, GetWindowTextW=get_text)
        )
        assert ffi.window_text(0x1234) == "Notes"
        # The buffer holds the title AND its terminator, or the last character is cut, and
        # one slot more, which a title that grew between the two calls fills.
        assert seen == {"handle": 0x1234, "size": 7}

    def test_an_untitled_window_is_empty_and_its_text_is_never_read(self, monkeypatch) -> None:
        def get_text(*args):
            raise AssertionError("GetWindowTextW must not run for a zero-length title")

        _install(
            monkeypatch, user32=_Lib(GetWindowTextLengthW=lambda h: 0, GetWindowTextW=get_text)
        )
        assert ffi.window_text(7) == ""

    @pytest.mark.parametrize("text, copied", [("", 0), ("\x00Payroll", 8)], ids=["fails", "nul"])
    def test_a_title_that_cannot_be_read_is_empty(self, monkeypatch, text, copied) -> None:
        """A copy that fails, or text that begins with a NUL, reads as "" like an
        untitled window, so ``window_list`` drops the window and no listing shows it."""

        def get_text(handle, buf, size):
            for at, char in enumerate(text):
                buf[at] = char
            return copied

        _install(
            monkeypatch, user32=_Lib(GetWindowTextLengthW=lambda h: 8, GetWindowTextW=get_text)
        )
        assert ffi.window_text(7) == ""

    @pytest.mark.parametrize(
        "title, text, read",
        [
            ("Safe\x00Payroll", "Safe", False),
            ("Safe\x00", "Safe", False),
            ("Safe Payroll", "Safe Payroll", True),
            ("\ud83dPayroll", "\ud83dPayroll", True),
            ("\U0001f600 Payroll", "\U0001f600 Payroll", True),
        ],
        ids=["nul-in-the-middle", "nul-last", "whole", "lone-surrogate", "surrogate-pair"],
    )
    def test_a_title_cut_at_a_nul_is_not_read_in_full(self, monkeypatch, title, text, read) -> None:
        """``buf.value`` stops at the first NUL, so a title shorter than the copy, in
        UTF-16 units, is not read in full; ``window_text`` still returns that text. A
        lone surrogate is one unit of the copy and a whole title, and a surrogate pair
        two units of one character."""
        raw = title.encode("utf-16-le", "surrogatepass")
        units = [int.from_bytes(raw[at : at + 2], "little") for at in range(0, len(raw), 2)]
        # The copy GetWindowTextW makes: UTF-16 units where wchar_t is 16 bits, as on
        # Windows; one character per code point where it is 32 bits.
        slots = [chr(u) for u in units] if ctypes.sizeof(ctypes.c_wchar) == 2 else list(title)

        def get_text(handle, buf, size):
            for at, char in enumerate(slots):
                buf[at] = char
            return len(units)

        _install(
            monkeypatch,
            user32=_Lib(GetWindowTextLengthW=lambda h: len(units), GetWindowTextW=get_text),
        )
        assert ffi.window_text_read(7) == (text, read)
        assert ffi.window_text(7) == text

    @pytest.mark.parametrize(
        "length, caption, text, read",
        [
            (4, "Safe!", "Safe", False),
            (4, "Safe Payroll", "Safe", False),
            (4, "Payroll", "Payr", False),
            (12, "Safe", "Safe", True),
            (12, "Safe Payroll", "Safe Payroll", True),
        ],
        ids=["grew-by-one-unit", "grew-by-many", "a-new-caption", "shrank", "unchanged"],
    )
    def test_a_title_that_grew_after_the_length_call_is_not_read_in_full(
        self, monkeypatch, length, caption, text, read
    ) -> None:
        """The length call and the copy are two calls, and the title can change between
        them. The copy fills at most the buffer less its terminator, as the API does, and
        the buffer has one slot past ``length``: a copy longer than ``length`` is a title
        that grew, so it is not read in full. The text is the first ``length`` units, so
        ``window_text`` returns what it did with a buffer of ``length + 1``."""

        def get_text(handle, buf, size):
            copied = caption[: size - 1]
            for at, char in enumerate(copied):
                buf[at] = char
            buf[len(copied)] = "\0"
            return len(copied)

        _install(
            monkeypatch,
            user32=_Lib(GetWindowTextLengthW=lambda h: length, GetWindowTextW=get_text),
        )
        assert ffi.window_text_read(7) == (text, read)
        assert ffi.window_text(7) == text


class TestWindowListCarriesTheTitleRead:
    def test_a_window_whose_title_was_cut_is_listed_with_the_flag(self, monkeypatch) -> None:
        """The enumeration keeps the window and its text, so every reader of the list
        sees what it saw before; the flag is what the window listing reads."""

        @contextmanager
        def _scope():
            yield

        class _User32:
            @staticmethod
            def IsWindowVisible(h):
                return True

            @staticmethod
            def EnumWindows(callback, param):
                for handle in (11, 12):
                    callback(handle, 0)
                return 1

        monkeypatch.setattr(ctypes, "WINFUNCTYPE", lambda *types: (lambda f: f), raising=False)
        monkeypatch.setattr(ffi, "_libraries", lambda: {"user32": _User32()})
        monkeypatch.setattr(ffi, "dpi_awareness_scope", _scope)
        monkeypatch.setattr(ffi, "window_text_read", lambda h: ("Safe", h == 11))
        monkeypatch.setattr(ffi, "window_is_on_screen", lambda h: True)
        monkeypatch.setattr(ffi, "window_root", lambda h: h)
        monkeypatch.setattr(ffi, "window_pid", lambda h: 42)
        monkeypatch.setattr(ffi, "window_class", lambda h: "Cls")
        monkeypatch.setattr(ffi, "window_bounds", lambda h: (0.0, 0.0, 10.0, 10.0))
        monkeypatch.setattr(ffi, "_exe_name", lambda pid: "app.exe")
        monkeypatch.setattr(ffi, "_image_path", lambda pid: "")
        listed = ffi.window_list()
        assert [(w.hwnd, w.title, w.title_read) for w in listed] == [
            (11, "Safe", True),
            (12, "Safe", False),
        ]


class TestWindowClass:
    def test_the_class_name_is_returned(self, monkeypatch) -> None:
        def get_class(handle, buf, size):
            buf.value = "Chrome_WidgetWin_1"
            return len(buf.value)

        _install(monkeypatch, user32=_Lib(GetClassNameW=get_class))
        assert ffi.window_class(9) == "Chrome_WidgetWin_1"

    def test_a_failed_read_is_empty(self, monkeypatch) -> None:
        _install(monkeypatch, user32=_Lib(GetClassNameW=lambda handle, buf, size: 0))
        assert ffi.window_class(9) == ""


class TestWindowPidAndRoot:
    def test_the_pid_comes_from_the_window(self, monkeypatch) -> None:
        def thread_process_id(handle, pid_ref):
            pid_ref._obj.value = 4242
            return 1

        _install(monkeypatch, user32=_Lib(GetWindowThreadProcessId=thread_process_id))
        assert ffi.window_pid(11) == 4242

    def test_the_root_is_the_ancestor_the_api_names(self, monkeypatch) -> None:
        seen: list[int] = []

        def ancestor(handle, flags):
            seen.append(flags)
            return 0x77

        _install(monkeypatch, user32=_Lib(GetAncestor=ancestor))
        assert ffi.window_root(0x10) == 0x77
        assert seen == [ffi.GA_ROOT]

    def test_a_window_with_no_ancestor_is_its_own_root(self, monkeypatch) -> None:
        _install(monkeypatch, user32=_Lib(GetAncestor=lambda handle, flags: 0))
        assert ffi.window_root(0x10) == 0x10


class TestWindowMenuOwner:
    @staticmethod
    def _menu(monkeypatch, *, thread: int = 7, answered: int = 1, owner: int = 0x51) -> list[int]:
        asked: list[int] = []

        def gui_thread_info(tid, info_ref):
            asked.append(tid)
            info = info_ref._obj
            assert info.cbSize == ctypes.sizeof(info), "Windows refuses an unset cbSize"
            info.hwndMenuOwner = owner
            return answered

        _install(
            monkeypatch,
            user32=_Lib(
                GetWindowThreadProcessId=lambda handle, pid_ref: thread,
                GetGUIThreadInfo=gui_thread_info,
                GetAncestor=lambda handle, flags: {0x51: 0x50}[handle.value],
            ),
        )
        return asked

    def test_the_root_of_the_threads_menu_owner_is_returned(self, monkeypatch) -> None:
        asked = self._menu(monkeypatch)
        assert ffi.window_menu_owner(0x60) == 0x50
        assert asked == [7]

    def test_a_dead_menu_never_asks_about_the_foreground_thread(self, monkeypatch) -> None:
        asked = self._menu(monkeypatch, thread=0)
        assert ffi.window_menu_owner(0x60) == 0
        assert asked == []

    @pytest.mark.parametrize("answer", [{"answered": 0}, {"owner": 0}], ids=["failed", "no-menu"])
    def test_no_named_owner_is_zero(self, monkeypatch, answer: dict[str, int]) -> None:
        self._menu(monkeypatch, **answer)
        assert ffi.window_menu_owner(0x60) == 0


class TestWindowBounds:
    def test_the_rect_becomes_left_top_width_height(self, monkeypatch) -> None:
        def window_rect(handle, rect_ref):
            rect = rect_ref._obj
            rect.left, rect.top, rect.right, rect.bottom = 10, 20, 310, 420
            return 1

        _install(monkeypatch, user32=_Lib(GetWindowRect=window_rect))
        assert ffi.window_bounds(5) == (10.0, 20.0, 300.0, 400.0)

    def test_a_failed_read_is_none_rather_than_a_rect_at_the_origin(self, monkeypatch) -> None:
        _install(monkeypatch, user32=_Lib(GetWindowRect=lambda handle, rect_ref: 0))
        assert ffi.window_bounds(5) is None


class TestExeName:
    def _libs(self, monkeypatch, *, handle: int, path: str, written: int) -> list[str]:
        calls: list[str] = []

        def open_process(access, inherit, pid):
            calls.append(f"open:{access}:{inherit}:{pid}")
            return handle

        def module_file_name(process, module, buf, size):
            calls.append(f"name:{process}:{size}")
            buf.value = path
            return written

        def close_handle(process):
            calls.append(f"close:{process}")
            return 1

        _install(
            monkeypatch,
            kernel32=_Lib(OpenProcess=open_process, CloseHandle=close_handle),
            psapi=_Lib(GetModuleFileNameExW=module_file_name),
        )
        return calls

    def test_the_image_name_is_the_last_path_component(self, monkeypatch) -> None:
        calls = self._libs(
            monkeypatch, handle=0x50, path="C:\\Program Files\\App\\app.exe", written=29
        )
        assert ffi._exe_name(1234) == "app.exe"
        access = ffi.PROCESS_QUERY_LIMITED_INFORMATION
        assert calls == [f"open:{access}:False:1234", "name:80:512", "close:80"]

    def test_a_forward_slash_path_splits_the_same_way(self, monkeypatch) -> None:
        self._libs(monkeypatch, handle=0x50, path="C:/tools/bin/tool.exe", written=21)
        assert ffi._exe_name(1) == "tool.exe"

    def test_a_process_that_cannot_be_opened_is_empty(self, monkeypatch) -> None:
        calls = self._libs(monkeypatch, handle=0, path="unused", written=6)
        assert ffi._exe_name(1) == ""
        assert [c for c in calls if not c.startswith("open:")] == []

    def test_a_failed_name_read_is_empty_and_still_closes_the_handle(self, monkeypatch) -> None:
        calls = self._libs(monkeypatch, handle=0x50, path="", written=0)
        assert ffi._exe_name(1) == ""
        assert calls[-1] == "close:80"


class TestRootWindowAtPoint:
    def _libs(self, monkeypatch, *, under: int, root: int) -> list[object]:
        seen: list[object] = []

        @contextmanager
        def scope():
            seen.append("enter")
            yield
            seen.append("exit")

        def window_from_point(point):
            seen.append((point.x, point.y))
            return under

        def ancestor(handle, flags):
            seen.append("ancestor")
            return root

        monkeypatch.setattr(ffi, "dpi_awareness_scope", scope)
        _install(monkeypatch, user32=_Lib(WindowFromPoint=window_from_point, GetAncestor=ancestor))
        return seen

    def test_the_point_is_floored_and_read_inside_the_dpi_scope(self, monkeypatch) -> None:
        seen = self._libs(monkeypatch, under=0x10, root=0x20)
        assert ffi.root_window_at_point(-100.5, 20.9) == 0x20
        # Read inside ONE awareness scope, at the SAME pixel the click normalizes:
        # floor, never truncation toward zero.
        assert seen == ["enter", (-101, 20), "ancestor", "exit"]

    def test_nothing_under_the_point_is_zero(self, monkeypatch) -> None:
        self._libs(monkeypatch, under=0, root=0x20)
        assert ffi.root_window_at_point(5.0, 5.0) == 0

    def test_a_point_on_a_top_level_window_is_that_window(self, monkeypatch) -> None:
        self._libs(monkeypatch, under=0x10, root=0)
        assert ffi.root_window_at_point(5.0, 5.0) == 0x10


class TestDpiScopeEdges:
    def test_a_host_without_the_setter_runs_the_block_unchanged(self, monkeypatch) -> None:
        _install(monkeypatch, user32=_Lib())
        ran: list[int] = []
        with ffi.dpi_awareness_scope():
            ran.append(1)
        assert ran == [1]

    def test_a_failed_restore_is_swallowed_after_the_block_ran(self, monkeypatch) -> None:
        calls: list[object] = []

        def setter(context):
            calls.append(context)
            if len(calls) > 1:
                raise OSError("restore failed")
            return 0x99

        _install(monkeypatch, user32=_Lib(SetThreadDpiAwarenessContext=setter))
        monkeypatch.setattr(ffi._ct, "set_last_error", lambda code: None, raising=False)
        ran: list[int] = []
        with ffi.dpi_awareness_scope():
            ran.append(1)
        assert ran == [1]
        assert calls[-1] == 0x99
