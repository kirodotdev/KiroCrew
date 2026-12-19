"""Keep a per-session table in gatewayd bounded without dropping a live session.

The rule the gateway's own binding cache keeps (``claim._evict_dead_bindings_over_cap``):
past the bound, only entries whose runtime process is gone are dropped; when every
entry is live they are all kept, and the overflow is logged once per table. Live
entries are kept up to :data:`HARD_CEILING`; past it the oldest goes, live or not.
With the runtime fabric off (``edition_locks.runtime_fabric_on``, the value gatewayd
inherits from the gateway that started it) no table holds more than its bound, as on
main: after the gone entries the oldest goes, live or not, and nothing is logged.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Any, Callable, Optional

from kiro_crew import platform_compat
from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)

#: Most entries a table keeps, live or not: past it the oldest is dropped, so no
#: sender can grow gatewayd's memory without bound (``http_front`` caps its grants
#: at the same number).
HARD_CEILING = 65_536
#: Tables whose overflow, and whose ceiling, was already logged.
_OVER_LOGGED: set[str] = set()
_CEILING_LOGGED: set[str] = set()
#: Per table, the size at which the next pass runs after one that kept every entry.
_NEXT_PASS: dict[str, int] = {}


def runtime_gone(pid: int, start_id: Optional[str]) -> bool:
    """Whether runtime *pid* exited, or the number now names another process."""
    if pid <= 1 or not platform_compat.pid_exists(pid):
        return True
    current = platform_compat.get_process_start_id(pid)
    return start_id is not None and current is not None and current != start_id


def drop_gone_over(
    table: "OrderedDict[str, Any]",
    bound: int,
    runtime: Callable[[Any], tuple[int, Optional[str]]],
    name: str,
) -> int:
    """Drop the oldest entries whose runtime is gone while *table* is over *bound*.

    *runtime* names an entry's (pid, start id). Returns how many were dropped.
    A pass that leaves the table over *bound* (every runtime live) is not run
    again until the table has doubled, so a write costs O(1) amortized.
    """
    dropped = 0
    while len(table) > HARD_CEILING:
        table.popitem(last=False)
        dropped += 1
        if name not in _CEILING_LOGGED:
            _CEILING_LOGGED.add(name)
            logger.warning(
                "%s: at its hard ceiling of %d entries; the oldest is dropped, live or not",
                name,
                HARD_CEILING,
            )
    if len(table) <= bound:
        _NEXT_PASS.pop(name, None)
        return dropped
    if len(table) <= _NEXT_PASS.get(name, 0):
        return dropped
    gone: dict[tuple[int, Optional[str]], bool] = {}  # one probe per runtime per pass
    for key, value in list(table.items()):
        if len(table) <= bound:
            return dropped
        ident = runtime(value)
        if ident not in gone:
            gone[ident] = runtime_gone(*ident)
        if gone[ident]:
            del table[key]
            dropped += 1
    if len(table) <= bound:
        return dropped
    if not runtime_fabric_on():
        # Off, main's bound: no table holds more than it, so the oldest goes, live or not.
        while len(table) > bound:
            table.popitem(last=False)
            dropped += 1
        return dropped
    _NEXT_PASS[name] = 2 * len(table)
    if name not in _OVER_LOGGED:
        _OVER_LOGGED.add(name)
        logger.warning(
            "%s: %d entries, every runtime live, over its bound of %d; all are kept",
            name,
            len(table),
            bound,
        )
    return dropped
