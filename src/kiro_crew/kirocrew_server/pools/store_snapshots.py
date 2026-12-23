"""Workspace snapshot records: one row per snapshot a runner saves for a lease.

The table is created by :data:`~kiro_crew.kirocrew_server.pools.store_pools.POOLS_SCHEMA`.
A row holds the snapshot's key sealed by the server's secret box, never in the
clear; the ciphertext lives in a file (:mod:`.snapshots`). Mixed into
:class:`~kiro_crew.kirocrew_server.store.Store`; every method runs under the store.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    import sqlite3

SNAPSHOT_PENDING = "pending"
SNAPSHOT_READY = "ready"


@dataclass(frozen=True)
class LeaseSnapshot:
    id: str
    lease_id: str
    state: str
    key_sealed: str = field(repr=False)
    size: int
    sha256: str
    created_at: float
    ready_at: float


def _snapshot(row: sqlite3.Row) -> LeaseSnapshot:
    return LeaseSnapshot(
        id=row["id"],
        lease_id=row["lease_id"],
        state=row["state"],
        key_sealed=row["key_sealed"],
        size=row["size"],
        sha256=row["sha256"],
        created_at=row["created_at"],
        ready_at=row["ready_at"],
    )


class SnapshotRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

    def create_snapshot(self, snapshot_id: str, lease_id: str, key_sealed: str) -> LeaseSnapshot:
        """A pending snapshot; the id is minted first so the key's seal can name it."""
        self._run(
            "INSERT INTO lease_snapshots (id, lease_id, state, key_sealed, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (snapshot_id, lease_id, SNAPSHOT_PENDING, key_sealed, self.clock()),
        )
        made = self.snapshot(snapshot_id)
        assert made is not None
        return made

    def snapshot(self, snapshot_id: str) -> Optional[LeaseSnapshot]:
        row = self._one("SELECT * FROM lease_snapshots WHERE id = ?", (snapshot_id,))
        return _snapshot(row) if row else None

    def lease_snapshots(self, lease_id: str) -> list[LeaseSnapshot]:
        rows = self._all(
            "SELECT * FROM lease_snapshots WHERE lease_id = ? ORDER BY created_at", (lease_id,)
        )
        return [_snapshot(r) for r in rows]

    def finish_snapshot(self, snapshot_id: str, size: int, sha256: str) -> bool:
        """Mark a pending snapshot stored; ``False`` when it is not pending."""
        return (
            self._run(
                "UPDATE lease_snapshots SET state = ?, size = ?, sha256 = ?, ready_at = ?"
                " WHERE id = ? AND state = ?",
                (SNAPSHOT_READY, size, sha256, self.clock(), snapshot_id, SNAPSHOT_PENDING),
            )
            > 0
        )

    def delete_snapshot(self, snapshot_id: str) -> bool:
        return self._run("DELETE FROM lease_snapshots WHERE id = ?", (snapshot_id,)) > 0

    def snapshot_bytes(self) -> int:
        """Bytes every stored snapshot holds, for the metrics."""
        row = self._one(
            "SELECT COALESCE(SUM(size), 0) AS n FROM lease_snapshots WHERE state = ?",
            (SNAPSHOT_READY,),
        )
        return int(row["n"]) if row else 0


__all__ = ["LeaseSnapshot", "SNAPSHOT_PENDING", "SNAPSHOT_READY", "SnapshotRecords"]
