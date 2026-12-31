"""End the commands one chat left running in an engine process that other chats share.

An engine process of its own takes a chat's commands with it when it is killed. A shared
one lives on, and there ``session/close`` ends them, unless the engine reads nothing: then
they run on. The engine sets the chat's own ACP session id on every command it runs
(``KIRO_SESSION_ID``), so the chat's commands are told from the other chats' by it.

A command whose shell has exited (``&``) is found only where the engine runs in a cgroup
scope of its own. Linux only, as the pinned terminator is; elsewhere nothing is signalled.
"""

from __future__ import annotations

import os

from kiro_crew import platform_compat, session_memory_guard
from kiro_crew.session_memory_guard import ProcessView

#: The most passes: a process forked while its parent was ended is found by the next.
_PASSES = 3


def id_is_inherited(session_id: str, engine_id: str | None) -> bool:
    """Whether all that an engine starts carries *session_id*, so that it names no one.

    A gateway started from the chat's own shell carries it and hands it to its engines, and
    they to their MCP servers. *engine_id* is the engine's own; None, an engine that cannot
    be read, counts as carrying it.
    """
    if engine_id is None:
        return True
    # Two entries come joined by NUL, which is no chat's id, but each is handed on.
    return session_id in (*engine_id.split("\0"), os.environ.get("KIRO_SESSION_ID"))


def find_commands(root: int, session_id: str, view: ProcessView) -> list[tuple[int, str]]:
    """``(pid, start_id)`` of each process of *session_id* below engine *root*, leaf first.

    A process is the chat's when it carries the chat's id, or was started by one that is
    and carries no other chat's. Empty when all below *root* inherit the id
    (:func:`id_is_inherited`); a *root* that cannot be read has the gateway's environment.
    """
    if id_is_inherited(session_id, view.session_id(root) or ""):
        return []
    found: dict[int, str] = {}
    seen = {root}
    # A process whose parent exited is outside the tree; its own id still names its chat. One
    # whose parent is outside too goes to the bottom, so it is read after, and through, it.
    left = {pid for pid, _start in view.leftovers(root)}
    stack: list[tuple[int, int | None, bool]] = [
        (pid, None, False) for pid in sorted(left, key=lambda pid: view.parent_of(pid) not in left)
    ]
    stack += [(pid, root, False) for pid in view.children(root)]
    while stack:
        pid, parent, inherited = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        # Its identity before what is read of it: a reused pid then never matches.
        start = view.start_id(pid)
        named = view.session_id(pid)
        below = inherited and not named and view.parent_of(pid) == parent
        ours = bool(start) and (below or named == session_id)
        if ours and start:
            found[pid] = start
        stack += [(child, pid, ours) for child in view.children(pid)]
    return list(reversed(found.items()))


def end_commands(root: int, root_start: str | None, session_id: str) -> int:
    """End *session_id*'s commands below engine *root*; how many ended.

    Nothing is signalled unless *root* is still the process that started at *root_start*.
    Blocking: executor thread, never the loop.
    """
    if not platform_compat.IS_LINUX or root <= 1 or not root_start or not session_id:
        return 0
    ended = 0
    for _ in range(_PASSES):
        view = session_memory_guard.host_view()
        if view is None or view.start_id(root) != root_start:
            break
        targets = find_commands(root, session_id, view)
        if not targets:
            break
        ended += platform_compat.terminate_pids_pinned(targets, protected_pids=(root,))
    return ended
