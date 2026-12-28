"""Where in its source transcript a member (V2) memory was recorded.

A consolidation pass reads one span of a session's transcript and writes the
facts, episodes and lessons it extracted from that span. This module keeps, per
record, the span it came from as stable row identifiers: the session key and
the ``ts`` (and ``meta.mid`` where present) of the span's first and last rows.

Row indices are not stored. A size rotation renumbers every kept row and moves
the dropped head verbatim into ``sessions/archive/``; ``ts`` is strictly
increasing per transcript and survives both, so it still finds the span.

The table lives beside ``memory_record_meta`` rather than inside it because
``memory_record_meta.source_ref`` is a field the consolidation model may author
(its evidence quote): a model value must never replace the span link, and the
quote is kept where it is.

Created on first write, so a store that never consolidated after this module
shipped has no table and every read answers "no position". A rowid table, so an
outbound snapshot can prove it clean like ``memory_usage``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Final

# The stores' own driver: where pysqlite3 is installed its exception classes are
# not the standard library's, and the refusal handled below is one of them.
from kiro_crew._sqlite_compat import sqlite3

logger = logging.getLogger(__name__)

TABLE: Final = "memory_record_positions"

_SAVEPOINT: Final = "memory_record_position"

#: Logged with the record count; the records themselves are saved.
POSITION_NOT_STORED: Final = (
    "The source position of %d memory record(s) was not stored; "
    "memory_recall open shows no turns for them"
)

_SCHEMA_SQL: Final = (
    f"CREATE TABLE IF NOT EXISTS {TABLE} ("
    "record_id TEXT PRIMARY KEY, session_key TEXT NOT NULL, first_ts TEXT, last_ts TEXT, "
    "first_mid TEXT, last_mid TEXT, recorded_at TEXT NOT NULL)"
)

#: A later span that writes the same record moves its position there: the
#: position answers where the record's CURRENT value was recorded.
_UPSERT_SQL: Final = (
    f"INSERT INTO {TABLE} (record_id, session_key, first_ts, last_ts, first_mid, "
    "last_mid, recorded_at) VALUES (?,?,?,?,?,?,?) "
    "ON CONFLICT(record_id) DO UPDATE SET "
    "session_key=excluded.session_key, first_ts=excluded.first_ts, last_ts=excluded.last_ts, "
    "first_mid=excluded.first_mid, last_mid=excluded.last_mid, "
    "recorded_at=excluded.recorded_at"
)


@dataclass(frozen=True)
class Position:
    """One record's source span, by stable row identifiers."""

    session_key: str
    first_ts: str | None
    last_ts: str | None
    first_mid: str | None
    last_mid: str | None
    #: When the position was stored; empty for a span not yet stored.
    recorded_at: str = ""

    def predates(self, written_at: object) -> bool:
        """Whether the record was written again after this position was stored.

        A fact or lesson written outside a consolidation pass (an edit on the Memory
        page, an explicit correction) keeps its key, so its position would still name
        the turns of the value it replaced. Both times must be readable to say so.
        """
        try:
            stored = datetime.fromisoformat(self.recorded_at)
            written = datetime.fromisoformat(str(written_at))
        except ValueError:
            return False
        if (stored.tzinfo is None) != (written.tzinfo is None):
            return False
        return written > stored


def _row_ts(row: dict) -> str | None:
    value = row.get("ts")
    return value if isinstance(value, str) and value else None


def _row_mid(row: dict) -> str | None:
    meta = row.get("meta")
    value = meta.get("mid") if isinstance(meta, dict) else None
    return value if isinstance(value, str) and value else None


def span_position(*, session_key: str, messages: list[dict]) -> Position:
    """The position of the span *messages*, as the pass prompted them."""
    first = messages[0] if messages else {}
    last = messages[-1] if messages else {}
    return Position(
        session_key=session_key,
        first_ts=_row_ts(first),
        last_ts=_row_ts(last),
        first_mid=_row_mid(first),
        last_mid=_row_mid(last),
    )


def record_in_transaction(
    db: sqlite3.Connection, position: Position, record_ids: Iterable[str], recorded_at: str
) -> bool:
    """Store *position* for each of *record_ids*; the caller owns the transaction.

    The write runs in a savepoint of its own. When SQLite refuses it (a table of
    another shape, for one), the savepoint is rolled back, the caller's
    transaction keeps everything it wrote before the call, and the answer is
    ``False``. A record without a position opens to "no position"; a
    consolidation rolled back for it would lose the memories themselves.

    When SQLite has ended the transaction itself (a full disk, an I/O error),
    the caller's writes went with it and the error is raised.
    """
    ids = list(dict.fromkeys(record_ids))
    if not ids:
        return True
    db.execute(f"SAVEPOINT {_SAVEPOINT}")
    try:
        db.execute(_SCHEMA_SQL)
        db.executemany(
            _UPSERT_SQL,
            [
                (
                    record_id,
                    position.session_key,
                    position.first_ts,
                    position.last_ts,
                    position.first_mid,
                    position.last_mid,
                    recorded_at,
                )
                for record_id in ids
            ],
        )
    except sqlite3.Error:
        if not db.in_transaction:
            raise
        db.execute(f"ROLLBACK TO {_SAVEPOINT}")
        db.execute(f"RELEASE {_SAVEPOINT}")
        logger.warning(POSITION_NOT_STORED, len(ids), exc_info=True)
        return False
    db.execute(f"RELEASE {_SAVEPOINT}")
    return True


#: The columns :func:`read` selects, in the order it reads them.
_READ_COLUMNS_ORDER = (
    "session_key",
    "first_ts",
    "last_ts",
    "first_mid",
    "last_mid",
    "recorded_at",
)
#: Every column :func:`read` names, the one it filters on included.
_READ_COLUMNS = frozenset(_READ_COLUMNS_ORDER) | {"record_id"}


def read(db: sqlite3.Connection, record_id: str) -> Position | None:
    """The stored position of *record_id*, or ``None`` when none was recorded.

    A position table of another shape (one that lacks a column read here) holds no
    position this reads, so every record of that store reads as having none.
    """
    columns = {row[1] for row in db.execute(f"PRAGMA table_info({TABLE})")}
    if not _READ_COLUMNS <= columns:
        return None
    row = db.execute(
        f"SELECT {', '.join(_READ_COLUMNS_ORDER)} FROM {TABLE} WHERE record_id=?",
        (record_id,),
    ).fetchone()
    if row is None:
        return None
    return Position(
        session_key=str(row[0]),
        first_ts=row[1],
        last_ts=row[2],
        first_mid=row[3],
        last_mid=row[4],
        recorded_at=str(row[5] or ""),
    )
