"""The ``work`` board's slot cell with the runtime fabric on: Runtime Fabric only.

An entry moves one item of a board that can hold thousands. Main's copier copies every
item for it, and main's charge counts every item after it. Here a board shares each item
the entry leaves alone with the board before it (:func:`board_fold`) and carries the two
totals its charge is made of (:func:`board_charge`), so both cost what the entry touched.
What an entry does to the board stays main's ``projection_work._work_step``.

Each ``acceptance``, ``artifacts`` and parked entry the fold keeps whole is charged by
its own serialized size, where main charges ``MAX_ENTRY_BYTES`` (64 KiB): a board of
thousands of small ``acceptance`` maps is not charged 64 KiB per map. A board with full
200-event tails on hundreds of items is still refused by the 256 MiB table, while a
4,000-item board of small reports fits.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any

from kiro_crew.crew_log import projection_work
from kiro_crew.crew_log.projection_catalogue import _Fold
from kiro_crew.crew_log.projection_registry import _FOLDS, _work_rows
from kiro_crew.crew_log.projection_values import _as_id, _rows_in
from kiro_crew.crew_log.schema import MAX_ENTRY_BYTES, Entry

#: Added to each whole-kept value's serialized size: a Python dict holds a few times
#: its JSON bytes, and a tiny map's fixed cost is larger than its text.
_WHOLE_OVERHEAD_BYTES = 512
_WHOLE_SIZE_FACTOR = 4

#: The containers ``_work_rows`` counts beside each item's event lines.
_COUNTED = ("items", "parked", "order", "closed", "tombstones", "wake_refs")


class Board(dict[str, Any]):
    """A ``work`` state carrying what its charge is made of.

    An item in it is never edited once the step that put it there has returned, so a
    later board can hold the same object.
    """

    __slots__ = ("event_rows", "whole_bytes")

    #: The event lines of every item, and what the values kept whole weigh.
    event_rows: int
    whole_bytes: int


def board_fold() -> _Fold:
    """The registry's ``work`` row, sharing between boards what an entry leaves alone."""
    return replace(_FOLDS["work"], start=_start, step=_step, copy_state=_share)


def board_charge(state: Mapping[str, Any]) -> tuple[int, int]:
    """*state*'s rows, as ``_work_rows`` counts them, and its whole-kept values' bytes."""
    if isinstance(state, Board):
        return state.event_rows + sum(_rows_in(state[key]) for key in _COUNTED), state.whole_bytes
    return _work_rows(state), _items_bytes(state) + _parked_bytes(state)


def _start() -> Board:
    return _weighed(projection_work._work_start())


def _share(state: dict[str, Any]) -> Board:
    """The copy :func:`_step` needs: the index containers, never an item.

    A state that is no :class:`Board` came off disk or out of a carry. It meets main's
    copier, which refuses one malformed below its top level: the savepoint readers rely
    on that to retire the file.
    """
    if not isinstance(state, Board):
        return _weighed(projection_work._work_copy(state))
    grown = Board(state)
    for key in ("items", "parked", "forgotten", "tombstones", "wake_refs"):
        grown[key] = dict(state[key])
    for key in ("order", "closed"):
        grown[key] = list(state[key])
    grown.event_rows, grown.whole_bytes = state.event_rows, state.whole_bytes
    return grown


def _step(state: dict[str, Any], entry: Entry) -> None:
    """``_work_step`` on a board that shares its items: the one the entry names, and the
    entries parked for it, are copied first. The totals move by what the step changed."""
    if not isinstance(state, Board):
        projection_work._work_step(state, entry)
        return
    items, closed = state["items"], state["closed"]
    named = _as_id(entry.data.get("item_id"))
    # A close can push the oldest closed items out of the window (``_work_settle``).
    leaving = closed[: max(0, len(closed) + 1 - projection_work.WORK_CLOSED_WINDOW)]
    before = {item_id: items.get(item_id) for item_id in (named, *leaving)}
    if (held := before[named]) is not None:
        items[named] = {**held, "events": list(held["events"])}
    if (waiting := state["parked"].get(named)) is not None:
        state["parked"][named] = list(waiting)
    projection_work._work_step(state, entry)
    if state["items"] is not items:
        _weigh(state)  # A new board under the slot: nothing of the earlier one is left.
        return
    for item_id, old in before.items():
        now = items.get(item_id)
        if now is not old:
            state.event_rows += _event_rows(now) - _event_rows(old)
            state.whole_bytes += _item_bytes(now, unlike=old) - _item_bytes(old, unlike=now)
    parked = state["parked"].get(named)
    if parked is None:
        state.whole_bytes -= _bytes(waiting or ())
    else:
        state.whole_bytes += _bytes(parked[len(waiting or ()) :])


def _weighed(state: dict[str, Any]) -> Board:
    board = Board(state)
    _weigh(board)
    return board


def _weigh(board: Board) -> None:
    board.event_rows = sum(_event_rows(item) for item in board["items"].values())
    board.whole_bytes = _items_bytes(board) + _parked_bytes(board)


def _event_rows(item: "Mapping[str, Any] | None") -> int:
    return 0 if item is None else _rows_in(item.get("events"))


def _items_bytes(state: Mapping[str, Any]) -> int:
    items = state.get("items")
    rows = items.values() if isinstance(items, dict) else ()
    return sum(_item_bytes(item) for item in rows if isinstance(item, Mapping))


def _parked_bytes(state: Mapping[str, Any]) -> int:
    parked = state.get("parked")
    return sum(map(_bytes, parked.values())) if isinstance(parked, dict) else 0


def _item_bytes(
    item: "Mapping[str, Any] | None", *, unlike: "Mapping[str, Any] | None" = None
) -> int:
    """What *item*'s whole-kept values weigh, leaving out each one *unlike* also holds.

    The fold replaces such a value and never edits it (``projection_work._work_copy``),
    so the same object weighs the same in both.
    """
    if item is None:
        return 0
    held = (item.get(key) for key in ("acceptance", "artifacts"))
    other = () if unlike is None else (unlike.get("acceptance"), unlike.get("artifacts"))
    return _bytes(value for value in held if value and not any(value is o for o in other))


def _bytes(values: Iterable[Any]) -> int:
    return sum(map(_whole_size, values))


def _whole_size(value: Any) -> int:
    try:
        raw = len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))
    except (TypeError, ValueError):
        return MAX_ENTRY_BYTES
    return _WHOLE_OVERHEAD_BYTES + _WHOLE_SIZE_FACTOR * raw
