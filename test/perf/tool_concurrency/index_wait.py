"""The bench's waits for the gateway's indexes: the memory index's first save, and the
chat history's content index.

Its own module, with no driver or stand-in imports, so a test can load it alone.
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

#: The chat history's content index under the sessions folder
#: (``history_index.INDEX_FILENAME`` in its ``.index`` folder).
HISTORY_INDEX = Path(".index") / "session_index.db"
#: How long the bench waits for the gateway's first save of its memory index. The
#: bench store's first build takes about 20 s; a wait past this fails the row. The
#: chat history index's wait uses the same limit: the index takes a chat only once it
#: is 120 s unwritten (``history_search._INDEX_QUIET_WINDOW_SECS``), and an idle
#: index pass comes every 60 s (``history_index_worker.INDEX_IDLE_PAUSE_SECS``).
INDEX_SAVE_WAIT_S = 300.0


def await_index_saved(index_dir: Path, limit: float = INDEX_SAVE_WAIT_S) -> None:
    """Wait until the generation ``current`` names under *index_dir* has its vectors
    saved: the recall children open that save, and until it is there they wait for it
    and the gateway answers their recalls. Raises :class:`TimeoutError` after *limit*."""
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        try:
            name = (index_dir / "current").read_text(encoding="utf-8").strip()
        except OSError:
            name = ""
        if name and (index_dir / name / "vectors.usearch").is_file():
            return
        time.sleep(0.5)  # flake-ok: polling a file the gateway writes, bounded
    raise TimeoutError(f"the gateway saved no memory index in {index_dir} after {limit:.0f} s")


def unindexed_chats(sessions: Path) -> list[str]:
    """The chats that the content index holds no current row for.

    A row is current when its stored mtime and size are the file's own, as the
    search checks before it trusts a row. Without the index file every chat is
    unindexed. A chat written in the last 120 s counts too: the bench seeds its
    store just before it starts, and a search reads every such chat from its file."""
    files = {}
    for entry in os.scandir(sessions):
        if entry.is_file() and entry.name.endswith(".jsonl"):
            stat = entry.stat()
            files[entry.name[: -len(".jsonl")]] = (stat.st_mtime_ns, stat.st_size)
    rows: dict[str, tuple[int, int]] = {}
    path = sessions / HISTORY_INDEX
    if path.is_file():
        uri = f"{path.as_uri()}?mode=ro"
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=5)  # flake-ok: the poll retries a lock
        except sqlite3.Error:
            return sorted(files)  # not openable yet: the next poll asks again
        try:
            for key, mtime_ns, size in conn.execute(
                "SELECT session_key, mtime_ns, size FROM session_entry"
            ):
                rows[key] = (mtime_ns, size)
        except sqlite3.Error:
            rows = {}  # no table yet, or a file mid-write: the next poll asks again
        finally:
            conn.close()
    return sorted(key for key, stamp in files.items() if rows.get(key) != stamp)


def await_history_indexed(sessions: Path, limit: float = INDEX_SAVE_WAIT_S) -> float:
    """Wait until the content index holds a current row for every chat, and return the seconds waited. Until then a search reads
    the other chats from their files, so a first search would time the index's
    catch-up, not the search. Raises :class:`TimeoutError` after *limit*."""
    start = time.monotonic()
    missing: list[str] = []
    while time.monotonic() - start < limit:
        missing = unindexed_chats(sessions)
        if not missing:
            return time.monotonic() - start
        time.sleep(1.0)  # flake-ok: polling a file the gateway writes, bounded
    raise TimeoutError(
        f"the gateway's chat history index still lacked {len(missing)} chats after "
        f"{limit:.0f} s (first: {', '.join(missing[:3])})"
    )
