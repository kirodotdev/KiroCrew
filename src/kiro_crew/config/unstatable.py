"""Warn once when a config file is listed in its folder but ``stat`` fails on it.

``loader._config_fingerprint`` and ``loader.env_fingerprint`` fold a failed
``stat`` into ``(path, None)``, the same value as an absent file, or into a
``(path, "link", ...)`` entry when only ``lstat`` works. That is right for the
cache key, but on a data home under WSL's ``/mnt/c`` (DrvFs) ``config.json`` can
stay listed while every ``stat`` fails with ENOENT, and then the watcher sees the
same value each cycle and no later edit. This module tells that case apart, once
per process per path and errno, so the log says why edits stop applying. The
fingerprint value is left unchanged.

Only the config watcher's poll calls it, on a worker thread, so the extra ``stat``
and the folder listing never run on the event loop and only run for an entry
whose ``stat`` failed.
"""

from __future__ import annotations

import errno
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger("kiro_crew.config.loader")

_warned: set[tuple[str, int]] = set()
_warned_lock = threading.Lock()


def _stat_errno(path: Path) -> int | None:
    """``None`` when ``stat`` works, else its errno (``0`` when the error carries none)."""
    try:
        path.stat()
    except OSError as exc:
        return exc.errno or 0
    return None


def _listed(path: Path) -> bool:
    try:
        return path.name in os.listdir(path.parent)
    except OSError:
        return False


def _present(path: Path) -> bool:
    """The entry exists: ``lstat`` finds it (any case rule), else its name is in the listing."""
    try:
        path.lstat()
    except OSError:
        return _listed(path)
    return True


def warn_unstatable(entries: tuple) -> None:
    """Log each fingerprint entry whose ``stat`` fails while the entry itself exists."""
    for entry in entries:
        if not isinstance(entry, tuple) or len(entry) < 2 or entry[1] not in (None, "link"):
            continue
        path = Path(entry[0])
        if _stat_errno(path) is None or not _present(path):
            continue
        # Stat again once the entry is known to exist: a file created between the
        # first stat and the presence check is readable, not broken.
        code = _stat_errno(path)
        if code is None:
            continue
        key = (str(path), code)
        with _warned_lock:
            if key in _warned:
                continue
            _warned.add(key)
        name = errno.errorcode.get(code, str(code))
        logger.warning(
            "%s is listed in its folder but cannot be read (stat failed with %s); "
            "edits to it are not picked up until it can be read again. A data home "
            "on a Windows drive under WSL (/mnt/c) can do this: move it to the "
            "Linux filesystem.",
            path,
            name,
        )


def polled(read: Callable[[], tuple]) -> tuple:
    """Return ``read()``, a fingerprint, after warning about its unstat-able entries.

    The document fingerprint is a tuple of per-file entries; the ``.env`` one is a
    single entry whose first item is the path.
    """
    fingerprint = read()
    if isinstance(fingerprint, tuple) and fingerprint:
        single = isinstance(fingerprint[0], str)
        warn_unstatable((fingerprint,) if single else fingerprint)
    return fingerprint
