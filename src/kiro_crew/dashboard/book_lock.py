"""One writer at a time for a small JSON book in the data home.

The Dashboard keeps small books beside its pages (the page summaries' input hashes, the
upgrade note's noted versions). Each is a read-modify-write that the gateway's threads
and another process (``kirocrew agent delete``) both run, so each is held by a thread
lock and by a file lock beside the book, through ``platform_compat`` so it works on
every platform.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator
from pathlib import Path


@contextlib.contextmanager
def book_locked(path: Path, thread_lock: threading.Lock) -> Iterator[None]:
    """Hold *path*'s book against this process's threads (*thread_lock*) and against
    another process (an exclusive lock on ``<path>.lock``)."""
    from kiro_crew import platform_compat

    path.parent.mkdir(parents=True, exist_ok=True)
    with thread_lock, platform_compat.open_lock_file(f"{path}.lock") as fd:
        with platform_compat.file_lock(fd, exclusive=True):
            yield
