"""The ``work`` fold's charge with the runtime fabric on: Runtime Fabric only.

``projection_budget.slot_fold_cell_bytes`` calls :func:`work_opaque_bytes` after
reading the switch. With the fabric off each ``acceptance`` and ``artifacts`` value
the work fold keeps whole is charged ``MAX_ENTRY_BYTES`` (64 KiB), as on main. With it
on each is charged by its own serialized size, so a board of thousands of small
``acceptance`` maps is not charged 64 KiB per map: a ``work`` board with full
200-event tails on hundreds of items is still refused by the 256 MiB table, while a
4,000-item board of small reports fits.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from typing import Any
from weakref import WeakKeyDictionary

from kiro_crew.crew_log.schema import MAX_ENTRY_BYTES

#: Added to each whole-kept value's serialized size: a Python dict holds a few times
#: its JSON bytes, and a tiny map's fixed cost is larger than its text.
_OPAQUE_OVERHEAD_BYTES = 512
_OPAQUE_SIZE_FACTOR = 4


def _opaque_size(value: Any) -> int:
    try:
        raw = len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))
    except (TypeError, ValueError):
        return MAX_ENTRY_BYTES
    return _OPAQUE_OVERHEAD_BYTES + _OPAQUE_SIZE_FACTOR * raw


#: Per holder of a ``work`` state, each whole-kept value it held at its last charge with
#: that value's size, by ``id``. The value is kept beside its size, so its ``id`` names
#: nothing else meanwhile. A row goes with its holder, and each charge keeps only the
#: values the state still holds.
_SIZES: "WeakKeyDictionary[object, dict[int, tuple[Any, int]]]" = WeakKeyDictionary()


def work_opaque_bytes(state: Mapping[str, Any], owner: "object | None" = None) -> int:
    """What the ``work`` fold's whole-kept values weigh, each by its own size.

    The fold replaces such a value and never edits it (``projection_work._work_copy``),
    so for the same *owner* only the values that came since the last charge are
    serialized: a report costs its own, however many items the board holds.
    """
    known = {} if owner is None else _SIZES.get(owner, {})
    held: "dict[int, tuple[Any, int]]" = {}
    for value in _whole_kept(state):
        size = known.get(id(value))
        held[id(value)] = (value, _opaque_size(value)) if size is None else size
    if owner is not None:
        _SIZES[owner] = held
    return sum(size for _value, size in held.values())


def _whole_kept(state: Mapping[str, Any]) -> "Iterator[Any]":
    """Every non-empty ``acceptance`` and ``artifacts``, and every parked entry."""
    items = state.get("items")
    if isinstance(items, dict):
        for item in items.values():
            if isinstance(item, Mapping):
                yield from (item[key] for key in ("acceptance", "artifacts") if item.get(key))
    parked = state.get("parked")
    if isinstance(parked, dict):
        for held in parked.values():
            yield from held
