"""The credit cap one ``POST /v1/responses`` request asked for (``crew.max_credits``).

A soft cap on the request's own turns: its first one, each continuation such a turn
queues, and the second ``json_schema`` attempt. The engine reports
what a prompt cost only when that prompt ends, so a running prompt is never cut: the cap
decides whether the request may send its *next* one. One gate decides it, where a turn is
admitted (:func:`refuse_spent`). Nobody else's queue entry is dropped for it.

A capped request is not retried after an error or a refusal (:func:`ends_on_error`): each
recovery from one asks first, and gives up with the error instead. A turn the engine ended
normally with its work unfinished (an empty reply, a promise with no action, a stop after a
compaction) did not fail: it is continued as without a cap, through the gate.

Every other turn on the session is handled and billed as it is without a cap, and is not
counted: a person's message, a scheduled job, another session's send, and what the
request led to and hears of later (a sub-agent's report, a workflow's result, a monitor's
or a resource's wake). The cap is therefore no limit on what a request costs in total.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Final

from kiro_crew.credit_math import add_credits, credits_reached
from kiro_crew.dashboard.gateway_notice import (
    GATEWAY_NOTICE_TURN_FAILED_BEFORE_START,
    gateway_notice_meta,
)
from kiro_crew.llm_helpers import good_amount

logger = logging.getLogger(__name__)

#: ``incomplete_details.reason`` of a request its cap kept from sending its next prompt.
BUDGET_EXCEEDED: Final = "budget_exceeded"

#: Why a capped turn is refused on an engine that would let it spend without end.
NEEDS_CREDITS: Final = (
    "crew.max_credits needs an engine that reports credits, and this agent's does not"
)

#: The request's error when the turn time limit cut it and a queued message runs on.
TURN_TIMED_OUT: Final = "The turn reached its time limit."

#: Process-local key on a queued continuation of the capped request's own turn.
_OWN_CONTINUATION_KEY: Final = "_credit_cap_own_continuation"
_CANCEL_CONTINUATION_KEY: Final = "_engine_cancel_continuation"


def begin(slot: Any, cap: float | None) -> None:
    """Hold *cap* on *slot* for the request about to run there; ``None`` is no cap."""
    slot._max_credits = cap
    slot._request_credits = 0.0
    slot._credit_stopped = False
    slot._request_error = None
    slot._request_unstarted_row = None


def counts(slot: Any, started_by_request: bool, entries: tuple[dict[str, Any], ...]) -> bool:
    """Whether a turn starting on *slot* is the capped request's own.

    It is when the request starts it (*started_by_request*), or when every queue entry it
    was drained from is a continuation the request's own turn queued
    (:func:`mark_continuation`). One the owner edited in the queue is the owner's message.
    """
    if getattr(slot, "_max_credits", None) is None:
        return False
    return _runs_request(started_by_request, entries)


def _runs_request(started_by_request: bool, entries: tuple[dict[str, Any], ...]) -> bool:
    """Whether a turn is an API request's own, with or without a cap."""
    return started_by_request or _all_marked(entries, _OWN_CONTINUATION_KEY)


def _all_marked(entries: tuple[dict[str, Any], ...], key: str) -> bool:
    """Whether every drained entry carries *key*. One the owner edited is their message."""
    return bool(entries) and all(e.get(key) and not (e.get("edit_rev") or 0) > 0 for e in entries)


def started(turn: Any, started_by_request: bool, entries: tuple[dict[str, Any], ...]) -> bool:
    """Whether *turn*, starting now, is the capped request's own (:func:`counts`).

    Its ``json_schema`` result turn is told too: under a cap, only the request's own turn
    may hand in the result, so a message that runs after it on the same session cannot
    replace the request's answer.
    """
    # circular import: the structured output module reaches back to the turn runner.
    from kiro_crew.dashboard.crew_api_structured_output import turn_of

    turn._runs_request = _runs_request(started_by_request, entries)
    own = counts(turn.slot, started_by_request, entries)
    if own:
        from kiro_crew.dashboard.state import row_mid  # circular import

        rows = turn.slot.messages
        turn.turn_exit.capped_from = row_mid(rows[-1]) if rows else ""
    if not own and getattr(turn.slot, "_max_credits", None) is not None:
        # From here the chat's rows are not only the request's: keep what they end on
        # now, "" when that is no error. A turn that never ran (admission refused it)
        # left its error here and nowhere else.
        if turn.slot._request_error is None:
            turn.slot._request_error = _ended_on(turn.slot, "") or ""
    data = turn_of(turn.slot)
    if data is not None:
        data.writer_is_request = own or getattr(turn.slot, "_max_credits", None) is None
    return own


def note_billed(turn: Any, credits: float) -> None:
    """Add what *turn* was billed to its request's spend, when the turn counts."""
    if getattr(turn, "_counts_to_cap", False) and good_amount(credits):
        turn.slot._request_credits = add_credits(turn.slot._request_credits, credits)


def mark_continuation(turn: Any, queue_id: str) -> None:
    """Mark the entry *queue_id* that *turn* queued as the request's own, when *turn* is."""
    if not (
        getattr(turn, "_counts_to_cap", False) or getattr(turn, "_runs_request", False) is True
    ):
        return
    for item in turn.slot._queue:
        if item.get("id") == queue_id:
            item[_OWN_CONTINUATION_KEY] = True


def reached(slot: Any) -> bool:
    """Whether the request on *slot* has spent its cap; never, when it has none."""
    cap = getattr(slot, "_max_credits", None)
    return cap is not None and credits_reached(slot._request_credits, cap)


def mark_cancel_continuation(turn: Any, queue_id: str) -> None:
    """Only this queued continuation spends the engine-cancel retry."""
    # circular import: the structured output module reaches back to the turn runner.
    from kiro_crew.dashboard.crew_api_structured_output import turn_of

    for entry in turn.slot._queue:
        if entry.get("id") == queue_id:
            entry[_CANCEL_CONTINUATION_KEY] = True
            data = turn_of(turn.slot)
            if data is not None and getattr(turn, "_runs_request", False) is True:
                data.cancel_continued = True
            break


def is_cancel_continuation(entries: tuple[dict, ...]) -> bool:
    """An edited entry, or a batch with another message, is a new request."""
    return _all_marked(entries, _CANCEL_CONTINUATION_KEY)


def cancel_continued(turn: Any) -> bool:
    """Whether *turn* is the one continuation of a turn the engine cancelled.

    However it ends, no other automatic prompt may follow it: the recoveries of a turn
    that ended by itself ask this, and those of an error or a refusal ask
    :func:`ends_on_error`. The drained entries decide this once as the turn opens.
    """
    return getattr(turn, "_continues_cancelled", False) is True


def ends_on_error(turn: Any) -> bool:
    """Whether *turn* ends on its first error: it is a capped request's own, or the one
    continuation of a turn the engine cancelled.

    Asked at the front of every recovery from an error or a refusal, before a notice, a
    wait, a rewind, a model swap or a queue entry. A session the error broke is
    still reset, and a conversation the engine refuses is still discarded.
    """
    return getattr(turn, "_counts_to_cap", False) is True or cancel_continued(turn)


def is_no_failure(slot: Any, row: dict[str, Any]) -> bool:
    """Whether *row* is the card of a tool call the gateway declined, in a capped request.

    It says why that call did not run. Without a cap the turn is continued after it, and
    the reply that follows clears it.
    """
    from kiro_crew.dashboard.chat_utils import HOST_DECLINE_CAUSE_META_KEY  # circular import

    return slot._max_credits is not None and HOST_DECLINE_CAUSE_META_KEY in (row.get("meta") or {})


def _ended_on(slot: Any, start: str) -> str | None:
    """The error the rows of *slot* from the row *start* end on, read as the answer reads them.

    ``""`` reads every row: the session is the request's own, so all are its.
    """
    # circular imports: both reach back to the turn runner.
    from kiro_crew.dashboard.openai_compat import _TurnOutcome
    from kiro_crew.dashboard.state import row_mid

    outcome = _TurnOutcome()
    for row in slot.messages:
        if start and row_mid(row) == start:
            outcome = _TurnOutcome()  # the rows up to here are earlier turns'
        elif not is_no_failure(slot, row):
            outcome.observe(row)
    return outcome.reason


def note_ended(slot: Any, turn_exit: Any) -> None:
    """Record what an own turn ended on, ``""`` for no error, before the queue moves on.

    Called from the turn's tail, which every exit passes: a local command, a return before
    the session is claimed, and the time limit too. A message that waited behind the turn
    runs next, and neither its reply nor its refusal is the request's.
    """
    if turn_exit.capped_from is None or slot._request_error:
        return
    # circular import: the dispatch module reaches back to the turn runner.
    from kiro_crew.dashboard.turn_dispatch import TURN_CUT

    # The limit writes its card after the queue has moved on, so it is named here.
    if TURN_CUT.get()():
        slot._request_error = TURN_TIMED_OUT
    else:
        slot._request_error = _ended_on(slot, turn_exit.capped_from) or ""


def note_not_started(slot: Any, turn_kwargs: Mapping[str, Any], note: str) -> None:
    """Record *note* as the request's error when the turn admission refused is its own.

    With or without a cap: a turn the request started (``_capped_request``), or its own
    continuation under a cap. The row *note* was written in is kept too: what the session
    writes after it is another turn's, and no part of the answer.
    """
    own = turn_kwargs.get("_capped_request", False) or counts(
        slot, False, turn_kwargs.get("_queued_entries", ())
    )
    if not own:
        return
    # circular import: the dashboard state reaches back to the turn runner.
    from kiro_crew.dashboard.state import row_mid

    slot._request_unstarted_row = row_mid(slot.messages[-1]) if slot.messages else ""
    if not slot._request_error:
        slot._request_error = note


def refuse_spent(turn: Any) -> bool:
    """Whether *turn* may not send its prompt: the one gate every turn of a request passes.

    Asked at admission, before the turn takes a session. A request that failed keeps its
    error as the answer; one that spent the cap is ``budget_exceeded``.
    """
    if not getattr(turn, "_counts_to_cap", False):
        return False
    slot = turn.slot
    if not slot._request_error and reached(slot):
        slot._credit_stopped = True
    return bool(slot._request_error) or slot._credit_stopped


def refuse_claimed(turn: Any, provider: Any) -> bool:
    """Whether the engine that serves *turn* reports no credits; True when refused.

    The request was let in on the engine its settings named, and the owner can change that
    before a turn of it holds its session. Each of its turns is judged on *provider*, the
    session it is about to prompt, and a refused one sends nothing. A ``json_schema``
    result an earlier attempt handed in is whole, so it is given and nothing failed.
    """
    if not getattr(turn, "_counts_to_cap", False):
        return False
    # circular import: the structured output module reaches back to the turn runner.
    from kiro_crew.apps.agent_launch import provider_bills_credits
    from kiro_crew.dashboard.crew_api_structured_output import turn_of

    if provider_bills_credits(provider):
        return False
    logger.warning("A capped turn on %s was given an engine without credits", turn.slot.key)
    data = turn_of(turn.slot)
    if data is not None and data.result is not None:
        turn.slot._credit_stopped = True
    else:
        turn.slot._request_error = NEEDS_CREDITS
        meta = gateway_notice_meta(GATEWAY_NOTICE_TURN_FAILED_BEFORE_START)
        turn.slot.append("error", NEEDS_CREDITS, "msg msg-err", meta=meta)
    return True
