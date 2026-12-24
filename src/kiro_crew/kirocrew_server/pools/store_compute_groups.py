"""Records for compute groups: runner pools shared with people under one name.

* ``compute_groups``: a name, whether it holds every pool (``all_pools``, so a
  pool made later joins it) or the pools listed in ``compute_group_pools`` in
  order, whether it is offered split by operating system and architecture
  (``split``), and whether every active member may use it (``everyone``).
* ``compute_group_pools``: a group's pools, in the order a lease tries them.
* ``compute_group_members``: who may use a group when ``everyone`` is off, as
  members or groups (the share shape pools and folders use).
* ``max_idle_minutes`` on a group: the longest a lease asked
  through it stays active once work on it stops before it is released into its
  hold; 0 leaves it to the pool's own ``idle_minutes``.

A server's first start adds one group, *Default*, that shares every
pool with everyone (:meth:`ComputeGroupRecords.ensure_default_compute_group`).
An admin may rename, narrow or remove it; it is never made again, since the
``meta`` row :data:`SEEDED_KEY` records that it was made once.

Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`; every method runs
under the store's lock like the rest of it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.pools import desktop_pool

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.kirocrew_server.store import _Transaction

COMPUTE_GROUPS_SCHEMA = """
CREATE TABLE IF NOT EXISTS compute_groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    all_pools INTEGER NOT NULL DEFAULT 0,
    split INTEGER NOT NULL DEFAULT 1,
    everyone INTEGER NOT NULL DEFAULT 1,
    max_idle_minutes INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS compute_group_pools (
    group_id TEXT NOT NULL REFERENCES compute_groups (id) ON DELETE CASCADE,
    pool_id TEXT NOT NULL REFERENCES pools (id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    PRIMARY KEY (group_id, pool_id)
);
CREATE INDEX IF NOT EXISTS compute_group_pools_pool ON compute_group_pools (pool_id);
CREATE TABLE IF NOT EXISTS compute_group_members (
    group_id TEXT NOT NULL REFERENCES compute_groups (id) ON DELETE CASCADE,
    grantee_type TEXT NOT NULL,
    grantee TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (group_id, grantee_type, grantee)
);
"""

#: The ``meta`` row saying the Default group was made once.
SEEDED_KEY = "compute_groups_seeded"
DEFAULT_GROUP_NAME = "Default"
#: The most groups a server keeps, and the most pools one group lists.
MAX_COMPUTE_GROUPS = 64
MAX_GROUP_POOLS = 32
_SYSTEM = "system"


@dataclass(frozen=True)
class ComputeGroup:
    id: str
    name: str
    #: Every pool but the desktops' pool, made now or later.
    all_pools: bool
    #: Offered as one choice per operating system and architecture when it has several.
    split: bool
    everyone: bool
    #: The pools it lists, in order; empty when ``all_pools``.
    pool_ids: tuple[str, ...]
    created_by: str
    created_at: float
    updated_at: float
    #: The longest a lease asked through it stays once work stops; 0 is the pool's own.
    max_idle_minutes: int = 0


@dataclass(frozen=True)
class ComputeGroupMember:
    grantee_type: str
    grantee: str
    created_at: float


def _group(row: Any, pool_ids: tuple[str, ...]) -> ComputeGroup:
    return ComputeGroup(
        id=row["id"],
        name=row["name"],
        all_pools=bool(row["all_pools"]),
        split=bool(row["split"]),
        everyone=bool(row["everyone"]),
        pool_ids=pool_ids,
        created_by=row["created_by"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        max_idle_minutes=int(row["max_idle_minutes"]),
    )


def _pool_ids(db: "sqlite3.Connection", group_id: str) -> tuple[str, ...]:
    rows = db.execute(
        "SELECT pool_id FROM compute_group_pools WHERE group_id = ? ORDER BY position",
        (group_id,),
    ).fetchall()
    return tuple(str(r["pool_id"]) for r in rows)


def _check_pools(db: "sqlite3.Connection", pool_ids: tuple[str, ...]) -> None:
    from kiro_crew.kirocrew_server.store import StoreError

    if len(pool_ids) > MAX_GROUP_POOLS or len(set(pool_ids)) != len(pool_ids):
        raise StoreError(
            "invalid_pools", f"List at most {MAX_GROUP_POOLS} different pools, in order."
        )
    desktops = desktop_pool.desktop_pool_id(db)
    for pool_id in pool_ids:
        if not db.execute("SELECT 1 FROM pools WHERE id = ?", (pool_id,)).fetchone():
            raise StoreError("invalid_pools", f"No pool {pool_id}.")
        if pool_id == desktops:
            raise StoreError(
                "invalid_pools",
                "Members' own desktops run only their own work, so they are not shared.",
            )


def _write_pools(db: "sqlite3.Connection", group_id: str, pool_ids: tuple[str, ...]) -> None:
    db.execute("DELETE FROM compute_group_pools WHERE group_id = ?", (group_id,))
    db.executemany(
        "INSERT INTO compute_group_pools (group_id, pool_id, position) VALUES (?, ?, ?)",
        [(group_id, pool_id, n) for n, pool_id in enumerate(pool_ids)],
    )


def _write_members(
    db: "sqlite3.Connection", group_id: str, members: Iterable[tuple[str, str]], now: float
) -> None:
    db.execute("DELETE FROM compute_group_members WHERE group_id = ?", (group_id,))
    db.executemany(
        "INSERT INTO compute_group_members (group_id, grantee_type, grantee, created_at)"
        " VALUES (?, ?, ?, ?)",
        [(group_id, kind, grantee, now) for kind, grantee in sorted(set(members))],
    )


def _name_taken(db: "sqlite3.Connection", name: str, group_id: str = "") -> bool:
    return bool(
        db.execute(
            "SELECT 1 FROM compute_groups WHERE name = ? AND id != ?", (name, group_id)
        ).fetchone()
    )


class ComputeGroupRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _tx(self) -> _Transaction: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

    def compute_groups(self) -> list[ComputeGroup]:
        """Every group, oldest first (Default leads on a server that kept it)."""
        with self._tx() as db:
            rows = db.execute(
                "SELECT * FROM compute_groups ORDER BY created_at, name, id"
            ).fetchall()
            return [_group(r, _pool_ids(db, r["id"])) for r in rows]

    def compute_group(self, group_id: str) -> Optional[ComputeGroup]:
        with self._tx() as db:
            row = db.execute("SELECT * FROM compute_groups WHERE id = ?", (group_id,)).fetchone()
            return _group(row, _pool_ids(db, group_id)) if row else None

    def compute_group_members(self, group_id: str) -> list[ComputeGroupMember]:
        return [
            ComputeGroupMember(r["grantee_type"], r["grantee"], r["created_at"])
            for r in self._all(
                "SELECT * FROM compute_group_members WHERE group_id = ?"
                " ORDER BY grantee_type, grantee",
                (group_id,),
            )
        ]

    def create_compute_group(
        self,
        name: str,
        *,
        all_pools: bool,
        pool_ids: Iterable[str] = (),
        split: bool = True,
        everyone: bool = True,
        members: Iterable[tuple[str, str]] = (),
        max_idle_minutes: int = 0,
        created_by: str,
    ) -> ComputeGroup:
        from kiro_crew.kirocrew_server.store import StoreError

        listed = () if all_pools else tuple(pool_ids)
        if not all_pools and not listed:
            raise StoreError("invalid_pools", "Share every pool, or name at least one.")
        group_id = ids.new_compute_group_id()
        now = self.clock()
        with self._tx() as db:
            count = db.execute("SELECT COUNT(*) AS n FROM compute_groups").fetchone()["n"]
            if count >= MAX_COMPUTE_GROUPS:
                raise StoreError(
                    "too_many_groups", f"A server keeps at most {MAX_COMPUTE_GROUPS} groups."
                )
            if _name_taken(db, name):
                raise StoreError("name_taken", f"A group named {name} already exists.")
            _check_pools(db, listed)
            db.execute(
                "INSERT INTO compute_groups (id, name, all_pools, split, everyone,"
                " max_idle_minutes, created_by, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    group_id,
                    name,
                    int(all_pools),
                    int(split),
                    int(everyone),
                    max_idle_minutes,
                    created_by,
                    now,
                    now,
                ),
            )
            _write_pools(db, group_id, listed)
            _write_members(db, group_id, members, now)
            row = db.execute("SELECT * FROM compute_groups WHERE id = ?", (group_id,)).fetchone()
            return _group(row, listed)

    def update_compute_group(
        self,
        group_id: str,
        *,
        name: Optional[str] = None,
        all_pools: Optional[bool] = None,
        pool_ids: Optional[Iterable[str]] = None,
        split: Optional[bool] = None,
        everyone: Optional[bool] = None,
        members: Optional[Iterable[tuple[str, str]]] = None,
        max_idle_minutes: Optional[int] = None,
    ) -> Optional[ComputeGroup]:
        from kiro_crew.kirocrew_server.store import StoreError

        now = self.clock()
        with self._tx() as db:
            row = db.execute("SELECT * FROM compute_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                return None
            every = bool(row["all_pools"]) if all_pools is None else all_pools
            listed = _pool_ids(db, group_id) if pool_ids is None else tuple(pool_ids)
            if every:
                listed = ()
            elif not listed:
                raise StoreError("invalid_pools", "Share every pool, or name at least one.")
            if name is not None and _name_taken(db, name, group_id):
                raise StoreError("name_taken", f"A group named {name} already exists.")
            _check_pools(db, listed)
            db.execute(
                "UPDATE compute_groups SET name = ?, all_pools = ?, split = ?, everyone = ?,"
                " max_idle_minutes = ?, updated_at = ? WHERE id = ?",
                (
                    row["name"] if name is None else name,
                    int(every),
                    row["split"] if split is None else int(split),
                    row["everyone"] if everyone is None else int(everyone),
                    row["max_idle_minutes"] if max_idle_minutes is None else max_idle_minutes,
                    now,
                    group_id,
                ),
            )
            _write_pools(db, group_id, listed)
            if members is not None:
                _write_members(db, group_id, members, now)
            row = db.execute("SELECT * FROM compute_groups WHERE id = ?", (group_id,)).fetchone()
            return _group(row, listed)

    def delete_compute_group(self, group_id: str) -> bool:
        """Remove a group; :class:`StoreError` while a shared folder lives on it."""
        from kiro_crew.kirocrew_server.store import StoreError

        with self._tx() as db:
            folders = db.execute(
                "SELECT COUNT(*) AS n FROM folders WHERE pool_id = ? OR pool_id LIKE ?",
                (group_id, group_id + "-%"),
            ).fetchone()["n"]
            if folders:
                raise StoreError(
                    "group_in_use",
                    f"{folders} shared folder(s) live on this group. Delete them first.",
                )
            return db.execute("DELETE FROM compute_groups WHERE id = ?", (group_id,)).rowcount > 0

    def ensure_default_compute_group(self) -> None:
        """Make the Default group once: every pool, shared with everyone."""
        with self._tx() as db:
            if db.execute("SELECT 1 FROM meta WHERE key = ?", (SEEDED_KEY,)).fetchone():
                return
            now = self.clock()
            db.execute(
                "INSERT INTO compute_groups (id, name, all_pools, split, everyone,"
                " created_by, created_at, updated_at) VALUES (?, ?, 1, 1, 1, ?, ?, ?)",
                (ids.new_compute_group_id(), DEFAULT_GROUP_NAME, _SYSTEM, now, now),
            )
            db.execute("INSERT INTO meta (key, value) VALUES (?, '1')", (SEEDED_KEY,))


__all__ = [
    "COMPUTE_GROUPS_SCHEMA",
    "DEFAULT_GROUP_NAME",
    "MAX_COMPUTE_GROUPS",
    "MAX_GROUP_POOLS",
    "SEEDED_KEY",
    "ComputeGroup",
    "ComputeGroupMember",
    "ComputeGroupRecords",
]
