"""Commands run in a lease's folder: one row per ``POST /api/v1/leases/{id}/exec``.

The table is created by :data:`~kiro_crew.kirocrew_server.pools.store_pools.POOLS_SCHEMA`.
A row keeps the command, its state (``queued``, ``done``, ``failed``), and once
the runner reports, the exit code and the tail of its output (at most
:data:`MAX_OUTPUT_CHARS`). A command may also name an upload to unpack into the
folder first (``upload_id``) and the paths to pack once it ends (``collect``);
``collected_bytes`` is ``-1`` until the runner stores that archive
(:mod:`.transfers`). A lease's rows stay readable for
:data:`EXEC_RETENTION_SECONDS` after it ends, then ``Store.prune`` deletes them.
Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`;
every method runs under the store.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Optional

from kiro_crew.kirocrew_server import ids

if TYPE_CHECKING:
    import sqlite3

EXEC_QUEUED = "queued"
EXEC_DONE = "done"
EXEC_FAILED = "failed"
MAX_OUTPUT_CHARS = 65536
#: Exec rows kept per lease; older ones go as new ones come.
EXECS_KEPT_PER_LEASE = 50
#: How long a lease's commands and their output stay once it ended, as long as
#: finished runner work does. ``Store.prune`` deletes them.
EXEC_RETENTION_SECONDS = 7 * 86400.0


@dataclass(frozen=True)
class LeaseExec:
    id: str
    lease_id: str
    owner_id: str
    command: str
    timeout: float
    work_id: int
    state: str
    exit_code: Optional[int]
    output: str
    detail: str
    created_at: float
    finished_at: float
    upload_id: str = ""
    collect: tuple[str, ...] = field(default=())
    collected_bytes: int = -1

    @property
    def finished(self) -> bool:
        return self.state != EXEC_QUEUED

    @property
    def collected(self) -> bool:
        return self.collected_bytes >= 0

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "lease_id": self.lease_id,
            "command": self.command,
            "timeout_seconds": self.timeout,
            "state": self.state,
            "exit_code": self.exit_code,
            "output": self.output,
            "detail": self.detail,
            "created_at": self.created_at,
            "finished_at": self.finished_at or None,
            "upload_id": self.upload_id or None,
            "collect": list(self.collect),
            "collected_bytes": self.collected_bytes if self.collected else None,
        }


def _exec(row: sqlite3.Row) -> LeaseExec:
    return LeaseExec(
        id=row["id"],
        lease_id=row["lease_id"],
        owner_id=row["owner_id"],
        command=row["command"],
        timeout=row["timeout"],
        work_id=row["work_id"],
        state=row["state"],
        exit_code=row["exit_code"],
        output=row["output"],
        detail=row["detail"],
        created_at=row["created_at"],
        finished_at=row["finished_at"],
        upload_id=row["upload_id"],
        collect=_paths(row["collect"]),
        collected_bytes=row["collected_bytes"],
    )


def _paths(raw: str) -> tuple[str, ...]:
    try:
        value = json.loads(raw) if raw else []
    except ValueError:
        return ()
    return tuple(p for p in value if isinstance(p, str)) if isinstance(value, list) else ()


class ExecRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

    def create_exec(
        self,
        lease_id: str,
        owner_id: str,
        command: str,
        timeout: float,
        *,
        upload_id: str = "",
        collect: tuple[str, ...] = (),
    ) -> LeaseExec:
        exec_id = ids.new_exec_id()
        self._run(
            "INSERT INTO lease_execs (id, lease_id, owner_id, command, timeout, state,"
            " created_at, upload_id, collect) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                exec_id,
                lease_id,
                owner_id,
                command,
                timeout,
                EXEC_QUEUED,
                self.clock(),
                upload_id,
                json.dumps(list(collect)) if collect else "",
            ),
        )
        self._run(
            "DELETE FROM lease_execs WHERE lease_id = ? AND id NOT IN (SELECT id FROM"
            " lease_execs WHERE lease_id = ? ORDER BY created_at DESC LIMIT ?)",
            (lease_id, lease_id, EXECS_KEPT_PER_LEASE),
        )
        made = self.lease_exec(exec_id)
        assert made is not None
        return made

    def lease_exec(self, exec_id: str) -> Optional[LeaseExec]:
        row = self._one("SELECT * FROM lease_execs WHERE id = ?", (exec_id,))
        return _exec(row) if row else None

    def set_exec_work(self, exec_id: str, work_id: int) -> None:
        self._run("UPDATE lease_execs SET work_id = ? WHERE id = ?", (work_id, exec_id))

    def finish_exec(
        self,
        exec_id: str,
        *,
        ok: bool,
        exit_code: Optional[int],
        output: str,
        detail: str,
    ) -> Optional[LeaseExec]:
        """Record the outcome of a queued exec; ``None`` when it was not queued."""
        changed = self._run(
            "UPDATE lease_execs SET state = ?, exit_code = ?, output = ?, detail = ?,"
            " finished_at = ? WHERE id = ? AND state = ?",
            (
                EXEC_DONE if ok else EXEC_FAILED,
                exit_code,
                output[-MAX_OUTPUT_CHARS:],
                detail,
                self.clock(),
                exec_id,
                EXEC_QUEUED,
            ),
        )
        return self.lease_exec(exec_id) if changed else None

    def set_exec_collected(self, exec_id: str, size: int) -> bool:
        """Record the stored archive of a command's ``collect`` paths, once."""
        return (
            self._run(
                "UPDATE lease_execs SET collected_bytes = ? WHERE id = ? AND collect != ''"
                " AND collected_bytes < 0",
                (size, exec_id),
            )
            > 0
        )

    def has_open_execs(self, lease_id: str) -> bool:
        """Whether a command of ``lease_id`` has not finished yet."""
        row = self._one(
            "SELECT 1 FROM lease_execs WHERE lease_id = ? AND state = ? LIMIT 1",
            (lease_id, EXEC_QUEUED),
        )
        return row is not None

    def fail_open_execs(self, lease_id: str, detail: str) -> list[str]:
        """Fail every queued exec of ``lease_id`` (its lease ended); their ids."""
        rows = self._all(
            "SELECT id FROM lease_execs WHERE lease_id = ? AND state = ?", (lease_id, EXEC_QUEUED)
        )
        self._run(
            "UPDATE lease_execs SET state = ?, detail = ?, finished_at = ?"
            " WHERE lease_id = ? AND state = ?",
            (EXEC_FAILED, detail, self.clock(), lease_id, EXEC_QUEUED),
        )
        return [str(r["id"]) for r in rows]


__all__ = [
    "EXEC_DONE",
    "EXEC_FAILED",
    "EXEC_QUEUED",
    "EXEC_RETENTION_SECONDS",
    "ExecRecords",
    "LeaseExec",
    "MAX_OUTPUT_CHARS",
]
