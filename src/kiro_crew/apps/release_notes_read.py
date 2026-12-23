"""Read an installed app's release-notes file, the way no app path can widen.

The file is app speech: every surface the app has (its package, ``setup.onInstall``,
its backend and crons, its own token routes into ``data/``) can write it, and the user
can by hand. So the read trusts nothing about the path:

- it goes through ``safe_read_file_bytes_nolink`` with the app root's real path as
  ``within_root``: the final component may not be a link, the opened descriptor must
  be a regular file with one link, and the descriptor's real path must sit inside the
  app root. A link that ends inside the root is read; one that leaves it, at any
  depth (``data/notes -> /elsewhere``, which can appear after install), is refused;
- at most :data:`~release_notes_parse.MAX_FILE_BYTES` are read, and a file longer
  than that is parsed as cut short, so its last, incomplete section is dropped;
- the bytes are decoded as UTF-8 with invalid bytes replaced.

A missing, refused or unreadable file reads as "no notes" (``None``), never as an
error the user sees; a refusal is logged at debug level.

The parse is cached per app on ``(real path, st_mtime_ns, st_size)``, as
``_read_changelog`` caches the host's file. The cache only ever holds a parse of
bytes that passed the checks, and the key's real path changes when a link is swapped
in, so a hit cannot show a file the checks would refuse.
"""

from __future__ import annotations

import logging
import os
import threading

from kiro_crew.apps.release_notes_parse import MAX_FILE_BYTES, Section, parse_sections

logger = logging.getLogger(__name__)

_StatKey = tuple[str, int, int]
_cache: dict[str, tuple[_StatKey, tuple[Section, ...]]] = {}
_cache_lock = threading.Lock()


def read_sections(app_name: str, rel_file: str) -> list[Section] | None:
    """The sections of *app_name*'s ``rel_file``, or ``None`` when there are no notes.

    *rel_file* is the manifest's ``contributes.releaseNotes.file``, already checked
    by ``ReleaseNotesConfig``. Blocking: an async caller offloads it.
    """
    from kiro_crew.apps.manager import app_dir  # noqa: PLC0415
    from kiro_crew.hooks import (  # noqa: PLC0415
        safe_read_file_bytes_nolink,
        validate_file_path,
    )

    if not rel_file:
        return None
    try:
        root = os.path.realpath(app_dir(app_name))
        candidate = os.path.join(root, rel_file)
        # Screen linked Windows ancestors before resolution can probe a UNC target.
        target = validate_file_path(candidate)
        if target is None:
            return None
        st = os.stat(target)
    except (OSError, ValueError):
        return None
    key: _StatKey = (target, st.st_mtime_ns, st.st_size)
    with _cache_lock:
        cached = _cache.get(app_name)
    if cached is not None and cached[0] == key:
        return list(cached[1])
    data = safe_read_file_bytes_nolink(
        candidate,
        within_root=root,
        max_bytes=MAX_FILE_BYTES + 1,
        allow_truncate=True,
    )
    if data is None:
        logger.debug("release notes of app %s refused or unreadable: %r", app_name, rel_file)
        return None
    cut_short = len(data) > MAX_FILE_BYTES
    text = data[:MAX_FILE_BYTES].decode("utf-8", errors="replace")
    sections = tuple(parse_sections(text, cut_short=cut_short))
    with _cache_lock:
        _cache[app_name] = (key, sections)
    return list(sections)


def forget_cached(app_name: str) -> None:
    """Drop *app_name*'s cached parse (its uninstall)."""
    with _cache_lock:
        _cache.pop(app_name, None)


__all__ = ["forget_cached", "read_sections"]
