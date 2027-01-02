"""The PreToolUse hooks one turn of an agent fires, run on one permission request.

A turn on a backend whose harness runs no hooks itself (KAS) fires, before any
approval path, the Hooks page's saved hooks, the agent's own spec hooks (a
turned-on folder agent's included) and the user's ``~/.kiro/hooks`` files
(:func:`~kiro_crew.agent_sdk.spec_hooks.turn_spec_hooks`). :func:`turn_pre_tool_block`
builds that set and the hooks' arguments from the session, the agent and the call,
so a caller that holds only those, such as a workflow step's gate
(``kas_workflows.policy.step_gate``), keeps no argument list of its own.
"""

from __future__ import annotations

import asyncio
from typing import Any

#: Why a call is refused when the agent it runs under is not known.
_NO_AGENT_REFUSAL = "no agent is known for this call, so its PreToolUse hooks cannot be read"


def _joined(first: list[Any], second: list[Any]) -> list[Any]:
    """*first*, then each hook of *second* that *first* does not hold, for one fire.

    A hook is held when its ``(event, command, matcher)``, the command in either
    form an agent file's hook is written in (``_spec_hook_script``), is one of
    *first*'s: the key :func:`~kiro_crew.agent_sdk.spec_hooks.merge_user_hook_files`
    folds the user's files by. Both agents' lists hold the user's files, and two
    agent files can name the same hook; each runs once, holding its copies (``joined``).
    """
    from kiro_crew.agent import _spec_hook_script  # circular import: agent imports hooks

    def keys(hook: Any) -> set[tuple[Any, ...]]:
        commands = (hook.command, _spec_hook_script(hook.command))
        return {(hook.event, command, hook.matcher) for command in commands}

    import dataclasses

    joined: list[Any] = list(first)
    held = [keys(kept) for kept in first]
    for hook, mine in ((hook, keys(hook)) for hook in second):
        matched = [i for i, theirs in enumerate(held) if theirs & mine]
        for i in matched:
            joined[i] = dataclasses.replace(joined[i], joined=(*joined[i].joined, hook))
        if not matched:
            joined.append(hook)
    return joined


async def turn_pre_tool_block(
    provider: Any,
    agent_id: str,
    event: Any,
    *,
    session_key: str,
    acp_session_id: str,
    also_agent_id: str = "",
) -> str | None:
    """Why the PreToolUse hooks a turn of *agent_id* on *provider* fires block *event*, or None.

    *provider* is the session whose backend, folder and session key choose the
    hook set; *event* is the call's permission event, whose structured arguments
    (``raw_tool_params``) the hooks read; *session_key* is the key the hooks'
    governance and scope are judged under; *acp_session_id* is the ACP session the
    call runs in, which the spec hooks get as their session (``""`` for none). On
    a backend Crew fires no spec hooks for, *provider* None included, only the
    Hooks page's hooks fire. *also_agent_id*, when it names another agent, adds
    that agent's spec hooks to the same fire (:func:`_joined`), so either agent's
    block refuses and the Hooks page's hooks, the user's files and a hook both
    agents' files name run once. Fails closed where spec
    hooks gate: an empty *agent_id* (whose hooks apply is unknown), a spec or saved
    hooks that cannot be read and a fire that raises all block.
    """
    # Deferred: kiro_crew.hooks and tool_permission import this package at load time.
    from kiro_crew import hooks as hooks_mod
    from kiro_crew.agent_sdk.capabilities import capabilities_of
    from kiro_crew.agent_sdk.spec_hooks import turn_spec_hooks
    from kiro_crew.deny_notice import DENY_CAUSE_CHECK_FAILED, HostSaid

    if not agent_id and capabilities_of(provider).crew_fires_spec_hooks:
        # turn_spec_hooks would read the session's own agent in its place.
        return HostSaid(_NO_AGENT_REFUSAL, DENY_CAUSE_CHECK_FAILED)
    agents = [agent_id] + ([also_agent_id] if also_agent_id not in ("", agent_id) else [])
    specs = [await turn_spec_hooks(provider, agent) for agent in agents]
    if any(spec.unreadable for spec in specs):
        from kiro_crew.tool_permission import SPEC_HOOKS_UNREADABLE

        return HostSaid(SPEC_HOOKS_UNREADABLE, DENY_CAUSE_CHECK_FAILED)
    spec_hooks = specs[0].hooks
    if len(specs) > 1:
        # Off the loop: the read-back stats a hook's script, maybe on a mapped drive.
        spec_hooks = await asyncio.to_thread(_joined, specs[0].hooks, specs[1].hooks)
    return await hooks_mod.permission_pre_tool_block(
        None,
        spec_hooks,
        specs[0].cwd,
        str(getattr(event, "title", "") or ""),
        getattr(event, "tool_input", None),
        tool_identity=str(getattr(event, "tool_name", "") or ""),
        mcp_server=str(getattr(event, "mcp_server_name", "") or ""),
        harness_tool_id=str(getattr(event, "harness_tool_id", "") or ""),
        session_key=session_key or None,
        acp_session_id=acp_session_id if spec_hooks and acp_session_id else None,
        raw_tool_params=getattr(event, "raw_tool_params", None),
    )
