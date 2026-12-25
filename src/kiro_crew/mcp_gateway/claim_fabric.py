"""The runtime fabric's half of :mod:`kiro_crew.mcp_gateway.claim`.

Loaded only with the runtime fabric on; ``claim`` reads the switch and keeps
main's eviction loops and log lines when it is off.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Any, Callable

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import claim

logger = logging.getLogger("kiro_crew.mcp_gateway.claim")

#: Per table over the cap with every entry live, the size the next pass waits for.
_NEXT_PASS: dict[str, int] = {}


def _drop_dead_over_cap(
    table: "OrderedDict[str, Any]", name: str, pid_of: Callable[[Any], int]
) -> list[str]:
    """Past the cap drop the oldest entries whose runtime pid is gone; return their tokens.

    A pass that leaves *table* over the cap is not rerun until it doubles; logged once.
    One that ends at or under the cap forgets that mark and logs nothing.
    """
    if len(table) <= claim.MAX_SESSION_BINDINGS:
        _NEXT_PASS.pop(name, None)
        return []
    if len(table) <= _NEXT_PASS.get(name, 0):
        return []
    dropped: list[str] = []
    alive: dict[int, bool] = {}  # a shared engine is asked for once, not per session
    for token, kept in list(table.items()):
        if len(table) <= claim.MAX_SESSION_BINDINGS:
            break
        pid = pid_of(kept)
        if pid not in alive:
            alive[pid] = platform_compat.pid_exists(pid)
        if not alive[pid]:
            table.pop(token, None)
            dropped.append(token)
    if len(table) <= claim.MAX_SESSION_BINDINGS:  # the overflow ended: no mark, no line
        _NEXT_PASS.pop(name, None)
        return dropped
    if name not in _NEXT_PASS:
        logger.warning(
            "%s cache holds %d live sessions, over the %d backstop; " "not evicting a live session",
            name,
            len(table),
            claim.MAX_SESSION_BINDINGS,
        )
    _NEXT_PASS[name] = 2 * len(table)
    return dropped
