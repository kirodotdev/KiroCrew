"""Where in its source transcript a member (V2) memory was recorded.

A consolidation pass reads one span of a session's transcript and writes the
facts, episodes and lessons it extracted from that span. This module keeps, per
record, the span it came from as stable row identifiers: the session key, the
transcript's ``rotation_generation`` when the span was read, and the ``ts`` (and
``meta.mid`` where present) of the span's first and last rows.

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

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

TABLE: Final = "memory_record_positions"

_SCHEMA_SQL: Final = (
    f"CREATE TABLE IF NOT EXISTS {TABLE} ("
    "record_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, session_key TEXT NOT NULL, "
    "generation INTEGER NOT NULL, first_ts TEXT, last_ts TEXT, "
    "first_mid TEXT, last_mid TEXT, recorded_at TEXT NOT NULL)"
)

#: A later span that writes the same record moves its position there: the
#: position answers where the record's CURRENT value was recorded.
_UPSERT_SQL: Final = (
    f"INSERT INTO {TABLE} (record_id, source_id, session_key, generation, first_ts, "
    "last_ts, first_mid, last_mid, recorded_at) VALUES (?,?,?,?,?,?,?,?,?) "
    "ON CONFLICT(record_id) DO UPDATE SET source_id=excluded.source_id, "
    "session_key=excluded.session_key, generation=excluded.generation, "
    "first_ts=excluded.first_ts, last_ts=excluded.last_ts, "
    "first_mid=excluded.first_mid, last_mid=excluded.last_mid, "
    "recorded_at=excluded.recorded_at"
)


@dataclass(frozen=True)
class Position:
    """One record's source span, by stable row identifiers."""

    source_id: str
    session_key: str
    generation: int
    first_ts: str | None
    last_ts: str | None
    first_mid: str | None
    last_mid: str | None


def _row_ts(row: dict) -> str | None:
    value = row.get("ts")
    return value if isinstance(value, str) and value else None


def _row_mid(row: dict) -> str | None:
    meta = row.get("meta")
    value = meta.get("mid") if isinstance(meta, dict) else None
    return value if isinstance(value, str) and value else None


def span_position(
    *, source_id: str, session_key: str, generation: int, messages: list[dict]
) -> Position:
    """The position of the span *messages*, as the pass prompted them."""
    first = messages[0] if messages else {}
    last = messages[-1] if messages else {}
    return Position(
        source_id=source_id,
        session_key=session_key,
        generation=generation,
        first_ts=_row_ts(first),
        last_ts=_row_ts(last),
        first_mid=_row_mid(first),
        last_mid=_row_mid(last),
    )


def record_in_transaction(
    db: sqlite3.Connection, position: Position, record_ids: Iterable[str], recorded_at: str
) -> None:
    """Store *position* for each of *record_ids*; the caller owns the transaction."""
    ids = list(dict.fromkeys(record_ids))
    if not ids:
        return
    db.execute(_SCHEMA_SQL)
    db.executemany(
        _UPSERT_SQL,
        [
            (
                record_id,
                position.source_id,
                position.session_key,
                position.generation,
                position.first_ts,
                position.last_ts,
                position.first_mid,
                position.last_mid,
                recorded_at,
            )
            for record_id in ids
        ],
    )


def read(db: sqlite3.Connection, record_id: str) -> Position | None:
    """The stored position of *record_id*, or ``None`` when none was recorded."""
    exists = db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (TABLE,)
    ).fetchone()
    if exists is None:
        return None
    row = db.execute(
        f"SELECT source_id, session_key, generation, first_ts, last_ts, first_mid, last_mid "
        f"FROM {TABLE} WHERE record_id=?",
        (record_id,),
    ).fetchone()
    if row is None:
        return None
    return Position(
        source_id=str(row[0]),
        session_key=str(row[1]),
        generation=int(row[2]),
        first_ts=row[3],
        last_ts=row[4],
        first_mid=row[5],
        last_mid=row[6],
    )
