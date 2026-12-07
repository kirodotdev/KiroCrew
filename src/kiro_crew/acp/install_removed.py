"""The session-start refusal for a gateway whose own install an update removed.

An install manager such as Builder Toolbox puts each version in its own folder
and deletes the previous one after an update, while a gateway started from that
folder keeps running. Every agent start runs this process's own interpreter
first (``sandbox_rlimit.spawn_shim_argv`` puts ``sys.executable`` at the head of
the argv), so once that file is gone each start fails with ``[Errno 2] No such
file or directory`` naming the interpreter. The spawn wrapper has already waited
out a tree that is only being rebuilt in place by then, and a respawn meets the
same missing file.

A running gateway is never restarted by an update (the decision entry "updates
never restart a running gateway" in ``docs/decisions``), so the chat says what happened and that restarting Kiro Crew starts the installed
version, instead of showing the bare error.
"""

from __future__ import annotations

import os
import sys

from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError


def is_own_install_removed(exc: BaseException) -> bool:
    """True when *exc* is a spawn failure on this process's own interpreter, now gone.

    The error must be a ``FileNotFoundError`` that names ``sys.executable``, or
    names no file at all, and the interpreter must be missing from disk right
    now. A missing agent binary or working directory names its own path, so it
    never matches.
    """
    if not isinstance(exc, FileNotFoundError):
        return False
    executable = sys.executable
    if not executable:
        return False
    if exc.filename is not None and os.fsdecode(exc.filename) != executable:
        return False
    return not os.path.exists(executable)


def install_removed_message(executable: str) -> str:
    """The person-facing sentence for a start refused because *executable* is gone."""
    return (
        f"Kiro Crew was updated, and the version this copy runs from ({executable}) "
        "was removed, so it cannot start an agent. Quit Kiro Crew and open it again, "
        "or run kirocrew restart, to start the new version."
    )


class AcpInstallRemoved(AcpRuntimeError):
    """The interpreter this gateway runs from was removed, so no agent can start.

    Not ``transient``: a respawn meets the same missing file. ``install_removed``
    is the structural tag the chat reads to word the card in the reader's
    language, and ``executable`` is the path it names.
    """

    transient = False
    install_removed = True

    def __init__(self, executable: str) -> None:
        super().__init__(install_removed_message(executable))
        self.executable = executable
