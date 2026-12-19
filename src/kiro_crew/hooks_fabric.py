"""The Runtime Fabric's ``mcp-not-given`` refusal and path anchor in the tool gate (on only).

Main's gate table (``hooks.GATE_TIERS``) has no such row. With the switch on,
``hooks._tier_spec_parent_limits`` calls :func:`mcp_not_given` where it would answer
``None``, so the refusal runs at the same place in the order the fabric's own row had
(after ``spec-parent-limits``, before every grant), with the same kind
(``deny_policy``) and stamped with the same tier name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.hooks import GateFacts, GateTier, ToolHookResult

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


# The two path tiers below run main's tier first (``hooks._rule_sensitive_path``,
# ``hooks._tier_param_paths``: the facade names, so a patch of ``hooks.<name>`` reaches
# them) and keep its refusal. Only when main allows does a KAS built-in's path get a
# second check, against the session's own folder (``ToolCall.path_base_dir``), so the
# anchor adds refusals and never drops one of main's.


def rule_sensitive_path(facts: GateFacts, target: str) -> str | None:
    """Main's ``_rule_sensitive_path``, then the same target at ``path_base_dir``."""
    from kiro_crew import hooks

    reason = hooks._rule_sensitive_path(facts, target)
    base = facts.call.path_base_dir
    if reason or not base:
        return reason
    # Main's exemptions, so the anchored check skips what main's rule never judges.
    if target in (facts.exempt_command, facts.exempt_identity) or (
        target == facts.judged_normalized and facts.call.names_fetch_url(target)
    ):
        return None
    return hooks.sensitive_path_refusal(target, base)


def tier_param_paths(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """Main's ``_tier_param_paths``, then each argument path at ``path_base_dir``."""
    from kiro_crew import hooks

    verdict = hooks._tier_param_paths(facts, tier)
    base = facts.call.path_base_dir
    if verdict is not None or not base or not facts.call.raw_params:
        return verdict
    # Main allowed, so its walk was complete (a truncated one is main's deny above).
    for real_path in hooks.target_paths(facts.call.raw_params):
        reason = hooks.sensitive_path_refusal(real_path, base)
        if reason:
            return hooks.ToolHookResult.deny(reason)
    return None
