"""Publish a file that must not exist yet, whole: its name appears with its content on the disk."""

from __future__ import annotations

import contextlib
import os
import secrets
from pathlib import Path

from kiro_crew.atomic_write import on_event_loop


def publish_new_file(path: Path, payload: bytes) -> None:
    """Create *path* with *payload*; :class:`FileExistsError` when anything holds the name.

    The bytes are staged and synced beside *path* and then linked to it: a link never
    replaces a file, and a power cut leaves no empty file that refuses every retry. A
    filesystem without hard links gets an exclusive create at *path* instead. On the
    event loop nothing is synced.
    """
    staged = path.with_name(f".{secrets.token_hex(8)}.tmp")
    try:
        _create(staged, payload)
        try:
            os.link(staged, path)
        except FileExistsError:
            raise
        except OSError:
            _create(path, payload)
    finally:
        with contextlib.suppress(OSError):
            staged.unlink()


def _create(path: Path, payload: bytes) -> None:
    try:
        with open(path, "xb") as f:
            f.write(payload)
            f.flush()
            if not on_event_loop():
                os.fsync(f.fileno())
    except FileExistsError:
        # The exclusive create lost the race: the file is a CONCURRENT CREATOR'S,
        # never ours to remove.
        raise
    except BaseException:
        # A partial write (ENOSPC) would leave a truncated file that every later create
        # refuses. The create is ours (exclusive), so removing it is always safe. Unlink
        # AFTER the with-block closed the handle: Windows refuses to unlink an open file.
        with contextlib.suppress(OSError):
            path.unlink()
        raise
