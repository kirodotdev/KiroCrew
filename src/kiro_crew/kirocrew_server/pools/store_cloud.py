"""Records for cloud sandbox pools: which provider starts a pool's runners, and its key.

* ``pool_cloud``: one row per pool whose runners a cloud sandbox provider starts
  (:mod:`.cloud_sandboxes`): the provider, its settings (template, API address,
  size, lifetime), whether it is on, and the provider's API key sealed with the
  server's secret box (:mod:`~kiro_crew.kirocrew_server.secret_box`) under the
  context ``pool-cloud-key:<pool id>``, so a copied database alone opens no key
  and a sealed key copied to another pool's row does not open. The key's last
  four characters are kept apart (``key_hint``) to tell two keys apart.

Deleting a pool deletes its row. Mixed into
:class:`~kiro_crew.kirocrew_server.store.Store`; every method runs under the
store's lock like the rest of it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.kirocrew_server.store import _Transaction

POOL_CLOUD_SCHEMA = """
CREATE TABLE IF NOT EXISTS pool_cloud (
    pool_id TEXT PRIMARY KEY REFERENCES pools (id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    config_json TEXT NOT NULL DEFAULT '{}',
    key_sealed TEXT NOT NULL DEFAULT '',
    key_hint TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_by TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""


@dataclass(frozen=True)
class PoolCloud:
    pool_id: str
    provider: str
    config: dict[str, Any] = field(compare=False)
    key_sealed: str
    key_hint: str
    enabled: bool
    updated_by: str
    updated_at: float


def _cloud(row: sqlite3.Row) -> PoolCloud:
    from kiro_crew.kirocrew_server.store import _loads

    return PoolCloud(
        pool_id=row["pool_id"],
        provider=row["provider"],
        config=dict(_loads(row["config_json"], {})),
        key_sealed=row["key_sealed"],
        key_hint=row["key_hint"],
        enabled=bool(row["enabled"]),
        updated_by=row["updated_by"],
        updated_at=row["updated_at"],
    )


class CloudRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _tx(self) -> _Transaction: ...

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

    def pool_cloud(self, pool_id: str) -> Optional[PoolCloud]:
        row = self._one("SELECT * FROM pool_cloud WHERE pool_id = ?", (pool_id,))
        return _cloud(row) if row else None

    def pool_clouds(self) -> list[PoolCloud]:
        return [_cloud(r) for r in self._all("SELECT * FROM pool_cloud ORDER BY pool_id")]

    def set_pool_cloud(
        self,
        pool_id: str,
        *,
        provider: str,
        config: dict[str, Any],
        enabled: bool,
        updated_by: str,
        key_sealed: Optional[str] = None,
        key_hint: str = "",
    ) -> PoolCloud:
        """Write the pool's provider and settings; ``key_sealed`` ``None`` keeps the stored key."""
        now = self.clock()
        with self._tx() as db:
            db.execute(
                "INSERT INTO pool_cloud (pool_id, provider, config_json, key_sealed, key_hint,"
                " enabled, updated_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (pool_id) DO UPDATE SET provider = excluded.provider,"
                " config_json = excluded.config_json, enabled = excluded.enabled,"
                " updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                (
                    pool_id,
                    provider,
                    json.dumps(config, sort_keys=True),
                    key_sealed or "",
                    key_hint if key_sealed else "",
                    1 if enabled else 0,
                    updated_by,
                    now,
                ),
            )
            if key_sealed is not None:
                db.execute(
                    "UPDATE pool_cloud SET key_sealed = ?, key_hint = ? WHERE pool_id = ?",
                    (key_sealed, key_hint, pool_id),
                )
            row = db.execute("SELECT * FROM pool_cloud WHERE pool_id = ?", (pool_id,)).fetchone()
        return _cloud(row)

    def delete_pool_cloud(self, pool_id: str) -> bool:
        return self._run("DELETE FROM pool_cloud WHERE pool_id = ?", (pool_id,)) > 0
