"""One Windows Job object that holds every process running agent-controlled code.

Windows has no OS sandbox for Kiro Crew agents, so the owner-token check
(``member_memory_auth._windows_host_process``) has to tell an agent's process
from the owner's another way. A parent-pid walk loses a process whose parent
exited first. Job membership does not: every process a member starts joins the
job and stays in it after its parent exits, and the job sets no
``JOB_OBJECT_LIMIT_BREAKAWAY_OK``, so a member cannot start a child outside it.

The job is named per user and data home in this session's namespace
(:func:`_job_name`), so a restarted gateway opens the same job by name and still finds every agent
process that outlived the gateway before it. The job is not kill-on-close: a
gateway exit, restart or crash ends no agent process, and a detached server an
agent started keeps running, as it does without this job. The gateway creates
the job with a DACL that gives the user only ``JOB_OBJECT_ASSIGN_PROCESS`` and
``JOB_OBJECT_QUERY`` and limits the owner's implicit rights to reading it, so no
process of the user (an agent included) can open the job to change its limits
or its DACL; a job of that name that allows breakaway is not used. Agent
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
import hashlib
import logging
import os
import threading
from typing import Any, Awaitable, Callable

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
_JOB_OBJECT_ASSIGN_PROCESS = 0x0001
_JOB_OBJECT_QUERY = 0x0004
_SYNCHRONIZE = 0x00100000
#: What anyone, the gateway after a restart included, may open the job for.
_REOPEN_ACCESS = _JOB_OBJECT_ASSIGN_PROCESS | _JOB_OBJECT_QUERY | _SYNCHRONIZE
_JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
_JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000
_ERROR_FILE_NOT_FOUND = 2
_ERROR_ALREADY_EXISTS = 183
_SDDL_REVISION_1 = 1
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
    kernel32.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenJobObjectW.restype = wintypes.HANDLE
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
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
    """The job handle, opened by name or, with ``create=True``, created under the lock.

    ``None`` when no job of that name exists and *create* is False, so no agent
    has run for this user in this session. Raises ``OSError`` when a job exists
    but cannot be used, so membership reads refuse.
    """
    with _LOCK:
        if _JOB:
            return _JOB[0]
        name = _job_name()
        if not name:
            raise OSError("agent job: the user SID for the job name is unreadable")
        handle = kernel32.OpenJobObjectW(_REOPEN_ACCESS, False, name)
        if not handle:
            error = platform_compat.ctypes.get_last_error()  # type: ignore[attr-defined]
            if error != _ERROR_FILE_NOT_FOUND:
                raise OSError(error, "agent job: OpenJobObject failed")
            if not create:
                return None
            handle = _create_named(kernel32, name)
        elif _allows_breakaway(kernel32, handle):
            kernel32.CloseHandle(handle)
            raise OSError("agent job: the job of this name lets members break away")
        _JOB.append(int(handle))
        return _JOB[0]


#: The job name before the user SID; ``Local\\`` is this session's namespace.
_JOB_NAME_PREFIX = "Local\\KiroCrewAgentJob-"


def _job_name() -> str | None:
    """The job's name, one per user, session and data home; ``None`` without a user SID.

    The data home tells gateways apart: a restart of the same gateway reopens
    its own job, while another gateway of the same user (a pod's) never opens
    it, so neither nests the other's agents under its own jobs.
    """
    sid = platform_compat.current_user_sid()
    if not sid:
        return None
    from kiro_crew.config.loader import config_dir

    home = os.path.normcase(os.path.realpath(config_dir()))
    digest = hashlib.sha256(home.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return f"{_JOB_NAME_PREFIX}{sid}-{digest}"


def _create_named(
    kernel32: Any, name: str
) -> int:  # pragma: no cover -- Windows-only ctypes plumbing; Windows shards run --no-cov
    """Create the named job with the restrictive DACL; raises ``OSError`` on any failure.

    The creating handle has full access. Every later open, this gateway's own
    after a restart included, gets only :data:`_REOPEN_ACCESS`, and the OWNER
    RIGHTS entry stops the owner from rewriting the DACL. A job that appeared
    under the name between the open and the create was not made here, so it is
    not used.
    """
    from ctypes import wintypes

    ctypes = platform_compat.ctypes
    sid = platform_compat.current_user_sid()
    sddl = f"D:P(A;;{hex(_REOPEN_ACCESS)};;;{sid})(A;;RC;;;OW)"
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.ULONG),
    ]
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL

    class _SecurityAttributes(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    descriptor = ctypes.c_void_p()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, _SDDL_REVISION_1, ctypes.byref(descriptor), None
    ):
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
        raise OSError(error, "agent job: the DACL could not be built")
    try:
        attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
        handle = kernel32.CreateJobObjectW(ctypes.byref(attributes), name)
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
    finally:
        kernel32.LocalFree(descriptor)
    if not handle:
        raise OSError(error, "agent job: CreateJobObject failed")
    if error == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        raise OSError(error, "agent job: a job of this name was made by another process")
    return int(handle)


def _allows_breakaway(
    kernel32: Any, job: int
) -> bool:  # pragma: no cover -- Windows-only ctypes plumbing; Windows shards run --no-cov
    """Whether *job* lets a member start a child outside it; True when unreadable."""
    ctypes = platform_compat.ctypes
    info = platform_compat._JobObjectExtendedLimitInformation()
    if not kernel32.QueryInformationJobObject(
        job,
        _JOBOBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
        ctypes.byref(info),
        ctypes.sizeof(info),
        None,
    ):
        return True
    flags = int(info.BasicLimitInformation.LimitFlags)
    return bool(flags & (_JOB_OBJECT_LIMIT_BREAKAWAY_OK | _JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK))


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


async def contain_async_child(
    proc: Any, *, hop: Callable[..., Awaitable[Any]] | None = None
) -> None:
    """Put a child spawned with :func:`suspended_flag` in the agent job, then resume it.

    For gateway spawns that run agent-influenced code outside an agent runtime
    (a Task Runner test command, a script hook). A child that cannot join or be
    resumed is killed before it runs a single instruction, and ``OSError`` is
    raised so the caller reports a spawn failure. No-op when the flag was 0.
    The blocking join runs through *hop* (``hop(fn, *args)``, the caller's own
    worker pool) or, without one, ``asyncio.to_thread``.
    """
    if not suspended_flag() or not may_be_running(proc.pid):
        return
    if await (hop or asyncio.to_thread)(_join_and_resume, proc.pid):
        return
    logger.warning("agent job: child pid %d could not join or resume; killing it", proc.pid)
    with contextlib.suppress(OSError, ProcessLookupError):
        proc.kill()
    with contextlib.suppress(Exception):
        await proc.wait()
    raise OSError(f"could not add pid {proc.pid} to the Windows agent job")
