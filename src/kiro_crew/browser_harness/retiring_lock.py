"""A keyed lock that leaves its registry once nobody holds or waits for it.

Each chat window, its media gate and its helper worker owner has a lock of its own,
kept in a dict by key. Keys keep coming (a stateless cron run browses on a fresh key
each time), so a lock left in the dict after its last use would grow that dict with
every key ever seen. A :class:`RetiringLock` counts the ops holding or awaiting it and
removes itself from its dict when that count reaches zero. A queued op is counted, so
it and the next arrival still share one lock; a lock nobody holds or awaits carries
no state, so the next arrival simply makes a new one.

Only :meth:`acquire` and :meth:`release` count. A caller that asks whether a key is
busy (held or awaited) reads the dict with :func:`busy`, which never adds an entry.
"""

from __future__ import annotations

from collections.abc import MutableMapping

from kiro_crew.loop_lock import LoopBoundLock


class RetiringLock(LoopBoundLock):
    """A :class:`LoopBoundLock` held in *registry* under *key* while it is in use."""

    __slots__ = ("_key", "_registry", "users")

    def __init__(self, registry: MutableMapping[str, RetiringLock], key: str) -> None:
        super().__init__()
        self._key = key
        self._registry = registry
        #: The ops holding or awaiting this lock.
        self.users = 0

    async def acquire(self) -> bool:
        self.users += 1
        try:
            return await super().acquire()
        except BaseException:
            self._let_go()
            raise

    def release(self) -> None:
        super().release()
        self._let_go()

    def _let_go(self) -> None:
        self.users -= 1
        if self.users <= 0 and self._registry.get(self._key) is self:
            del self._registry[self._key]


def lock_for(registry: MutableMapping[str, RetiringLock], key: str) -> RetiringLock:
    """*key*'s lock in *registry*, made on first use."""
    lock = registry.get(key)
    if lock is None:
        lock = registry[key] = RetiringLock(registry, key)
    return lock


def busy(registry: MutableMapping[str, RetiringLock], key: str) -> bool:
    """Whether an op holds or awaits *key*'s lock in *registry* now. Adds no entry.

    With no await between this answer and an ``acquire``, a ``False`` means that
    acquire takes the lock at once.
    """
    lock = registry.get(key)
    return lock is not None and (lock.users > 0 or lock.locked())
