"""The turn Kiro Crew starts when the turn a background job's end started has failed.

KAS starts a turn when a job ends in an idle chat. When that turn fails (a rate limit, a
short network cut), KAS ends it with the stop reason ``error`` and starts nothing again.
It answered no prompt, so no retry of the dashboard's has a prompt to send again, and the
chat would wait for ever under "the jobs are running".

So the end of each turn is read here (:func:`note_turn_end`), and Kiro Crew starts one
hidden turn in the idle chat instead, which goes on from the notices the failed turn left:
the one that opened it is in the session's history, and the ones it did not read are owed
to the next prompt (``agent_sdk.held_job_notices``). That turn has a prompt, so the retries
of any other turn apply to it, and its error row is shown when they are spent. A job's end
gives at most one such turn. Whatever else may not start says so in the chat.

A person's Stop starts nothing, and a message or a queued entry goes first: its own prompt
carries the owed notices. Contract: ``docs/system-specs/modules/acp-client.md``, "KAS
background jobs and the turn KAS starts".
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.agent_sdk import background_settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import held_job_notices
from kiro_crew.dashboard import background_tasks as dash_bt

logger = logging.getLogger(__name__)

_NOTICE = (
    "⚠ The turn the agent took for a background job failed, and Kiro Crew does not try "
    "again. Send a message to go on: the agent can still look at the job."
)


def _waiting(state: Any) -> dict[str, Any]:
    """The ended turn each chat's next hidden turn goes on from, by slot key."""
    waiting: dict[str, Any] = dash_bt._registry(state).setdefault("failed_job_turns", {})
    return waiting


def stamp(state: Any, slot: Any, turn: Any) -> None:
    """Bind *turn* to the session generation it starts in.

    A committed conversation discard advances that generation at the pop,
    before provider shutdown, while a refused discard leaves it untouched.
    Reading it back at registration and at dispatch therefore keeps a failed
    wake's hidden turn out of the fresh conversation without losing the
    recovery when a discard is refused.
    """
    turn._failed_job_session_generation = _generation(state, slot)


def _generation(state: Any, slot: Any) -> Any:
    sessions = getattr(state, "sessions", None)
    generation = getattr(sessions, "session_generation", None)
    if generation is None:
        return None
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    try:
        return generation(effective_session_key(slot))
    except Exception:  # noqa: BLE001 -- an unreadable generation reads as moved
        return object()


def _discarded(state: Any, slot: Any, turn: Any) -> bool:
    """Whether *turn*'s conversation was discarded after it started."""
    bound = getattr(turn, "_failed_job_session_generation", None)
    return bound is not None and _generation(state, slot) != bound


def drop(state: Any, slot_key: str) -> None:
    """Start no hidden turn in *slot_key* for a turn that ended before now: a person pressed
    Stop in the idle chat, or gave it a fresh conversation."""
    _waiting(state).pop(slot_key, None)


def note_turn_end(state: Any, slot: Any, turn: Any) -> None:
    """*turn* ended on *slot*: start the hidden turn when a job's news was lost with it.

    Called once each turn is over, its queue handed off. Never raises.
    """
    from kiro_crew.shared_crew.turn_gate import independent_turn

    try:
        if turn._prompt_depth != 0:
            return
        before = _waiting(state).pop(slot.key, None)
        if _stopped(turn) or _discarded(state, slot, turn):
            return
        if turn._job_wake and turn.died_notice:
            dash_bt._notice(state, slot.key, _NOTICE)
        elif _lost_news(turn) or (before is not None and turn.is_slash):
            # A command's prompt carries no notice, so what waited before it still does.
            _waiting(state)[slot.key] = turn
            # Without ``independent_turn`` the hidden turn would run as this ended turn's
            # admitted work instead of being admitted itself.
            with independent_turn():
                dash_bt._spawn(state, _go_on(state, slot, turn))
    except Exception:  # noqa: BLE001 -- on the turn's exit path
        logger.warning("failed job turn: the end of a turn was not read", exc_info=True)


def _stopped(turn: Any) -> bool:
    from kiro_crew.dashboard.chat_runner import _stop_pressed

    return _stop_pressed(turn)


def _lost_news(turn: Any) -> bool:
    """Whether *turn*, a job's wake, failed, or ended well with a notice still owed.

    A turn KAS starts carries no owed notice, so one that an earlier failed turn left
    stays untold after it.
    """
    if not turn._kas_wake:
        return False
    if turn._agent_started and turn._stop_reason == held_job_notices.STOP_FAILED:
        return True
    session_id = bt.provider_session(turn.client)[0]
    return turn._turn_landed and held_job_notices.has_owed(session_id)


async def _go_on(state: Any, slot: Any, turn: Any) -> None:
    from kiro_crew import crew_pause
    from kiro_crew.dashboard.interrupted_job_turns import may_start
    from kiro_crew.dashboard.mate_welcome import dispatch_hidden_turn
    from kiro_crew.dashboard.slot_projection import turn_in_flight
    from kiro_crew.dashboard.slot_queue_repository import holds_sendable_entry

    try:
        await asyncio.sleep(background_settle.FAILED_WAKE_SETTLE_SECS)
        await crew_pause.ensure_loaded()
        # No await from here to the dispatch: a message sent meanwhile holds the chat already.
        waiting = _waiting(state)
        if waiting.get(slot.key) is not turn:
            return  # a later turn's end took it over, or it was dropped
        if (
            state._slots.get(slot.key) is not slot
            or slot.is_closing
            or _stopped(turn)
            or _discarded(state, slot, turn)
        ):
            del waiting[slot.key]
            return
        if turn_in_flight(slot) or holds_sendable_entry(slot._queue):
            return  # that turn's end decides
        del waiting[slot.key]
        if not may_start(slot):
            dash_bt._notice(state, slot.key, _NOTICE)
        elif dash_bt.wake_allowed(state, slot.key) and not dispatch_hidden_turn(
            state,
            slot,
            background_settle.FAILED_WAKE_PROMPT,
            human_seen=False,
            sound_automation=True,
            job_wake=True,
        ):
            dash_bt._notice(state, slot.key, _NOTICE)
    except Exception:  # noqa: BLE001 -- the chat's next message carries the notices
        logger.warning("failed job turn: no turn in %s", slot.key, exc_info=True)


__all__ = ["drop", "note_turn_end", "stamp"]
