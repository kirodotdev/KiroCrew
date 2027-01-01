"""Start one gateway turn in a chat once it is idle: the wait every such turn shares.

Four turns use it: the one a terminal command the user ran starts when it ends
(``terminal_run_wake``, ``crew-mode.md`` "What the run printed"), the one a change
card's outcome starts in the chat that asked for it (``card_continuation``,
``learn-cron-dashboard.md`` "A card's outcome continues the asking chat"), the one
each asking chat of a restart card takes after the restart (``pending_restart``), and
the one that goes on once a person is through with the agent's browser
(``browser_continue``, ``browser.md``). The second and the third wait through
:func:`turn_when_idle`, which a Stop or a spent limit holds.

* **One wake per kind and chat.** A second call of the same kind while one waits is
  joined: the waiting wake reads ``still_needed`` afresh at every look, so whatever
  the second caller added is covered by the one turn.
* **Only while still needed.** A turn that started first (the person's message, a
  queued one) took what the turn was for, so nothing starts.
* **Never into a running turn.** It waits for the chat to be idle (:func:`idle`): no
  turn, the linked channel's included, no queued message, no open approval or
  question (a card its turn went on without is not waited for), no sub-agent holding
  messages, no Pause.
* **Not when held.** Once no turn runs, ``held`` (a person's Stop, a spent usage limit)
  ends the wait with ``on_held`` and no turn. A closed or replaced chat and a stopping
  gateway start nothing. The wake lives in memory, so a restart starts nothing either.

The turn itself is the gateway's (:func:`start_turn`): an ``inject`` row, no user
authority, and the chat's own approval mode.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

#: How long after the call the first look happens, so causes landing together share it.
SETTLE_SECONDS = 1.0
#: How often a chat that is busy without a running turn is looked at again.
POLL_SECONDS = 1.0


def _pending(state: Any) -> dict[tuple[str, int], asyncio.Task[None]]:
    pending = getattr(state, "_gateway_wakes", None)
    if not isinstance(pending, dict):
        pending = {}
        state._gateway_wakes = pending
    return pending


def pending(state: Any, kind: str, slot: Any) -> bool:
    """Whether a wake of *kind* waits on *slot*."""
    return (kind, id(slot)) in _pending(state)


def start_when_idle(
    state: Any,
    slot: Any,
    *,
    kind: str,
    still_needed: Callable[[], bool],
    held: Callable[[], bool],
    on_held: Callable[[], None],
    start: Callable[[], None],
    ready: Callable[[], bool] | None = None,
    settle: float | None = None,
    poll: float | None = None,
    done: Callable[[], object] | None = None,
) -> asyncio.Task[None] | None:
    """Call *start* under *slot*'s lock once the chat is idle, if still needed and not held.

    *ready* replaces :func:`idle` as the idle test, and *settle* and *poll* the module's
    waits. *done* runs, with no await before it, when the wake ends however it ends.
    Returns the wake's task, or ``None`` when a wake of *kind* already waits on *slot*
    and this call joined it.
    """
    waiting = _pending(state)
    key = (kind, id(slot))
    if key in waiting:
        return None
    look = ready if ready is not None else functools.partial(idle, state, slot)
    first = SETTLE_SECONDS if settle is None else settle
    every = POLL_SECONDS if poll is None else poll
    task = asyncio.get_running_loop().create_task(
        _wake(state, slot, kind, still_needed, held, on_held, start, look, first, every, done)
    )
    # The task holds the slot, so its id is not reused while the key is here.
    waiting[key] = task
    return task


def free(slot: Any) -> bool:
    """No turn runs in the chat, one its linked channel started included."""
    return not slot.running and not slot.linked_turn_running


def idle(state: Any, slot: Any) -> bool:
    """No turn, no queued message, no open approval or question, no held message, no Pause,
    and no turn a running Resume all still owes the chat (``crew_pause.holds_automatic``)."""
    from kiro_crew import crew_pause
    from kiro_crew.dashboard.card_send import has_open_decision
    from kiro_crew.dashboard.chat_handlers import (
        effective_session_key,
        subagents_hold_user_messages,
    )
    from kiro_crew.dashboard.chat_runner import idle_slot_admits_drain
    from kiro_crew.dashboard.slot_retention import has_pending_approval

    return (
        free(slot)
        and idle_slot_admits_drain(state, slot)
        and not slot._queue
        and not crew_pause.holds_automatic(slot)
        and not has_open_decision(state, slot)
        and not has_pending_approval(state, slot)
        and not subagents_hold_user_messages(state, effective_session_key(slot))
    )


def limit_holds(slot: Any) -> bool:
    """A spent usage limit: the account's, or the one the chat last ended on."""
    from kiro_crew import usage_limit_pause
    from kiro_crew.dashboard.limit_continue import limit_reset_of, usage_limit_row

    if usage_limit_pause.hold_in_force():
        return True
    if usage_limit_row(slot.messages) is None:
        return False
    # The chat ended on a limit: held until its reset, or while that is unknown.
    reset_at = limit_reset_of(slot.messages)
    return reset_at is None or reset_at > time.time()


async def _wake(
    state: Any,
    slot: Any,
    kind: str,
    still_needed: Callable[[], bool],
    held: Callable[[], bool],
    on_held: Callable[[], None],
    start: Callable[[], None],
    ready: Callable[[], bool],
    settle: float,
    poll: float,
    done: Callable[[], object] | None,
) -> None:
    from kiro_crew.dashboard.mate_welcome import app_is_stopping

    try:
        await asyncio.sleep(settle)
        while True:
            async with slot._lock:
                if (
                    state.get_slot(slot.key) is not slot
                    or slot.is_closing
                    or app_is_stopping(state)
                ):
                    return
                if not still_needed():
                    return
                if free(slot) and held():
                    on_held()
                    return
                if ready():
                    start()
                    return
            task = slot.task
            if isinstance(task, asyncio.Future) and not task.done():
                await asyncio.wait({task})
            else:
                await asyncio.sleep(poll)
    except Exception:
        logger.warning("%s turn for %s not started", kind, slot.key, exc_info=True)
    finally:
        # No await since the last look: a cause that lands from here on finds no
        # wake and starts its own.
        _pending(state).pop((kind, id(slot)), None)
        if done is not None:
            done()


def _runner() -> Any:
    """The turn runner, the one import path of its owners' functions. It binds them at
    import, so a type checker does not see them on the module."""
    from kiro_crew.dashboard import chat_runner

    return chat_runner


def stop_marks(state: Any, slot: Any) -> tuple[int, int]:
    """How often *slot*'s turns were stopped: from the dashboard, and on any surface."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return slot._stop_generation, _runner()._session_stop_generation_for(
        getattr(state, "sessions", None), effective_session_key(slot)
    )


def stopped_since(state: Any, slot: Any, marks: tuple[int, int]) -> bool:
    """Whether someone pressed Stop in the chat or its linked channel since *marks*.

    The session's count starts again at 0 when its session is retired, so 0 reads as
    no Stop there.
    """
    slot_stops, session_stops = stop_marks(state, slot)
    return slot_stops != marks[0] or session_stops not in (marks[1], 0)


def turn_when_idle(
    state: Any,
    slot: Any,
    *,
    kind: str,
    still_needed: Callable[[], bool],
    start: Callable[[], None],
    ready: Callable[[], bool] | None = None,
) -> asyncio.Task[None] | None:
    """:func:`start_when_idle`, held by a Stop in the chat from now on or a spent usage
    limit: a held turn starts nothing, and what it was for waits for the next turn."""
    marks = stop_marks(state, slot)
    return start_when_idle(
        state,
        slot,
        kind=kind,
        still_needed=still_needed,
        held=lambda: stopped_since(state, slot, marks) or limit_holds(slot),
        on_held=lambda: None,
        start=start,
        ready=ready,
    )


def start_turn(
    state: Any, slot: Any, prompt: str, kind: str, *, extra_meta: dict[str, Any] | None = None
) -> None:
    """Start the gateway's turn *prompt* in *slot*, as the gateway prompt *kind*.

    *extra_meta* is what the turn's row carries (``enqueue_or_run_prompt``).
    """
    from kiro_crew.dashboard.chat import _run_chat

    slot.enqueue_or_run_prompt(
        prompt,
        functools.partial(
            _run_chat, _turn_actor="gateway", _synthetic_payload=True, _text_injected=True
        ),
        state,
        extra_meta=extra_meta,
        gateway_prompt_kind=kind,
    )
    state.push_slots_update()
