"""The empty conversation a Bot restart starts when its body says ``conversation: "new"``.

``crew_api_owner_bot_restart`` stops the turn and the sub-agents first and holds the queue.
This module then does what Fresh start does on the dashboard: it drops the chat's engine
session with replay off, ends its engine, and writes the line that folds the earlier
messages. The chat, its transcript, the Bot's memory and its settings stay.

Two things differ from Fresh start. A clear the session refuses is taken back, never left
queued: the answer then says ``replaced: false``, and a later turn end must not drop the
conversation it says is kept. And the reports of the old conversation's sub-agents are set
aside before (``stop_report_hold``): the clear drops them, a refused one puts them back.

A new engine that cannot start is no error here. The old conversation is gone by then, so
the answer is the 200 that says so, and the Bot's health says the engine did not start.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Final

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

#: The longest the clear waits for the stopped sub-agents to hand in their reports.
REPORTS_WAIT_SECS: Final = 10.0
_POLL_SECS: Final = 0.05


async def prepare(slot: _ChatSlot) -> None:
    """Load the rows :func:`message_waits` reads, so that it needs no wait before the Stop."""
    from kiro_crew.dashboard.state import load_window_off_loop

    await load_window_off_loop(slot)


def message_waits(slot: _ChatSlot) -> bool:
    """Whether a message for the conversation that runs now waits in *slot*'s queue.

    A sub-agent's report is no message: it goes with that conversation. Nor is a gateway
    notice, which is for whoever runs the chat's next turn. A message held since a gateway
    restart counts, unless its row is written already: no one can send or cancel that one.
    """
    from kiro_crew.dashboard.chat_utils_injected_rows import AUTOMATION_NOTICE_KIND
    from kiro_crew.dashboard.handlers.members_thread_turns import _written_held_ids
    from kiro_crew.dashboard.stop_report_hold import _reports

    if slot._pending_steers or slot._deferred_steers:
        return True
    skip = {*_written_held_ids(slot), *(item.get("id") for item in _reports(slot))}
    return any(
        item.get("id") not in skip and item.get("kind") != AUTOMATION_NOTICE_KIND
        for item in slot._queue
    )


async def start(
    state: DashboardState,
    slot: _ChatSlot,
    session: str,
    *,
    slug: str,
    name: str,
    start_wait: float,
) -> web.Response:
    """Give *slot* an empty conversation, or keep the one it has; a Reload's kind of answer."""
    from kiro_crew.dashboard import conversation_clear, stop_report_hold
    from kiro_crew.dashboard.chat_runner import CONVERSATION_CLEARED, _append_command_reply
    from kiro_crew.dashboard.handlers.members_thread_turns import (
        _drop_queue_entries,
        _written_held_ids,
    )
    from kiro_crew.dashboard.warm_task_brief import cancel_warm_task_brief

    cancel_warm_task_brief(state, slot.key)
    if not await _reports_are_in(state, slot, session):
        return web.json_response({"code": "engine_busy"}, status=409)
    if not await _no_engine_starts(state, slot, session, start_wait):
        return web.json_response({"code": "engine_busy"}, status=409)
    if not stop_report_hold.holds(slot):
        # Only a turn ends the hold: a message found the chat idle meanwhile, and its turn
        # ran, or runs, in the conversation that the clear would drop.
        return web.json_response({"code": "turn_started"}, status=409)
    # The owner asked for this start: earlier failed ones do not hold it back.
    slot._eager_spawn_failures, slot._eager_spawn_retry_at = 0, 0.0
    before = slot._eager_spawn_task
    reset_at = conversation_clear.reset_time()
    written = _written_held_ids(slot)
    try:
        cleared = await conversation_clear.without_resume(
            slot.key, lambda: _clear_or_keep(state, slot, session)
        )
    except conversation_clear.PauseNotSaved:
        return web.json_response({"code": "pause_file_unsaved"}, status=500)
    if not cleared:
        code = "turn_in_flight" if stop_report_hold.holds(slot) else "turn_started"
        return web.json_response({"code": code}, status=409)
    _drop_queue_entries(state, slot, written)
    _append_command_reply(slot, CONVERSATION_CLEARED)
    state.push_slots_update()
    if not await conversation_clear.record_reset(slug, name, reset_at):
        logger.warning("Bot restart: the new conversation of %s is not in its log", slug)
    started = slot._eager_spawn_task
    if started is not None and started is not before:
        await asyncio.wait({started}, timeout=start_wait)
    return web.json_response({"ok": True})


async def _reports_are_in(state: DashboardState, slot: _ChatSlot, session: str) -> bool:
    """Wait until no sub-agent of *session* runs or still hands in its report.

    One that came later would be told to the new conversation.
    """
    from kiro_crew.dashboard import stop_report_hold
    from kiro_crew.dashboard.chat_utils import subagents_attached_async

    loop = asyncio.get_running_loop()
    deadline = loop.time() + REPORTS_WAIT_SECS
    while await subagents_attached_async(state, slot, session, "bot_restart_new"):
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(_POLL_SECS)
    stop_report_hold.set_aside(state, slot)
    return True


async def _no_engine_starts(
    state: DashboardState, slot: _ChatSlot, session: str, limit: float
) -> bool:
    """Wait for an engine that starts on the old conversation; whether none does now.

    A Stop that ended a stuck engine starts the next one itself, on the saved conversation.
    A clear before that one is registered finds nothing to drop. A turn's own start is not
    waited for: the clear refuses on that turn.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit
    while state.sessions.start_in_flight(session) and not slot.running:
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(_POLL_SECS)
    return True


async def _clear_or_keep(state: DashboardState, slot: _ChatSlot, session: str) -> bool:
    """Drop the conversation now, or leave no discard behind that drops it later."""
    from kiro_crew.dashboard.chat_runner import clear_conversation

    # A discard the Bot's own turn asked for before stays owed.
    owed = slot._pending_discard_conversation_key, slot._pending_discard_from_wake
    cleared = False
    try:
        engine = state.sessions.get_provider(session)
        cleared = await clear_conversation(state, slot, session, own_turn=False)
        if not cleared and state.sessions.get_provider(session) is not engine:
            # The teardown failed after the session was gone: the rest of the clear is owed.
            cleared = await clear_conversation(state, slot, session, own_turn=False)
        return cleared
    finally:
        if not cleared:
            slot._pending_discard_conversation_key, slot._pending_discard_from_wake = owed
