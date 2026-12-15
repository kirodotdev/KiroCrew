"""One Windows Job object that holds every process running agent-controlled code.

Windows has no OS sandbox for Kiro Crew agents, so the owner-token check
(``member_memory_auth._windows_host_process``) has to tell an agent's process
from the owner's another way. A parent-pid walk loses a process whose parent
exited first. Job membership does not: every process a member starts joins the
job and stays in it after its parent exits, and the job sets no
``JOB_OBJECT_LIMIT_BREAKAWAY_OK``, so a member cannot start a child outside it.

The gateway creates the job on first use and keeps its only handle in memory,
so no other process can open it (it has no name) or remove a member. The job is
kill-on-close: when the gateway exits, every agent process ends with it, so a
restarted gateway never meets a live agent process it has no record of. Agent
runtime roots join while still suspended, before the resource-ceiling job
(``platform_compat.apply_job_limits``) is applied, so that ceiling job nests
inside this one. Script cron children are also created suspended and join
before they run (``cron_script_procs._finish_spawn``).

It also reads a process's user SID from the session's process list
(:func:`session_process_user_sid`), for a peer whose token the gateway may not
open.

Every function here is a no-op that answers ``False`` off Windows.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOBOBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9

_LOCK = threading.Lock()
_JOB: list[int] = []  # the job handle once created; never closed while the gateway runs


def _kernel32() -> (
    Any
):  # pragma: no cover -- Windows-only ctypes plumbing; Windows shards run --no-cov
    from ctypes import wintypes

    ctypes = platform_compat.ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.IsProcessInJob.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.BOOL),
    ]
    kernel32.IsProcessInJob.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def _job(
    kernel32: Any, *, create: bool
) -> int | None:  # pragma: no cover -- Windows-only ctypes plumbing; Windows shards run --no-cov
    """The job handle; created under the lock on the first ``create=True`` call."""
    with _LOCK:
        if _JOB:
            return _JOB[0]
        if not create:
            return None
        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            return None
        if not _kill_on_close(kernel32, handle):
            # A job whose members could outlive this gateway would leave them
            # unknown to the next one, so it is not used at all.
            kernel32.CloseHandle(handle)
            return None
        _JOB.append(int(handle))
        return _JOB[0]


def _kill_on_close(
    kernel32: Any, job: int
) -> bool:  # pragma: no cover -- Windows-only ctypes plumbing; Windows shards run --no-cov
    """Set ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` on *job*, before any member joins.

    The gateway holds the only handle, so its exit ends every agent process. A
    restarted gateway never meets a live agent process it has no record of.
    """
    from ctypes import wintypes

    ctypes = platform_compat.ctypes
    info = platform_compat._JobObjectExtendedLimitInformation()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    return bool(
        kernel32.SetInformationJobObject(
            job,
            _JOBOBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
    )


_WTS_CURRENT_SERVER_HANDLE = 0
_WTS_TYPE_PROCESS_INFO_LEVEL_1 = 1  # WTSTypeProcessInfoLevel1


def session_process_user_sid(pid: int) -> str | None:
    """The user SID Windows reports for *pid* in this session, without opening its token.

    ``platform_owner_compat.process_owner_sid`` opens the process token, which a
    non-elevated gateway may be refused for the owner's elevated terminal.
    ``WTSEnumerateProcessesExW`` lists this session's processes with their user
    SIDs and needs no access to each one. ``None`` when *pid* is not listed or
    on any failure.
    """
    if not platform_compat.IS_WINDOWS or type(pid) is not int or pid <= 0:
        return None
    try:  # pragma: no cover -- Windows-only ctypes plumbing; Windows shards run --no-cov
        return _session_process_sids().get(pid)
    except Exception:
        logger.debug("WTS user SID read failed for pid %s", pid, exc_info=True)
        return None


def _session_process_sids() -> (
    dict[int, str]
):  # pragma: no cover -- Windows-only ctypes plumbing; Windows shards run --no-cov
    """``{pid: user SID}`` for this session's processes; raises ``OSError`` naming the step."""
    from ctypes import wintypes

    ctypes = platform_compat.ctypes

    class _ProcessInfoEx(ctypes.Structure):
        _fields_ = [
            ("SessionId", wintypes.DWORD),
            ("ProcessId", wintypes.DWORD),
            ("pProcessName", wintypes.LPWSTR),
            ("pUserSid", ctypes.c_void_p),
            ("NumberOfThreads", wintypes.DWORD),
            ("HandleCount", wintypes.DWORD),
            ("PagefileUsage", wintypes.DWORD),
            ("PeakPagefileUsage", wintypes.DWORD),
            ("WorkingSetSize", wintypes.DWORD),
            ("PeakWorkingSetSize", wintypes.DWORD),
            ("UserTime", ctypes.c_int64),
            ("KernelTime", ctypes.c_int64),
        ]

    wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)  # type: ignore[attr-defined]
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    wtsapi32.WTSEnumerateProcessesExW.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.DWORD),
    ]
    wtsapi32.WTSEnumerateProcessesExW.restype = wintypes.BOOL
    wtsapi32.WTSFreeMemoryExW.argtypes = [ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    wtsapi32.WTSFreeMemoryExW.restype = wintypes.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    kernel32.GetCurrentProcessId.argtypes = []
    kernel32.GetCurrentProcessId.restype = wintypes.DWORD
    kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
    # The enumeration takes an explicit session id; this process's own.
    session = wintypes.DWORD(0)
    if not kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(session)):
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
        raise OSError(error, "ProcessIdToSessionId failed")
    level = wintypes.DWORD(_WTS_TYPE_PROCESS_INFO_LEVEL_1)
    buffer = ctypes.c_void_p()
    count = wintypes.DWORD(0)
    if not wtsapi32.WTSEnumerateProcessesExW(
        wintypes.HANDLE(_WTS_CURRENT_SERVER_HANDLE),
        ctypes.byref(level),
        session,
        ctypes.byref(buffer),
        ctypes.byref(count),
    ):
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
        raise OSError(error, "WTSEnumerateProcessesExW failed")
    sids: dict[int, str] = {}
    try:  # pragma: no cover -- Windows-only ctypes plumbing; Windows shards run --no-cov
        rows = ctypes.cast(buffer, ctypes.POINTER(_ProcessInfoEx * count.value)).contents
        for row in rows:
            if not row.pUserSid:
                continue
            text = ctypes.c_void_p()
            if not advapi32.ConvertSidToStringSidW(row.pUserSid, ctypes.byref(text)):
                continue
            if not text.value:
                continue
            try:
                sid = ctypes.wstring_at(text.value)
            finally:
                kernel32.LocalFree(text)
            if sid.startswith("S-1-"):
                sids[int(row.ProcessId)] = sid
    finally:
        wtsapi32.WTSFreeMemoryExW(_WTS_TYPE_PROCESS_INFO_LEVEL_1, buffer, count)
    return sids


def may_be_running(pid: object) -> bool:
    """Whether *pid* may name a live process that would run outside the job.

    A real spawn always yields a pid that fits a Windows DWORD; anything else (a
    test's synthetic number or object) names no process, so there is nothing
    to contain. A real pid counts as running unless it is proven gone.
    """
    if type(pid) is not int or pid <= 0 or pid > platform_compat._WINDOWS_PID_MAX:
        return False
    return platform_compat.pid_exists(pid)


def join(pid: int) -> bool:
    """Put the suspended *pid* in the agent job.

    Failure is logged and answers False; both callers then kill the child before
    it runs (``acp.client_spawn_env.finish_suspended_spawn``,
    ``cron_script_procs._contain_suspended_child``).
    """
    if not platform_compat.IS_WINDOWS or type(pid) is not int or pid <= 0:
        return False
    try:  # pragma: no cover -- Windows-only ctypes plumbing; Windows shards run --no-cov
        kernel32 = _kernel32()
        job = _job(kernel32, create=True)
        if job is None:
            logger.warning("agent job: CreateJobObject failed; pid %d not added", pid)
            return False
        process = kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
        if not process:
            logger.warning("agent job: cannot open pid %d to add it", pid)
            return False
        try:
            if kernel32.AssignProcessToJobObject(job, process):
                return True
            logger.warning("agent job: AssignProcessToJobObject failed for pid %d", pid)
            return False
        finally:
            kernel32.CloseHandle(process)
    except Exception:
        logger.warning("agent job: adding pid %d failed", pid, exc_info=True)
        return False


def contains(pid: int) -> bool | None:
    """Whether *pid* is in the agent job: ``None`` when that cannot be read.

    ``False`` when no agent has joined yet (the job does not exist).
    """
    if not platform_compat.IS_WINDOWS:
        return False
    try:  # pragma: no cover -- Windows-only ctypes plumbing; Windows shards run --no-cov
        kernel32 = _kernel32()
        job = _job(kernel32, create=False)
        if job is None:
            return False
        process = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not process:
            return None
        try:
            from ctypes import wintypes

            member = wintypes.BOOL(0)
            if not kernel32.IsProcessInJob(process, job, platform_compat.ctypes.byref(member)):
                return None
            return bool(member.value)
        finally:
            kernel32.CloseHandle(process)
    except Exception:
        logger.debug("agent job: membership read failed for pid %s", pid, exc_info=True)
        return None
