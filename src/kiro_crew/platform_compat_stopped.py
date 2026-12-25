"""Whether a process is stopped: suspended from outside, so that it cannot run at all.

Not how busy a process is or how long it waits: one that is starved, swapped out, blocked
on a disk or deadlocked is not stopped, on any platform.

* Linux: state ``T`` in ``/proc/<pid>/stat`` (SIGSTOP, SIGTSTP). ``t``, held by a debugger,
  is not counted;
* macOS: ``SSTOP`` in ``PROC_PIDT_SHORTBSDINFO``;
* Windows: every thread waits with the reason ``Suspended``, in the kernel's process table.
"""

from __future__ import annotations

import ctypes
import struct
import sys

from kiro_crew.platform_compat_ancestry import _SystemProcessEntry, _windows_process_snapshot
from kiro_crew.platform_compat_proctable import (
    _DARWIN_PROC_BSDSHORTINFO_SIZE,
    _DARWIN_PROC_PIDT_SHORTBSDINFO,
    _darwin_libproc_handle,
    read_proc_stat,
)

#: ``pbsi_status``: the fourth uint32 of ``proc_bsdshortinfo``; ``SSTOP`` in ``sys/proc.h``.
_DARWIN_PBSI_STATUS_OFFSET = 12
_DARWIN_SSTOP = 4
#: 64-bit Windows: where a process entry's threads start, one thread's size, and its
#: ``ThreadState`` and ``WaitReason``; the values for a suspended one.
_THREADS_OFFSET, _THREAD_SIZE, _THREAD_STATE_OFFSET = 0x100, 0x50, 0x44
_SUSPENDED = (5, 5)


def process_is_stopped(pid: object) -> bool:
    """Whether *pid* is stopped now. False when it cannot be read: nothing is proven then."""
    if type(pid) is not int or pid <= 0:
        return False
    try:
        if sys.platform == "linux":
            stat = read_proc_stat(pid)
            return stat is not None and stat.state == "T"
        if sys.platform == "darwin":
            return _darwin_stopped(pid)
        if sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8:
            return _stopped_in_table(_windows_process_snapshot(), pid)
    except Exception:  # noqa: BLE001 - unreadable proves nothing
        pass
    return False


def _darwin_stopped(pid: int) -> bool:
    lib = _darwin_libproc_handle()
    size = _DARWIN_PROC_BSDSHORTINFO_SIZE
    buf = ctypes.create_string_buffer(size)
    if lib is None or lib.proc_pidinfo(pid, _DARWIN_PROC_PIDT_SHORTBSDINFO, 0, buf, size) != size:
        return False
    return bool(struct.unpack_from("<I", buf, _DARWIN_PBSI_STATUS_OFFSET)[0] == _DARWIN_SSTOP)


def _stopped_in_table(buf: ctypes.Array[ctypes.c_char], pid: int) -> bool:
    offset = 0
    while True:
        entry = _SystemProcessEntry.from_buffer(buf, offset)
        if entry.UniqueProcessId == pid:
            first = offset + _THREADS_OFFSET + _THREAD_STATE_OFFSET
            at = [first + n * _THREAD_SIZE for n in range(entry.NumberOfThreads)]
            return bool(at) and all(struct.unpack_from("<II", buf, a) == _SUSPENDED for a in at)
        if not entry.NextEntryOffset:
            return False
        offset += entry.NextEntryOffset
