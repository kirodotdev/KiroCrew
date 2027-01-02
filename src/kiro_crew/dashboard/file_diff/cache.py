"""The file diff cache: one directory per computed diff, least recently read first out.

Layout under ``$KIROCREW_HOME/file-diff-cache/``:

- ``<diff_id>/`` -- a finished diff. ``diff_id`` is 64 lowercase hex characters,
  the SHA-256 of what decides the diff (``engine.content_key``). It holds
  ``summary.json``, ``patch`` (git's unified diff), ``hunks.bin`` and
  ``old.lines.bin`` / ``new.lines.bin`` (the indexes ``engine`` pages from), the
  two compared texts ``old.txt`` / ``new.txt``, and for a ``media`` view the raw
  sides ``old.raw`` / ``new.raw`` instead.
- ``.staging/<random>/`` -- a diff being computed. It is renamed into place
  whole, so a reader never sees a half-written entry.

An entry's directory mtime is its last read: :func:`touch` sets it on every
read and :func:`evict` deletes the oldest entries until the cache fits
``files.diff_cache_max_bytes``. Directories are created owner-only (0700).
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config.paths import config_dir
from kiro_crew.config.sections_files import DEFAULT_DIFF_CACHE_MAX_BYTES
from kiro_crew.owner_only_files import mkdirs_owner_only

logger = logging.getLogger(__name__)

_DIFF_ID_RE = re.compile(r"[0-9a-f]{64}")
_STAGING = ".staging"
#: A staging directory this old belongs to a computation that died with its process.
_STALE_STAGING_SECS = 3600
#: Held while an entry is published and while the cache is trimmed, and by
#: :func:`publish_and_fit` across both: two workers that each measure the cache
#: with the other's entry in it would otherwise each delete the other's.
_PUBLISH_LOCK = threading.RLock()
SUMMARY_FILE = "summary.json"


#: A TOP-LEVEL leaf of the data home, masked in every agent sandbox
#: (``sandbox_leaves._CREW_HIDDEN_LEAVES``). The unsandboxed gateway stages and reads
#: both sides here, so a same-UID agent that could write the directory could swap a
#: staged file for a link and have the gateway write through it or publish what it
#: points at. A mask covers the leaf, not its ancestors, so it is not under ``cache/``.
CACHE_DIR_LEAF = "file-diff-cache"


def root() -> Path:
    """The cache directory, under the data home."""
    return config_dir() / CACHE_DIR_LEAF


def budget_bytes() -> int:
    """``files.diff_cache_max_bytes`` from the config in force, else its default."""
    from kiro_crew.config import live

    snap = live.snapshot()
    value = getattr(getattr(snap, "files", None), "diff_cache_max_bytes", None)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return DEFAULT_DIFF_CACHE_MAX_BYTES


def valid_diff_id(diff_id: str) -> bool:
    """Whether *diff_id* has the shape of an id this cache hands out."""
    return bool(_DIFF_ID_RE.fullmatch(diff_id))


def entry(diff_id: str) -> Path | None:
    """The finished entry *diff_id* names, or None. Never a path outside :func:`root`."""
    if not valid_diff_id(diff_id):
        return None
    path = root() / diff_id
    return path if (path / SUMMARY_FILE).is_file() else None


def touch(path: Path) -> None:
    """Record a read of the entry at *path* for the least-recently-read order."""
    with contextlib.suppress(OSError):
        os.utime(path)


def new_staging() -> Path:
    """A fresh, empty, owner-only directory to compute one diff in."""
    parent = root() / _STAGING
    path = parent / uuid.uuid4().hex
    mkdirs_owner_only(path)
    return path


def discard(path: Path) -> None:
    """Delete a staging directory, whatever it holds."""
    shutil.rmtree(path, ignore_errors=True)


def publish(staging: Path, diff_id: str) -> Path:
    """Move *staging* into place as *diff_id*'s entry; the entry's path.

    A concurrent computation of the same diff may have published first. Its
    entry is the same content, so it is kept and *staging* is dropped.
    """
    if not valid_diff_id(diff_id):
        raise ValueError("invalid diff id")
    dst = root() / diff_id
    with _PUBLISH_LOCK:
        try:
            replace_with_retry(staging, dst)
        except OSError:
            if not (dst / SUMMARY_FILE).is_file():
                raise
            discard(staging)
        touch(dst)
    return dst


def publish_and_fit(staging: Path, diff_id: str, *, budget: int) -> Path:
    """:func:`publish` *staging*, then :func:`evict` to *budget*, as one step.

    Two workers that finish together hold the cache over its budget for a moment.
    Run as one step each, the second trims the older entry and keeps its own, so
    at most the older diff is lost and never both.
    """
    with _PUBLISH_LOCK:
        dst = publish(staging, diff_id)
        evict(keep=diff_id, budget=budget)
    return dst


def _tree_bytes(path: Path) -> int:
    total = 0
    with contextlib.suppress(OSError):
        with os.scandir(path) as it:
            for item in it:
                with contextlib.suppress(OSError):
                    if item.is_file(follow_symlinks=False):
                        total += item.stat(follow_symlinks=False).st_size
    return total


def staged_bytes(staging: Path) -> int:
    """The bytes a staged entry holds, which the budget is measured in."""
    return _tree_bytes(staging)


def evict(*, keep: str = "", budget: int | None = None) -> None:
    """Delete the least recently read entries until the cache fits its budget.

    *keep* (the entry just written) is never deleted: an entry larger than the
    whole budget is refused before it is published (``engine.compute``), so it
    never holds the cache over its limit. Stale staging directories are deleted
    on the way.
    """
    with _PUBLISH_LOCK:
        _evict_locked(keep=keep, limit=budget_bytes() if budget is None else budget)


def _evict_locked(*, keep: str, limit: int) -> None:
    base = root()
    entries: list[tuple[float, int, Path]] = []
    total = 0
    try:
        scan = list(os.scandir(base))
    except OSError:
        return
    now = time.time()
    for item in scan:
        try:
            if not item.is_dir(follow_symlinks=False):
                continue
            mtime = item.stat(follow_symlinks=False).st_mtime
        except OSError:
            continue
        path = Path(item.path)
        if item.name == _STAGING:
            with contextlib.suppress(OSError):
                for stage in os.scandir(path):
                    if now - stage.stat(follow_symlinks=False).st_mtime > _STALE_STAGING_SECS:
                        discard(Path(stage.path))
            continue
        if not valid_diff_id(item.name):
            continue
        size = _tree_bytes(path)
        total += size
        if item.name != keep:
            entries.append((mtime, size, path))
    entries.sort(key=lambda row: (row[0], row[2].name))
    for _mtime, size, path in entries:
        if total <= limit:
            break
        discard(path)
        total -= size
        logger.debug("file diff cache: evicted %s (%d bytes)", path.name, size)
