"""Keep a per-session table in gatewayd bounded without dropping a live session.

The rule the gateway's own binding cache keeps (``claim._evict_dead_bindings_over_cap``):
past the bound, only entries whose runtime process is gone are dropped; when every
entry is live they are all kept, and the overflow is logged once per table. Live
entries are kept up to :data:`HARD_CEILING`; past it the oldest goes, live or not.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import OrderedDict
from typing import Any, Callable, ContextManager, Iterable, Optional

from kiro_crew import platform_compat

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
#: The passes whose probe is on a worker thread, held so none is collected mid-way.
_PASSES: "set[asyncio.Future[None]]" = set()

#: A runtime process, as (pid, start id).
Runtime = tuple[int, Optional[str]]


def runtime_gone(pid: int, start_id: Optional[str]) -> bool:
    """Whether runtime *pid* exited, or the number now names another process."""
    if pid <= 1 or not platform_compat.pid_exists(pid):
        return True
    current = platform_compat.get_process_start_id(pid)
    return start_id is not None and current is not None and current != start_id


def gone_among(runtimes: Iterable[Runtime]) -> set[Runtime]:
    """The (pid, start id) pairs of *runtimes* that are gone, each probed once."""
    return {ident for ident in set(runtimes) if runtime_gone(*ident)}


def drop_gone_over(
    table: "OrderedDict[str, Any]",
    bound: int,
    runtime: Callable[[Any], Runtime],
    name: str,
    *,
    guard: Optional[ContextManager[Any]] = None,
    dropped_later: Optional[Callable[[int], None]] = None,
) -> int:
    """Drop the oldest entries whose runtime is gone while *table* is over *bound*.

    *runtime* names an entry's (pid, start id). Returns how many were dropped by now. On
    an event loop the processes are probed on a worker thread, since the loop answers
    every session's calls: the entries go when it is back, under *guard* (the lock the
    caller holds now), and *dropped_later* is told how many. A pass that leaves the
    table over *bound* (every runtime live) is not run again until the table has
    doubled, so a write costs O(1) amortized.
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
    seen = {key: runtime(value) for key, value in table.items()}

    def drop(gone: set[Runtime]) -> int:
        count = 0
        for key, ident in seen.items():
            if len(table) <= bound:
                break
            # Written again since *seen*: judged by its next pass, not by this one.
            if ident in gone and key in table and runtime(table[key]) == ident:
                del table[key]
                count += 1
        _settle(table, bound, name)
        return count

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return dropped + drop(gone_among(seen.values()))
    _NEXT_PASS[name] = 2 * len(table)  # one pass at a time; ``drop`` sets it again

    async def probe_then_drop() -> None:
        gone = await asyncio.to_thread(gone_among, set(seen.values()))
        with guard or contextlib.nullcontext():
            count = drop(gone)
            if dropped_later is not None:
                dropped_later(count)

    task = asyncio.ensure_future(probe_then_drop())
    _PASSES.add(task)
    task.add_done_callback(_PASSES.discard)
    return dropped


def _settle(table: "OrderedDict[str, Any]", bound: int, name: str) -> None:
    """After a pass: when the next one runs, and one line if every runtime is live."""
    if len(table) <= bound:
        _NEXT_PASS.pop(name, None)
        return
    _NEXT_PASS[name] = 2 * len(table)
    if name not in _OVER_LOGGED:
        _OVER_LOGGED.add(name)
        logger.warning(
            "%s: %d entries, every runtime live, over its bound of %d; all are kept",
            name,
            len(table),
            bound,
        )
