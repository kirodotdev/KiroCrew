"""Move a chat to the runner picked for it, as its next message starts.

A pick made while the chat runs on a server runner is kept beside the choice it
runs on (``SessionEnvironmentChoices.set_next``), so the reply in progress and the
chat's sub-agents finish where they are. A person's next message moves the chat
here, under its switch lock and before the turn claims a session. A turn nobody
typed (a sub-agent's report, an automatic continuation) never moves it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)


async def apply_next_environment(state: DashboardState, slot: _ChatSlot, session_key: str) -> None:
    """Make the pick waiting for *session_key* its choice, ending its idle runtime.

    The pick keeps waiting while sub-agents are attached or another turn holds the
    session: ending the runtime would stop them. The conversation carries over, since
    the new runtime replays it.
    """
    from kiro_crew.dashboard.chat_utils_completion import subagents_attached_async
    from kiro_crew.session_environment import _choices, session_environments_enabled

    if not session_environments_enabled():
        return
    choices = _choices()
    if await asyncio.to_thread(choices.next_choice, session_key) is None:
        return
    if await subagents_attached_async(state, slot, session_key, "apply_next_environment"):
        logger.info("Slot %s keeps its runner: sub-agents attached", slot.key)
        return
    # Before the reset: a start it schedules for the key reads the new choice.
    left = await asyncio.to_thread(choices.take_next, session_key)
    if left is None or not state.sessions.has_session(session_key):
        return
    # Shielded: a cancel after the pop would leak the process.
    ended = await asyncio.shield(
        state.sessions.reset(session_key, skip_if_busy=True, forget_unused_start=True)
    )
    if ended:
        slot.forget_session_model_state()
    elif state.sessions.has_session(session_key):
        await asyncio.to_thread(choices.put_back, session_key, left)
        logger.info("Slot %s keeps its runner: another turn holds its session", slot.key)
