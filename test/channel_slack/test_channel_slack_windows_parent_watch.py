"""On Windows a channel server waits on its host only while the host's pid still names it.

Windows hands a dead process's pid to a later one. A host that died before its
server opened a handle to it would leave the server waiting on that stranger, and
outliving its gateway. The Slack and the bot messaging servers share this watch.
"""

from __future__ import annotations

import ctypes
import os
import sys
from typing import Any

import pytest

from kirocrew_channel_kit import owner

#: A FILETIME-sized creation time, so the high word is exercised too.
T0 = 133_000_000_000_000_000
HOST = 4242
LAUNCHER = 777
#: ``GetCurrentProcess``'s pseudo handle.
CURRENT = -1


class _Fn:
    def __init__(self, fn: Any) -> None:
        self._fn = fn
        self.argtypes: object = None
        self.restype: object = None

    def __call__(self, *args: Any) -> Any:
        return self._fn(*args)


class _Kernel32:
    """``kernel32`` holding processes by pid, each with its creation time."""

    def __init__(self, created: dict[int, int], self_created: int) -> None:
        self.calls: list[tuple[object, ...]] = []
        self._times = {CURRENT: self_created}
        self._created = created
        self.OpenProcess = _Fn(self._open)
        self.GetCurrentProcess = _Fn(lambda: CURRENT)
        self.GetProcessTimes = _Fn(self._times_of)
        self.CloseHandle = _Fn(lambda handle: self.calls.append(("close", handle)) or 1)
        self.WaitForSingleObject = _Fn(lambda handle, ms: self.calls.append(("wait", handle)))

    def _open(self, access: int, inherit: bool, pid: int) -> int | None:
        self.calls.append(("open", access, pid))
        if pid not in self._created:
            return None
        self._times[pid + 0x10000] = self._created[pid]
        return pid + 0x10000

    def _times_of(self, handle: int, creation: Any, *_rest: Any) -> int:
        if handle not in self._times:
            return 0
        filetime = creation._obj
        filetime.dwLowDateTime = self._times[handle] & 0xFFFFFFFF
        filetime.dwHighDateTime = self._times[handle] >> 32
        return 1


class _Os:
    def __init__(self, exits: list[int], ppid: int) -> None:
        self._exits, self._ppid = exits, ppid

    def _exit(self, code: int) -> None:
        self._exits.append(code)

    def getppid(self) -> int:
        return self._ppid

    def __getattr__(self, name: str) -> object:
        return getattr(os, name)


@pytest.mark.parametrize(
    ("created", "ppid", "watched"),
    [
        pytest.param({HOST: T0}, HOST, True, id="host-started-the-server"),
        pytest.param({HOST: T0 + 20}, HOST, False, id="host-id-reused-after-the-server"),
        pytest.param({HOST: T0, LAUNCHER: T0 + 5}, LAUNCHER, True, id="host-started-the-launcher"),
        pytest.param(
            {HOST: T0 + 7, LAUNCHER: T0 + 5}, LAUNCHER, False, id="host-id-reused-after-launcher"
        ),
        pytest.param({HOST: T0}, LAUNCHER, True, id="launcher-not-openable"),
    ],
)
def test_the_windows_watch_waits_only_on_the_host_that_started_the_server(
    monkeypatch: pytest.MonkeyPatch, created: dict[int, int], ppid: int, watched: bool
) -> None:
    kernel = _Kernel32(created, self_created=T0 + 10)
    exits: list[int] = []
    started: list[str] = []
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, use_last_error: kernel, raising=False)
    monkeypatch.setattr(owner, "os", _Os(exits, ppid))
    monkeypatch.setattr(
        owner.threading,
        "Thread",
        lambda name, **kw: type("T", (), {"start": lambda s: started.append(name)})(),
    )
    monkeypatch.setattr(owner.sys, "platform", "win32")
    owner.exit_with_parent(HOST)
    assert (started, exits) == ((["parent-watch"], []) if watched else ([], [0]))
    assert kernel.calls[0] == ("open", 0x00100000 | 0x1000, HOST), "the handle comes first"
    if not watched:
        assert ("close", HOST + 0x10000) in kernel.calls


@pytest.mark.skipif(sys.platform != "win32", reason="the real Windows parent watch")
def test_a_windows_server_still_watches_a_live_host(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    exits: list[int] = []
    started: list[str] = []

    def thread(name: str, *, target: Any, **_kw: Any) -> object:
        closure = dict(zip(target.__code__.co_freevars, target.__closure__ or ()))
        handle = closure["handle"].cell_contents
        kernel32 = closure["kernel32"].cell_contents

        def close_watched_handle() -> None:
            assert kernel32.CloseHandle(handle), ctypes.get_last_error()

        request.addfinalizer(close_watched_handle)
        return type("T", (), {"start": lambda s: started.append(name)})()

    monkeypatch.setattr(owner.os, "_exit", exits.append)
    monkeypatch.setattr(owner.threading, "Thread", thread)
    owner.exit_with_parent(os.getppid())  # this process's live parent, created first
    assert (started, exits) == (["parent-watch"], [])
