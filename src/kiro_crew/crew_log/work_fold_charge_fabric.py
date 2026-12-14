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
from collections.abc import Mapping
from typing import Any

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


def work_opaque_bytes(state: Mapping[str, Any]) -> int:
    """What the ``work`` fold's whole-kept values weigh, each by its own size."""
    total = 0
    items = state.get("items")
    if isinstance(items, dict):
        for item in items.values():
            if isinstance(item, Mapping):
                for key in ("acceptance", "artifacts"):
                    if item.get(key):
                        total += _opaque_size(item[key])
    parked = state.get("parked")
    if isinstance(parked, dict):
        for held in parked.values():
            total += _opaque_size(held)
    return total
