"""When the eager folder folds a slot fold nobody subscribes to. Loads only on.

While no open dashboard tab watches a board, the tab's exporter subscribes to none and the
folder skips every cell no other subscriber wants. Somebody reads the cell later, or the
next process does, so some of those cells are folded all the same:

* One with nothing to go on from, at the first entry that moves it. Its first fold reads
  the whole log, and a gateway starts a child process for that once the log has a
  savepoint's worth of records (:mod:`~kiro_crew.crew_log.slot_backfill_child`). What every
  session's opener moves waits in a session that another one created (:data:`_SHORT`).
* A held one, at an entry that moves it once its next savepoint is due. Such entries then
  leave less than one read's budget (:data:`~kiro_crew.crew_log.read_budget.K`) of records
  to whoever goes on from it.

An entry that does not move a held cell is left to the cell's next reader, as with a tab
open.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Final

from kiro_crew.config.paths import data_home
from kiro_crew.crew_log import projection_slot_memo as memos
from kiro_crew.crew_log import projection_workers
from kiro_crew.crew_log.fabric_store_units import listed_unit
from kiro_crew.crew_log.projection_catalogue import (
    WORKER_FOLD_NAME,
    WORKERS_FOLD_NAME,
    WORKSTREAMS_FOLD_NAME,
)
from kiro_crew.crew_log.read_budget import K
from kiro_crew.crew_log.store import session_units_for_slot

if TYPE_CHECKING:
    from kiro_crew.crew_log.projection_slot_memo import _SlotMemo

#: What every session's opener moves: ``workstreams``, and a worker's own cell, which its
#: creator's ``workers`` board reads.
_OPENED: Final[frozenset[str]] = frozenset({WORKSTREAMS_FOLD_NAME, WORKER_FOLD_NAME})
#: How long the one log of a session that another one created gets before the first fold of
#: those two: a shorter one costs neither. A chat nobody created does not wait. A Bot's own
#: chat is one, and its cards read only what is held.
_SHORT: Final[int] = K // 2

#: Whether no open tab watches a board, as the exporter last said. Beside a tab that does, a
#: cell nobody subscribes to is left to its reader.
_unwatched: "bool | None" = None


def set_unwatched(unwatched: bool) -> None:
    """Take the exporter's word on whether no open tab watches a board."""
    global _unwatched
    _unwatched = unwatched


def owed(
    cells: "Collection[tuple[str, str]]", newest: "Mapping[str, int]", closed: "Mapping[str, int]"
) -> "list[tuple[str, str]]":
    """The cells one batch has folded although nobody subscribes to them.

    *cells* are those its entries move, *newest* is each woken unit's newest seq and *closed*
    the seq of each closer. A worker's own cell is owed for itself, not as a part of its
    creator's board: a cold part costs the board a child process by the length of the
    creator's log.
    """
    if not _unwatched:
        return []
    from kiro_crew.crew_log import eager

    asked = dict.fromkeys(cell for cell in cells if _skipped(*cell))
    if not asked and not any(_SHORT <= seq < K for seq in newest.values()):
        return []
    woken: "dict[str, list[tuple[str, int]]]" = {}
    for unit, seq in newest.items():
        slot = eager._slot_of(unit)
        woken.setdefault(slot, []).append((unit, seq))
        # Any entry asks for the first fold of what the opener moved, not only one that
        # moves it again: that can be a whole turn away, and the log long by then. From K
        # records on only such a one does.
        due = _SHORT <= seq < K
        # A closer with nothing after it has just had the slot's boards dropped.
        if slot and due and closed.get(unit, 0) < seq:
            asked.setdefault((slot, WORKSTREAMS_FOLD_NAME))
        creator = eager._creator_slot(slot)
        if creator and (due or (creator, WORKERS_FOLD_NAME) in asked):
            asked.setdefault((slot, WORKER_FOLD_NAME))
    return [cell for cell in asked if _skipped(*cell) and _is_owed(*cell, woken.get(cell[0], ()))]


def _skipped(slot: str, name: str) -> bool:
    """Whether the folder leaves *slot*'s *name* out because nobody subscribes to it."""
    from kiro_crew.crew_log import eager

    return not eager._slot_fold_wanted(slot, name) and not memos.slot_fold_over_ceiling(slot, name)


def _is_owed(slot: str, name: str, woken: "Collection[tuple[str, int]]") -> bool:
    """Whether *slot*'s *name* is folded now, *woken* being the slot's own units that grew."""
    from kiro_crew.crew_log import eager

    if not woken:
        return False
    if name == WORKER_FOLD_NAME and projection_workers._let_go(slot):
        # A worker let go is read over every unit it ran under.
        return True
    with memos._slot_memo_guard:
        held = memos._slot_memos.get((str(data_home()), slot, name))
    for unit, seq in woken:
        if held is not None:
            # A held cell goes on in its newest unit only.
            if held.units[-1:] != (unit,) or seq >= _due(held):
                return True
        elif (
            name not in _OPENED
            or seq >= _SHORT
            or not eager._creator_slot(slot)
            or _units_of(slot, unit) != (unit,)
        ):
            return True
    return False


def _due(held: "_SlotMemo") -> int:
    """The newest unit's seq at which *held*'s next savepoint is written."""
    due = held.saved + K - sum(mark.last_seq for mark in held.marks[:-1])
    # One that could not be written is not tried again at every entry.
    return due if held.reached < due else held.reached + K


def _units_of(slot: str, unit: str) -> "tuple[str, ...]":
    """*slot*'s units, *unit* among them. One created after the listing that proved *unit*
    can be missing: its own first entry asks again."""
    listed = listed_unit(unit)
    return session_units_for_slot(slot) if listed is None else listed[1]
