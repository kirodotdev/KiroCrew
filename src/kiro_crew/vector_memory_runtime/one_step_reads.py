"""Readers that take the rows of a SELECT in a few steps of SQLite, not in one step each.

SQLite's driver gives the interpreter lock away at every row it steps to, and CPython 3.12
once more for every column of that row. While another thread computes, each of those waits
one switch interval to get the lock back, so a request that reads a thousand lessons row by
row stands still for seconds. A reader here has SQLite put :data:`STEP_ROWS` rows into one
JSON value and join their vectors into one BLOB, and takes both in one step.

A reader is the ``read`` of ``VectorMemoryStore._fetch_all_locked``. It gets the connection,
the caller's SELECT and its parameters, and returns the rows as dicts.

**The same rows.** A reader returns what ``execute(sql).fetchall()`` returns:

* The caller's SELECT stays whole, as the subquery of an aggregate. SQLite runs such a
  subquery with its ``ORDER BY`` and hands the rows to the aggregate in that order.
* A read of a whole table can start each step at a rowid instead (``by_rowid``). Its rows
  come in rowid order. So do those of the plain SELECT: SQLite walks the table, or the
  index on ``is_deleted``, where rows with the same value lie in rowid order.
* One statement reads one state of the database. A read of more than one step runs in one
  transaction.
* JSON gives text, integers and NULL back unchanged.
* A REAL goes as a whole number of parts of ``2**-62``. That is exact for 0 and from
  ``2**-10`` up to 2, where every stored confidence and importance lies. A decimal text
  would be as exact as the ``printf`` of the SQLite in use, which is not always exact.
* A vector is cut from the joined BLOB by its own length, so NULL, an empty vector and
  vectors of several widths stay what they are.

Every other value sends the whole read to the row by row path, which then returns what it
returns for such a row, or raises what it raises: a BLOB where text belongs, a vector kept
as text, a REAL outside that range, text that is not UTF-8, a value past SQLite's length
limit, a SQLite without its JSON functions. An interrupt ends the read instead, because
``close()`` interrupts a read to get its connection back.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import closing
from typing import TYPE_CHECKING, Any

from kiro_crew._sqlite_compat import rollback_if_open, rows_in_one_step

if TYPE_CHECKING:
    from kiro_crew._sqlite_compat import sqlite3

    Reader = Callable[[sqlite3.Connection, str, Sequence[object]], list]
    Collect = Callable[[Iterator[dict[str, Any]]], list[dict[str, Any]]]

#: Rows that one step of :class:`PackedRows` takes. It bounds what a step holds at once:
#: 2,000 vectors of 1,024 floats are 8 MB, which SQLite and Python each hold for a moment.
STEP_ROWS = 2_000

#: The same for a step that starts at a rowid. It does not walk the rows of the steps before
#: it, so it can be small. With steps of 2,000 rows the process keeps up to 40 MB more
#: after a load of 20,000 vectors, because freed buffers of that size stay in its heap.
ROWID_STEP_ROWS = 500

_FIRST_ROWID = -(1 << 63)

_PARTS = 1 << 62


class _NotExact(Exception):
    """The rows hold a value that only the row by row path hands over unchanged."""


def text_rows(*columns: str) -> Reader:
    """A reader of *columns* that hold text, integers or NULL: every row in one step."""
    odd = " OR ".join(f"typeof({column}) IN ('blob', 'real')" for column in columns)
    listed = f"{', '.join(columns)}, {odd}"

    def read(conn: sqlite3.Connection, sql: str, params: Sequence[object]) -> list:
        try:
            rows = rows_in_one_step(conn, listed, f"({sql})", params)
            if any(row[-1] for row in rows):
                raise _NotExact
        except (_NotExact, conn.Error, ValueError) as why:
            return _row_by_row(conn, sql, params, why)
        return [dict(zip(columns, row)) for row in rows]

    return read


class PackedRows:
    """A reader of rows that hold a REAL, a vector or both beside text, integers and NULL.

    ``None`` stands for a column the rows do not have. *by_rowid* is for a SELECT of one
    table that has a WHERE clause and nothing after it.
    """

    def __init__(
        self,
        *columns: str,
        real: str | None = None,
        vector: str | None = None,
        by_rowid: bool = False,
    ) -> None:
        self._columns = columns
        self._by_rowid = by_rowid
        self._real = None if real is None else columns.index(real)
        self._vector = None if vector is None else columns.index(vector)
        parts = f"CAST({real} * {_PARTS}.0 AS INTEGER)"
        listed = [
            parts if name == real else f"length({name})" if name == vector else name
            for name in columns
        ]
        odd = [
            f"typeof({name}) IN ('blob', 'real')" for name in columns if name not in (real, vector)
        ]
        joined = "NULL"
        if real is not None:
            odd.append(f"typeof({real}) NOT IN ('real', 'null') OR {real} <> {parts} / {_PARTS}.0")
        if vector is not None:
            odd.append(f"typeof({vector}) NOT IN ('blob', 'null')")
            # A join reads a BLOB as text of the database's encoding, which keeps its
            # bytes only when that is UTF-8.
            odd.append("CAST('a' AS BLOB) <> X'61'")
            joined = f"CAST(group_concat({vector}, '') AS BLOB)"
        self._packed = (
            f"SELECT json_group_array(json_array({', '.join(listed)})), {joined}, "
            f"total({' OR '.join(odd)}), max(at_row)"
        )

    def __call__(
        self,
        conn: sqlite3.Connection,
        sql: str,
        params: Sequence[object],
        collect: Collect = list,
    ) -> list[dict[str, Any]]:
        """The rows, as *collect* makes a list of them.

        *collect* gets one row at a time and may take it apart, so a large population never
        exists twice. It is called again, with every row, when a later step holds a value
        that does not come over unchanged.
        """
        try:
            with closing(self._in_steps(conn, sql, params)) as rows:
                return collect(rows)
        except (_NotExact, conn.Error, ValueError, OverflowError) as why:
            return _row_by_row(conn, sql, params, why, collect)

    def _step(self, sql: str) -> str:
        """One step of *sql*. Two more parameters say where it starts and how long it is."""
        if self._by_rowid:
            head, _, condition = sql.partition(" WHERE ")
            rows = (
                f"SELECT rowid AS at_row, {head.removeprefix('SELECT ')} "
                f"WHERE ({condition}) AND rowid >= ? ORDER BY rowid LIMIT ?"
            )
        else:
            rows = f"SELECT *, NULL AS at_row FROM ({sql}) LIMIT ?, ?"
        return f"{self._packed} FROM ({rows})"

    def _in_steps(
        self, conn: sqlite3.Connection, sql: str, params: Sequence[object]
    ) -> Generator[dict[str, Any], None, None]:
        step = self._step(sql)
        size = min(STEP_ROWS, ROWID_STEP_ROWS) if self._by_rowid else STEP_ROWS
        start = _FIRST_ROWID if self._by_rowid else 0
        own = not conn.in_transaction
        if own:
            conn.execute("BEGIN")
        try:
            while True:
                with closing(conn.execute(step, (*params, start, size))) as cursor:
                    *packed, last = cursor.fetchone()
                count = yield from self._unpacked(*packed)
                if self._by_rowid and not count and start == _FIRST_ROWID:
                    # No row, or a view: some builds of SQLite read a view's rowid as NULL.
                    raise _NotExact
                if count < size:
                    return
                start = last + 1 if self._by_rowid else start + size
        finally:
            if own:
                rollback_if_open(conn)

    def _unpacked(
        self, listed: str, joined: bytes | None, odd: float
    ) -> Generator[dict[str, Any], None, int]:
        """The rows of one step. Returns how many there are."""
        rows = json.loads(listed)
        joined = joined or b""
        sizes = 0 if self._vector is None else sum(row[self._vector] or 0 for row in rows)
        if odd or sizes != len(joined):
            raise _NotExact
        at = 0
        for row in rows:
            if self._real is not None and row[self._real] is not None:
                row[self._real] /= _PARTS
            if self._vector is not None and (size := row[self._vector]) is not None:
                row[self._vector] = joined[at : at + size]
                at += size
            yield dict(zip(self._columns, row))
        return len(rows)


def _row_by_row(
    conn: sqlite3.Connection,
    sql: str,
    params: Sequence[object],
    why: Exception,
    collect: Collect = list,
) -> list[dict[str, Any]]:
    """The rows one by one, because of *why*; raises it again when it is an interrupt."""
    if str(why) == "interrupted":
        raise why
    with closing(conn.execute(sql, params)) as cursor:
        return collect(dict(row) for row in cursor)
