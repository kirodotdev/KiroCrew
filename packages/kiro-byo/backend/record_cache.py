"""Small sanitized Records response cache for repeat visits to the App view.

Only immutable, already JSON-encoded public projections are retained, never
prompts, provider credentials, or approval state. Changes are checked against
on-disk cross-process revision markers before reuse, with a short TTL as a
secondary defense against filesystems with coarse directory timestamps.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Callable


class RecordResponseCache:
    def __init__(self, *, ttl: float = 10.0, max_homes: int = 4,
                 max_payload_bytes: int = 4 * 1024 * 1024,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if ttl <= 0 or max_homes < 1 or max_payload_bytes <= 0:
            raise ValueError("invalid record response cache bounds")
        self.ttl = ttl
        self.max_homes = max_homes
        self.max_payload_bytes = max_payload_bytes
        self.clock = clock
        self.lock = threading.Lock()
        self.entries: OrderedDict[tuple[Path, int], tuple[str, float, bytes]] = OrderedDict()
        # A mutation can overlap a long disk read. Never republish a response
        # captured before that mutation invalidated the in-process cache.
        self._generation = 0

    def generation(self) -> int:
        with self.lock:
            return self._generation

    def read(self, home: Path, limit: int, revision: str, *,
             generation: int | None = None) -> bytes | None:
        if not revision or revision == "unavailable":
            return None
        key = (home, limit)
        with self.lock:
            if generation is not None and generation != self._generation:
                return None
            old = self.entries.get(key)
            if old is None:
                return None
            stamp, created, body = old
            if stamp != revision or self.clock() < created or self.clock() - created >= self.ttl:
                self.entries.pop(key, None)
                return None
            self.entries.move_to_end(key)
            return body

    def store(self, home: Path, limit: int, revision: str, body: bytes, *,
              generation: int | None = None) -> bool:
        if not revision or revision == "unavailable" or not isinstance(body, bytes) or not body \
                or len(body) > self.max_payload_bytes:
            return False
        key = (home, limit)
        with self.lock:
            if generation is not None and generation != self._generation:
                return False
            self.entries[key] = (revision, self.clock(), body)
            self.entries.move_to_end(key)
            while len(self.entries) > self.max_homes:
                self.entries.popitem(last=False)
            return True

    def invalidate(self, home: Path) -> None:
        with self.lock:
            self._generation += 1
            for key in tuple(self.entries):
                if key[0] == home:
                    self.entries.pop(key, None)
