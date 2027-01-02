"""The ``agent.kas_workflows`` switch, put on each running dashboard chat's Kiro Agent session.

Kiro Agent takes ``session/set_config_option`` with ``configId: "workflows"`` on a
top-level session: an idle session has the new value for its next turn, and a
session in a turn keeps that turn's tools and message 0 and gets the value when the
turn ends. So a switch flip reaches each chat at its next user, channel or
background job turn, on the same session and process, and the turn that was running
keeps its tools to its end.

:func:`follow_switch` runs when the switch changes and sends the switch as it reads
under each chat's session lock: each open chat whose live session is a Kiro Agent
session holding its runtime lease on a live runtime, on an engine at Kiro Crew's
minimum, whose agent list was sent the workflow tool names
(``chat.takes_workflow_switch``) and whose record disagrees with the switch, gets
one call. A chat with no running process gets nothing: its next ``session/load``
states the switch. A failed call is logged and sent again by
:func:`follow_switch_for_turn`, which the chat's next turn runs before its claim.
A session switched on offers "Use workflows" only from then on, or from the end of the
turn it was in, at Kiro Agent's default: :func:`_put_own_pick` sets it to its chat's own
pick after the call, and before each of the chat's turns when the two differ.
The record (``chat.has_kas_workflows``) changes only on Kiro Agent's answer. An "on"
taken while the chat's turn runs leaves it off and unsettled, since that turn has no
workflow tool: the next turn sends it again and records it. A
failed call marks the session unsettled (``chat.note_unsettled_switch``), since a
set whose answer never came may have been applied, and an unsettled session is
sent the switch at the next flip or turn even where its record agrees. A
sub-agent's or a step's session is never sent the option.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The Kiro Agent session config option the switch sets, and its two values.
CONFIG_ID = "workflows"
_VALUES = {True: "on", False: "off"}


async def follow_switch(state: Any) -> None:
    """Put the switch on every open chat's running Kiro Agent session.

    Each chat's call runs under that chat's ``slot_switch_session_lock``, so it never
    lands while the chat's turn settles its session or starts one, and it sends the
    switch as it reads once that lock is taken: a flip and a flip back while the lock
    was held send nothing stale. A call that fails is logged; the chat's next turn
    sends it again (:func:`follow_switch_for_turn`).
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    keys = list(dict.fromkeys(effective_session_key(slot) for slot in list(state._slots.values())))
    await asyncio.gather(*(_follow_one(state, key) for key in keys))


async def _follow_one(state: Any, session_key: str) -> None:
    """:func:`follow_switch` for one chat's *session_key*."""
    from kiro_crew.kas_workflows.chat import chat_workflows_enabled
    from kiro_crew.llm_helpers import slot_switch_session_lock

    async with slot_switch_session_lock(session_key):
        # The switch's fallback reads config.json: off the loop.
        enabled = await asyncio.to_thread(chat_workflows_enabled)
        in_turn = state.sessions.is_busy(session_key)
        failure = await _send_switch(state, session_key, enabled, in_turn=in_turn)
        if failure is None:
            await _put_own_pick(state, session_key)
    if failure is not None:
        logger.warning(
            "%s: Kiro Workflows %s did not reach the chat's session (%s: %s); "
            "its next turn sends it again",
            session_key,
            _VALUES[enabled],
            type(failure).__name__,
            failure,
        )


async def follow_switch_for_turn(state: Any, session_key: str) -> None:
    """Send the switch to *session_key*'s live session again when its record disagrees.

    Run by the chat's turn before its claim (``live_session_settle``), whose caller
    holds ``slot_switch_session_lock(session_key)``. When the call fails the turn
    runs with the value the session has, and the log says so; when it gets no
    answer in time the log says that value is not known.
    """
    from kiro_crew.kas_workflows.chat import chat_workflows_enabled

    # The switch's fallback reads config.json: off the loop.
    enabled = await asyncio.to_thread(chat_workflows_enabled)
    from kiro_crew.agent_sdk.kas_workflows_driver import AcpTimeoutError

    failure = await _send_switch(state, session_key, enabled)
    if failure is None:
        await _put_own_pick(state, session_key)
    else:
        # With no answer the set may have been applied, so the turn's value is not known.
        outcome = (
            "this turn may run with workflows on or off"
            if isinstance(failure, AcpTimeoutError)
            else f"this turn runs with workflows still {_VALUES[not enabled]}"
        )
        logger.warning(
            "%s: Kiro Workflows %s did not reach the chat's session again (%s: %s); %s",
            session_key,
            _VALUES[enabled],
            type(failure).__name__,
            failure,
            outcome,
        )


async def _send_switch(
    state: Any, session_key: str, enabled: bool, *, in_turn: bool = False
) -> Exception | None:
    """Set ``workflows`` to *enabled* on *session_key*'s live session when it needs it.

    Returns the error of a call that failed, else None (sent, or nothing to send).
    On Kiro Agent's answer the chat's record follows it, except an "on" *in_turn*: the
    running turn keeps its tools, so the record waits for the next turn's own set.
    """
    from kiro_crew.kas_workflows import chat

    provider = state.sessions.get_provider(session_key)
    if not _takes_the_call(session_key, provider, enabled):
        return None
    session_id = provider.client.session_id
    try:
        await provider.client.set_config_option(CONFIG_ID, _VALUES[enabled])
    except Exception as exc:  # noqa: BLE001 -- logged by the caller, sent again at the next turn
        # A set whose answer never came may have been applied, so the next flip or
        # turn sends the switch even where the record agrees with it.
        chat.note_unsettled_switch(session_key, session_id)
        return exc
    if enabled and in_turn:
        chat.note_unsettled_switch(session_key, session_id)
    elif enabled:
        chat.note_workflow_chat(session_key, session_id)
    else:
        chat.note_switchable_chat(session_key, session_id)
    return None


async def _put_own_pick(state: Any, session_key: str) -> None:
    """Set *session_key*'s live session, with workflows on, to its chat's own "Use workflows" pick.

    Nothing is sent when the chat has no pick, the session has that value already, or the
    session does not offer the option yet (``launch_setting.apply_pick``).
    """
    from kiro_crew.kas_workflows import chat, launch_setting

    provider = state.sessions.get_provider(session_key)
    if provider is not None and chat.has_kas_workflows(session_key, provider):
        await launch_setting.apply_pick(provider.client, session_key, restored=True)


def _takes_the_call(session_key: str, provider: Any, enabled: bool) -> bool:
    """Whether *provider*, *session_key*'s live session, is sent the switch now.

    A dashboard chat's Kiro Agent session that holds its runtime lease on a live
    runtime and an engine at the minimum, whose agent list has the workflow tool
    names and whose record differs from *enabled* or had a set fail
    (``chat.switch_unsettled``); for on, also on a process whose sink routes runs.
    """
    from kiro_crew import runtime_ownership
    from kiro_crew.agent_sdk.kas_workflows_driver import engine_switches_workflows, routes_runs
    from kiro_crew.kas_workflows import chat
    from kiro_crew.kas_workflows.router_base import session_binding

    binding = session_binding(provider)
    if binding is None or not chat.is_chat_session_key(session_key):
        return False
    runtime = binding[0]
    # Liveness through the session's lease: it still holds the lease it took at
    # registration, and the lease table counts a live lease on its runtime (none for
    # a runtime whose process ended).
    if not runtime_ownership.holds_runtime_lease(provider):
        return False
    if runtime_ownership.RUNTIME_OWNERSHIP.leases_on_runtime(runtime) <= 0:
        return False
    if not chat.takes_workflow_switch(session_key, provider):
        return False
    if chat.has_kas_workflows(session_key, provider) is enabled and not chat.switch_unsettled(
        session_key, provider
    ):
        return False
    if not engine_switches_workflows(getattr(runtime, "_harness", None)):
        return False
    return not enabled or routes_runs(getattr(runtime, "_workflow_sink", None))


__all__ = ["CONFIG_ID", "follow_switch", "follow_switch_for_turn"]
