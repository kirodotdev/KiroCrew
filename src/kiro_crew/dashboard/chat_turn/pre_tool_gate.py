"""The checks a chat permission request passes after policy: PreToolUse, then lessons.

``_pre_tool_hooks_refused`` fires PreToolUse for an auto-approve rung unless the hook
gate already did, then runs ``_lesson_triggers_advise``. The hook gate runs the
lesson check itself and sets ``_pre_tool_hooks_fired``, so one request is checked once.
The lessons come from the memory store the session is bound to, the same store
``PUT /api/lessons/trigger`` writes for that session.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, hook_tool_input

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import logger
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import (
        _reject_hook_blocked,
        _reject_hook_error,
        _steer_repeat_loop_notice,
    )
    from kiro_crew.dashboard.chat_turn.tool_approval import _pre_tool_hooks_should_block
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import _fire


def _session_lesson_store(state: Any, session_key: str) -> tuple[str, Any]:
    """The store *session_key* reads its lessons from: its name, then its vector store.

    The name is "" for the global store. The vector store is None when the session reads none.
    """
    from kiro_crew.context import ContextBuilder
    from kiro_crew.dashboard.handlers._shared import _get_memory, _session_memory_store
    from kiro_crew.memory_provider.chokepoints import session_route

    named = _session_memory_store(state, session_key)
    if session_route(named, session_key or None).replaces:
        return named, None
    memory = ContextBuilder.get_memory_for(memory_store=named) if named else _get_memory(state)
    return named, getattr(memory, "vector_store", None)


def _lessons_withheld(slot: Any) -> bool:
    """Whether *slot*'s session gets no trigger check: a custom agent, or lessons withheld.

    Only the built-in agent is checked: its spec is generated, so it cannot opt out of
    stored lessons the way a custom agent's ``includeCrossSessionContext`` does.
    """
    from kiro_crew.agent_files import is_kirocrew_default_agent
    from kiro_crew.context import _config_scoped_groups
    from kiro_crew.context_assembly.inclusion import (
        CONTEXT_GROUP_LESSONS,
        SWITCHABLE_CONTEXT_GROUPS,
    )
    from kiro_crew.session_context_scope import _withheld_of

    agent = str(getattr(slot, "agent", "") or "")
    if agent and not is_kirocrew_default_agent(agent):
        return True
    kept = frozenset(SWITCHABLE_CONTEXT_GROUPS) - _withheld_of(slot)
    scoped = _config_scoped_groups(kept)
    return CONTEXT_GROUP_LESSONS not in (kept if scoped is None else scoped)


async def _lesson_triggers_advise(turn: _ChatTurn, event: Any) -> None:
    """Check the call against lessons that carry a trigger, after hooks and policy passed.

    A matching lesson is steered into the turn as advice and the call goes on; a
    trigger never refuses or allows. A lesson whose notice is not delivered is
    unmarked, so a client that cannot take a steer does not use it up.
    """
    from kiro_crew import lesson_triggers as _lt
    from kiro_crew import lesson_triggers_runtime as _ltr

    key = str(turn.session_key or "")
    try:
        if _ltr.configured_mode() == _ltr.MODE_OFF or getattr(turn.slot, "blocks_reads", False):
            return
        if _lessons_withheld(turn.slot):
            return
        named, store = await asyncio.to_thread(_session_lesson_store, turn.state, key)
        names = _ltr.trusted_names(
            str(getattr(event, "title", "") or ""),
            tool_identity=str(getattr(event, "tool_name", "") or ""),
            mcp_server=str(getattr(event, "mcp_server_name", "") or ""),
            harness_tool_id=str(getattr(event, "harness_tool_id", "") or ""),
        )
        tool_input = hook_tool_input(
            event.raw_tool_params,
            event.tool_input,
            mcp_server=str(getattr(event, "mcp_server_name", "") or ""),
            tool_identity=str(getattr(event, "tool_name", "") or ""),
        )
    except Exception:  # noqa: BLE001 - a trigger check must never stop a tool call
        logger.debug("lesson trigger check skipped", exc_info=True)
        return
    decision = await asyncio.to_thread(_ltr.check_call, store, names, tool_input, session_key=key)
    if not decision.notice:
        return
    # The steer helper reads the client's capability; an unsent notice is unmarked.
    if await _steer_repeat_loop_notice(turn.client, decision.notice):
        await asyncio.to_thread(_stamp_trigger_notice, named)
    else:
        _lt.WARN_LEDGER.forget(key, decision.shown_keys)


def _stamp_trigger_notice(store: str) -> None:
    """Tell Dreaming that the store named *store* showed a model a lesson no receipt names.

    A trigger's notice is a steer, and a steer writes no injection receipt line, so the
    store the lesson was read from is stamped, as a pinned lesson sent mid-turn stamps
    its own. Never raises.
    """
    try:
        from kiro_crew import injection_receipts

        injection_receipts.stamp_unreceipted(store or None)
    except Exception:  # noqa: BLE001 - an observation must never stop a tool call
        logger.debug("lesson trigger notice not stamped", exc_info=True)


async def _pre_tool_hooks_refused(
    turn: _ChatTurn,
    event: Any,
    validated_tool: str,
) -> bool:
    """Fire PreToolUse for *event* unless the hook gate above already did.

    True when a hook blocked the call or failed, with the refusal already sent.
    An auto-approve rung that approves with no card calls this first, so a hook's
    BLOCKED holds there as it does on the card.
    """
    if turn._pre_tool_hooks_fired:
        return False
    try:
        pre_hook_results = await _fire(
            turn,
            HOOK_EVENT_PRE_TOOL_USE,
            tool_name=validated_tool,
            tool_input=hook_tool_input(
                event.raw_tool_params,
                event.tool_input,
                mcp_server=event.mcp_server_name,
                tool_identity=event.tool_name,
            ),
            tool_id=event.harness_tool_id,
            tool_identity=event.tool_name,
            mcp_server=event.mcp_server_name,
        )
    except Exception as hook_exc:
        await _reject_hook_error(
            turn.client,
            turn.slot,
            event,
            session_key=turn.session_key,
            error=str(hook_exc),
            refusal_notices=turn._refusal_notices,
            state=turn.state,
            refusal_reasons=turn._refusal_reasons,
        )
        return True
    if _pre_tool_hooks_should_block(pre_hook_results):
        await _reject_hook_blocked(
            turn.client,
            turn.slot,
            event,
            session_key=turn.session_key,
            pre_hook_results=pre_hook_results,
            refusal_reasons=turn._refusal_reasons,
            refusal_notices=turn._refusal_notices,
            refusal_causes=turn._refusal_causes,
        )
        return True
    await _lesson_triggers_advise(turn, event)
    return False
