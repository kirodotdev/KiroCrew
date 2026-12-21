"""Warn once when a config file is listed in its folder but ``stat`` fails on it.

``loader._config_fingerprint`` and ``loader.env_fingerprint`` fold any ``stat``
error into ``(path, None)``, the same value as an absent file. That is right for the cache key, but on a data home
under WSL's ``/mnt/c`` (DrvFs) ``config.json`` can stay listed while every
``stat`` fails with ENOENT, and then the watcher sees the same value each cycle
and no later edit. This module tells that case apart, once per process
per path and errno, so the log says why edits stop applying. The fingerprint
value is left unchanged.

Only the config watcher calls it, once per poll, so the extra ``stat`` and the
folder listing run off the event loop and only for a file whose ``stat`` failed.
"""

from __future__ import annotations

import errno
import logging
import os
import threading
from pathlib import Path

logger = logging.getLogger("kiro_crew.config.loader")

_warned: set[tuple[str, int | None]] = set()
_warned_lock = threading.Lock()


def _listed(path: Path) -> bool:
    try:
        return path.name in os.listdir(path.parent)
    except OSError:
        return False


def warn_unstatable(fingerprint: tuple) -> tuple:
    """Log each fingerprint entry that reads as absent but is not; return *fingerprint*."""
    for entry in fingerprint:
        if len(entry) != 2 or entry[1] is not None:
            continue
        path = Path(entry[0])
        try:
            path.stat()
            continue
        except OSError as exc:
            code = exc.errno
        if not _listed(path):
            continue
        key = (str(path), code)
        with _warned_lock:
            if key in _warned:
                continue
            _warned.add(key)
        name = errno.errorcode.get(code or 0, str(code))
        logger.warning(
            "%s is listed in its folder but cannot be read (stat failed with %s); "
            "edits to it are not picked up until it can be read again. A data home "
            "on a Windows drive under WSL (/mnt/c) can do this: move it to the "
            "Linux filesystem.",
            path,
            name,
        )
    return fingerprint
