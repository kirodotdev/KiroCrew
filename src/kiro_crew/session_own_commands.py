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


def find_commands(root: int, session_id: str, view: ProcessView) -> list[tuple[int, str]]:
    """``(pid, start_id)`` of each process of *session_id* below engine *root*, leaf first.

    A process is the chat's when it carries the chat's id, or was started by one that is
    and carries no other chat's. Empty when *root* carries the id itself, as an engine does
    whose gateway was started from the chat's own shell: all below it inherit it then.
    """
    if view.session_id(root) == session_id:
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

    Nothing is signalled unless *root* is still the process that started at *root_start*,
    or when this gateway runs with the chat's id itself.
    Blocking: executor thread, never the loop.
    """
    if not platform_compat.IS_LINUX or root <= 1 or not root_start or not session_id:
        return 0
    if os.environ.get("KIRO_SESSION_ID") == session_id:
        return 0  # every engine this gateway starts carries it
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
