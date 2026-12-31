"""Whether a Windows process handle still names the process that started this one.

Windows keeps a dead parent's id in its children and hands the id to a later
process. A child that waits on a handle opened from that id alone can wait on a
stranger. Open the handle with :data:`PROCESS_QUERY_LIMITED_INFORMATION` beside
``SYNCHRONIZE`` and pass it to :func:`started_this_process` before waiting on it:
the check reads the handle itself, so the id cannot pass to another process
between the check and the wait.

Shared by the KAS launcher (:mod:`kiro_crew.kas_env_shim`) and the channel kit
(``kirocrew_channel_kit.owner``), so standard library only.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Any

#: ``PROCESS_QUERY_LIMITED_INFORMATION``: the access ``GetProcessTimes`` needs.
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _creation_time(kernel32: Any, process: int | None) -> int | None:
    times = [wintypes.FILETIME() for _ in range(4)]
    if not process or not kernel32.GetProcessTimes(process, *map(ctypes.byref, times)):
        return None
    return times[0].dwHighDateTime << 32 | times[0].dwLowDateTime


def started_this_process(kernel32: Any, handle: int, parent_pid: int) -> bool:
    """True when *handle* names a process created no later than this one and its parent.

    An id is reused only once its process has ended, and the process that started
    this one was alive when it started it, or when it started *parent_pid* (a venv
    launcher between the two). So a process at that id created after either of them
    is not the one that started this process. False also when the handle's creation
    time, or neither of the other two, can be read.
    """
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetCurrentProcess.argtypes = ()
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4)
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    parent = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, parent_pid)
    started = [
        _creation_time(kernel32, kernel32.GetCurrentProcess()),
        _creation_time(kernel32, parent),
    ]
    if parent:
        kernel32.CloseHandle(parent)
    known = [t for t in started if t is not None]
    created = _creation_time(kernel32, handle)
    return bool(known) and created is not None and created <= min(known)
