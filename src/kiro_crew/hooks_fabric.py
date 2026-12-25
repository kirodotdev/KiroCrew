"""The Runtime Fabric's ``mcp-not-given`` refusal in the tool gate (on only).

Main's gate table (``hooks.GATE_TIERS``) has no such row. With the switch on,
``hooks._tier_spec_parent_limits`` calls :func:`mcp_not_given` where it would answer
``None``, so the refusal runs at the same place in the order the fabric's own row had
(after ``spec-parent-limits``, before every grant), with the same kind
(``deny_policy``) and stamped with the same tier name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.hooks import GateFacts, ToolHookResult

#: The tier name a refusal here is stamped with (what the gate's own row was called).
TIER = "mcp-not-given"


def mcp_not_given(facts: GateFacts) -> ToolHookResult | None:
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
    if not reason:
        return None
    verdict = ToolHookResult.deny_policy(reason)
    verdict.tier = TIER
    return verdict
