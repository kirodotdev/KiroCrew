"""Request-scoped economy for Crew's explicit tool-free utility agent.

The host owns the deadline and cancellation. No timeout guesses, new provider
calls, stored preference edits, or changes to foreground/knowledge routing.
"""
from __future__ import annotations

from typing import Any

from ..providers.wire_contracts import reasoning_off_contract
from .reasoning_control import effort_is_active, resolve_effort_level
from ..diagnostics.utility_purpose import ECONOMY


def background_round_controls(
    session: Any, model: Any, transport: str, thinking: str, effort: str,
    *, role: str, provider: Any = None,
) -> tuple[str, str, str]:
    """Return effective thinking, effort, and content-free policy attribution.

    Require both the actual Crew agent projection and the current workload.
    Do not apply on prompt keywords, a background-looking path, or a model name.
    Preserve explicit settings and fixed reasoning contracts. A declared Off
    switch alone is insufficient: the installed encoder must express it.
    """
    agent = getattr(session, "agent", None)
    if (role != "lead" or getattr(session, "active_workload", "chat") != "background"
            or getattr(agent, "agent_id", "") != "kirocrew-lite"
            or not getattr(agent, "explicit_zero_tools", False)
            or getattr(agent, "allowed_tools", ())):
        return thinking, effort, ""
    options = getattr(session, "host_options", None)
    if getattr(options, "confirmed", False) and getattr(options, "attribution_channel", "") == "consolidation":
        return thinking, effort, "memory_consolidation_preserved"
    purpose = getattr(session, "active_utility_purpose", "")
    # Unidentified legacy sessions retain existing behavior. Positively known
    # summaries, memory-adjacent and structured work retain their own strategy.
    if purpose and purpose not in ECONOMY:
        return thinking, effort, "utility_task_strategy_preserved"
    if not transport:
        return thinking, effort, "transport_unknown"
    preference = getattr(model, "thinking_preference", "auto")
    if (preference != "auto" or getattr(session, "thinking_user_set", False)
            or getattr(session, "effort_user_set", False)):
        return thinking, effort, "explicit_controls_preserved"
    if getattr(model, "reasoning_mode", "") == "fixed":
        return thinking, effort, "fixed_contract_preserved"
    # An installed wire mapping is necessary, but does not prove live endpoint
    # entitlement. Use the same model contract as the normal execution layer.
    off = reasoning_off_contract(transport, model, provider=provider)
    if off.state == "encodable":
        thinking = "off"
        if not effort_is_active(model, thinking):
            return thinking, "", "utility_thinking_off"
        # Some providers expose independent effort even while thinking is off.
        lowest = resolve_effort_level(model, strategy="lowest", effective_thinking=thinking)
        return thinking, lowest or effort, "utility_thinking_off"
    lowest = resolve_effort_level(model, strategy="lowest", effective_thinking=thinking)
    if lowest:
        return thinking, lowest, "utility_lowest_declared_effort"
    return thinking, effort, "utility_provider_default_preserved"
