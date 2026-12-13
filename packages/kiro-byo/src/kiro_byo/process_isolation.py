"""Shell subprocess boundaries shared by short and long-running native tools.

Windows: start suspended, attach a KILL_ON_JOB_CLOSE Job Object, then resume.
This contains the process tree for cleanup; it is NOT a restricted-token,
filesystem, network or privilege sandbox. On POSIX only process-group cleanup
is available. Host approval is still required for shell tool execution.
"""
from __future__ import annotations

import os
import subprocess
from typing import Any

# Explicit child-process environment allowlist. In particular, API keys,
# connection strings, credential-bearing proxies and provider tokens from the
# parent ACP process must never be inherited implicitly by shell commands.
# A future opt-in passthrough must go through the host's permission gate.
_CHILD_ENV_NAMES = frozenset({
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
    "TMPDIR", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA",
    "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROGRAMW6432", "PUBLIC", "ALLUSERSPROFILE", "USERNAME", "USER", "LOGNAME",
    "SHELL", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "TERM", "COLORTERM",
    "NO_COLOR", "FORCE_COLOR", "PYTHONIOENCODING", "PYTHONUTF8", "VIRTUAL_ENV",
    "CONDA_PREFIX", "CONDA_DEFAULT_ENV", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
    "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "GIT_CONFIG_NOSYSTEM",
})


def child_environment(parent: dict[str, str] | None = None) -> dict[str, str]:
    """Return a new, narrow environment without inherited provider secrets."""
    source = os.environ if parent is None else parent
    return {key: value for key, value in source.items() if key.upper() in _CHILD_ENV_NAMES}


class WindowsJobObject:
    """Own one Windows job, closing it to terminate all associated descendants."""

    def __init__(self) -> None:
        # Import lazily: POSIX users must not require Windows-only DLLs.
        import ctypes
        from ctypes import wintypes

        class IOCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class BasicLimit(ctypes.Structure):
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

        class ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimit), ("IoInfo", IOCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ]
        kernel.SetInformationJobObject.restype = wintypes.BOOL
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel.TerminateJobObject.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        self._kernel = kernel
        self._handle = kernel.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            info = ExtendedLimit()
            info.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
            if not kernel.SetInformationJobObject(self._handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
                raise ctypes.WinError(ctypes.get_last_error())
        except BaseException:
            self.close()
            raise

    def attach_and_resume(self, proc: subprocess.Popen[bytes]) -> None:
        import ctypes
        from ctypes import wintypes

        if not self._kernel.AssignProcessToJobObject(self._handle, wintypes.HANDLE(int(proc._handle))):  # type: ignore[attr-defined]
            raise ctypes.WinError(ctypes.get_last_error())
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
        ntdll.NtResumeProcess.restype = ctypes.c_long
        status = ntdll.NtResumeProcess(wintypes.HANDLE(int(proc._handle)))  # type: ignore[attr-defined]
        if status != 0:
            raise OSError(f"NtResumeProcess failed (NTSTATUS=0x{status & 0xffffffff:08x})")

    def terminate(self) -> None:
        if self._handle:
            self._kernel.TerminateJobObject(self._handle, 1)

    def close(self) -> None:
        if self._handle:
            handle, self._handle = self._handle, None
            self._kernel.CloseHandle(handle)


def launch_owned_process(
    argv: list[str], kwargs: dict[str, Any]
) -> tuple[subprocess.Popen[bytes], WindowsJobObject | None]:
    """Launch with a tree-cleanup job on Windows; fail closed if it cannot attach.

    CREATE_SUSPENDED prevents the child running before job assignment. Some
    host jobs may prohibit nesting, in which case execution is denied rather
    than silently falling back to an uncontained Windows process.
    """
    if os.name != "nt":
        return subprocess.Popen(argv, **kwargs), None
    job = WindowsJobObject()
    proc: subprocess.Popen[bytes] | None = None
    try:
        flags = int(kwargs.get("creationflags", 0)) | 0x00000004  # CREATE_SUSPENDED
        proc = subprocess.Popen(argv, **{**kwargs, "creationflags": flags})
        job.attach_and_resume(proc)
        return proc, job
    except BaseException:
        if proc is not None:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        job.close()
        raise
