"""Bounded, request-on-demand cache for the BYO App's expensive /status projection.

No Gateway startup I/O, background thread, timer, or credential persistence.
The host source/permission preflight is not cached and is never bypassed.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Callable


class StatusCache:
    def __init__(self, *, ttl: float = 20.0, max_homes: int = 8,
                 max_payload_bytes: int = 2 * 1024 * 1024,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if ttl <= 0 or max_homes < 1 or max_payload_bytes < 1:
            raise ValueError("invalid status cache bounds")
        self._ttl = ttl
        self._max_homes = max_homes
        self._max_payload_bytes = max_payload_bytes
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: OrderedDict[Path, tuple[float, int, bytes]] = OrderedDict()
        # One bounded epoch also covers in-flight reads for every App home.
        # Avoid unbounded metadata from arbitrary/removed App data directories.
        self._revision = 0

    def revision(self, home: Path) -> int:
        with self._lock:
            return self._revision

    def read(self, home: Path) -> bytes | None:
        with self._lock:
            entry = self._entries.get(home)
            if entry is None:
                return None
            stamp, revision, body = entry
            if (self._clock() - stamp > self._ttl or self._clock() < stamp
                    or revision != self._revision):
                self._entries.pop(home, None)
                return None
            self._entries.move_to_end(home)
            return body

    def store_if_unchanged(self, home: Path, revision: int, body: bytes) -> bool:
        """A write that overlaps a read must not reintroduce stale status."""
        if not isinstance(body, bytes) or not body or len(body) > self._max_payload_bytes:
            return False
        with self._lock:
            if self._revision != revision:
                return False
            self._entries[home] = (self._clock(), revision, body)
            self._entries.move_to_end(home)
            while len(self._entries) > self._max_homes:
                self._entries.popitem(last=False)
            return True

    def invalidate(self, home: Path) -> None:
        with self._lock:
            self._entries.pop(home, None)
            self._revision += 1


def state_revision(home: Path, revision: int) -> str:
    """Small read-only invalidation hint, not a credential/authorization fact.

    Fixed metadata reads only: no directory walk, file content, or provider call.
    PID scopes the local counter across ordinary Gateway process restarts.
    """
    import hashlib
    import os

    parts = [str(os.getpid()), str(revision)]
    for path in (home / "config", home / "config" / "providers.json",
                 home / "data" / "integration.json", home / "integration.json"):
        try:
            st = path.stat()
            parts.append(f"{st.st_mtime_ns}:{st.st_size}")
        except FileNotFoundError:
            parts.append("missing")
        except OSError:
            return "unavailable"
    return hashlib.sha256("|".join(parts).encode("ascii")).hexdigest()[:24]
