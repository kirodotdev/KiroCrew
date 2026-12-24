"""Records for shared folders: the folder, who it is shared with, and its sessions.

* ``folders``: a folder a member made on a runner pool, or one chat shared on its
  own (``kind``: :data:`KIND_FOLDER`, or :data:`KIND_SESSION` with exactly one row
  in ``folder_sessions``, titled like it). ``lease_id`` is the
  ``workspace`` lease that holds its files and hosts its agents on a runner; it
  is replaced when that lease ends and the folder is opened again.
* ``folder_shares``: who else may open it, a member or a group
  (:func:`~kiro_crew.kirocrew_server.config.group_key` names), the same grantee
  shapes a pool's members use.
* ``folder_sessions``: the index of the folder's conversations, so a client can
  list them without waking the runner. Titles and who last sent, never messages:
  the conversation itself lives in the lease's folder.

Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`; every method runs under
the store's lock like the rest of it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.kirocrew_server.store import Member, _Transaction

#: A folder share to an email nobody has signed in with yet: whoever later signs in
#: with that email verified is shared on it. Kept lowercased.
GRANTEE_EMAIL = "email"

#: What a record is: a folder of chats, or one shared chat.
KIND_FOLDER = "folder"
KIND_SESSION = "session"
FOLDER_KINDS = (KIND_FOLDER, KIND_SESSION)

FOLDERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS folders (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'folder',
    owner_id TEXT NOT NULL REFERENCES members (id) ON DELETE CASCADE,
    pool_id TEXT NOT NULL,
    lease_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS folders_owner ON folders (owner_id);
CREATE INDEX IF NOT EXISTS folders_lease ON folders (lease_id);
CREATE TABLE IF NOT EXISTS folder_shares (
    folder_id TEXT NOT NULL REFERENCES folders (id) ON DELETE CASCADE,
    grantee_type TEXT NOT NULL,
    grantee TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (folder_id, grantee_type, grantee)
);
CREATE INDEX IF NOT EXISTS folder_shares_grantee ON folder_shares (grantee_type, grantee);
CREATE TABLE IF NOT EXISTS folder_sessions (
    id TEXT PRIMARY KEY,
    folder_id TEXT NOT NULL REFERENCES folders (id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_sender TEXT NOT NULL DEFAULT '',
    last_active_at REAL NOT NULL,
    turns INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS folder_sessions_folder ON folder_sessions (folder_id, last_active_at);
"""

#: A session row with the number of its transcript's newest entry
#: (``store_folder_entries``), so a client sees that there is more to read.
_SESSION_SELECT = (
    "SELECT folder_sessions.*, COALESCE((SELECT MAX(seq) FROM folder_session_entries"
    " WHERE session_id = folder_sessions.id), 0) AS last_seq FROM folder_sessions"
)


@dataclass(frozen=True)
class Folder:
    id: str
    name: str
    owner_id: str
    pool_id: str
    lease_id: str
    created_at: float
    updated_at: float
    kind: str = KIND_FOLDER


@dataclass(frozen=True)
class FolderShare:
    grantee_type: str
    grantee: str
    created_at: float


@dataclass(frozen=True)
class FolderSession:
    id: str
    folder_id: str
    title: str
    created_by: str
    created_at: float
    last_sender: str
    last_active_at: float
    turns: int
    #: The number of the newest entry of its transcript, 0 for none.
    last_seq: int = 0

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "folder_id": self.folder_id,
            "title": self.title,
            "created_by": self.created_by,
            "created_at": self.created_at,
            "last_sender": self.last_sender or None,
            "last_active_at": self.last_active_at,
            "turns": self.turns,
            "last_seq": self.last_seq,
        }


def _folder(row: Any) -> Folder:
    return Folder(
        row["id"],
        row["name"],
        row["owner_id"],
        row["pool_id"],
        row["lease_id"],
        row["created_at"],
        row["updated_at"],
        row["kind"],
    )


def _session(row: Any) -> FolderSession:
    return FolderSession(
        row["id"],
        row["folder_id"],
        row["title"],
        row["created_by"],
        row["created_at"],
        row["last_sender"],
        row["last_active_at"],
        row["turns"],
        row["last_seq"],
    )


class FolderRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

        def _tx(self) -> _Transaction: ...

    # -- folders ---------------------------------------------------------------------------
    def create_folder(
        self, folder_id: str, name: str, owner_id: str, pool_id: str, *, session_id: str = ""
    ) -> Folder:
        """A shared folder; with ``session_id``, a shared chat whose one session is that id."""
        now = self.clock()
        kind = KIND_SESSION if session_id else KIND_FOLDER
        with self._tx() as db:
            db.execute(
                "INSERT INTO folders (id, name, owner_id, pool_id, lease_id, created_at,"
                " updated_at, kind) VALUES (?, ?, ?, ?, '', ?, ?, ?)",
                (folder_id, name, owner_id, pool_id, now, now, kind),
            )
            if session_id:
                db.execute(
                    "INSERT INTO folder_sessions (id, folder_id, title, created_by, created_at,"
                    " last_sender, last_active_at, turns) VALUES (?, ?, ?, ?, ?, '', ?, 0)",
                    (session_id, folder_id, name, owner_id, now, now),
                )
        return Folder(folder_id, name, owner_id, pool_id, "", now, now, kind)

    def folder(self, folder_id: str) -> Optional[Folder]:
        row = self._one("SELECT * FROM folders WHERE id = ?", (folder_id,))
        return _folder(row) if row is not None else None

    def folder_for_lease(self, lease_id: str) -> Optional[Folder]:
        if not lease_id:
            return None
        row = self._one("SELECT * FROM folders WHERE lease_id = ?", (lease_id,))
        return _folder(row) if row is not None else None

    def folders_for(self, member: Member) -> list[Folder]:
        """The folders ``member`` owns or is shared on: directly, by their verified email or
        through a group."""
        from kiro_crew.kirocrew_server.store import GRANTEE_GROUP, GRANTEE_MEMBER

        groups = list(member.group_keys)
        marks = ",".join("?" * len(groups))
        group_clause = f" OR (s.grantee_type = ? AND s.grantee IN ({marks}))" if groups else ""
        args: tuple[Any, ...] = (member.id, GRANTEE_MEMBER, member.id)
        if groups:
            args += (GRANTEE_GROUP, *groups)
        email = member.verified_email.lower()
        email_clause = " OR (s.grantee_type = ? AND s.grantee = ?)" if email else ""
        if email:
            args += (GRANTEE_EMAIL, email)
        rows = self._all(
            "SELECT DISTINCT f.* FROM folders f LEFT JOIN folder_shares s ON s.folder_id = f.id"
            " WHERE f.owner_id = ? OR (s.grantee_type = ? AND s.grantee = ?)"
            + group_clause
            + email_clause
            + " ORDER BY f.name COLLATE NOCASE, f.id",
            args,
        )
        return [_folder(r) for r in rows]

    def all_folders(self) -> list[Folder]:
        return [_folder(r) for r in self._all("SELECT * FROM folders ORDER BY name, id")]

    def update_folder(self, folder_id: str, **fields: Any) -> Optional[Folder]:
        allowed = {"name", "lease_id"}
        sets = {k: v for k, v in fields.items() if k in allowed}
        if sets:
            assigns = ", ".join(f"{k} = ?" for k in sets)
            self._run(
                f"UPDATE folders SET {assigns}, updated_at = ? WHERE id = ?",
                (*sets.values(), self.clock(), folder_id),
            )
        if "name" in sets:
            # A shared chat has one name: its session goes by it too.
            self._run(
                "UPDATE folder_sessions SET title = ? WHERE folder_id IN"
                " (SELECT id FROM folders WHERE id = ? AND kind = ?)",
                (sets["name"], folder_id, KIND_SESSION),
            )
        return self.folder(folder_id)

    def delete_folder(self, folder_id: str) -> bool:
        return self._run("DELETE FROM folders WHERE id = ?", (folder_id,)) > 0

    # -- shares ----------------------------------------------------------------------------
    def folder_shares(self, folder_id: str) -> list[FolderShare]:
        return [
            FolderShare(r["grantee_type"], r["grantee"], r["created_at"])
            for r in self._all(
                "SELECT * FROM folder_shares WHERE folder_id = ? ORDER BY grantee_type, grantee",
                (folder_id,),
            )
        ]

    def set_folder_shares(self, folder_id: str, shares: Iterable[tuple[str, str]]) -> None:
        """Replace who the folder is shared with by ``shares`` (``(type, grantee)`` pairs)."""
        now = self.clock()
        wanted = sorted(set(shares))
        with self._tx() as db:
            db.execute("DELETE FROM folder_shares WHERE folder_id = ?", (folder_id,))
            db.executemany(
                "INSERT INTO folder_shares (folder_id, grantee_type, grantee, created_at)"
                " VALUES (?, ?, ?, ?)",
                [(folder_id, kind, grantee, now) for kind, grantee in wanted],
            )

    # -- sessions --------------------------------------------------------------------------
    def create_folder_session(
        self, session_id: str, folder_id: str, title: str, created_by: str
    ) -> FolderSession:
        now = self.clock()
        self._run(
            "INSERT INTO folder_sessions (id, folder_id, title, created_by, created_at,"
            " last_sender, last_active_at, turns) VALUES (?, ?, ?, ?, ?, '', ?, 0)",
            (session_id, folder_id, title, created_by, now, now),
        )
        return FolderSession(session_id, folder_id, title, created_by, now, "", now, 0)

    def folder_session(self, session_id: str) -> Optional[FolderSession]:
        row = self._one(_SESSION_SELECT + " WHERE id = ?", (session_id,))
        return _session(row) if row is not None else None

    def folder_sessions(self, folder_id: str, limit: int = 200) -> list[FolderSession]:
        rows = self._all(
            _SESSION_SELECT + " WHERE folder_id = ?" " ORDER BY last_active_at DESC, id LIMIT ?",
            (folder_id, limit),
        )
        return [_session(r) for r in rows]

    def note_folder_turn(self, session_id: str, member_id: str) -> None:
        self._run(
            "UPDATE folder_sessions SET last_sender = ?, last_active_at = ?, turns = turns + 1"
            " WHERE id = ?",
            (member_id, self.clock(), session_id),
        )

    def rename_folder_session(self, session_id: str, title: str) -> Optional[FolderSession]:
        self._run("UPDATE folder_sessions SET title = ? WHERE id = ?", (title, session_id))
        return self.folder_session(session_id)


__all__ = [
    "FOLDERS_SCHEMA",
    "FOLDER_KINDS",
    "Folder",
    "FolderRecords",
    "FolderSession",
    "FolderShare",
    "KIND_FOLDER",
    "KIND_SESSION",
]
