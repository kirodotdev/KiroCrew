"""Windows children whose trees end with this process, however it ends.

A stop ends a child tree it has time for. A process that is killed, or that exits
with stops still queued, has none, and Windows ends no child with its parent. So the
trees that must not outlive this process share one Job object with
``KILL_ON_JOB_CLOSE``. This process holds the only handle to it, no child inherits
that handle, and nothing closes it: the kernel does when the process ends, and then
ends every member.

One Job for all of them, so the guarantee does not depend on a tree's own Job, which
the Windows cleanup registry (``platform_compat_wintree``) can refuse. It ends nothing
while this process runs: stopping one tree stays that tree's own Job's part.

A member that asks to leave (``CREATE_BREAKAWAY_FROM_JOB``) leaves, as it can from a
tree's own Job. That is how a program that is meant to outlive this process is started,
with a console of its own (``CREATE_NO_WINDOW``, ``CREATE_NEW_CONSOLE``) or none
(``DETACHED_PROCESS``): a member's console has a host that is a member too, and the
programs attached to it end with it.
"""

from __future__ import annotations

import ctypes
import logging
import subprocess
import threading
from ctypes import wintypes
from typing import Any

from kiro_crew.platform_compat_native import (
    IS_WINDOWS,
    _close_process_handle,
    _JobObjectExtendedLimitInformation,
    _windows_last_error,
)

logger = logging.getLogger(__name__)

# JOBOBJECTINFOCLASS.JobObjectExtendedLimitInformation
_EXTENDED_LIMIT_INFORMATION_CLASS = 9
_LIMIT_BREAKAWAY_OK = 0x00000800
_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

#: The Job every tree shares, made for the first one. Closed by the kernel alone.
_job: int | None = None  # process-cache-ok: a kernel object of the process, no test data
_job_lock = threading.Lock()


def end_with_this_process(proc: subprocess.Popen[Any]) -> bool:
    """Tie the tree of *proc*, a child created suspended, to this process's life.

    Call it before the child runs, so nothing it starts is outside, and before the
    child joins another Job: a process's later Job nests inside its earlier one, and
    this one, which holds other trees too, cannot nest inside a tree's own. The child
    is named by its own ``Popen`` handle, so no other process can be meant.

    Never raises. False when *proc* is not tied: off Windows, and when Windows
    refused, which is logged.
    """
    handle = getattr(proc, "_handle", None)
    if not IS_WINDOWS or not isinstance(handle, int):
        return False
    global _job
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        with _job_lock:
            if _job is None:
                _job = _new_job(kernel32)
        if kernel32.AssignProcessToJobObject(_job, int(handle)):
            return True
        error: object = f"err={_windows_last_error()}"
    except Exception as exc:  # noqa: BLE001 - the child runs without the tie, as logged
        error = exc
    logger.warning(
        "pid %d is not tied to this process and may outlive it if it is killed (%s)",
        proc.pid,
        error,
    )
    return False


def _new_job(kernel32: Any) -> int:
    """A new Job that ends its members when its handle closes. Raises ``OSError`` if refused."""
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    info = _JobObjectExtendedLimitInformation()
    info.BasicLimitInformation.LimitFlags = _LIMIT_KILL_ON_JOB_CLOSE | _LIMIT_BREAKAWAY_OK
    # No security attributes: the handle is not inheritable.
    job = kernel32.CreateJobObjectW(None, None)
    if job and kernel32.SetInformationJobObject(
        job, _EXTENDED_LIMIT_INFORMATION_CLASS, ctypes.byref(info), ctypes.sizeof(info)
    ):
        return int(job)
    refused = OSError(_windows_last_error(), "no lifetime Job")
    if job:
        _close_process_handle(int(job))
    raise refused
