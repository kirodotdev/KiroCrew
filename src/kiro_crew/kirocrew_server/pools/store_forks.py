"""Records of forked leases: which lease's sandbox a new lease is a copy of.

``lease_forks`` holds one row per lease asked for with ``fork_from``
(:mod:`.fork_leases`): the lease and sandbox it copies, the copy once the
provider made one, and how far it got. A row is

* ``forking`` until the copy runs a runner of its own,
* ``ready`` while that copy is the lease's sandbox,
* ``done`` once the copy is stopped, or was never made.

A copy's runner is reserved: it is the one that enrolled with the copy's own
token (``cloud:<sandbox id>``, :mod:`.cloud_sandboxes`) under the copy's name.
Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`; every method runs
under the store's lock.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

from kiro_crew.kirocrew_server.pools.cloud_sandboxes import TOKEN_NAME_PREFIX
from kiro_crew.kirocrew_server.pools.store_pools import LEASE_ACTIVE, LEASE_HELD

if TYPE_CHECKING:
    import sqlite3

FORK_FORKING = "forking"
FORK_READY = "ready"
FORK_DONE = "done"
_OPEN = (FORK_FORKING, FORK_READY)
#: States in which a lease's sandbox runs with its folder in it, and can be copied.
LEASE_COPIABLE = (LEASE_ACTIVE, LEASE_HELD)

LEASE_FORKS_SCHEMA = """
CREATE TABLE IF NOT EXISTS lease_forks (
    lease_id TEXT PRIMARY KEY,
    source_lease_id TEXT NOT NULL,
    source_sandbox_id TEXT NOT NULL,
    pool_id TEXT NOT NULL,
    state TEXT NOT NULL,
    sandbox_id TEXT NOT NULL DEFAULT '',
    request_key TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    copied_at REAL NOT NULL DEFAULT 0,
    ready_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS lease_forks_open ON lease_forks (pool_id, state);
"""


@dataclass(frozen=True)
class LeaseFork:
    lease_id: str
    source_lease_id: str
    source_sandbox_id: str
    pool_id: str
    state: str
    #: The copy, once the provider made one.
    sandbox_id: str
    #: What the provider is asked with, so asking again for one copy never makes two.
    request_key: str
    attempts: int
    created_at: float
    copied_at: float
    ready_at: float

    @property
    def open(self) -> bool:
        """The lease waits for its copy, or runs on it."""
        return self.state in _OPEN


def _fork(row: sqlite3.Row) -> LeaseFork:
    return LeaseFork(**{key: row[key] for key in row.keys()})


class ForkRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

    def create_lease_fork(
        self,
        lease_id: str,
        *,
        source_lease_id: str,
        source_sandbox_id: str,
        pool_id: str,
        request_key: str,
    ) -> LeaseFork:
        self._run(
            "INSERT INTO lease_forks (lease_id, source_lease_id, source_sandbox_id, pool_id,"
            " state, request_key, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                lease_id,
                source_lease_id,
                source_sandbox_id,
                pool_id,
                FORK_FORKING,
                request_key,
                self.clock(),
            ),
        )
        made = self.lease_fork(lease_id)
        assert made is not None
        return made

    def lease_fork(self, lease_id: str) -> Optional[LeaseFork]:
        row = self._one("SELECT * FROM lease_forks WHERE lease_id = ?", (lease_id,))
        return _fork(row) if row else None

    def open_forks(self, pool_id: str = "") -> list[LeaseFork]:
        """The forks being made or running (in ``pool_id``), oldest first."""
        rows = self._all(
            "SELECT * FROM lease_forks WHERE state IN (?, ?) AND (? = '' OR pool_id = ?)"
            " ORDER BY created_at, lease_id",
            (*_OPEN, pool_id, pool_id),
        )
        return [_fork(r) for r in rows]

    def forking_sources(self) -> set[str]:
        """The sandboxes being copied now, which must stay as they are until it is done."""
        rows = self._all(
            "SELECT DISTINCT source_sandbox_id AS id FROM lease_forks"
            " WHERE state = ? AND sandbox_id = ''",
            (FORK_FORKING,),
        )
        return {str(r["id"]) for r in rows}

    def fork_runners(self) -> dict[str, str]:
        """The runner each open fork's copy enrolled, by lease id: that lease's alone."""
        rows = self._all(
            "SELECT f.lease_id AS lease_id, r.id AS runner_id FROM lease_forks f"
            " JOIN pool_tokens t ON t.pool_id = f.pool_id AND t.name = ? || f.sandbox_id"
            " JOIN runners r ON r.token_id = t.id AND r.name = f.sandbox_id"
            " WHERE f.state IN (?, ?) AND f.sandbox_id != ''",
            (TOKEN_NAME_PREFIX, *_OPEN),
        )
        return {str(r["lease_id"]): str(r["runner_id"]) for r in rows}

    def fork_attempt(self, lease_id: str, request_key: str) -> int:
        """Count one more ask for the copy, with the key the next one uses; the asks so far."""
        self._run(
            "UPDATE lease_forks SET attempts = attempts + 1, request_key = ? WHERE lease_id = ?",
            (request_key, lease_id),
        )
        found = self.lease_fork(lease_id)
        return found.attempts if found else 0

    def fork_copied(self, lease_id: str, sandbox_id: str) -> bool:
        """Record the copy the provider made; ``False`` once the fork is over."""
        return (
            self._run(
                "UPDATE lease_forks SET sandbox_id = ?, copied_at = ?"
                " WHERE lease_id = ? AND state = ?",
                (sandbox_id, self.clock(), lease_id, FORK_FORKING),
            )
            > 0
        )

    def fork_ready(self, lease_id: str) -> bool:
        """The copy runs its own runner; ``False`` once the fork is over."""
        return (
            self._run(
                "UPDATE lease_forks SET state = ?, ready_at = ? WHERE lease_id = ? AND state = ?",
                (FORK_READY, self.clock(), lease_id, FORK_FORKING),
            )
            > 0
        )

    def fork_done(self, lease_id: str) -> None:
        self._run("UPDATE lease_forks SET state = ? WHERE lease_id = ?", (FORK_DONE, lease_id))


__all__ = [
    "FORK_DONE",
    "FORK_FORKING",
    "FORK_READY",
    "LEASE_COPIABLE",
    "ForkRecords",
    "LEASE_FORKS_SCHEMA",
    "LeaseFork",
]
