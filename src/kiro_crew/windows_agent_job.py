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
inside this one. Script cron children, Task Runner test commands and script
hooks are also created suspended and join before they run
(``cron_script_procs._finish_spawn``, :func:`contain_async_child`).

Membership is read from the job's own process list through the gateway's
handle (:func:`contains`), so it needs no access to the process asked about:
an elevated owner terminal is answered the same way as any other.

Every function here is a no-op that answers ``False`` off Windows.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from typing import Any

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOBOBJECT_BASIC_PROCESS_ID_LIST_CLASS = 3
_JOBOBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
_ERROR_MORE_DATA = 234
#: Reads of the member list before a job that keeps growing between them refuses.
_LIST_ATTEMPTS = 4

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
    kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryInformationJobObject.restype = wintypes.BOOL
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

    Read from the job's own process list through the gateway's handle, so the
    process asked about is never opened. Processes in a job nested inside this
    one (the resource ceiling) are members of this one too and are listed.
    ``False`` when no agent has joined yet (the job does not exist).
    """
    if not platform_compat.IS_WINDOWS:
        return False
    try:  # pragma: no cover -- Windows-only ctypes plumbing; Windows shards run --no-cov
        kernel32 = _kernel32()
        job = _job(kernel32, create=False)
        if job is None:
            return False
        members = _member_pids(kernel32, job)
        return None if members is None else pid in members
    except Exception:
        logger.debug("agent job: membership read failed for pid %s", pid, exc_info=True)
        return None


def _member_pids(
    kernel32: Any, job: int
) -> (
    set[int] | None
):  # pragma: no cover -- Windows-only ctypes plumbing; Windows shards run --no-cov
    """Every pid in *job* (``JobObjectBasicProcessIdList``), or ``None`` when unreadable."""
    from ctypes import wintypes

    ctypes = platform_compat.ctypes
    capacity = 256
    for _ in range(_LIST_ATTEMPTS):

        class _IdList(ctypes.Structure):
            _fields_ = [
                ("NumberOfAssignedProcesses", wintypes.DWORD),
                ("NumberOfProcessIdsInList", wintypes.DWORD),
                ("ProcessIdList", ctypes.c_size_t * capacity),
            ]

        info = _IdList()
        ok = kernel32.QueryInformationJobObject(
            job,
            _JOBOBJECT_BASIC_PROCESS_ID_LIST_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
            None,
        )
        if not ok and ctypes.get_last_error() != _ERROR_MORE_DATA:  # type: ignore[attr-defined]
            return None
        listed = int(info.NumberOfProcessIdsInList)
        if ok and listed >= int(info.NumberOfAssignedProcesses):
            return {int(info.ProcessIdList[index]) for index in range(listed)}
        capacity = max(capacity * 4, int(info.NumberOfAssignedProcesses) + 64)
    return None


def suspended_flag() -> int:
    """``CREATE_SUSPENDED`` on Windows, where :func:`contain_async_child` resumes the child; else 0."""
    return platform_compat.CREATE_SUSPENDED if platform_compat.IS_WINDOWS else 0


def _join_and_resume(pid: int) -> bool:
    return join(pid) and bool(platform_compat.resume_process_main_thread(pid))


async def contain_async_child(proc: Any) -> None:
    """Put a child spawned with :func:`suspended_flag` in the agent job, then resume it.

    For gateway spawns that run agent-influenced code outside an agent runtime
    (a Task Runner test command, a script hook). A child that cannot join or be
    resumed is killed before it runs a single instruction, and ``OSError`` is
    raised so the caller reports a spawn failure. No-op when the flag was 0.
    """
    if not suspended_flag() or not may_be_running(proc.pid):
        return
    if await asyncio.to_thread(_join_and_resume, proc.pid):
        return
    logger.warning("agent job: child pid %d could not join or resume; killing it", proc.pid)
    with contextlib.suppress(OSError, ProcessLookupError):
        proc.kill()
    with contextlib.suppress(Exception):
        await proc.wait()
    raise OSError(f"could not add pid {proc.pid} to the Windows agent job")
