"""The WAL checkpointer: the one step of the store that waits on the disk, off the loop.

The store runs every statement on the event loop (:mod:`.store`). In WAL mode
with ``synchronous = NORMAL`` a commit only appends to the WAL file; copying the
WAL back into the database, the checkpoint, is what syncs the disk. SQLite runs
one inside whichever commit crosses ``wal_autocheckpoint`` pages, which would be
a commit on the event loop. While a :class:`Checkpointer` runs, the store's own
connection never checkpoints (``wal_autocheckpoint = 0``) and this thread does,
every ``interval`` seconds, on a connection of its own. A ``PASSIVE`` checkpoint
takes no lock that a reader or a writer waits on, so the event loop never waits
for it either.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path

logger = logging.getLogger(__name__)


class Checkpointer:
    """A daemon thread that checkpoints one database's WAL every ``interval`` seconds."""

    def __init__(self, path: Path, interval: float) -> None:
        self.path = Path(path)
        self.interval = interval
        self.passes = 0
        #: The last checkpoint's answer: (busy, frames in the WAL, frames checkpointed).
        self.last: tuple[int, int, int] = (0, 0, 0)
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="kirocrew-server-checkpoint", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """Stop after a last checkpoint, so a clean shutdown leaves the WAL folded in."""
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()

    def _run(self) -> None:
        db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        try:
            while True:
                stopping = self._stop.wait(self.interval)
                try:
                    row = db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                    self.last = (int(row[0]), int(row[1]), int(row[2]))
                    self.passes += 1
                except sqlite3.Error as exc:
                    logger.warning("Kiro Crew Server: checkpoint failed (%s)", type(exc).__name__)
                if stopping:
                    return
        finally:
            db.close()
