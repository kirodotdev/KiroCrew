"""Small marks for what the gateway tells, or asks, the owner about ``config.json``.

``refused-save``: a save that would remove every Bot, or every named memory store, was
refused. The save can be another process's, so the mark is a file, and the gateway takes it
away once it has told the owner (``notifications/config_loss_notes.py``).
``sandbox-off-told``: the owner was told that the sandbox is off, so a restart says nothing.
``open-loss``: the loss the owner has not answered, or the version they chose to keep
(``config/bots_missing.py``).

A mark holds a word, or times, counts and version ids, never a setting. They lie in the
folder of the kept versions, which every sandbox hides, so an agent can neither read nor
forge one. None of these raises: a mark is never worth a failed save.
"""

from __future__ import annotations

import logging

from kiro_crew.atomic_write import atomic_write, on_event_loop
from kiro_crew.config import config_history
from kiro_crew.owner_only_files import mkdirs_owner_only

logger = logging.getLogger("kiro_crew.config.loader")

REFUSED_SAVE = "refused-save"
SANDBOX_OFF_TOLD = "sandbox-off-told"
BOTS_MISSING = "open-loss"

#: More than any mark holds.
_MOST_BYTES = 2048

BOTS = "bots"
STORES = "stores"


def put(name: str, word: str) -> bool:
    """Leave the mark; False when it could not be written."""
    try:
        if not config_history._own_folder():
            mkdirs_owner_only(config_history.history_dir())
        atomic_write(
            config_history.history_dir() / name,
            word.encode(),
            fsync=not on_event_loop(),
            mode=0o600,
        )
    except Exception:
        logger.debug("could not leave the mark %s", name, exc_info=True)
        return False
    return True


def refused(*, every_bot: bool) -> None:
    """A save that would lose every Bot, or else every named store, was refused."""
    put(REFUSED_SAVE, BOTS if every_bot else STORES)


def read(name: str) -> str | None:
    """The word in the mark, ``None`` when there is none."""
    path = config_history.history_dir() / name
    try:
        if not config_history._own_folder() or path.is_symlink() or not path.is_file():
            return None
        return path.read_bytes()[:_MOST_BYTES].decode("ascii", "replace")
    except OSError:
        return None


def drop(name: str) -> bool:
    """Take the mark away; False when it could not be."""
    try:
        if config_history._own_folder():
            (config_history.history_dir() / name).unlink(missing_ok=True)
    except OSError:
        logger.debug("could not remove the mark %s", name, exc_info=True)
        return False
    return True
