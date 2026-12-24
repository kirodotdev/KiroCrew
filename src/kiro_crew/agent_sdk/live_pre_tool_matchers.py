"""The PreToolUse hooks a running KAS session's calls meet, as they stand now."""

from __future__ import annotations


def live_pre_tool_matchers(
    provider: object,
    agent_id: str,
    session_key: str,
    *,
    project_hooks: bool = True,
    store_hooks: bool = True,
) -> tuple[str, ...]:
    """The matchers of the hooks *provider*'s session meets under *agent_id*. Blocking.

    Fails toward gating, as ``kas_agents.pre_tool_hook_matchers`` does; a spec that
    exists and cannot be read raises.
    """
    # circular import: the ACP layer imports the config loader, which sits below
    # this package, and ``spec_hooks`` calls this module.
    from kiro_crew.acp.kas_agents import pre_tool_hook_matchers
    from kiro_crew.agent_sdk import spec_hooks

    # A built-in mode with no spec: only the Hooks page's hooks count.
    checkout = spec_hooks.kas_hook_checkout(provider) if project_hooks else None
    spec = spec_hooks._agent_spec(
        agent_id,
        None,
        session_key,
        kas_checkout=checkout,
        kas_folder=spec_hooks.kas_session_folder(provider),
    )
    return pre_tool_hook_matchers(
        agent_id, spec, session_key=session_key, checkout=checkout, store_hooks=store_hooks
    )


__all__ = ["live_pre_tool_matchers"]
