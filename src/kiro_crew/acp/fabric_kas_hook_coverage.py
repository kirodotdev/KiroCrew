"""The runtime fabric's answer cache for :func:`kiro_crew.acp.kas_hook_coverage.hook_held_grants`.

Fabric-only: ``hook_held_grants`` reaches it from its switch branch; with the switch
off every call matches afresh, as on main.
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew.acp.kas_hook_coverage import _MCP_PREFIX

#: :func:`held_grants` answers by (allow rules, held rules, candidates).
_HELD_GRANTS: dict[tuple[str, str, tuple[str, ...]], tuple[str, ...]] = {}
#: Distinct rule sets one gateway sees are a few per agent; the oldest goes first.
_HELD_GRANTS_MAX = 256


def held_grants(before: list[Any], after: list[Any], candidates: set[str]) -> list[str]:
    """The grants *before* auto-approves and *after* does not, kept per rule set.

    Every chat on one agent asks with the same rules and tools; matching each
    candidate against both rule lists was 4% of the gateway's held GIL at 100
    chats. The answer is a function of the two rule lists and the candidates
    alone, so it is kept under exactly those (canonical JSON), never by object.
    """
    from kiro_crew.acp.batch_guard import _auto_approved

    key: tuple[str, str, tuple[str, ...]] | None
    try:
        key = (
            json.dumps(before, sort_keys=True, default=str),
            json.dumps(after, sort_keys=True, default=str),
            tuple(sorted(candidates)),
        )
    except (TypeError, ValueError):
        key = None
    if key is not None and key in _HELD_GRANTS:
        return list(_HELD_GRANTS[key])
    granted = sorted(
        f"{_MCP_PREFIX}{resource}"
        for resource in candidates
        if _auto_approved(before, resource) and not _auto_approved(after, resource)
    )
    if key is not None:
        while len(_HELD_GRANTS) >= _HELD_GRANTS_MAX:
            # A start on another thread may have evicted this oldest key first, and
            # stored its own: evict again. Each pass that is not raced removes a row,
            # so the loop ends once the other starts stop.
            try:
                del _HELD_GRANTS[next(iter(_HELD_GRANTS))]
            except (KeyError, RuntimeError, StopIteration):
                pass
        _HELD_GRANTS[key] = tuple(granted)
    return granted
