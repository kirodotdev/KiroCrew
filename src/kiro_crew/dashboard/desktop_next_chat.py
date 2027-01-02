"""The next chat of the Ask Kiro Crew panel, made and started ahead of its question.

A new chat's engine and tool servers need some five seconds before the model gets the prompt.
The person presses New, or opens the panel with New chosen, before the words are typed or said.
So the gateway makes that chat then and starts its session, and the next ask that opens a new
chat takes it.

It has asked nothing and run nothing. Until it is taken it is in no list: it stands among the
conductors' ready workers (``ready_worker.unlisted``), which every list and the open-tab
snapshot leave out. There is one at a time. It goes, with its engine, once New was chosen
:data:`KEPT_SECS` ago, or when what it was made with has changed (:func:`usable`).
"""

from __future__ import annotations

import asyncio
import functools
import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import desktop_chat_defaults, late_press, ready_worker

if TYPE_CHECKING:
    from aiohttp import web

    from kiro_crew.dashboard.handlers.computer_use_desktop_agent import DesktopAgent

logger = logging.getLogger(__name__)

#: How long an unused chat is kept after New was chosen last, as a resumed session nobody used.
KEPT_SECS = 600.0
#: How often a kept chat is judged.
LOOK_SECS = 30.0
#: Where it stands among the ready workers: under the creator (``_created_by``) of a chat that
#: no session made, so under no conductor's key.
_HOLDER = ""


@dataclass
class NextChat:
    """The kept chat. ``ready_worker.unlisted`` reads :attr:`key`, and :attr:`before` until
    the slot is there."""

    #: The slot keys there were as it was made.
    before: frozenset[str]
    #: What it started with (``desktop_chat_defaults.Start``), and what that rests on.
    start: Any
    #: Its place among the modes set for every chat (``late_press.arrive``).
    order: int
    #: The account and the MCP config it started under (``SessionManager.prestart_stamp``).
    stamp: Any
    #: When New was chosen last, on the loop's clock.
    wanted_at: float
    key: str = ""
    slot: Any = None
    #: Its session's model is being settled: nobody takes it meanwhile.
    settling: bool = False
    #: The next look at it. There is one.
    timer: Any = None


def usable(agent: DesktopAgent) -> bool:
    """Whether the next ask may take the kept chat. A memory read.

    Not once the config or the policy in force is another one (the folder, the agent, the
    memory mode, the harness and the panel's own defaults come from there), a mode was set for
    every chat, the account changed or an MCP server did. An ask then opens a chat as before.
    """
    kept = agent.next_chat
    return (
        kept is not None
        and not kept.settling
        and ready_worker.is_fresh(agent.state, kept.key, kept.slot)
        and desktop_chat_defaults.still_holds(kept.start)
        and not late_press.every_chat_since(agent.state, kept.order, all_chats=True)
        and agent.state.sessions.prestart_stamp() == kept.stamp
    )


def take(agent: DesktopAgent) -> Any:
    """The kept chat's slot, listed from here on and nobody else's; ``None`` for none usable."""
    kept = agent.next_chat
    if kept is None:
        return None
    if not usable(agent):
        agent.in_background(_let_go(agent, kept))
        return None
    agent.next_chat = None
    agent.state._ready_workers.pop(_HOLDER, None)
    return kept.slot


async def prepare(agent: DesktopAgent, request: web.Request, summon: int) -> None:
    """Make and start the next chat, for summon *summon*, or keep the one there is. Never raises.

    Nothing is made while Computer Use or the preview is off, sessions are not started ahead or
    no more chats may be open, or once a newer summon or the question itself came. One whose
    session the host's memory did not admit is let go.
    """
    # circular import: the handler imports this module.
    from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
    from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

    state, loop, asks = agent.state, asyncio.get_running_loop(), agent.asks
    try:
        async with agent.next_chat_lock:
            kept = agent.next_chat
            if kept is not None and usable(agent) and _runs(agent, kept):
                kept.wanted_at = loop.time()
                return
            if kept is not None:
                await _close(agent, kept)
            if agent.next_chat is not None or not ready_worker.prestarts_on():
                return
            stamp, order = state.sessions.prestart_stamp(), late_press.arrive()
            async with desktop_chat_defaults.opening(state, request) as start:
                on = await asyncio.to_thread(panel._computer_use_on)
                if not on or not await panel._preview_admits():
                    return
                # From here to the start of its session nothing is awaited.
                late = agent.summons != summon or agent.asks != asks
                if late or not desktop_chat_defaults.still_holds(start):
                    return
                if state.live_slot_count() - bool(start.key) >= MAX_LIVE_SLOTS:
                    return
                kept = NextChat(frozenset(state._slots), start, order, stamp, loop.time())
                # On record before the slot is there: no frame and no snapshot ever has it.
                state._ready_workers[_HOLDER] = kept
                try:
                    kept.slot = panel._new_desktop_slot(request, start)
                    kept.key = kept.slot.key
                    agent.next_chat = kept
                finally:
                    if not kept.key:
                        del state._ready_workers[_HOLDER]
                _start(agent, request, kept)
    except Exception:
        logger.debug("the panel's next chat was not made ahead", exc_info=True)


def _start(agent: DesktopAgent, request: web.Request, kept: NextChat) -> None:
    from kiro_crew.dashboard.chat_runner import schedule_eager_spawn
    from kiro_crew.dashboard.request_priority import owner_start_priority

    _look_later(agent, kept)
    started = schedule_eager_spawn(
        agent.state,
        kept.slot,
        start_priority=owner_start_priority(request),
        debounce=0.0,
        on_ended=functools.partial(_started, agent, request, kept),
    )
    if started is None:
        agent.in_background(_let_go(agent, kept))


def _started(
    agent: DesktopAgent, request: web.Request, kept: NextChat, _failure: Exception | None
) -> None:
    """The start of *kept*'s session ended, with a session or without."""
    if agent.next_chat is not kept:
        return  # an ask took it: its turn has the session, or starts one, and sets its model
    kept.settling = _runs(agent, kept)
    settled = _use_listed_model(agent, request, kept) if kept.settling else _let_go(agent, kept)
    agent.in_background(settled)


def _runs(agent: DesktopAgent, kept: NextChat) -> bool:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    starting = getattr(kept.slot, "_eager_spawn_task", None)
    return agent.state.sessions.has_session(effective_session_key(kept.slot)) or (
        starting is not None and not starting.done() and starting is not asyncio.current_task()
    )


async def _use_listed_model(agent: DesktopAgent, request: web.Request, kept: NextChat) -> None:
    """Put the live session on the model the panel prefers, when only this start listed the
    account's models. Milliseconds on a running session. The chat goes when that does not work,
    because its engine may be on either model, or when the list lacks the person's. Never raises.
    """
    from kiro_crew.dashboard.chat_handlers import _try_live_model_switch
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.session_idle_clock import releasing_without_a_turn

    state, slot = agent.state, kept.slot
    key = effective_session_key(slot)
    async with agent.next_chat_lock:
        now = await desktop_chat_defaults.model_now(state, request, kept.start)
        kept.settling = now is not None
        try:
            if now and now[0] and await state.sessions.try_acquire(key):
                try:
                    slot.model, slot.reasoning_effort = now
                    provider = state.sessions.get_provider(key)
                    switched = await _try_live_model_switch(slot.key, slot, provider, now[0])
                    kept.settling = not switched
                    kept.start = replace(kept.start, model=now[0], effort=now[1])
                finally:
                    with releasing_without_a_turn():
                        state.sessions.release(key)
        except Exception:
            logger.debug("the panel's next chat did not take its model", exc_info=True)
        if kept.settling and agent.next_chat is kept:
            await _close(agent, kept)


def _look_later(agent: DesktopAgent, kept: NextChat) -> None:
    if kept.timer is not None:
        kept.timer.cancel()
    kept.timer = asyncio.get_running_loop().call_later(LOOK_SECS, _look, agent, kept)


def _look(agent: DesktopAgent, kept: NextChat) -> None:
    if agent.next_chat is kept:
        agent.in_background(_judge(agent, kept))


async def _judge(agent: DesktopAgent, kept: NextChat) -> None:
    from kiro_crew.dashboard.handlers.computer_use_desktop_agent import _computer_use_on

    loop = asyncio.get_running_loop()
    async with agent.next_chat_lock:  # so never while its model is settled
        on = await asyncio.to_thread(_computer_use_on)
        if agent.next_chat is not kept:
            return
        old = loop.time() - kept.wanted_at >= KEPT_SECS
        if on and not old and _runs(agent, kept) and usable(agent):
            _look_later(agent, kept)
        else:
            await _close(agent, kept)


async def _let_go(agent: DesktopAgent, kept: NextChat) -> None:
    async with agent.next_chat_lock:
        if agent.next_chat is kept:
            await _close(agent, kept)


async def _close(agent: DesktopAgent, kept: NextChat) -> None:
    """Close *kept* and end its session. Unlisted until it is gone. The lock is held.

    Only a chat somebody used meanwhile is not closed: it is an ordinary chat from here on.
    """
    agent.next_chat = None
    state, slot = agent.state, kept.slot
    await ready_worker.close_unused(state, kept.key, slot)
    if state._slots.get(kept.key) is slot and (
        slot.is_closing or ready_worker.is_unused(state, kept.key, slot)
    ):
        # The close failed, or is another's: still in no list, and tried again.
        agent.next_chat = kept
        _look_later(agent, kept)
    else:
        state._ready_workers.pop(_HOLDER, None)
