"""The turn Kiro Crew starts when the turn a background job's end started has told nothing.

KAS starts a turn when a job ends in an idle chat. When that turn fails (a rate limit, a
short network cut), KAS ends it with the stop reason ``error`` and starts nothing again. Nor
does it when its own process dies during that turn (:func:`cut_by_engine_death`), when the
turn is cancelled by nobody (:func:`_cut_by_nobody`), or when the session ends before the
chat reads the turn: an account change, a hook added, a crash.
It answered no prompt, so no retry of the dashboard's has a prompt to send again, and the
chat would wait for ever under "the jobs are running".

So the end of each turn is read here (:func:`note_turn_end`), and the end of a session with
a notice unread (:func:`note_news_left`), and Kiro Crew starts one
hidden turn in the idle chat instead, which goes on from the notices the lost turn left:
the one that opened it is in the session's history, and the ones nobody read are owed
to the next prompt (``agent_sdk.held_job_notices``). That turn has a prompt, so the retries
of any other turn apply to it, and its error row is shown when they are spent. A job's end
gives at most one such turn. Whatever else may not start says so in the chat.

A person's Stop starts nothing, nor does a conversation that is over. A message or a queued
entry goes first: its own prompt carries the owed notices. A queued automation notice starts
no turn, so nothing waits for it. With ``agent.agent_started_turns`` off no turn starts either.
Contract: ``docs/system-specs/modules/acp-client.md``, "KAS
background jobs and the turn KAS starts".
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from kiro_crew.agent_sdk import TURN_STOP_REASON_CANCELLED, background_settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import held_job_notices
from kiro_crew.dashboard import background_tasks as dash_bt

logger = logging.getLogger(__name__)

_NOTICE = (
    "⚠ The turn the agent took for a background job failed, and Kiro Crew does not try "
    "again. Send a message to go on: the agent can still look at the job."
)
_UNREAD_NOTICE = (
    "⚠ A background job ended, and the agent has not read its result. Kiro Crew starts no "
    "turn for it in this chat. Send a message to go on."
)


def _waiting(state: Any) -> dict[str, Callable[[], bool]]:
    """Whether the hidden turn each chat waits for is still owed, by slot key."""
    waiting: dict[str, Callable[[], bool]]
    waiting = dash_bt._registry(state).setdefault("failed_job_turns", {})
    return waiting


def drop(state: Any, slot_key: str) -> None:
    """Start no hidden turn in *slot_key* for a turn that ended before now: a person pressed
    Stop in the idle chat."""
    _waiting(state).pop(slot_key, None)


def forget(state: Any, slot_key: str, session_key: str) -> None:
    """An edited message cut the chat *slot_key*: no turn is told what *session_key*, the
    conversation it cut, left unread.
    """
    drop(state, slot_key)
    bt.STORE.conversation_over(session_key)


def note_turn_end(state: Any, slot: Any, turn: Any) -> None:
    """*turn* ended on *slot*: start the hidden turn when a job's news was lost with it.

    Called once each turn is over, its queue handed off. Never raises.
    """
    try:
        if turn._prompt_depth != 0:
            return
        before = _waiting(state).pop(slot.key, None)
        if _ended_for_good(turn):
            return
        if turn._job_wake and turn.died_notice:
            # ``goes_on_later``: the bell left the turn to the recovery that resumes it.
            if not getattr(turn, "goes_on_later", False):
                dash_bt._notice(state, slot.key, _NOTICE)
        elif _lost_news(state, slot, turn) or (before is not None and turn.is_slash):
            # A command's prompt carries no notice, so what waited before it still does.
            _start_soon(state, slot, lambda: not _ended_for_good(turn))
    except Exception:  # noqa: BLE001 -- on the turn's exit path
        logger.warning("failed job turn: the end of a turn was not read", exc_info=True)


def note_news_left(state: Any, slot_key: str) -> None:
    """The session of the chat *slot_key* ended with a job's notice nobody read: start the
    hidden turn, unless a turn of the chat carries the notice first.

    Not once the gateway's stop began: every session ends then. Never raises.
    """
    from kiro_crew.dashboard.interrupted_job_turns import _stop_began

    try:
        slot = state._slots.get(slot_key)
        if slot is not None and not _stop_began(state):
            _start_soon(
                state,
                slot,
                lambda: held_job_notices.has_owed(dash_bt.slot_session(state, slot_key)),
            )
    except Exception:  # noqa: BLE001 -- on the session's exit path
        logger.warning("failed job turn: a session's end was not read", exc_info=True)


def _start_soon(state: Any, slot: Any, owed: Callable[[], bool]) -> None:
    """Start the hidden turn in *slot* once the chat has settled, if it is *owed* then."""
    from kiro_crew.shared_crew.turn_gate import independent_turn

    _waiting(state)[slot.key] = owed
    # Without ``independent_turn`` the hidden turn would run as the ended turn's admitted
    # work instead of being admitted itself.
    with independent_turn():
        dash_bt._spawn(state, _go_on(state, slot, owed))


def cut_by_engine_death(turn: Any) -> bool:
    """The engine died under *turn*: True, and noted, when it is a job's turn KAS started.

    It answered no prompt, so nothing can be sent again, and its end starts the hidden
    turn instead: the notice to show is that Kiro Crew goes on, not that the person must.
    """
    turn._job_turn_cut = bool(turn._prompt_depth == 0 and turn._agent_started and turn._kas_wake)
    return turn._job_turn_cut


def _ended_for_good(turn: Any) -> bool:
    """Whether nothing goes on from *turn*: a person pressed Stop, or its conversation is
    over (``BackgroundTaskStore.conversation_over``), whose close can cancel it."""
    from kiro_crew.dashboard.chat_runner import _stop_pressed

    return _stop_pressed(turn) or bt.STORE.is_over(bt.provider_session(turn.client)[0])


def _say_none_starts(state: Any, slot_key: str) -> None:
    """No hidden turn starts in *slot_key*: say so, and whether the agent has a job's result
    still to read or the turn it took for one failed."""
    unread = held_job_notices.has_owed(dash_bt.slot_session(state, slot_key))
    dash_bt._notice(state, slot_key, _UNREAD_NOTICE if unread else _NOTICE)


def _cut_by_nobody(turn: Any) -> bool:
    """Whether *turn*, a job's wake KAS started, was cancelled with nobody asking for it.

    A session closed under its turn, on an engine other sessions use too, ends one so: the
    close cancels the turn, and no engine dies (``AcpSessionProvider.shutdown``). A Stop is
    read first (:func:`_ended_for_good`). Kiro Crew's own cancel, for a pause, past the wake
    cap or at a second quiet end, leaves a mark on the turn, and so does a cancelled runner:
    a closed tab, the turn's time limit.
    """
    return (
        turn._agent_started
        and turn._stop_reason == TURN_STOP_REASON_CANCELLED
        and not turn._crew_log_error
        and turn._agent_cancel_event is None
        and not turn._agent_cancel_owed
        and not turn._quiet_repeat
    )


def _lost_news(state: Any, slot: Any, turn: Any) -> bool:
    """Whether *turn*, opened for a job's wake, left news untold
    (``held_job_notices.news_lost``)."""
    session_id = dash_bt.slot_session(state, slot.key)
    if bt.provider_session(turn.client)[0] and not bt.provider_jobs_on(turn.client):
        # A live session whose prompts carry no notice (another harness, jobs off). What the
        # one before it left is told in no later turn of it, so it is let go, and one turn
        # goes on where this one opened for the wake that was lost.
        left = held_job_notices.has_owed(session_id)
        held_job_notices.forget(session_id)
        return left and turn._agent_started
    if turn._agent_started and not turn._kas_wake:
        # It opened for a turn of the agent's and read none. When the session it claimed
        # holds none, the one that held it ended first.
        if turn.client is not None and not dash_bt.agent_turn_pending(turn.client):
            bt.STORE.owe_unread(session_id)
        return held_job_notices.has_owed(session_id)
    if not turn._kas_wake:
        return False
    if turn._job_turn_cut or _cut_by_nobody(turn):
        return True
    # A typed turn that failed is retried or reported as any typed turn is.
    ended = turn._stop_reason if turn._agent_started else None
    session_id = bt.provider_session(turn.client)[0]
    return held_job_notices.news_lost(session_id, ended, landed=turn._turn_landed)


async def _go_on(state: Any, slot: Any, owed: Callable[[], bool]) -> None:
    from kiro_crew import crew_pause
    from kiro_crew.dashboard.interrupted_job_turns import _started_turns_on, _stop_began, may_start
    from kiro_crew.dashboard.mate_welcome import dispatch_hidden_turn
    from kiro_crew.dashboard.slot_projection import turn_in_flight
    from kiro_crew.dashboard.slot_queue_repository import holds_sendable_entry, without_notices

    try:
        await asyncio.sleep(background_settle.FAILED_WAKE_SETTLE_SECS)
        turns_on = await asyncio.to_thread(_started_turns_on)
        await crew_pause.ensure_loaded()
        # No await from here to the dispatch: a message sent meanwhile holds the chat already.
        waiting = _waiting(state)
        if waiting.get(slot.key) is not owed:
            return  # a later turn's end took it over, or it was dropped
        if (
            _stop_began(state)
            or state._slots.get(slot.key) is not slot
            or slot.is_closing
            or not owed()
        ):
            del waiting[slot.key]
            return
        if turn_in_flight(slot) or holds_sendable_entry(without_notices(slot._queue)):
            return  # that turn's end decides
        del waiting[slot.key]
        if not turns_on or not may_start(slot):
            _say_none_starts(state, slot.key)
        elif dash_bt.wake_allowed(state, slot.key) and not dispatch_hidden_turn(
            state,
            slot,
            background_settle.FAILED_WAKE_PROMPT,
            human_seen=False,
            sound_automation=True,
            job_wake=True,
        ):
            _say_none_starts(state, slot.key)
    except Exception:  # noqa: BLE001 -- the chat's next message carries the notices
        logger.warning("failed job turn: no turn in %s", slot.key, exc_info=True)


__all__ = ["cut_by_engine_death", "drop", "forget", "note_news_left", "note_turn_end"]
