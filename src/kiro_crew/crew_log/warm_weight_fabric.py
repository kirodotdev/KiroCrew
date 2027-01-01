"""What each table of warm folds weighs, as a running total. Loads only on.

A store into the session or the slot table evicts until the table fits its byte ceiling.
Adding up every cell for that costs more the more chats are open, at every store.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.crew_log import projection_session_memo as sessions
from kiro_crew.crew_log import projection_slot_memo as slots


class HeldWeight:
    """One table's total. Its caller holds the table's guard.

    Cells enter the table only through :meth:`keep`. Every other path (a closed session, a
    forgotten slot, a cell above the whole ceiling) takes cells out, so a table with as
    many cells as the last store left is the table that store left, and any other one is
    added up again.
    """

    def __init__(self) -> None:
        self._cells = 0
        self._bytes = 0

    def keep(self, table: "dict[Any, Any]", key: Any, memo: Any, ceiling: int) -> None:
        """Store *memo*, which alone fits *ceiling*, as the newest cell, then evict the
        oldest until the table fits it."""
        if len(table) != self._cells:
            self._bytes = sum(cell.weight for cell in table.values())
        replaced = table.pop(key, None)
        if replaced is not None:
            self._bytes -= replaced.weight
        table[key] = memo
        self._bytes += memo.weight
        while self._bytes > ceiling:
            self._bytes -= table.pop(next(iter(table))).weight
        self._cells = len(table)


_SESSIONS = HeldWeight()
_SLOTS = HeldWeight()


def keep_session_cell(key: "tuple[str, str]", memo: Any, ceiling: int) -> None:
    """``_remember_session_fold`` for a cell that fits *ceiling*."""
    with sessions._session_memo_guard:
        _SESSIONS.keep(sessions._session_memos, key, memo, ceiling)


def keep_slot_cell(key: "tuple[str, str, str]", memo: Any, ceiling: int) -> None:
    """``_remember_slot_fold`` for a cell that fits *ceiling*."""
    with slots._slot_memo_guard:
        slots._oversize_slot_cells.pop(key, None)
        _SLOTS.keep(slots._slot_memos, key, memo, ceiling)
