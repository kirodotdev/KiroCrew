"""The two looks of Computer Use go to Crew's gate without the engine's own safety check.

On a process started for Approve for me (``kas_approve_for_me``), KAS judges each call that
no rule settles, which takes about one second. ``computer_get_state`` and
``computer_list_apps`` only read, so each entry gets an exact ``ask`` for them. It outranks
the ``evaluate`` Approve for me adds, and an ``allow`` too: the engine sends the look's
``session/request_permission`` at once, and Crew's gate decides it, with its deny rules, the
app lists, ``hooks.confirm_tools`` and the audit row.

Never an ``allow``: the engine would run the look with no request, so the gate would not see
it. Never a pattern: the tools that act would skip the check too. Which tools are named is
the owner's decision (``docs/decisions``).
"""

from __future__ import annotations

from typing import Any

from kiro_crew.computer_use.types_tools import TOOL_GET_STATE, TOOL_LIST_APPS
from kiro_crew.platform.governance import CU_MCP_SERVER

#: The KAS ``mcp`` resources of the two looks.
LOOKS = (f"{CU_MCP_SERVER}/{TOOL_GET_STATE}", f"{CU_MCP_SERVER}/{TOOL_LIST_APPS}")


def _reaches_computer_use(entry: dict[str, Any], session_servers: object) -> bool:
    """Whether *entry*'s agent can call the Computer Use server: it is in the session's
    ``mcpServers`` array, which reaches every agent, or in the entry's own block."""
    own = entry.get("mcpServers")
    if isinstance(own, dict) and CU_MCP_SERVER in own:
        return True
    sent = session_servers if isinstance(session_servers, list) else []
    return any(isinstance(server, dict) and server.get("name") == CU_MCP_SERVER for server in sent)


def with_look_asks(entry: dict[str, Any], session_servers: object) -> dict[str, Any]:
    """*entry* with an exact ``ask`` for the looks after its own rules, where its agent can
    call the Computer Use server (*session_servers* is the request's ``mcpServers``).

    A look that an own ``ask`` or ``deny`` covers is left out: that rule brings it to Crew's
    gate already, or refuses it. An own ``allow`` stays as it is, for the other tools it
    covers, with the ``ask`` beside it: alone it would run the look with no request, and
    Crew would neither decide it nor write its audit row. A copy; *entry* is not changed.
    """
    if not _reaches_computer_use(entry, session_servers):
        return entry
    from kiro_crew.acp.kas_permissions import _chunked_rules
    from kiro_crew.acp.kas_skill_scope import rule_covers

    own = entry.get("permissions")
    block = dict(own) if isinstance(own, dict) else {}
    rules = block.get("rules")
    kept: list[Any] = rules if isinstance(rules, list) else []
    strict = [r for r in kept if isinstance(r, dict) and r.get("effect") in ("ask", "deny")]
    asks = [look for look in LOOKS if not any(rule_covers(rule, "mcp", look) for rule in strict)]
    block["rules"] = [*kept, *_chunked_rules("mcp", "ask", asks)]
    return {**entry, "permissions": block}
