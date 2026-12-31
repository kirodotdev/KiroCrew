"""A ``max_backends`` slot :class:`~kiro_crew.mcp_gateway.pool.BackendPool`
claims for a backend before it is spawned."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.pool import BackendPool, PoolKey


class ResidentSlot:
    """One ``max_backends`` slot claimed BEFORE its backend is spawned.

    A capacity check that runs only in ``add`` runs AFTER the spawn: under
    pressure the daemon forks a process it then has to reap, and a stub learns
    it is refused only after paying for the fork. A slot is taken by
    :meth:`BackendPool.reserve_resident_slot` while nothing is spawned yet,
    counts against capacity from that moment, and is CONSUMED by ``add`` when
    the backend lands (the slot becomes the pool entry). ``release`` gives
    it back on any failure between the two and is idempotent; releasing a
    consumed slot is a no-op, since the entry owns the capacity then.
    ``key`` is the slot's key without its build (:meth:`PoolKey.without_build`),
    the unit ``max_backends`` counts.
    """

    __slots__ = ("_pool", "digest", "key", "_state")

    def __init__(self, pool: "BackendPool", digest: str, key: "PoolKey") -> None:
        self._pool = pool
        self.digest = digest
        self.key = key
        self._state = "pending"

    @property
    def pending(self) -> bool:
        return self._state == "pending"

    @property
    def consumed(self) -> bool:
        return self._state == "consumed"

    def _consume(self) -> None:
        self._state = "consumed"

    def release(self) -> None:
        if self._state != "pending":
            return
        self._state = "released"
        self._pool._release_resident_slot(self)
