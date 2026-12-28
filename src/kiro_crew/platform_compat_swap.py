"""Whether macOS can still grow its swap.

macOS swaps to files it creates as it needs them (``vm.swapfileprefix``, normally
``/System/Volumes/VM/swapfile<N>``, 1 GiB each), on the same APFS container as the
user's data. When the volume has no room for the next file the kernel logs ``low swap:
failed to create swapfile``, its health check reports ``swap_low``, and with no process
it may kill the Mac hangs until the watchdog panics it. Measured on a 24 GB M2 with
6 GB of free disk: ``rfc-host-memory-guard.md`` §4.6.

The kernel's free figure (``kern.memorystatus_level``) counts a process's anonymous
pages as available whether or not swap can still take them, so it reads the same on
that Mac as on one with a free disk. :func:`macos_swap_headroom_bytes` is the missing
half: the room left in the swap files plus the free space of their volume.
:func:`platform_compat_metrics._macos_available_mib` reads it to count only the
anonymous pages swap can take, and the room under
:data:`MACOS_SWAP_GROWTH_MARGIN_BYTES` is the second condition of the macOS
background-job stop (``dashboard/background_job_swap_watch.py``,
``docs/request-for-change/rfc-host-memory-guard.md`` §4.6, and its decision entry). The
same margin turns the dashboard's memory pill red (``resource_status_memory_pill``).

Read in-process, through the cached ``sysctlbyname`` handle and ``os.statvfs``: no
subprocess, for the reason ``macos_vm_statistics`` gives.
"""

from __future__ import annotations

import ctypes
import os

from kiro_crew.platform_compat_native import IS_MACOS
from kiro_crew.platform_compat_proctable import _darwin_sysctl_handle

#: Below this much room, swap counts as unable to grow. About 9 s at the fastest growth
#: measured (about 440 MB/s, a 24 GB M2 filling 20 jobs): time for the swap watch's 1 s
#: reading to see it and for the jobs it kills to give their pages back.
MACOS_SWAP_GROWTH_MARGIN_BYTES = 4 * 1024**3

_SWAP_USAGE_SYSCTL = b"vm.swapusage"
_SWAPFILE_PREFIX_SYSCTL = b"vm.swapfileprefix"
#: Where the swap files live when the prefix cannot be read.
_DEFAULT_SWAP_DIR = "/System/Volumes/VM"
_SWAPFILE_PREFIX_MAX = 1024


class _XswUsage(ctypes.Structure):
    """``struct xsw_usage`` from ``sys/sysctl.h``, the answer of ``vm.swapusage``."""

    _fields_ = [
        ("xsu_total", ctypes.c_uint64),
        ("xsu_avail", ctypes.c_uint64),
        ("xsu_used", ctypes.c_uint64),
        ("xsu_pagesize", ctypes.c_uint32),
        ("xsu_encrypted", ctypes.c_int),
    ]


def _swap_dir(libc: object) -> str:
    """The directory the kernel creates swap files in."""
    buf = ctypes.create_string_buffer(_SWAPFILE_PREFIX_MAX)
    size = ctypes.c_size_t(_SWAPFILE_PREFIX_MAX)
    try:
        result = libc.sysctlbyname(  # type: ignore[attr-defined]
            _SWAPFILE_PREFIX_SYSCTL, buf, ctypes.byref(size), None, 0
        )
    except (OSError, ValueError, ctypes.ArgumentError):
        return _DEFAULT_SWAP_DIR
    prefix = buf.value.decode("utf-8", "replace") if result == 0 else ""
    directory = os.path.dirname(prefix)
    return directory if directory.startswith("/") else _DEFAULT_SWAP_DIR


def macos_swap_headroom_bytes() -> int | None:
    """Bytes swap can still grow by: free space in the swap files plus on their volume.

    ``None`` off macOS and on any failed read, which every caller takes as "swap can
    grow", so an unreadable Mac keeps the kernel's own figure.
    """
    if not IS_MACOS:
        return None
    libc = _darwin_sysctl_handle()
    if libc is None:
        return None
    usage = _XswUsage()
    size = ctypes.c_size_t(ctypes.sizeof(usage))
    try:
        result = libc.sysctlbyname(
            _SWAP_USAGE_SYSCTL, ctypes.byref(usage), ctypes.byref(size), None, 0
        )
    except (OSError, ValueError, ctypes.ArgumentError):
        return None
    if result != 0 or size.value != ctypes.sizeof(usage):
        return None
    try:
        volume = os.statvfs(_swap_dir(libc))
    except OSError:
        return None
    return int(usage.xsu_avail) + int(volume.f_bavail) * int(volume.f_frsize)
