"""The Runtime Fabric's ``mcp-not-given`` refusal in the tool gate (on only).

Main's gate table (``hooks.GATE_TIERS``) has no such row. With the switch on,
``HookManager.judge`` walks :func:`with_fabric_tiers` of it: main's rows in main's
order, with this one after the last refusal and before the first grant.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.hooks import GateFacts, GateTier, ToolHookResult

#: The row's name, which the gate stamps on a refusal here.
TIER = "mcp-not-given"


def with_fabric_tiers(tiers: tuple[GateTier, ...]) -> tuple[GateTier, ...]:
    """*tiers* with the ``mcp-not-given`` row before its first grant."""
    from kiro_crew.hooks import GateTier

    at = next((i for i, tier in enumerate(tiers) if tier.kind == "grant"), len(tiers))
    return (*tiers[:at], GateTier(TIER, "deny_policy", mcp_not_given), *tiers[at:])


def mcp_not_given(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """A call to an MCP server the session's ``mcp_servers`` selection withholds.

    The conditions live in :func:`kiro_crew.worker_mcp_selection.gate_refusal`, which
    reads the session's execution record, so only a call naming a server pays for it.
    The server is the ``_meta.kiro`` identity, verified or not, else a
    ``mcp__<server>__<tool>`` title: like ``mcp-auto-deny``, it only refuses.
    """
    from kiro_crew import worker_mcp_selection
    from kiro_crew.hooks import ToolHookResult, mcp_title_to_ref

    if facts.call.mcp_server:
        server = facts.call.mcp_server
    elif facts.normalized.startswith("mcp__"):
        server = mcp_title_to_ref(facts.normalized).partition("/")[0].removeprefix("@")
    else:
        return None
    reason = worker_mcp_selection.gate_refusal(facts.session_key, server)
    return ToolHookResult.deny_policy(reason) if reason else None
