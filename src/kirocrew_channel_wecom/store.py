"""The files people sent, kept in the WeCom server's own memory, fetched as each message arrives.

WeCom's download link lives about 5 minutes and a Bot is often busy for longer, so
the server fetches an allowed sender's file at once and keeps the decrypted copy
here, in its own process, never on disk. ``download_file`` writes a copy into the
asking Bot's work folder only after the policy check. Each file is capped
(*per_file*), the store as a whole too (*total*): past it the oldest file goes
first. A file is gone *keep_s* after it arrived, and at any restart.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

#: How long a file is kept after its message arrived.
KEEP_S = 24 * 3600
#: The most the store holds at once; the oldest file goes first past it.
TOTAL_MAX_BYTES = 200_000_000


def _now() -> float:
    """The store's clock; a test moves it on."""
    return time.time()


class StoreError(Exception):
    """A file the store did not take; the message says why, in plain words."""


class MemoryStore:
    def __init__(
        self,
        per_file: int,
        total: int = TOTAL_MAX_BYTES,
        keep_s: float = KEEP_S,
        now: Callable[[], float] | None = None,
    ):
        self.per_file, self.total, self.keep_s = per_file, total, keep_s
        self.now = now or (lambda: _now())
        #: ``{file id: (record, bytes)}``, oldest first.
        self._files: OrderedDict[str, tuple[dict[str, Any], bytes]] = OrderedDict()
        self._used = 0
        # Callbacks run as tasks of their own, and a download may read meanwhile.
        self._lock = threading.Lock()

    def _drop(self, file_id: str) -> None:
        _meta, data = self._files.pop(file_id)
        self._used -= len(data)

    def expire(self) -> None:
        """Release every file past its time now, read or not."""
        with self._lock:
            self._expire()

    def seconds_left(self) -> float | None:
        """Seconds until the oldest file is due, or None when none is kept."""
        with self._lock:
            if not self._files:
                return None
            meta, _data = next(iter(self._files.values()))
            return max(0.0, meta["at"] + self.keep_s - self.now())

    def _expire(self) -> None:
        cutoff = self.now() - self.keep_s
        for file_id, (meta, _data) in list(self._files.items()):
            if meta["at"] > cutoff:
                break  # oldest first: the rest are younger; one due now goes
            self._drop(file_id)

    def used(self) -> int:
        with self._lock:
            self._expire()
            return self._used

    def put(self, file_id: str, data: bytes, meta: dict[str, Any]) -> None:
        """Keep *data* for *file_id*; :class:`StoreError` says why it did not."""
        # Refused before anything is pushed out: no eviction could make it fit.
        limit = min(self.per_file, self.total)
        if len(data) > limit:
            raise StoreError(f"it is larger than {limit} bytes")
        with self._lock:
            self._expire()
            if file_id in self._files:
                self._drop(file_id)
            while self._files and self._used + len(data) > self.total:
                self._drop(next(iter(self._files)))
            self._files[file_id] = ({**meta, "size": len(data), "at": self.now()}, data)
            self._used += len(data)

    def get(self, file_id: str) -> tuple[dict[str, Any], bytes] | None:
        """The kept file and its record, or None when it is not here (gone or never)."""
        with self._lock:
            self._expire()
            return self._files.get(file_id)
