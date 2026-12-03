"""Whether a new chat's backend runs its agent's own guards (``create_session``).

A chat one session opens for an agent (``session_create``, ``work_dispatch``) is
judged as a sub-agent run is (``subagent_backend_guards``). On a backend that
configuration gives it (what it gives the asking chat, or the one the new chat gets
when the call names none; a backend the asking chat was created on is not one) it opens, and one line says which guards do not run there. On any
other backend it is refused: this path has no card a person could answer.
"""

from __future__ import annotations

import asyncio
from typing import Any

from kiro_crew.dashboard.session_control_parts.caller_access import SessionControlError, logger

#: ``(agent, backend, lost guards)`` of a chat that opens without some of its guards.
GuardLine = tuple[str, str, tuple[str, ...]]


def _unnamed_backend(config: Any, worker_member: str) -> str | None:
    """The backend the new chat gets when the call names none, or ``None`` if unknown."""
    from kiro_crew.crewmate_harness import crew_for_member_id
    from kiro_crew.mate_worker import crewmate_worker_backend

    try:
        if worker_member:
            return crewmate_worker_backend(config, crew_for_member_id(config, worker_member))
        return str(config.agent.acp_backend)
    except Exception:  # noqa: BLE001 - a pin that cannot start configures nothing
        logger.debug("unnamed create backend unknown", exc_info=True)
        return None


def _judge(
    caller_key: str, chat: Any, folder: str, backend: str, config: Any, worker_member: str
) -> tuple[str, tuple[str, ...], bool]:
    """``(agent, lost, configured)`` of the agent the chat's turns start from *chat*."""
    from kiro_crew import subagent_backend_guards as guards
    from kiro_crew.requested_start_agent import requested_start_agent
    from kiro_crew.session_agent_selection import chat_record_agent

    execution, slot_agent = chat
    agent = requested_start_agent(chat_record_agent(config, execution), None, slot_agent)
    name, lost = guards.start_guards(backend, folder, agent=agent, member_id=worker_member)
    if not lost:
        return name, (), True
    configured = {
        guards._configured_for(caller_key, config),
        _unnamed_backend(config, worker_member),
    }
    return name, lost, backend in configured


async def judge_create_backend(
    caller_key: str, chat: Any, folder: str, backend: str, config: Any, worker_member: str = ""
) -> GuardLine | None:
    """Refuse a new *chat* ``(execution, slot agent)`` on an unconfigured *backend* losing guards.

    *worker_member* is the bot whose own worker the chat runs, read as that bot's
    merged worker spec. Returns the line to say once the chat exists
    (:func:`say_create_line`), or ``None`` when every guard runs there.
    """
    agent, lost, configured = await asyncio.to_thread(
        _judge, caller_key, chat, folder, backend, config, worker_member
    )
    if not lost:
        return None
    from kiro_crew import subagent_backend_guards as guards

    if not configured:
        from kiro_crew.sel import sel

        sel().log_tool_invocation(
            session_key=caller_key,
            source="session_control",
            tool_name="session_create",
            outcome="rejected_create",
            metadata={"reason": guards.REFUSED_REASON, "agent": agent, "backend": backend},
        )
        raise SessionControlError(
            guards.guard_chat_refusal(agent, lost, backend), status=409, code=guards.REFUSED_REASON
        )
    return agent, backend, lost


async def say_create_line(line: GuardLine | None, caller_key: str, state: Any, slot: Any) -> None:
    """Say *line* once: in the asking chat when it has a tab, else in the new chat."""
    if line is None:
        return
    from kiro_crew import subagent_backend_guards as guards
    from kiro_crew.dashboard.state import append_and_surface

    def into_new_chat(text: str) -> None:
        append_and_surface(state, slot, "notice", text, "msg msg-info")

    await guards.say_once(*line, caller_key, on_notice=into_new_chat)
