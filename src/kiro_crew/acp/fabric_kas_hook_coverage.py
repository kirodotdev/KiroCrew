"""The runtime fabric's side of :mod:`kiro_crew.acp.kas_hook_coverage` (fabric only).

What a PreToolUse hook covers follows from the tools each MCP server lists, and a chat works
it out once, as it begins. A start of the gateway knows no server's tools until it has asked
each one, and it lets a person's first word go first (``dashboard.cautious_boot_fabric``). So
a chat begun before that reads the stored lists where a wrong name does no harm
(:func:`known_tool_names`), and a start whose hooks or deny rules need the live ones waits for
them (:func:`a_rule_reads_tool_lists`).

With the switch off nothing here is read: every call matches afresh, over the live lists alone.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterator
from itertools import chain
from typing import Any

from kiro_crew import mcp_tool_names_store
from kiro_crew import project_hooks_consent as consent
from kiro_crew.acp.kas_hook_coverage import (
    _MCP_PREFIX,
    _cached_tool_names,
    hook_gated_capabilities,
)

logger = logging.getLogger(__name__)


def known_tool_names(server: str) -> list[str] | None:
    """*server*'s tools as it listed them since this start, else as its last probe before did.

    For a reader that judges each name by the owner's own rules, or that a wrong name costs
    nothing: the agent's file tools can write the stored list. So no hook's ask is narrowed by
    it: ``withhold_hook_gated_auto_approval`` reads the live list alone.
    """
    return _cached_tool_names(server) or mcp_tool_names_store.remembered_tool_names(server) or None


def a_rule_reads_tool_lists() -> bool:
    """Whether a hook or a deny rule holds back more than it names until its server lists its tools.

    A hook on one MCP tool (``@server/tool``, or the tool's bare name) asks on that tool alone
    once the server listed it, and before that on the whole server, or on everything. A
    ``hooks.auto_deny_tools`` rule on one tool withholds an agent's grant of the whole server,
    and only the list tells which other tools keep a grant of their own
    (``operator_deny_grants.sibling_tool_grants``). A chat keeps the rules it began with, and
    each call they hold back can be a card.

    The matchers are the Hooks page's, the user's hook files', every user-level agent file's
    and those of each project folder whose own hooks run: the folders Crew recorded as on, and
    the Bots' workspaces, which kiro-cli's trust alone may turn on. The stored lists only tell
    which servers there are and whether a matcher names a tool.
    ``True`` too when they cannot be read: such a start waits. BLOCKING.
    """
    from kiro_crew.acp.kas_agents import pre_tool_hook_matchers
    from kiro_crew.agent import declares_pre_tool_use_hook
    from kiro_crew.agent_discovery import parsed_agent_specs
    from kiro_crew.config import KiroCrewConfig, live
    from kiro_crew.config.loader_locations import usable_workspace_dir_from_entry
    from kiro_crew.platform.governance import withheld_by_auto_deny_tools
    from kiro_crew.platform.tool_names import expand_kiro_cli_allowed_tools

    try:
        stored = mcp_tool_names_store._load()
        withheld = {ref for ref in map("@{}".format, stored) if withheld_by_auto_deny_tools(ref)}
        folders = {f for f, v in consent._load().get("folders", {}).items() if v == consent.ON}
        spaces = (live.snapshot() or KiroCrewConfig.load()).workspaces
        folders |= {str(usable_workspace_dir_from_entry(w, n)) for n, w in spaces.items()}
        matchers = {m for f in (None, *folders) for m in pre_tool_hook_matchers("", {}, checkout=f)}
        for spec, _path in parsed_agent_specs(operation="hook_tool_lists", source="unknown"):
            granted = expand_kiro_cli_allowed_tools(
                spec.get("allowedTools") or [], spec.get("mcpServers")
            )
            if not withheld.isdisjoint(granted):
                return True
            if declares_pre_tool_use_hook(spec.get("hooks")):
                matchers.update(_written_matchers(spec["hooks"]))
        return any(
            hook_gated_capabilities([m], mcp_servers=stored, mcp_tool_names=stored.get)
            != hook_gated_capabilities([m], mcp_servers=stored)
            for m in matchers
        )
    except Exception:  # noqa: BLE001 - waiting is what every start does with the switch off
        logger.warning(
            "the rules could not be read; the start waits for the MCP handshake", exc_info=True
        )
        return True


def _written_matchers(hooks: Any) -> Iterator[str]:
    """The matchers a spec's *hooks* field writes, in either of its two forms."""
    lists = hooks.values() if isinstance(hooks, dict) else [hooks]
    for entry in chain.from_iterable(entries for entries in lists if isinstance(entries, list)):
        if isinstance(entry, dict) and isinstance(entry.get("matcher"), str):
            yield entry["matcher"]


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
