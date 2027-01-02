"""Whose shell child a matched process is: this session's, another's, or unknown.

Several sessions share one runtime, so two of them can run the same command text at
once, and a cmdline match alone cannot tell their children apart. The shell tool of
kiro-cli and KAS writes the running session's ACP id into each command's environment
(``KIRO_SESSION_ID``), and the kernel's exec-time copy of it is what is read here: one
variable, kept only to compare, never stored or logged.

Read only for a process whose cmdline already matched, so a scan pays one read per
lookalike and nothing for the rest of the tree.
"""

from __future__ import annotations

from typing import Callable

from kiro_crew import platform_compat
from kiro_crew.acp.liveness import DarwinProcessBackend, LibprocBackend, ProcessRow
from kiro_crew.session_memory_guard import SHELL_TOOL_MARKERS, linux_session_id


def read_shell_session_id(
    pid: int, proc_root: str, darwin: DarwinProcessBackend | None
) -> str | None:
    """The session id *pid*'s environment names, or None when unset or unreadable.

    Two entries name nobody for certain, so they answer None too.

    Main's libproc backend has no ``environ``, so it reads the kernel record here.
    Another darwin backend without ``environ`` (a test double) answers None, as an
    unreadable record does.
    """
    try:
        if darwin is None:
            named = linux_session_id(pid, proc_root) or ""
        else:
            if isinstance(darwin, LibprocBackend):
                env = platform_compat.darwin_process_environ(pid)
            else:
                probe = getattr(darwin, "environ", None)
                env = probe(pid) if probe is not None else None
            marker = SHELL_TOOL_MARKERS[0]
            ids = [item[len(marker) :] for item in env or () if item.startswith(marker)]
            named = b"\x00".join(ids).decode("ascii", errors="backslashreplace")
    except Exception:
        return None
    return named if named and "\0" not in named else None


def own_candidates(
    rows: list[ProcessRow], own_sid: str | None, read: Callable[[int], str | None]
) -> tuple[list[ProcessRow], bool]:
    """``(candidates, saw_other)`` for the matched *rows* of session *own_sid*.

    A row whose id is *own_sid* is this session's; one with a different id is
    another session's and is never a candidate; one with no readable id is
    unknown. The candidates are the session's own rows when there is one, else
    the unknown rows, in scan order. ``saw_other`` tells the caller another
    session's lookalike is running. With no *own_sid* every row is a candidate
    and nothing is read.
    """
    if not own_sid or not rows:
        return rows, False
    own: list[ProcessRow] = []
    unknown: list[ProcessRow] = []
    saw_other = False
    for row in rows:
        theirs = read(row.pid)
        if theirs is None:
            unknown.append(row)
        elif theirs == own_sid:
            own.append(row)
        else:
            saw_other = True
    return (own or unknown), saw_other
