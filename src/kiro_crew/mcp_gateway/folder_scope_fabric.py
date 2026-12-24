"""The session folder table's runtime fabric half: each session's runtime, a gone-only bound.

With the runtime fabric on, :func:`folder_scope.record_session_folder` hands its write
here. The folder stays in ``folder_scope._FOLDERS`` (main's ``session key -> folder``);
:data:`_RUNTIMES` keeps, in the same order, the runtime that named each session, so
past the bound only an entry whose runtime is gone is dropped (``live_bound``) and a
live session in a long turn keeps its folder. A session's end drops its own entry
(:func:`forget_ended`), since a shared engine outlives its sessions and so never
counts as gone. Nothing here loads with the switch off.
"""

from __future__ import annotations

import os
from collections import OrderedDict
from typing import Iterable, Optional

from kiro_crew.mcp_gateway import folder_scope, live_bound

#: session key -> (the claiming runtime's pid, that pid's start id), in ``_FOLDERS``' order.
#: With no pid (0) an entry counts as gone, so past the bound the write that made it may
#: drop it; the claim and the grant always pass theirs.
_RUNTIMES: "OrderedDict[str, tuple[int, Optional[str]]]" = OrderedDict()


def record(
    session_key: str, clean: str, if_unknown: bool, pid: int, pid_start_id: Optional[str]
) -> bool:
    """Record *clean* (a checked folder) for *session_key*; the caller holds ``_LOCK``.

    *if_unknown* keeps a folder already recorded (a replayed HTTP re-grant).
    """
    folders = folder_scope._FOLDERS
    if if_unknown and session_key in folders:
        return False
    folders.pop(session_key, None)
    folders[session_key] = os.path.normpath(clean)
    _RUNTIMES.pop(session_key, None)
    _RUNTIMES[session_key] = (pid, pid_start_id)
    _forget_dropped(
        live_bound.drop_gone_over(
            _RUNTIMES,
            folder_scope._MAX_SESSIONS,
            lambda v: v,
            "folder scope",
            guard=folder_scope._LOCK,
            dropped_later=_forget_dropped,
        )
    )
    return True


def _forget_dropped(dropped: int) -> None:
    """Forget the folders of the *dropped* runtimes and count them; under ``_LOCK``."""
    folders = folder_scope._FOLDERS
    if dropped:
        for key in [key for key in folders if key not in _RUNTIMES]:
            del folders[key]
    folder_scope._EVICTED[0] += dropped


def forget_ended(session_keys: Iterable[str]) -> None:
    """Drop the folders of *session_keys*, whose sessions ended (``identity_fabric``)."""
    with folder_scope._LOCK:
        for key in session_keys:
            _RUNTIMES.pop(key, None)
            folder_scope._FOLDERS.pop(key, None)


def forget() -> None:
    """Drop every runtime record; the caller holds ``_LOCK`` (tests)."""
    _RUNTIMES.clear()
