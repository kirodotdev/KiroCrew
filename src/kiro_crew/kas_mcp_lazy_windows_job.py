"""The Windows job object :mod:`kiro_crew.kas_mcp_lazy` holds each server run in.

A sibling file of the launcher, which loads it by path and on Windows only
(``kas_mcp_lazy._new_job``): the launcher runs as ``python -I -S <file>``, so it can
import nothing of the package. Standard library only, for the same reason.
"""

from __future__ import annotations

from typing import Any

#: ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK``, as in
#: ``kas_env_shim``: the job ends its members when its last handle closes, and a server
#: that asks for ``CREATE_BREAKAWAY_FROM_JOB`` may still detach a process.
_JOB_LIMITS = 0x2000 | 0x0800
#: ``JobObjectExtendedLimitInformation``, the information class of the struct.
_JOB_EXTENDED_LIMITS = 9


def _job_limits() -> Any:
    """``JOBOBJECT_EXTENDED_LIMIT_INFORMATION`` holding :data:`_JOB_LIMITS`.

    A copy of ``platform_compat_native._JobObjectExtendedLimitInformation`` (this file
    imports nothing of the package). ``ctypes`` is imported here: only Windows needs it.
    """
    import ctypes
    from ctypes import wintypes

    class _Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _Extended(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _Basic),
            ("IoInfo", ctypes.c_ulonglong * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    info = _Extended()
    info.BasicLimitInformation.LimitFlags = _JOB_LIMITS
    return info


def _windows_apis() -> tuple[Any, Any]:
    """``(kernel32, ntdll)`` with the signatures :class:`_WindowsJob` calls."""
    import ctypes

    load = ctypes.WinDLL  # type: ignore[attr-defined]
    kernel32, ntdll = load("kernel32", use_last_error=True), load("ntdll")
    handle, integer = ctypes.c_void_p, ctypes.c_int
    kernel32.CreateJobObjectW.argtypes = [handle, ctypes.c_wchar_p]
    kernel32.CreateJobObjectW.restype = handle
    kernel32.SetInformationJobObject.argtypes = [handle, integer, handle, ctypes.c_uint32]
    kernel32.SetInformationJobObject.restype = integer
    kernel32.AssignProcessToJobObject.argtypes = [handle, handle]
    kernel32.AssignProcessToJobObject.restype = integer
    kernel32.TerminateJobObject.argtypes = [handle, ctypes.c_uint32]
    kernel32.TerminateJobObject.restype = integer
    kernel32.CloseHandle.argtypes = [handle]
    kernel32.CloseHandle.restype = integer
    ntdll.NtResumeProcess.argtypes = [handle]
    ntdll.NtResumeProcess.restype = ctypes.c_long
    return kernel32, ntdll


class _WindowsJob:
    """The Windows job one run of the server lives in, with everything it starts.

    The server is created suspended (``CREATE_SUSPENDED``), put in the job and
    then let run, so nothing it starts is outside. The handle is this process's alone
    and is never inherited, so the kernel ends the job when this launcher ends.
    """

    def __init__(self, kernel32: Any, ntdll: Any, handle: int) -> None:
        self.kernel32, self.ntdll, self.handle = kernel32, ntdll, handle

    @classmethod
    def make(cls) -> _WindowsJob | None:
        """A new empty job, or ``None`` where one cannot be made."""
        try:
            import ctypes

            kernel32, ntdll = _windows_apis()
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                return None
            info = _job_limits()
            if not kernel32.SetInformationJobObject(
                handle, _JOB_EXTENDED_LIMITS, ctypes.byref(info), ctypes.sizeof(info)
            ):
                kernel32.CloseHandle(handle)
                return None
            return cls(kernel32, ntdll, handle)
        except Exception:
            # Containment only: a host that cannot make the job still runs the server.
            return None

    def hold(self, process: int) -> bool:
        """Put the suspended *process* (its handle) in the job, then let it run.

        Whether the job holds it; ``OSError`` when it cannot be let run.
        """
        held = bool(self.kernel32.AssignProcessToJobObject(self.handle, process))
        if self.ntdll.NtResumeProcess(process) < 0:
            raise OSError("the MCP server could not be resumed after its start")
        return held

    def end(self) -> None:
        """End every process in the job. Idempotent."""
        handle, self.handle = self.handle, 0
        if handle:
            self.kernel32.TerminateJobObject(handle, 1)
            self.kernel32.CloseHandle(handle)
