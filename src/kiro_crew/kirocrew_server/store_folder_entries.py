"""The shared transcript of a folder session: what was asked and answered in it.

A folder session's conversation runs wherever its participants run it: on the
folder's runner, or on a member's own computer when they shared a folder of
their own and kept running it there. Each participant's client posts the turns
it ran as entries here, so everyone the folder is shared with can read what
happened and pick it up (``api_folder_entries``).

* ``folder_session_entries``: one row per prompt (``role`` ``user``) or reply
  (``assistant``), numbered by ``seq`` within the session, with who posted it,
  the client chat it came from (``origin``, so a client can tell its own rows
  apart) and where it ran (``ran``: ``local`` or ``runner``). A session keeps at
  most :data:`MAX_SESSION_ENTRIES`; older rows are dropped as new ones arrive.

Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`; every method runs under
the store's lock like the rest of it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.kirocrew_server.store import _Transaction

#: The most entries one session keeps; the oldest go first.
MAX_SESSION_ENTRIES = 2000
ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"
ROLES = (ROLE_USER, ROLE_ASSISTANT)
RAN_LOCAL = "local"
RAN_RUNNER = "runner"
RAN = (RAN_LOCAL, RAN_RUNNER)

FOLDER_ENTRIES_SCHEMA = """
CREATE TABLE IF NOT EXISTS folder_session_entries (
    session_id TEXT NOT NULL REFERENCES folder_sessions (id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    member_id TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT '',
    ran TEXT NOT NULL DEFAULT 'local',
    at REAL NOT NULL,
    PRIMARY KEY (session_id, seq)
);
"""


@dataclass(frozen=True)
class FolderEntry:
    session_id: str
    seq: int
    role: str
    text: str
    member_id: str
    origin: str
    ran: str
    at: float

    def to_public(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "role": self.role,
            "text": self.text,
            "by": self.member_id,
            "origin": self.origin,
            "ran": self.ran,
            "at": self.at,
        }


def _entry(row: Any) -> FolderEntry:
    return FolderEntry(
        row["session_id"],
        row["seq"],
        row["role"],
        row["text"],
        row["member_id"],
        row["origin"],
        row["ran"],
        row["at"],
    )


class FolderEntryRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

        def _tx(self) -> _Transaction: ...

    def append_folder_entries(
        self,
        session_id: str,
        member_id: str,
        origin: str,
        ran: str,
        entries: Iterable[tuple[str, str]],
    ) -> list[FolderEntry]:
        """Number ``entries`` (``(role, text)`` pairs) after the session's last and keep them.

        Each user entry counts as a turn of ``member_id`` in the session's index.
        """
        rows = list(entries)
        now = self.clock()
        made: list[FolderEntry] = []
        with self._tx() as db:
            last = db.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM folder_session_entries WHERE session_id = ?",
                (session_id,),
            ).fetchone()[0]
            for offset, (role, text) in enumerate(rows, start=1):
                made.append(
                    FolderEntry(session_id, last + offset, role, text, member_id, origin, ran, now)
                )
            db.executemany(
                "INSERT INTO folder_session_entries (session_id, seq, role, text, member_id,"
                " origin, ran, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (e.session_id, e.seq, e.role, e.text, e.member_id, e.origin, e.ran, e.at)
                    for e in made
                ],
            )
            db.execute(
                "DELETE FROM folder_session_entries WHERE session_id = ? AND seq <= ?",
                (session_id, last + len(rows) - MAX_SESSION_ENTRIES),
            )
            turns = sum(1 for role, _ in rows if role == ROLE_USER)
            if turns:
                db.execute(
                    "UPDATE folder_sessions SET last_sender = ?, last_active_at = ?,"
                    " turns = turns + ? WHERE id = ?",
                    (member_id, now, turns, session_id),
                )
        return made

    def folder_entries(
        self, session_id: str, after: int = 0, limit: int = 500
    ) -> list[FolderEntry]:
        """The session's entries numbered after ``after``, oldest first."""
        rows = self._all(
            "SELECT * FROM folder_session_entries WHERE session_id = ? AND seq > ?"
            " ORDER BY seq LIMIT ?",
            (session_id, after, limit),
        )
        return [_entry(r) for r in rows]


__all__ = [
    "FOLDER_ENTRIES_SCHEMA",
    "FolderEntry",
    "FolderEntryRecords",
    "MAX_SESSION_ENTRIES",
    "RAN",
    "ROLES",
]
