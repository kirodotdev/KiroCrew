"""What the metrics export counts, and who may read it.

* ``pool_counters`` holds every counter and histogram bucket the export reports,
  one row per (metric, pool, label), bumped in the database so every server
  process sharing it adds to the same numbers and a restart loses none.
* ``metrics_tokens`` holds the digests of the ``pcs_metrics_`` tokens an admin
  mints for a scraper. A token reads ``/metrics`` and ``/api/v1/metrics`` and
  nothing else.

Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`; every method runs
under the store.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

from kiro_crew.kirocrew_server import ids

if TYPE_CHECKING:
    import sqlite3

METRICS_SCHEMA = """
CREATE TABLE IF NOT EXISTS pool_counters (
    name TEXT NOT NULL,
    pool_id TEXT NOT NULL,
    label TEXT NOT NULL,
    value REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (name, pool_id, label)
);
CREATE TABLE IF NOT EXISTS metrics_tokens (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    digest TEXT NOT NULL UNIQUE,
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    revoked_at REAL NOT NULL DEFAULT 0,
    last_used_at REAL NOT NULL DEFAULT 0
);
"""

METRICS_TOKEN_PREFIX = "pcs_metrics_"
MAX_METRICS_TOKENS = 16
#: Upper bounds of the wait histogram's buckets, in seconds (``+Inf`` is the count).
WAIT_BUCKETS = (1.0, 5.0, 15.0, 30.0, 60.0, 120.0, 300.0, 600.0, 1800.0, 3600.0)
WAIT_METRIC = "pcs_lease_wait_seconds"


@dataclass(frozen=True)
class MetricsToken:
    id: str
    name: str
    created_by: str
    created_at: float
    revoked_at: float
    last_used_at: float

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "created_by": self.created_by,
            "created_at": self.created_at,
            "revoked_at": self.revoked_at or None,
            "last_used_at": self.last_used_at or None,
        }


def _token(row: sqlite3.Row) -> MetricsToken:
    return MetricsToken(
        id=row["id"],
        name=row["name"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        revoked_at=row["revoked_at"],
        last_used_at=row["last_used_at"],
    )


def bump_in(db: Any, name: str, pool_id: str, label: str = "", by: float = 1.0) -> None:
    """Add ``by`` to a counter inside an open transaction ``db``."""
    db.execute(
        "INSERT INTO pool_counters (name, pool_id, label, value) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (name, pool_id, label) DO UPDATE SET value = value + excluded.value",
        (name, pool_id, label, by),
    )


def observe_wait_in(db: Any, pool_id: str, waited: float) -> None:
    """Record one wait in the ``pcs_lease_wait_seconds`` histogram, inside ``db``."""
    for bound in WAIT_BUCKETS:
        if waited <= bound:
            bump_in(db, WAIT_METRIC + "_bucket", pool_id, repr(bound))
    bump_in(db, WAIT_METRIC + "_count", pool_id)
    bump_in(db, WAIT_METRIC + "_sum", pool_id, "", waited)


class MetricRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

        def _tx(self) -> Any: ...

    def bump_counter(self, name: str, pool_id: str = "", label: str = "", by: float = 1.0) -> None:
        with self._tx() as db:
            bump_in(db, name, pool_id, label, by)

    def counters(self) -> list[tuple[str, str, str, float]]:
        """Every ``(metric, pool id, label, value)``, in a stable order."""
        return [
            (str(r["name"]), str(r["pool_id"]), str(r["label"]), float(r["value"]))
            for r in self._all(
                "SELECT name, pool_id, label, value FROM pool_counters"
                " ORDER BY name, pool_id, label"
            )
        ]

    def create_metrics_token(self, name: str, created_by: str) -> tuple[MetricsToken, str]:
        live = self._one("SELECT COUNT(*) AS n FROM metrics_tokens WHERE revoked_at = 0")
        if live is not None and int(live["n"]) >= MAX_METRICS_TOKENS:
            from kiro_crew.kirocrew_server.store import StoreError

            raise StoreError(
                "too_many_tokens", f"At most {MAX_METRICS_TOKENS} live metrics tokens."
            )
        token_id = "m-" + ids.random_b32(ids.SHORT_ID_CHARS)
        secret = ids.new_secret(METRICS_TOKEN_PREFIX)
        self._run(
            "INSERT INTO metrics_tokens (id, name, digest, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (token_id, name, ids.secret_digest(secret), created_by, self.clock()),
        )
        made = self.metrics_token(token_id)
        assert made is not None
        return made, secret

    def metrics_token(self, token_id: str) -> Optional[MetricsToken]:
        row = self._one("SELECT * FROM metrics_tokens WHERE id = ?", (token_id,))
        return _token(row) if row else None

    def metrics_tokens(self) -> list[MetricsToken]:
        return [
            _token(r) for r in self._all("SELECT * FROM metrics_tokens ORDER BY created_at DESC")
        ]

    def revoke_metrics_token(self, token_id: str) -> bool:
        return (
            self._run(
                "UPDATE metrics_tokens SET revoked_at = ? WHERE id = ? AND revoked_at = 0",
                (self.clock(), token_id),
            )
            > 0
        )

    def metrics_token_for(self, secret: str) -> Optional[MetricsToken]:
        """The live token ``secret`` is, marked used; ``None`` for anything else."""
        if not secret.startswith(METRICS_TOKEN_PREFIX):
            return None
        row = self._one(
            "SELECT * FROM metrics_tokens WHERE digest = ? AND revoked_at = 0",
            (ids.secret_digest(secret),),
        )
        if row is None:
            return None
        self._run(
            "UPDATE metrics_tokens SET last_used_at = ? WHERE id = ?", (self.clock(), row["id"])
        )
        return _token(row)


__all__ = [
    "METRICS_SCHEMA",
    "METRICS_TOKEN_PREFIX",
    "MetricRecords",
    "MetricsToken",
    "WAIT_BUCKETS",
    "WAIT_METRIC",
    "bump_in",
    "observe_wait_in",
]
