"""End a process tree so that no shell in it runs its next command first.

``a; b`` in a shell is safe to end only while the shell cannot see ``a`` end. Ending the
innermost process first, or giving a tree SIGTERM and a grace, does the opposite: ``sleep``
goes, the shell above it goes on to ``b``. So the whole tree is frozen first
(:func:`freeze_tree`) and ended after (:meth:`FrozenTree.end`), across process groups.

* The freeze goes from the outside in, because an interactive shell takes a child that
  stops for one that gave its place back. A stopped process starts nothing, so its
  children are all found, and it reaps nothing, so none of their pids is used again.
* The end goes from the inside out, because a parent's death makes the kernel continue the
  stopped process groups it leaves orphaned. A stopped shell is ended before it reads the
  end of its child.

On Windows the freeze is a suspend, which nothing undoes, so the caller's own tree drain
ends the processes, in any order.
"""

from __future__ import annotations

import ctypes
import os
import signal
import sys
import time
from dataclasses import dataclass, field

from kiro_crew import platform_compat
from kiro_crew.platform_compat_kill import _pidfd_signal_pinned
from kiro_crew.platform_compat_proctable import darwin_child_pids, read_proc_stat
from kiro_crew.platform_compat_stopped import process_is_stopped

#: How long one process gets to read as stopped. One waiting in the kernel stops as it
#: leaves it, before it runs another instruction of its own, so the walk goes on.
_SETTLE_SECS = 0.25
#: Listings of a Windows tree, until one finds nobody new.
_LISTINGS = 8
_PROCESS_SUSPEND_RESUME = 0x0800


@dataclass
class FrozenTree:
    """The frozen processes by pid and start id, each after its parent."""

    members: list[tuple[int, str]] = field(default_factory=list)

    def end(self) -> int:
        """SIGKILL them, each before its parent; how many took it. Quick: no waiting."""
        ended = [_signal(pid, start, "SIGKILL") for pid, start in reversed(self.members)]
        return sum(ended)


def freeze_tree(root: int, start_id: str | None) -> FrozenTree:
    """Freeze *root*, while it is still *start_id*'s process, and all that runs under it.

    *root* leads its own session (every runtime is spawned so): what a shell left running
    there after it exited is not in the tree any more and is frozen with it. A process in a
    session of its own whose parent exited is found by neither. Blocking.
    """
    frozen = FrozenTree()
    if not start_id or platform_compat.get_process_start_id(root) != start_id:
        return frozen
    if platform_compat.IS_WINDOWS:
        _suspend_windows_tree(root)
        return frozen
    seen = {os.getpid()}
    _freeze(root, start_id, frozen, seen)
    for pid in _session(root):
        start = platform_compat.get_process_start_id(pid)
        # Asked after the start id, so the id is that of a process in this session.
        if pid not in seen and start and _in_session(pid, root):
            _freeze(pid, start, frozen, seen)
    return frozen


def _freeze(pid: int, start: str, frozen: FrozenTree, seen: set[int]) -> None:
    waiting = [(pid, start)]
    while waiting:
        pid, start = waiting.pop()
        if pid in seen or not _signal(pid, start, "SIGSTOP"):
            continue
        seen.add(pid)
        frozen.members.append((pid, start))
        settled = time.monotonic() + _SETTLE_SECS
        while not process_is_stopped(pid) and time.monotonic() < settled:
            time.sleep(0.001)
        for child in _children(pid):
            child_start = platform_compat.get_process_start_id(child)
            if child_start and _child_of(child, pid):
                waiting.append((child, child_start))


def _signal(pid: int, start: str, name: str) -> bool:
    """Whether *pid* took the signal as the process *start* names."""
    sig = getattr(signal, name)
    if platform_compat.IS_LINUX:
        pinned = _pidfd_signal_pinned(pid, start, sig)
        if pinned is not False:
            return pinned is True
    # No handle to a process here (not Linux, or a kernel or container without pidfd): its
    # frozen parent keeps the pid from being used again.
    if platform_compat.get_process_start_id(pid) != start:
        return False
    try:
        os.kill(pid, sig)
    except OSError:
        return False
    return True


def _children(pid: int) -> list[int]:
    if not platform_compat.IS_LINUX:
        return darwin_child_pids(pid) or []
    from kiro_crew.platform_compat_proctable import _proc_children

    return _proc_children(pid)


def _child_of(pid: int, parent: int) -> bool:
    if not platform_compat.IS_LINUX:
        return True
    stat = read_proc_stat(pid)
    return stat is not None and stat.ppid == parent


def _session(leader: int) -> list[int]:
    """Its members, the earliest started first, so a parent comes before its child."""
    if platform_compat.IS_LINUX:
        members = platform_compat.linux_session_members(leader) or {}
        return sorted(members, key=lambda pid: (members[pid] or 0, pid))
    return sorted(platform_compat.darwin_session_pids(leader) or [])


def _in_session(pid: int, leader: int) -> bool:
    if sys.platform == "win32":
        return False
    try:
        return os.getsid(pid) == leader
    except OSError:
        return False


def _suspend_windows_tree(root: int) -> None:
    if sys.platform != "win32":
        return
    kernel32, ntdll = ctypes.WinDLL("kernel32"), ctypes.WinDLL("ntdll")
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = ntdll.NtSuspendProcess.argtypes = [ctypes.c_void_p]
    done: set[int] = {os.getpid()}
    for _ in range(_LISTINGS):
        # The listing holds every member's handle, so no pid in it is used again meanwhile.
        with platform_compat.windows_lineage_tree_pids(root) as tree:
            new = (tree or {root}) - done
            for pid in new:
                handle = kernel32.OpenProcess(_PROCESS_SUSPEND_RESUME, False, pid)
                if handle:
                    ntdll.NtSuspendProcess(handle)
                    kernel32.CloseHandle(handle)
            done |= new
        if not new:
            return
