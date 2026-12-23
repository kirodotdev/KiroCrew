"""Records for the groups an admin keeps on the server itself, beside the identity provider's.

* ``member_groups``: a group an admin made here, by id (``mg-``), with a name
  unique on the server whatever its case.
* ``members.local_groups_json``: the names of the server's groups a member is
  in, sorted. It sits on the member's row beside ``groups_json`` (the identity
  provider's groups, refreshed at each sign-in, which never touches this one), so
  every read of a member carries both.

A grant names one of these groups by its key, ``local:<name>``
(:func:`local_group_key`): the provider id ``local`` is the server's own
(:data:`~kiro_crew.kirocrew_server.config.LOCAL_PROVIDER_ID`), no configured
provider may take it, and a local account has no provider groups, so no
identity provider's group shares the key. Folders, pools and compute groups
store grants as keys, so a rename rewrites every grant naming the old key, and
a delete removes them, in the same transaction: a group made later under the
same name does not inherit what the deleted one was given.

Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`; every method runs
under the store's lock like the rest of it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.config import LOCAL_PROVIDER_ID, group_key

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.kirocrew_server.store import _Transaction

MEMBER_GROUPS_SCHEMA = """
CREATE TABLE IF NOT EXISTS member_groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
"""

#: The most groups a server keeps, and the longest name one has.
MAX_MEMBER_GROUPS = 500
MAX_GROUP_NAME = 64
#: The most members one write sets on a group.
MAX_GROUP_MEMBERS = 2000

#: Every table that holds grants as ``(grantee_type, grantee)``.
_GRANT_TABLES = ("folder_shares", "pool_members", "compute_group_members")


def local_group_key(name: str) -> str:
    """The key a grant names the server's group ``name`` by."""
    return group_key(LOCAL_PROVIDER_ID, name)


def clean_group_name(raw: str) -> str:
    """``raw`` trimmed, or :class:`StoreError` when it cannot name a group."""
    from kiro_crew.kirocrew_server.store import StoreError

    name = " ".join(str(raw).split())
    if not name or len(name) > MAX_GROUP_NAME or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise StoreError("invalid_name", f"A group's name is 1 to {MAX_GROUP_NAME} characters.")
    return name


@dataclass(frozen=True)
class MemberGroup:
    id: str
    name: str
    created_by: str
    created_at: float
    updated_at: float
    #: The ids of the members in it.
    member_ids: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return local_group_key(self.name)


def _loads(raw: Any) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def _in_group(db: "sqlite3.Connection", name: str) -> tuple[str, ...]:
    rows = db.execute(
        "SELECT members.id FROM members, json_each(members.local_groups_json) AS g"
        " WHERE g.value = ? ORDER BY members.name, members.email, members.id",
        (name,),
    ).fetchall()
    return tuple(str(r["id"]) for r in rows)


def _group(db: "sqlite3.Connection", row: Any) -> MemberGroup:
    return MemberGroup(
        id=row["id"],
        name=row["name"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        member_ids=_in_group(db, row["name"]),
    )


def _set_names(db: "sqlite3.Connection", member_id: str, names: Iterable[str]) -> None:
    db.execute(
        "UPDATE members SET local_groups_json = ? WHERE id = ?",
        (json.dumps(sorted(set(names))), member_id),
    )


def _rewrite_names(db: "sqlite3.Connection", old: str, new: Optional[str]) -> None:
    """Rename ``old`` to ``new`` on every member in it, or drop it when ``new`` is None."""
    for member_id in _in_group(db, old):
        row = db.execute(
            "SELECT local_groups_json FROM members WHERE id = ?", (member_id,)
        ).fetchone()
        names = [n for n in _loads(row["local_groups_json"]) if n != old]
        _set_names(db, member_id, names + ([new] if new is not None else []))


def _rewrite_grants(db: "sqlite3.Connection", old: str, new: Optional[str]) -> None:
    """Point every grant of ``old`` at ``new``, or remove them when ``new`` is None."""
    from kiro_crew.kirocrew_server.store import GRANTEE_GROUP

    for table in _GRANT_TABLES:
        if new is None:
            db.execute(
                f"DELETE FROM {table} WHERE grantee_type = ? AND grantee = ?",
                (GRANTEE_GROUP, old),
            )
        else:
            # OR IGNORE: a record that already names the new key keeps that one grant.
            db.execute(
                f"UPDATE OR IGNORE {table} SET grantee = ? WHERE grantee_type = ? AND grantee = ?",
                (new, GRANTEE_GROUP, old),
            )
            db.execute(
                f"DELETE FROM {table} WHERE grantee_type = ? AND grantee = ?",
                (GRANTEE_GROUP, old),
            )


def _write_members(db: "sqlite3.Connection", name: str, member_ids: Iterable[str]) -> None:
    """Make ``member_ids`` exactly the members of ``name``."""
    from kiro_crew.kirocrew_server.store import StoreError

    wanted = set(member_ids)
    if len(wanted) > MAX_GROUP_MEMBERS:
        raise StoreError("invalid_members", f"A group holds at most {MAX_GROUP_MEMBERS} members.")
    for member_id in sorted(wanted):
        if (
            not ids.MEMBER_ID_RE.fullmatch(member_id)
            or not db.execute("SELECT 1 FROM members WHERE id = ?", (member_id,)).fetchone()
        ):
            raise StoreError("unknown_person", f"No member {member_id}.")
    current = set(_in_group(db, name))
    for member_id in current | wanted:
        row = db.execute(
            "SELECT local_groups_json FROM members WHERE id = ?", (member_id,)
        ).fetchone()
        names = {n for n in _loads(row["local_groups_json"]) if n != name}
        if member_id in wanted:
            names.add(name)
        _set_names(db, member_id, names)


def _name_taken(db: "sqlite3.Connection", name: str, group_id: str = "") -> bool:
    return bool(
        db.execute(
            "SELECT 1 FROM member_groups WHERE name = ? AND id != ?", (name, group_id)
        ).fetchone()
    )


class MemberGroupRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _tx(self) -> _Transaction: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

    def member_groups(self) -> list[MemberGroup]:
        """Every group the server keeps, by name."""
        with self._tx() as db:
            rows = db.execute("SELECT * FROM member_groups ORDER BY name COLLATE NOCASE").fetchall()
            return [_group(db, r) for r in rows]

    def member_group(self, group_id: str) -> Optional[MemberGroup]:
        with self._tx() as db:
            row = db.execute("SELECT * FROM member_groups WHERE id = ?", (group_id,)).fetchone()
            return _group(db, row) if row else None

    def member_group_keys(self) -> list[str]:
        """Every group the server keeps, as grants name them."""
        rows = self._all("SELECT name FROM member_groups ORDER BY name COLLATE NOCASE")
        return [local_group_key(str(r["name"])) for r in rows]

    def create_member_group(
        self, name: str, *, member_ids: Iterable[str] = (), created_by: str
    ) -> MemberGroup:
        from kiro_crew.kirocrew_server.store import StoreError

        name = clean_group_name(name)
        now = self.clock()
        group_id = ids.new_member_group_id()
        with self._tx() as db:
            count = db.execute("SELECT COUNT(*) AS n FROM member_groups").fetchone()["n"]
            if count >= MAX_MEMBER_GROUPS:
                raise StoreError("too_many_groups", f"A server keeps at most {MAX_MEMBER_GROUPS}.")
            if _name_taken(db, name):
                raise StoreError("name_taken", f"A group named {name} exists.")
            db.execute(
                "INSERT INTO member_groups (id, name, created_by, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (group_id, name, created_by, now, now),
            )
            # Grants a group of this name once had were removed with it, so a
            # new group starts with none (``delete_member_group``).
            _write_members(db, name, member_ids)
            row = db.execute("SELECT * FROM member_groups WHERE id = ?", (group_id,)).fetchone()
            return _group(db, row)

    def update_member_group(
        self,
        group_id: str,
        *,
        name: Optional[str] = None,
        member_ids: Optional[Iterable[str]] = None,
    ) -> Optional[MemberGroup]:
        """Rename a group (its grants follow), replace its members, or both; None when gone."""
        from kiro_crew.kirocrew_server.store import StoreError

        new_name = clean_group_name(name) if name is not None else None
        with self._tx() as db:
            row = db.execute("SELECT * FROM member_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                return None
            old = str(row["name"])
            if new_name is not None and new_name != old:
                if _name_taken(db, new_name, group_id):
                    raise StoreError("name_taken", f"A group named {new_name} exists.")
                db.execute("UPDATE member_groups SET name = ? WHERE id = ?", (new_name, group_id))
                _rewrite_names(db, old, new_name)
                _rewrite_grants(db, local_group_key(old), local_group_key(new_name))
            current = new_name if new_name is not None else old
            if member_ids is not None:
                _write_members(db, current, member_ids)
            db.execute(
                "UPDATE member_groups SET updated_at = ? WHERE id = ?", (self.clock(), group_id)
            )
            row = db.execute("SELECT * FROM member_groups WHERE id = ?", (group_id,)).fetchone()
            return _group(db, row)

    def delete_member_group(self, group_id: str) -> Optional[MemberGroup]:
        """Remove a group, its members' membership and every grant naming it; None when gone."""
        with self._tx() as db:
            row = db.execute("SELECT * FROM member_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                return None
            group = _group(db, row)
            _rewrite_names(db, group.name, None)
            _rewrite_grants(db, group.key, None)
            db.execute("DELETE FROM member_groups WHERE id = ?", (group_id,))
            return group
