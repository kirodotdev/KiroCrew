"""The session-start refusal for a gateway whose own install an update removed.

An install manager such as Builder Toolbox puts each version in its own folder
and deletes the previous one after an update, while a gateway started from that
folder keeps running. Every agent start runs through the spawn shim
(``sandbox_rlimit.spawn_shim_argv``), so once a path this process was started from
is gone (``supervised_tree._started_from``: ``sys.executable``, or under a recorded
loader start the program it names, as given and as resolved, and an ``--argv0`` file)
each start fails with ``[Errno 2] No such file or directory`` naming it: where the
shim runs that path its exec fails, and on Linux, where the shim runs the program
this process runs, the spawn wrapper raises the same error itself
(``sandbox_rlimit._fail_as_a_removed_interpreter``). The spawn wrapper has already
waited out a tree that is only being rebuilt in place by then, and a respawn meets
the same missing file.

A running gateway is never restarted by an update (the decision entry "updates
never restart a running gateway" in ``docs/decisions``), so the chat says what to
do instead of showing the bare error: restart Kiro Crew. The refusal records
whether a restart from this process can run at all (:func:`restart_available`),
so the card offers its restart button only where pressing it can work, and
otherwise says to quit and open Kiro Crew again.
"""

from __future__ import annotations

import asyncio
import logging
import os

from kiro_crew import supervised_tree
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError

logger = logging.getLogger(__name__)

#: How long the refusal waits for the restart probe before it answers "no restart".
_RESTART_PROBE_TIMEOUT_S = 2.0


def is_own_install_removed(exc: BaseException) -> bool:
    """True when *exc* is a spawn failure on this process's own interpreter, now gone.

    The interpreter is the paths ``supervised_tree._started_from`` gives:
    ``sys.executable``, or under a recorded loader start the program it names, as given
    and as resolved, and an ``--argv0`` name that named a file when this process started.
    The error must be a ``FileNotFoundError`` that names one of them that is missing
    from disk, or names no file at all while one of them is missing. A missing agent
    binary or working directory names its own path, so it never matches.
    """
    if not isinstance(exc, FileNotFoundError):
        return False
    started = supervised_tree._started_from()
    if not all(started):
        return False
    if exc.filename is not None:
        name = os.fsdecode(exc.filename)
        return name in started and not os.path.exists(name)
    return not all(os.path.exists(path) for path in started)


def install_removed_message(*, restart: bool) -> str:
    """The person-facing sentence for a start refused because the install is gone.

    *restart* says whether a restart from this process can run
    (:func:`restart_available`); without one the only step left is to quit
    and open Kiro Crew again.
    """
    # The cause is unknown here: an update, a removed base Python or a deleted
    # venv all look the same, so the sentence names only the missing files.
    removed = "The files Kiro Crew is running from were removed."
    if restart:
        return f"{removed} Restart Kiro Crew, then send your message again."
    return f"{removed} Quit Kiro Crew and open it again, then send your message again."


async def restart_available() -> bool:
    """Whether ``POST /api/restart`` would find something to exec right now.

    Asks the restart's own resolution (``updates_apply.restart_can_run``):
    an edition launcher, or an interpreter that is still on disk. Never
    raises: an answer it cannot get reads as no restart, whose sentence (quit
    and open again) is right on every install.
    """
    try:
        from kiro_crew.dashboard.handlers.updates_apply import restart_can_run

        # Bounded: the probe stats paths on the mount the install sat on, and a
        # stalled mount must not hold the refusal the chat is waiting for.
        return await asyncio.wait_for(restart_can_run(), timeout=_RESTART_PROBE_TIMEOUT_S)
    except Exception:
        logger.debug("install_removed: could not resolve a restart target", exc_info=True)
        return False


class AcpInstallRemoved(AcpRuntimeError):
    """The interpreter this gateway runs from was removed, so no agent can start.

    Not ``transient``: a respawn meets the same missing file. ``install_removed``
    is the structural tag the chat reads to word the card in the reader's
    language; ``executable`` is the missing interpreter, for the log; and
    ``restart_available`` decides whether the card offers its restart button.
    """

    transient = False
    install_removed = True

    def __init__(self, executable: str, *, can_restart: bool = False) -> None:
        super().__init__(install_removed_message(restart=can_restart))
        self.executable = executable
        self.restart_available = can_restart
