"""The macOS and Windows halves of reading and freezing a process, on any host.

The Linux half runs on real processes (``test_engine_stuck_kill``). Here the other two
systems' calls are stand-ins that keep what they were asked.
"""

from __future__ import annotations

import contextlib
import ctypes
import signal
import struct
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from kiro_crew import platform_compat, platform_compat_stopped, platform_compat_tree_end
from kiro_crew.testing.ids import UNALLOCATABLE_PID

_PID = UNALLOCATABLE_PID


class _Libproc:
    """``libproc``: every process reads with the state *status*."""

    def __init__(self, status: int, short: bool = False) -> None:
        self.status, self.short = status, short

    def proc_pidinfo(self, pid: int, flavor: int, arg: int, buf: Any, size: int) -> int:
        struct.pack_into("<I", buf, platform_compat_stopped._DARWIN_PBSI_STATUS_OFFSET, self.status)
        return size - 1 if self.short else size


def _on(monkeypatch: pytest.MonkeyPatch, module: Any, platform: str) -> None:
    monkeypatch.setattr(module, "sys", SimpleNamespace(platform=platform))


@pytest.mark.parametrize(
    ("lib", "stopped"),
    [
        (_Libproc(platform_compat_stopped._DARWIN_SSTOP), True),
        (_Libproc(2), False),
        (_Libproc(platform_compat_stopped._DARWIN_SSTOP, short=True), False),
        (None, False),
    ],
    ids=["stopped", "running", "short answer", "no library"],
)
def test_on_macos_only_sstop_reads_as_stopped(monkeypatch, lib, stopped) -> None:
    _on(monkeypatch, platform_compat_stopped, "darwin")
    monkeypatch.setattr(platform_compat_stopped, "_darwin_libproc_handle", lambda: lib)
    assert platform_compat_stopped.process_is_stopped(_PID) is stopped


def test_a_process_table_that_will_not_read_proves_nothing(monkeypatch) -> None:
    _on(monkeypatch, platform_compat_stopped, "win32")

    def refused() -> Any:
        raise OSError("access denied")

    monkeypatch.setattr(platform_compat_stopped, "_windows_process_snapshot", refused)
    assert platform_compat_stopped.process_is_stopped(_PID) is False
    _on(monkeypatch, platform_compat_stopped, "plan9")
    assert platform_compat_stopped.process_is_stopped(_PID) is False


def test_on_macos_the_tree_and_its_session_are_frozen_outside_in(monkeypatch) -> None:
    """A child that would not take the signal is left out, and so is what it runs."""
    root, child, gone, left = _PID, _PID - 1, _PID - 2, _PID - 3
    tree = platform_compat_tree_end
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: f"s{pid}")
    monkeypatch.setattr(platform_compat, "darwin_session_pids", lambda leader: {root, left})
    monkeypatch.setattr(tree, "darwin_child_pids", {root: [child, gone]}.get)
    monkeypatch.setattr(tree, "process_is_stopped", lambda pid: True)
    sent: list[tuple[int, int]] = []

    def kill(pid: int, sig: int) -> None:
        if pid == gone:
            raise ProcessLookupError(pid)
        sent.append((pid, sig))

    def getsid(pid: int) -> int:
        if pid == gone:
            raise ProcessLookupError(pid)
        return root

    system = SimpleNamespace(kill=kill, getsid=getsid, getpid=lambda: 1)
    monkeypatch.setattr(tree, "os", system)
    monkeypatch.setattr(tree, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(tree, "signal", SimpleNamespace(SIGSTOP=17, SIGKILL=signal.SIGTERM))
    frozen = tree.freeze_tree(root, f"s{root}")
    assert [pid for pid, _start in frozen.members] == [root, child, left]
    assert sent == [(root, 17), (child, 17), (left, 17)]
    assert tree._in_session(gone, root) is False
    sent.clear()
    assert frozen.end() == 3 and [pid for pid, _sig in sent] == [left, child, root]


def test_on_windows_the_tree_is_listed_until_nobody_new_is_in_it(monkeypatch) -> None:
    tree = platform_compat_tree_end
    listings = iter([{_PID}, {_PID, _PID - 1}, {_PID, _PID - 1}])
    suspended: list[int] = []
    closed: list[int] = []

    class _Call:
        argtypes: Any = None
        restype: Any = None

        def __init__(self, answer: Any) -> None:
            self.answer = answer

        def __call__(self, *args: Any) -> Any:
            return self.answer(*args)

    @contextlib.contextmanager
    def lineage(root: int) -> Iterator[set[int]]:
        yield next(listings)

    kernel32 = SimpleNamespace(
        OpenProcess=_Call(lambda access, inherit, pid: pid), CloseHandle=_Call(closed.append)
    )
    ntdll = SimpleNamespace(NtSuspendProcess=_Call(suspended.append))
    windll = {"kernel32": kernel32, "ntdll": ntdll}.__getitem__
    types = {n: getattr(ctypes, n) for n in ("c_uint32", "c_int", "c_void_p")}
    monkeypatch.setattr(tree, "ctypes", SimpleNamespace(WinDLL=windll, **types))
    monkeypatch.setattr(tree, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: "s")
    monkeypatch.setattr(platform_compat, "windows_lineage_tree_pids", lineage)
    frozen = tree.freeze_tree(_PID, "s")
    assert frozen.members == [], "the caller's own drain ends a Windows tree"
    assert suspended == closed == [_PID, _PID - 1]
    assert tree._in_session(_PID, _PID) is False
