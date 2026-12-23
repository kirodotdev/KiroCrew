"""Records of suspended cloud sandboxes: which lease each one belongs to, and how far along it is.

* ``lease_suspensions``: one row per lease whose sandbox was suspended at least
  once (:mod:`.suspend`): the sandbox and the runner in it, which both belong to
  that lease alone, and the step it is at. The row stays while the lease runs
  again, for the time its sandbox last came back (``run_since``), and goes when
  the lease ends.

Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`; every method runs under
the store's lock like the rest of it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional

if TYPE_CHECKING:
    import sqlite3

SUSPENSIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS lease_suspensions (
    lease_id TEXT PRIMARY KEY,
    pool_id TEXT NOT NULL,
    sandbox_id TEXT NOT NULL,
    runner_id TEXT NOT NULL,
    state TEXT NOT NULL,
    wanted INTEGER NOT NULL DEFAULT 0,
    changed_at REAL NOT NULL,
    run_since REAL NOT NULL DEFAULT 0,
    kept_until REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS lease_suspensions_pool ON lease_suspensions (pool_id);
"""

#: The runner was asked to stop the lease's agents.
QUIETING = "quieting"
#: They stopped: the runner saves a snapshot of the lease's folder.
COPYING = "copying"
#: Saved, or not to be: the provider is asked to pause the sandbox.
PAUSING = "pausing"
#: Paused at the provider, its lease parked.
SUSPENDED = "suspended"
#: Its lease resumed: the provider is asked to bring the sandbox back.
RESUMING = "resuming"
#: Back at the provider; its runner has not started the lease again yet.
WAKING = "waking"
#: The lease runs again.
AWAKE = "awake"
#: Steps in which the sandbox is not an ordinary running one.
SUSPENSION_BUSY = (QUIETING, COPYING, PAUSING, SUSPENDED, RESUMING, WAKING)


@dataclass(frozen=True)
class Suspension:
    lease_id: str
    pool_id: str
    sandbox_id: str
    runner_id: str
    state: str
    #: Its lease was asked for again before the sandbox was paused.
    wanted: bool
    changed_at: float
    #: When the sandbox last came back; 0 before it first does.
    run_since: float
    #: Until when the provider was asked to keep the paused sandbox.
    kept_until: float


def _suspension(row: sqlite3.Row) -> Suspension:
    return Suspension(
        lease_id=row["lease_id"],
        pool_id=row["pool_id"],
        sandbox_id=row["sandbox_id"],
        runner_id=row["runner_id"],
        state=row["state"],
        wanted=bool(row["wanted"]),
        changed_at=row["changed_at"],
        run_since=row["run_since"],
        kept_until=row["kept_until"],
    )


class SuspensionRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

    def suspension(self, lease_id: str) -> Optional[Suspension]:
        row = self._one("SELECT * FROM lease_suspensions WHERE lease_id = ?", (lease_id,))
        return _suspension(row) if row else None

    def suspensions(self, pool_id: Optional[str] = None) -> list[Suspension]:
        """Every suspension, or one pool's, the longest at its step first."""
        where, args = ("", ()) if pool_id is None else (" WHERE pool_id = ?", (pool_id,))
        return [
            _suspension(r)
            for r in self._all(
                f"SELECT * FROM lease_suspensions{where} ORDER BY changed_at, lease_id", args
            )
        ]

    def start_suspension(
        self, lease_id: str, pool_id: str, sandbox_id: str, runner_id: str
    ) -> None:
        """The lease's sandbox starts to be suspended; ``run_since`` of an earlier one stays."""
        self._run(
            "INSERT INTO lease_suspensions (lease_id, pool_id, sandbox_id, runner_id, state,"
            " changed_at) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (lease_id) DO UPDATE SET pool_id = excluded.pool_id,"
            " sandbox_id = excluded.sandbox_id, runner_id = excluded.runner_id,"
            " state = excluded.state, wanted = 0, changed_at = excluded.changed_at",
            (lease_id, pool_id, sandbox_id, runner_id, QUIETING, self.clock()),
        )

    def move_suspension(self, lease_id: str, expect: Iterable[str], state: str) -> bool:
        """Take the suspension to ``state`` if it is at one of ``expect``."""
        wanted = tuple(expect)
        now = self.clock()
        since = ", run_since = ?" if state == WAKING else ""
        return (
            self._run(
                f"UPDATE lease_suspensions SET state = ?, changed_at = ?{since}"
                f" WHERE lease_id = ? AND state IN ({','.join('?' * len(wanted))})",
                (state, now, *((now,) if since else ()), lease_id, *wanted),
            )
            > 0
        )

    def want_suspension(self, lease_id: str) -> bool:
        """Note that a lease still being suspended is wanted back."""
        return (
            self._run(
                "UPDATE lease_suspensions SET wanted = 1 WHERE lease_id = ? AND state IN (?, ?, ?)",
                (lease_id, QUIETING, COPYING, PAUSING),
            )
            > 0
        )

    def keep_suspension(self, lease_id: str, until: float) -> None:
        """Note until when the provider keeps the lease's paused sandbox."""
        self._run(
            "UPDATE lease_suspensions SET kept_until = ? WHERE lease_id = ?", (until, lease_id)
        )

    def give_back_suspension_time(self, db: sqlite3.Connection, seconds: float) -> None:
        """Move every step's start on by ``seconds`` no server ran, in ``db``'s transaction."""
        db.execute(
            "UPDATE lease_suspensions SET changed_at = MIN(changed_at + ?, MAX(changed_at, ?))",
            (seconds, self.clock()),
        )

    def delete_suspension(self, lease_id: str) -> bool:
        return self._run("DELETE FROM lease_suspensions WHERE lease_id = ?", (lease_id,)) > 0


__all__ = [
    "AWAKE",
    "COPYING",
    "PAUSING",
    "QUIETING",
    "RESUMING",
    "SUSPENDED",
    "SUSPENSION_BUSY",
    "WAKING",
    "Suspension",
    "SuspensionRecords",
]
