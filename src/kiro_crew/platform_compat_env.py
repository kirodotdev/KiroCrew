"""Finding a call's processes where a walk over parents alone would miss one.

A child whose parent has exited is given another parent, so no walk over parents finds it
from the process that started it. The environment it inherited still says whose it is. A
child forked during the walk is missed too, so a launcher is paused while it is walked.
"""

from __future__ import annotations

import contextlib
import os
import signal
import sys
import time

from kiro_crew.platform_compat_descendants import pinned_descendants
from kiro_crew.platform_compat_identity import get_process_start_id
from kiro_crew.platform_compat_kill import signal_pid_pinned
from kiro_crew.platform_compat_proctable import darwin_pgroup_members, darwin_process_environ


def terminate_paused(pid: int, start_id: str) -> list[tuple[int, str]]:
    """SIGTERM the caller's own child; returns its descendants, read while it was paused.

    Paused, it cannot fork between the read and the signal. Every signal is pinned to the
    process *start_id* names, and so is the answer. Best effort: empty, with nothing
    signalled, for another process or on a host without pidfds (every one but Linux).
    """
    found: list[tuple[int, str]] = []
    if sys.platform != "linux" or not signal_pid_pinned(pid, start_id, signal.SIGSTOP):
        return found
    try:
        with contextlib.suppress(OSError):  # another thread may reap it meanwhile
            options = os.WSTOPPED | os.WEXITED | os.WNOHANG | os.WNOWAIT
            deadline = time.monotonic() + 1
            while os.waitid(os.P_PID, pid, options) is None and time.monotonic() < deadline:
                time.sleep(0.01)
            found = pinned_descendants(pid) or []
            if get_process_start_id(pid) != start_id:  # the walk may have read a stranger's
                found = []
    finally:
        signal_pid_pinned(pid, start_id, signal.SIGTERM)  # first: it runs no further code
        signal_pid_pinned(pid, start_id, signal.SIGCONT)
    return found


def processes_with_env(name: str, value: str) -> list[tuple[int, str]]:
    """Every other running process started with ``name=value``, as ``(pid, start id)``.

    Best effort, for a stop: a process that cannot be read is left out, and so is one that
    was started with a cleared environment. On macOS only the caller's own process group is
    searched, and Apple's own binaries hide their environment. Empty on any other host.
    """
    entry = f"{name}={value}".encode()
    found: list[tuple[int, str]] = []
    for pid in _candidate_pids():
        # Read before the environment: a pid reused in between then carries the old
        # process's start id, and the stop's identity check refuses it.
        start_id = get_process_start_id(pid)
        if start_id and pid != os.getpid() and entry in _environ(pid):
            found.append((pid, start_id))
    return found


def _candidate_pids() -> list[int]:
    if sys.platform == "linux":
        try:
            return [int(entry) for entry in os.listdir("/proc") if entry.isdigit()]
        except OSError:
            return []
    if sys.platform == "darwin":
        return [m.pid for m in darwin_pgroup_members(os.getpgrp()) or () if not m.zombie]
    return []


def _environ(pid: int) -> list[bytes]:
    if sys.platform == "darwin":
        return darwin_process_environ(pid) or []
    try:
        with open(f"/proc/{pid}/environ", "rb") as fh:
            return fh.read().split(b"\0")
    except OSError:
        return []
