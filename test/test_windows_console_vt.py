"""A Windows console gets VT processing before the CLI writes escape sequences to it.

``ensure_utf8_console()`` turns ``ENABLE_VIRTUAL_TERMINAL_PROCESSING`` and
``ENABLE_PROCESSED_OUTPUT`` on for the stdout and stderr consoles, and the
permission prompt's terminal reset follows ``stdout_renders_escapes()``: a
console that refuses the flags gets plain text. ``kernel32`` is faked, so this
runs on every platform. See platform-compat.md.
"""

from __future__ import annotations

import ctypes
import sys

import pytest

from kiro_crew import cli_chat
from kiro_crew import platform_compat as pc
from kiro_crew import platform_compat_runtime as pc_runtime

# Win32 ABI values, not Kiro Crew's: ENABLE_VIRTUAL_TERMINAL_PROCESSING, and it
# with ENABLE_PROCESSED_OUTPUT; STD_OUTPUT_HANDLE and STD_ERROR_HANDLE.
VT = 0x0004
VT_OUTPUT = 0x0001 | VT
HANDLES = {-11: 0x10, -12: 0x20}
#: ENABLE_PROCESSED_OUTPUT | ENABLE_WRAP_AT_EOL_OUTPUT, a new console's output mode.
NEW_CONSOLE_MODE = 0x0003


class _Tty:
    """A stream that reports a terminal and cannot be reconfigured."""

    def isatty(self) -> bool:
        return True


class _FakeKernel32:
    """The three console calls, over one mode per handle; a missing handle is no console."""

    def __init__(self, modes: dict[int, int], *, set_ok: bool = True) -> None:
        self.modes = modes
        self.set_ok = set_ok
        self.set_calls: list[tuple[int, int]] = []

        def GetStdHandle(std_handle: int) -> int:  # noqa: N802 -- the Win32 name
            return HANDLES[std_handle]

        self.GetStdHandle = GetStdHandle  # a plain function, so restype can be set on it

    def GetConsoleMode(self, handle, mode_ref) -> int:  # noqa: N802 -- the Win32 name
        if handle.value not in self.modes:
            return 0
        mode_ref._obj.value = self.modes[handle.value]
        return 1

    def SetConsoleMode(self, handle, mode) -> int:  # noqa: N802 -- the Win32 name
        self.set_calls.append((handle.value, mode.value))
        if not self.set_ok:
            return 0
        self.modes[handle.value] = mode.value
        return 1


@pytest.fixture
def windows_console(monkeypatch):
    """Run as Windows; returns a hook that installs a fake kernel32 and terminal streams.

    The streams go in from the test body: pytest's capture puts its own back on
    ``sys`` between a fixture's setup and the test call.
    """
    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    # A value the user set is kept, so ensure_utf8_console writes no lookup setting.
    monkeypatch.setenv(pc_runtime._NO_CWD_LOOKUP, "1")

    def install(kernel32: _FakeKernel32) -> _FakeKernel32:
        monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: kernel32, raising=False)
        monkeypatch.setattr(sys, "stdout", _Tty())
        monkeypatch.setattr(sys, "stderr", _Tty())
        return kernel32

    return install


def test_ensure_utf8_console_ors_vt_into_each_console_mode(windows_console) -> None:
    kernel32 = windows_console(_FakeKernel32({0x10: NEW_CONSOLE_MODE, 0x20: NEW_CONSOLE_MODE}))

    pc_runtime.ensure_utf8_console()

    assert kernel32.set_calls == [
        (0x10, NEW_CONSOLE_MODE | VT_OUTPUT),
        (0x20, NEW_CONSOLE_MODE | VT_OUTPUT),
    ]
    assert cli_chat._terminal_reset() == cli_chat._PROMPT_TERMINAL_RESET


def test_a_console_with_vt_on_is_not_set_again(windows_console) -> None:
    kernel32 = windows_console(_FakeKernel32({0x10: NEW_CONSOLE_MODE | VT}))

    assert cli_chat._terminal_reset() == cli_chat._PROMPT_TERMINAL_RESET
    assert kernel32.set_calls == []


def test_vt_without_processed_output_turns_both_on(windows_console) -> None:
    # VT processing acts only with processed output, so the VT bit alone is not enough.
    kernel32 = windows_console(_FakeKernel32({0x10: VT}))

    assert cli_chat._terminal_reset() == cli_chat._PROMPT_TERMINAL_RESET
    assert kernel32.set_calls == [(0x10, VT | VT_OUTPUT)]


def test_a_console_that_refuses_vt_gets_no_escapes(windows_console) -> None:
    kernel32 = windows_console(_FakeKernel32({0x10: NEW_CONSOLE_MODE}, set_ok=False))

    pc_runtime.ensure_utf8_console()

    assert cli_chat._terminal_reset() == ""
    assert kernel32.set_calls[0] == (0x10, NEW_CONSOLE_MODE | VT_OUTPUT)


def test_a_handle_that_is_no_console_is_left_alone(windows_console) -> None:
    # A tty-reporting stdout that is not a console, such as NUL on Windows.
    kernel32 = windows_console(_FakeKernel32({}))

    assert cli_chat._terminal_reset() == ""
    assert kernel32.set_calls == []


def test_non_windows_terminals_are_unchanged(monkeypatch) -> None:
    def no_kernel32(*_a, **_k):
        raise AssertionError("kernel32 reached off Windows")

    monkeypatch.setattr(pc, "IS_WINDOWS", False)
    monkeypatch.setattr(ctypes, "WinDLL", no_kernel32, raising=False)
    monkeypatch.setattr(sys, "stdout", _Tty())

    pc_runtime.ensure_utf8_console()

    assert cli_chat._terminal_reset() == cli_chat._PROMPT_TERMINAL_RESET
