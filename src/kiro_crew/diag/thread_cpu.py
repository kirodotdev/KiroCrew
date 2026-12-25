"""Per-thread CPU time on Windows, where ``/proc/self/task`` does not exist.

On Linux the thread ledger reads each thread's CPU ticks from procfs. Windows has
no procfs, so :func:`thread_times` opens the thread with query-limited access and
reads ``GetThreadTimes``: kernel plus user time, the same quantity the Linux
``utime + stime`` ticks count. Run-queue wait has no Windows counterpart here, so
the ledger's run-queue columns stay ``None`` on Windows.

:func:`loop_thread_cpu_line` turns two readings of the loop thread into the one
stall-enrichment line that says whether a silent loop was running or blocked.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from typing import Callable, NamedTuple

from kiro_crew import platform_compat

_THREAD_QUERY_LIMITED_INFORMATION = 0x0800
_WINDOWS_TID_MAX = (1 << 32) - 1

#: The window the stall line measures the loop thread's CPU over.
LOOP_CPU_WINDOW_SECS = 0.1


#: Two readings time a CPU delta only while their summed slack is at most this
#: share of the time between them, so a running thread never reads as idle.
MAX_SLACK_FRAC = 0.5


class ThreadTimes(NamedTuple):
    """One counter snapshot, taken within *slack* seconds after *read_at*."""

    created: int
    cpu_ms: float
    read_at: float
    slack: float


def thread_times(native_id: int) -> ThreadTimes | None:
    """Return one thread's creation time, CPU milliseconds and timing, or ``None``.

    The creation time (100 ns FILETIME units) tells two threads apart when
    Windows reuses an exited thread's id. The slack is how long the native call
    took to return, a wait for the GIL included. *native_id* is the thread's
    ``threading.get_native_id()``. Windows only; ``None`` on every other platform,
    and when ``OpenThread`` or ``GetThreadTimes`` fails. Never raises.
    """
    if not platform_compat.IS_WINDOWS:
        return None
    if type(native_id) is not int or not 0 < native_id <= _WINDOWS_TID_MAX:
        return None
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        # argtypes/restype are load-bearing on 64-bit: the default 32-bit int
        # return would truncate the thread handle (as in proc_cpu_seconds).
        kernel32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenThread.restype = wintypes.HANDLE
        kernel32.GetThreadTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        ]
        kernel32.GetThreadTimes.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenThread(_THREAD_QUERY_LIMITED_INFORMATION, False, native_id)
        if not handle:
            return None
        try:
            creation = wintypes.FILETIME()
            exit_ = wintypes.FILETIME()
            kernel = wintypes.FILETIME()
            user = wintypes.FILETIME()
            # perf_counter: monotonic() can step by 15.6 ms on Windows.
            read_at = time.perf_counter()
            ok = kernel32.GetThreadTimes(
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_),
                ctypes.byref(kernel),
                ctypes.byref(user),
            )
            slack = time.perf_counter() - read_at
            if not ok:
                return None
        finally:
            kernel32.CloseHandle(handle)

        def _ticks(ft: "wintypes.FILETIME") -> int:
            return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

        cpu_ms = (_ticks(kernel) + _ticks(user)) / 1e4
        return ThreadTimes(_ticks(creation), cpu_ms, read_at, slack)
    except Exception:
        return None


def loop_thread_cpu_line(
    native_id: int | None,
    *,
    read: Callable[[int], ThreadTimes | None] = thread_times,
    sleep: Callable[[float], None] = time.sleep,
    rss: Callable[[], int] | None = None,
) -> list[str]:
    """Return the Windows stall line for the loop thread's CPU, or no lines.

    Two readings :data:`LOOP_CPU_WINDOW_SECS` apart, taken on the watchdog's
    thread while the loop is silent: a figure near the whole window is a loop
    thread running, one near zero a loop thread blocked. Empty off Windows,
    where the Linux enrichment already carries its own capture, and when the
    native id is not known yet. Never raises.
    """
    if not platform_compat.IS_WINDOWS or native_id is None:
        return []
    unavailable = ["(loop thread cpu unavailable: OpenThread or GetThreadTimes failed)"]
    try:
        before = read(native_id)
        if before is None:
            return unavailable
        sleep(LOOP_CPU_WINDOW_SECS)
        after = read(native_id)
        if after is None:
            return unavailable
        # The measured interval, not the requested one: a busy host oversleeps.
        window = after.read_at - before.read_at
        if before.slack + after.slack > window * MAX_SLACK_FRAC:
            return ["(loop thread cpu unavailable: the readings could not be timed closely)"]
        rss_bytes = (rss or platform_compat.proc_rss_bytes)()  # 0 when the query failed
        working_set = f"{rss_bytes / (1024 * 1024):.0f} MB" if rss_bytes else "unavailable"
        return [
            f"loop thread cpu: {max(0.0, after.cpu_ms - before.cpu_ms):.0f} of "
            f"{window * 1000.0:.0f} ms; "
            f"process working set {working_set}"
        ]
    except Exception as exc:  # noqa: BLE001 — enrichment must never hurt the watchdog
        return [f"(loop thread cpu capture failed: {exc!r})"]
