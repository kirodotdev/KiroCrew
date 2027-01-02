"""The processes of the shell command one session of a shared engine has running.

A force end of a session alone on its engine kills the engine with everything under it.
On a shared engine only the session closes: the engine ends the command it runs for it,
but not a child the command put in a session or process group of its own, and nothing when
it does not answer the close. So the command's process tree is read before the close
(:func:`capture`) and what is left of it is ended after (:func:`end`).

Only a tree that is provably this session's is read. Its root is a child of the engine
that names this session in its environment (``KIRO_SESSION_ID``, which the shell tool
sets) and started after a shell call still in flight. The command text is not asked: a
shell that execs its last command carries that one's argv. A process that left the tree
before the read, such as one the command detached, hangs under no engine child and is not
in it.

Linux only. :func:`~kiro_crew.platform_compat.terminate_pids_pinned` signals nothing on a
host without pidfds, so nothing is read there. Fabric-only.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.acp import liveness
from kiro_crew.acp.fabric_liveness_owner import read_shell_session_id
from kiro_crew.session_memory_guard import linux_session_id
from kiro_crew.session_own_commands import id_is_inherited

logger = logging.getLogger(__name__)

_PROC = "/proc"
_LISTINGS = 5
#: How long a process may take to leave after its SIGKILL before it is called running.
_KILL_SETTLE_SECS = 2.0

#: A process by pid and start id, so a pid used again is never taken for it.
Identity = tuple[int, str]


@dataclass(frozen=True)
class ShellCalls:
    """The shell calls one session has in flight, as :func:`capture` looks for them."""

    #: The process Kiro Crew spawned: the engine, or a launcher in front of it.
    runtime_pid: int
    #: How many launchers stand between it and the engine.
    launchers: int
    session_id: str
    #: The boot-clock instant the oldest of them can have started its process.
    since: float


def shell_calls(provider: Any) -> ShellCalls | None:
    """The shell calls *provider*'s session has in flight, or None.

    Reads session state: call it on the event loop.
    """
    handle: Any = getattr(getattr(provider, "_client", provider), "_handle", None)
    runtime: Any = getattr(handle, "_runtime", None)
    pid = getattr(runtime, "pid", None)
    sid = getattr(handle, "_session_id", None)
    if type(pid) is not int or pid <= 1 or not isinstance(sid, str) or not sid:
        return None
    since = [
        call.dispatch_boot_ts
        - liveness._DISPATCH_START_TOLERANCE_SECS
        - max(0.0, call.dispatch_parked_secs)
        for _id, call in handle._tool_tracker.states()
        if call.is_shell and call.dispatch_boot_ts
    ]
    if not since:
        return None
    launchers = int(runtime.sandbox_wrapped_by_crew is True) + int(runtime.engine_is_child is True)
    return ShellCalls(pid, launchers, sid, min(since))


def capture(calls: ShellCalls) -> list[Identity]:
    """The process trees of *calls*, leaf first. OSError when a live engine's children cannot
    be told, as on a host with no ``/proc``. Blocking: walks ``/proc``."""
    if not os.path.isdir(_PROC):
        raise OSError("this host has no /proc to read the engine's children from")
    try:
        engine = _engine_of(calls)
        if id_is_inherited(calls.session_id, linux_session_id(engine, _PROC) or ""):
            raise OSError("every process of this engine names the session")
        children = _children(engine)
    except OSError:
        if liveness.read_pid_stat(_PROC, calls.runtime_pid) is None:
            return []  # it ended, and its commands with it
        raise
    found: dict[int, str] = {}
    for pid in children:
        stat = liveness.read_pid_stat(_PROC, pid)
        started = liveness.process_start_boot_secs(stat[1]) if stat is not None else None
        if started is None or started < calls.since or _owner(pid) != calls.session_id:
            continue
        tree = _tree(pid)
        # Asked again after the walk: a pid used again since names another process.
        if _owner(pid) == calls.session_id:
            found.update(tree)
    return list(reversed(found.items()))


def _owner(pid: int) -> str | None:
    return read_shell_session_id(pid, _PROC, None)


def _children(pid: int) -> list[int]:
    """*pid*'s direct children; OSError when they cannot be read. A thread of *pid* that ends
    during a listing spoils only that one, so it is listed again."""
    for _ in range(_LISTINGS):
        found = liveness.strict_direct_children(_PROC, pid)
        if found is not None:
            return found
    raise OSError(f"the children of process {pid} could not be read")


def _engine_of(calls: ShellCalls) -> int:
    """The engine under its launchers; OSError when it cannot be told.

    A process a command detached is adopted by the outermost launcher; it names a
    session, which the engine and the launchers never do.
    """
    pid = calls.runtime_pid
    for _ in range(calls.launchers):
        below = [p for p in _children(pid) if _owner(p) is None]
        if len(below) != 1:
            raise OSError(f"{len(below)} processes under launcher {pid} may be the engine")
        pid = below[0]
    return pid


def _tree(root: int) -> dict[int, str]:
    """*root* and its descendants with their start ids, parents first.

    One that is not under *root* any more after its start id was read is left out: its pid
    may have been used again in between, for a process that is none of *root*'s.
    """
    ids: dict[int, str] = {}
    for pid in liveness.iter_descendants(_PROC, root):
        start = platform_compat.get_process_start_id(pid)
        if isinstance(start, str) and start:
            ids[pid] = start
    under = set(liveness.iter_descendants(_PROC, root))
    return {pid: start for pid, start in ids.items() if pid in under}


def end(engine_pid: int, tree: list[Identity]) -> list[int]:
    """End what is left of *tree*, with what its members started since; the pids still there.

    Every member is identified again by its start id before a signal. Blocking.
    """
    left: dict[int, str] = {}
    for pid, start in reversed(tree):
        if platform_compat.get_process_start_id(pid) != start:
            continue
        # Found under *pid* only while it is still the process that was captured.
        below = _tree(pid)
        if platform_compat.get_process_start_id(pid) == start:
            left.update({pid: start, **below})
    if not left:
        return []
    targets = list(reversed(left.items()))
    ended = platform_compat.terminate_pids_pinned(targets, protected_pids=(engine_pid,))
    logger.warning(
        "force end: %d process(es) of the ended session's command on shared engine %d were "
        "still running; %d ended",
        len(targets),
        engine_pid,
        ended,
    )
    # A process that took the SIGKILL is gone within moments, not at once.
    deadline = time.monotonic() + _KILL_SETTLE_SECS
    while running := [pid for pid, start in targets if _runs(pid, start)]:
        if not ended or time.monotonic() >= deadline:
            break
        time.sleep(0.02)
    return running


def _runs(pid: int, start: str) -> bool:
    stat = liveness.read_pid_stat(_PROC, pid)
    return (
        stat is not None and stat[0] != "Z" and platform_compat.get_process_start_id(pid) == start
    )
