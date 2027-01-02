"""The runtime fabric's side of :mod:`kiro_crew.acp.kas_hook_coverage` (fabric only).

What a PreToolUse hook covers follows from the tools each MCP server lists, and a chat works
it out once, as it begins. A start of the gateway knows no server's tools until it has asked
each one, and it lets a person's first word go first (``dashboard.cautious_boot_fabric``). So
a chat begun before that reads the stored lists where a wrong name does no harm
(:func:`known_tool_names`).

With the switch off nothing here is read: every call matches afresh, over the live lists alone.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from kiro_crew import mcp_tool_names_store
from kiro_crew.acp.kas_hook_coverage import _MCP_PREFIX, _cached_tool_names


def known_tool_names(server: str) -> list[str] | None:
    """*server*'s tools as it listed them since this start, else as its last probe before did.

    For a reader that judges each name by the owner's own rules, or that a wrong name costs
    nothing: the agent's file tools can write the stored list. So no hook's ask is narrowed by
    it: ``withhold_hook_gated_auto_approval`` reads the live list alone.
    """
    return _cached_tool_names(server) or mcp_tool_names_store.remembered_tool_names(server) or None


#: :func:`held_grants` answers by the digest of (allow rules, held rules, candidates).
_HELD_GRANTS: dict[bytes, tuple[str, ...]] = {}
#: Distinct rule sets one gateway sees are a few per agent; the oldest goes first.
_HELD_GRANTS_MAX = 256
#: The most characters one kept answer holds: a longer one is matched afresh each time.
_HELD_GRANT_MAX_CHARS = 65_536


def held_grants(before: list[Any], after: list[Any], candidates: set[str]) -> list[str]:
    """The grants *before* auto-approves and *after* does not, kept per rule set.

    Every chat on one agent asks with the same rules and tools; matching each
    candidate against both rule lists was 4% of the gateway's held GIL at 100
    chats. The answer is a function of the two rule lists and the candidates
    alone, so it is kept under exactly those (the SHA-256 of their canonical JSON,
    so a large catalog costs a row no more than a small one), never by object.
    """
    from kiro_crew.acp.batch_guard import _auto_approved

    key: bytes | None
    try:
        asked = json.dumps([before, after, sorted(candidates)], sort_keys=True, default=str)
        key = hashlib.sha256(asked.encode("utf-8", "surrogatepass")).digest()
    except (TypeError, ValueError):
        key = None
    # One read: a start on another thread may evict the row between two.
    kept = _HELD_GRANTS.get(key) if key is not None else None
    if kept is not None:
        return list(kept)
    granted = sorted(
        f"{_MCP_PREFIX}{resource}"
        for resource in candidates
        if _auto_approved(before, resource) and not _auto_approved(after, resource)
    )
    if key is not None and sum(map(len, granted)) <= _HELD_GRANT_MAX_CHARS:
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
