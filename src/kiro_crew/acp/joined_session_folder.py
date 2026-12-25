"""The folder of a session that joins a shared process founded in another folder.

Split out of ``kiro_crew.acp.runtime_session_setup``, whose fabric half calls them before
a session start, off the loop; neither is an ``AcpRuntime`` member. The module logs as
``kiro_crew.acp.runtime``, the name the runtime's owners use.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger("kiro_crew.acp.runtime")


def _may_be_crew_folder(path: str | Path) -> bool:
    """Whether *path*'s parent names the workspace root, by text. Reading the root
    (``workspace_root``) stats and reads a file: off the loop (:func:`_join_crew_folder`)."""
    try:
        from kiro_crew.config.loader_locations import workspace_root

        return os.path.dirname(os.path.normpath(os.fspath(path))) == os.path.normpath(
            os.fspath(workspace_root(create=False))
        )
    except Exception:  # noqa: BLE001 - an unreadable root makes no folder
        return False


def _join_crew_folder(path: str | Path) -> None:
    """:func:`_ensure_joined_session_folder` for a :func:`_may_be_crew_folder`, in one call."""
    if _may_be_crew_folder(path):
        _ensure_joined_session_folder(path)


def _ensure_joined_session_folder(path: str | Path) -> None:
    """Make a missing Crew-derived folder for a session joining another folder's process.

    The spawn makes its founder's folder (``ensure_directory``), so a session that
    founds its own process always has one. A session that joins a shared process
    founded elsewhere does not: a cron job's ``workspace/cron_<job>`` folder is then
    missing, and the engine's MCP spawns in it fail with ENOENT. Only a folder whose
    parent is :func:`workspace_root` is made, by ``ensure_directory`` as the spawn's:
    owner-only inside the data home, by the umask outside it (the default workspace
    root); a person's own folder that is missing is left missing
    (``_ensure_unbound_session_workspace``).
    Every error is swallowed: a guard in front of the start, never a new failure.
    """
    candidate = Path(path)
    try:
        if candidate.is_dir():
            return
        from kiro_crew.config.loader_locations import workspace_root
        from kiro_crew.owner_only_files import ensure_directory

        root = Path(os.path.realpath(workspace_root(create=False)))
        if Path(os.path.realpath(candidate.parent)) == root:
            ensure_directory(candidate)
    except Exception:
        logger.debug("joined session folder check failed for %s", candidate, exc_info=True)
