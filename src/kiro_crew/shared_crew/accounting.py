"""Per-principal storage accounting and session-creation rate limiting.

Storage. The data home sits on a filesystem without project quotas on the
measured profile, so there is no kernel disk quota to lean on. Instead the
admission gate records each accepted request's bytes on its work row in
``tasks.db``, and refuses new work with ``storage_limit`` while a principal's
kept rows add up to more than ``PRINCIPAL_STORAGE_MB``. The bytes stop counting
when the row is purged (``IDEMPOTENCY_TTL_SECONDS`` after its work ended) or its
session is deleted. It is application accounting: it bounds growth
caused through Crew entry points, and it is reported as ``app_accounting``,
never as a quota.

Session creation. :class:`SessionCreateRate` is a per-principal sliding
window, so many tabs of one person share one allowance and cheap empty
sessions cannot be minted without bound.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Callable, Collection

if TYPE_CHECKING:
    from kiro_crew.shared_crew.work_store import WorkStore


class StorageAccount:
    """Each principal's counted bytes. Coroutines run on the store's writer thread."""

    def __init__(self, store: WorkStore) -> None:
        self._store = store

    async def used(self, budget_key: str) -> int:
        tasks = self._store.tasks
        value: int = await tasks.run(tasks.storage_bytes, budget_key)
        return value

    async def would_exceed(self, budget_key: str, nbytes: int, limit: int) -> bool:
        """Whether *nbytes* more is over *limit*, once expired rows are purged."""
        room = limit - max(0, int(nbytes))
        if await self.used(budget_key) <= room:
            return False
        # The only other purge runs once, at the process's first admission.
        await self._store.tasks.run(self._store.purge_sync)
        return await self.used(budget_key) > room

    async def release_session(self, stems: Collection[str]) -> None:
        """Stop counting the sessions whose transcript stem is in *stems* (deleted)."""
        from kiro_crew.history_files import transcript_stem
        from kiro_crew.taskq.store import release_work_bytes

        tasks = self._store.tasks
        await tasks.run(release_work_bytes, tasks, lambda key: transcript_stem(key) in stems)


class SessionCreateRate:
    """At most ``per_minute`` session creations per principal in any 60 s window."""

    WINDOW_SECONDS = 60.0

    def __init__(self, per_minute: int, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._per_minute = max(1, int(per_minute))
        self._clock = clock
        self._lock = threading.Lock()
        self._events: dict[str, deque[float]] = {}

    def set_rate(self, per_minute: int) -> None:
        with self._lock:
            self._per_minute = max(1, int(per_minute))

    def allow(self, budget_key: str) -> tuple[bool, int]:
        """Record one creation if allowed. Returns ``(allowed, retry_after_seconds)``."""
        now = self._clock()
        with self._lock:
            events = self._events.setdefault(budget_key, deque())
            while events and now - events[0] >= self.WINDOW_SECONDS:
                events.popleft()
            if len(events) >= self._per_minute:
                retry = int(self.WINDOW_SECONDS - (now - events[0])) + 1
                return False, max(1, retry)
            events.append(now)
            # Bound memory: an idle principal's empty window is dropped.
            for key in [k for k, v in self._events.items() if not v and k != budget_key]:
                self._events.pop(key, None)
            return True, 0


__all__ = ["SessionCreateRate", "StorageAccount"]
