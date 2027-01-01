"""The turn Kiro Crew starts when the turn a background job's end started has failed.

KAS starts a turn when a job ends in an idle chat. When that turn fails (a rate limit, a
short network cut), KAS ends it with the stop reason ``error`` and starts nothing again. Nor
does it when its own process dies during that turn (:func:`cut_by_engine_death`).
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


def _discards(state: Any) -> dict[str, int]:
    """How many times each chat's waiting hidden turn has been dropped, by slot key."""
    discards: dict[str, int] = dash_bt._registry(state).setdefault(
        "failed_job_turn_discards", {}
    )
    return discards


def stamp(state: Any, slot: Any, turn: Any) -> None:
    """Bind *turn* to its chat's discard epoch.

    Only :func:`drop` advances that epoch: a Stop in the idle chat, or a
    committed discard of the conversation (a typed ``/clear``, a pending
    reset, a clear status). A session claim or a provider recycle keeps the
    conversation and never calls :func:`drop`, so it leaves the epoch -- and
    a failed wake's recovery -- untouched, unlike the session generation,
    which every claim advances. Reading the epoch back at registration keeps
    the hidden turn out of a fresh conversation when the discard lands in
    the failed turn's tail, before :func:`note_turn_end` registers it; a
    discard while it waits is already covered by :func:`drop` removing the
    waiting entry. A refused discard never calls :func:`drop`, so the
    recovery stands.
    """
    turn._failed_job_discard_epoch = _discards(state).get(slot.key, 0)


def _discarded(state: Any, slot: Any, turn: Any) -> bool:
    """Whether *turn*'s chat was dropped or discarded after it started."""
    bound = getattr(turn, "_failed_job_discard_epoch", None)
    return bound is not None and _discards(state).get(slot.key, 0) != bound


def drop(state: Any, slot_key: str) -> None:
    """Start no hidden turn in *slot_key* for a turn that ended before now: a person pressed
    Stop in the idle chat, or gave it a fresh conversation."""
    _waiting(state).pop(slot_key, None)
    discards = _discards(state)
    discards[slot_key] = discards.get(slot_key, 0) + 1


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


def cut_by_engine_death(turn: Any) -> bool:
    """The engine died under *turn*: True, and noted, when it is a job's turn KAS started.

    It answered no prompt, so nothing can be sent again, and its end starts the hidden
    turn instead: the notice to show is that Kiro Crew goes on, not that the person must.
    """
    turn._job_turn_cut = bool(turn._prompt_depth == 0 and turn._agent_started and turn._kas_wake)
    return turn._job_turn_cut


def _stopped(turn: Any) -> bool:
    from kiro_crew.dashboard.chat_runner import _stop_pressed

    return _stop_pressed(turn)


def _lost_news(turn: Any) -> bool:
    """Whether *turn* is a job's wake that left news untold (``held_job_notices.news_lost``)."""
    if not turn._kas_wake:
        return False
    if turn._job_turn_cut:
        return True
    # A typed turn that failed is retried or reported as any typed turn is.
    ended = turn._stop_reason if turn._agent_started else None
    session_id = bt.provider_session(turn.client)[0]
    return held_job_notices.news_lost(session_id, ended, landed=turn._turn_landed)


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
        if state._slots.get(slot.key) is not slot or slot.is_closing or _stopped(turn):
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
