"""Which ``.env`` credential lines a container launch wrote, kept across starts.

The image's entrypoint (``docker/entrypoint.sh``) moves each credential a container
launch sets into the data home's ``.env`` and names it in ``_KIROCREW_LAUNCH_CRED_KEYS``
for that start only. It also adds the name to :data:`FILE_NAME` beside ``.env``, so a
recreated container that does not set the key still knows the line is the launch's,
not one the owner saved. Kiro Crew's own ``.env`` writer (a Settings save or removal)
takes a line over and drops its name (:func:`forget`). Names only, never a value.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Iterable

from kiro_crew.atomic_write import atomic_write

logger = logging.getLogger("kiro_crew.config.loader")

#: Beside ``.env`` in the data home: one credential name per line.
FILE_NAME = ".env-launch-keys"


def _path() -> Path:
    from kiro_crew.config.loader import env_path

    return env_path().with_name(FILE_NAME)


def _names() -> list[str]:
    try:
        return _path().read_text(encoding="utf-8").split()
    except FileNotFoundError:
        return []


def launch_set(name: str) -> bool:
    """Whether a container launch, this start or an earlier one, wrote *name*'s line.

    An unreadable record counts as launch-set: the key is then not treated as saved.
    """
    if name in os.environ.get("_KIROCREW_LAUNCH_CRED_KEYS", "").split():
        return True
    try:
        return name in _names()
    except (OSError, UnicodeDecodeError):
        logger.debug("could not read %s", FILE_NAME, exc_info=True)
        return True


def forget(names: Iterable[str]) -> None:
    """Drop *names*: Kiro Crew's own writer just wrote or removed their lines."""
    drop = set(names)
    try:
        names = _names()
        kept = [n for n in names if n not in drop]
        if len(kept) == len(names):
            return
        path = _path()
        if kept:
            # Replaced whole: a write cut short must not lose the other names, which
            # would read those launch credentials as keys the owner saved.
            atomic_write(path, "".join(f"{n}\n" for n in kept), fsync=True, mode=0o600)
        else:
            path.unlink()
    except (OSError, UnicodeDecodeError):
        logger.warning("could not update %s", FILE_NAME, exc_info=True)
