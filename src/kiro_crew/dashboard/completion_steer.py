"""Steer a sub-agent completion into the parent's running completion turn.

A completion that finds its parent tab busy waits for the running turn to end and
then starts a turn of its own (``subagent_injection._route_subagent_to_tab``). When
the running turn is itself a completion turn, that second turn often finds nothing
new: the parent read the result from the run's files while it waited.

So, on a harness that reports a steer consumed mid-turn and carries its origin
(``supports_refusal_steer``: kiro and KAS), the completion is steered into the
running turn at its next tool boundary, written as Crew's own text
(``STEER_ORIGIN_AUTOMATION``). It counts as delivered only on that live turn's
steer-consumed echo, matched by equality (``steer_settle``). Anything else -- the
turn ends first, a Stop, a failed write, an echo that does not match -- leaves the
completion on its usual path, so a result is never lost and the worst case is one
extra turn.

It is never steered into a turn a person, an app or a peer started or steered: only
into a turn whose prompt was a sub-agent completion
(``slot._turn_takes_completion_steer``) and that nothing else was steered into.
A run the running turn spawned itself is not steered either: a blocking
``spawn_sub_agents`` call returns it inline in that same turn.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Callable

from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION
from kiro_crew.dashboard.steer_settle import settle_consumed_steers

logger = logging.getLogger(__name__)

#: Seconds the steer write may take before the completion keeps its usual path.
COMPLETION_STEER_WRITE_SECS = 5.0


@dataclass
class CompletionSteer:
    """One completion steered into one running turn.

    ``task`` is the turn it went into: only that turn's own echo settles it.
    ``on_consumed`` runs once, inside the echo handler, when it settles.
    ``queued_as`` names the copy today's path queued after the wait ran out while
    the turn still ran: a later echo in that turn removes that copy.
    """

    text: str
    task: Any
    on_consumed: Callable[[], None]
    consumed: asyncio.Event = field(default_factory=asyncio.Event)
    queued_as: str = ""


def turn_takes_completion_steer(
    state: Any, slot: Any, parent_key: str, carried: tuple[str, ...]
) -> bool:
    """Whether a completion for *parent_key* may be steered into *slot*'s running turn."""
    from kiro_crew.cron_turn_agents import report_runs
    from kiro_crew.dashboard import stop_report_hold
    from kiro_crew.dashboard.chat_utils_injected_rows import SUBAGENT_DELIVERY_KINDS
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    client = getattr(slot, "_acp_client", None)
    task = getattr(slot, "task", None)
    if client is None or task is None or task.done():
        return False
    # The harness's own steer capability is read at the write
    # (``deny_notice.steer_notice_into_refused_turn``): one without it writes nothing.
    if getattr(slot, "_turn_takes_completion_steer", False) is not True:
        return False
    if getattr(slot, "executor", "") == "remote" or getattr(slot, "is_closing", False):
        return False
    if effective_session_key(slot) != parent_key:
        return False
    if getattr(slot, "_active_turn_session_key", "") != parent_key:
        return False
    # A turn anything else was steered into is not only a completion turn.
    if slot._turn_steered or slot._turn_foreign_steered or slot._pending_steers:
        return False
    if stop_report_hold.holds(slot):
        return False
    # A turn that saves nothing would keep a persistent run's answer out of memory.
    if getattr(slot, "_turn_out_of_memory", False) is True:
        return False
    # An older result still queued is delivered first, in order, by the drain.
    if any(e.get("kind") in SUBAGENT_DELIVERY_KINDS for e in getattr(slot, "_queue", ())):
        return False
    # A job's report turn runs under that job's agent and Trust (`report_turn_note`).
    if report_runs(slot.key):
        return False
    # The turn flag is set before the prompt is written and cleared only late in the
    # turn's tail: outside the prompt's flight no tool boundary is left to take it.
    in_flight = getattr(getattr(state, "sessions", None), "turn_prompt_in_flight", None)
    if not callable(in_flight) or in_flight(parent_key) is not True:
        return False
    return _carried_runs_take_steer(state, parent_key, carried)


def _carried_runs_take_steer(state: Any, parent_key: str, carried: tuple[str, ...]) -> bool:
    """Whether every run *carried* names may reach the running turn by steer.

    Not a run the running turn spawned: a blocking ``spawn_sub_agents`` returns it
    inline. A spawn from inside a turn opens that turn's attempt
    (``run_views._session_turn_holding``), so no open attempt means the running turn
    spawned nothing. Not a run whose report is kept out of memory
    (``child_report_mark``) or is a job's report (``report_agent_of``): its own turn
    carries that mark and that agent. An unknown run or a failed read answers False:
    the completion then keeps its usual path.
    """
    from kiro_crew.cron_turn_agents import report_agent_of
    from kiro_crew.dashboard.external_turns import child_report_mark

    mgr = getattr(state, "subagents", None)
    if mgr is None or not carried:
        return False
    token_of = getattr(getattr(state, "sessions", None), "turn_token", None)
    try:
        # Read only: an attempt is opened by a done read, never by this probe.
        token = token_of(parent_key, open_attempt=False) if callable(token_of) else None
    except Exception:
        logger.debug("turn attempt read failed for %s", parent_key, exc_info=True)
        return False
    for agent_id in carried:
        record = mgr.get(agent_id)
        if record is None:
            return False
        spawned_under = getattr(record, "_spawned_under", None)
        if spawned_under is not None and spawned_under == token:
            return False
        if child_report_mark(record) or report_agent_of(record) is not None:
            return False
    return True


async def steer_completion(
    slot: Any, text: str, on_consumed: Callable[[], None], deadline: float
) -> CompletionSteer | None:
    """Write *text* into *slot*'s running turn; the ticket, or None when not written.

    The write is the bounded steer every Crew-written notice takes
    (``deny_notice.steer_notice_into_refused_turn``): only on a harness that reports
    ``supports_refusal_steer``, at most :data:`COMPLETION_STEER_WRITE_SECS`, and never
    past *deadline* (the event loop's clock). The ticket is registered before the
    write, so an echo that arrives before the write returns still settles it.
    """
    from kiro_crew.deny_notice import steer_notice_into_refused_turn

    ticket = CompletionSteer(text=text, task=slot.task, on_consumed=on_consumed)
    slot._completion_steers.append(ticket)
    left = deadline - asyncio.get_running_loop().time()
    try:
        sent = await steer_notice_into_refused_turn(
            slot._acp_client,
            text,
            bound_secs=max(0.0, min(COMPLETION_STEER_WRITE_SECS, left)),
            origin=STEER_ORIGIN_AUTOMATION,
        )
    except asyncio.CancelledError:
        forget(slot, ticket)
        raise
    if not sent and not ticket.consumed.is_set():
        forget(slot, ticket)
        return None
    return ticket


def _edited(entry: dict[str, Any]) -> bool:
    """Whether a person saved an edit to queue *entry*, as the queue records it."""
    rev = entry.get("edit_rev")
    return isinstance(rev, int) and not isinstance(rev, bool) and rev > 0


def settle(slot: Any, snapshot: str) -> None:
    """Settle the completion steers of *slot*'s running turn that *snapshot* names.

    Called from the turn's steer-consumed handler. An empty or unmatched echo
    settles nothing (``settle_consumed_steers``).
    """
    steers = getattr(slot, "_completion_steers", None)
    if not steers:
        return
    live = [t for t in steers if t.task is slot.task and not t.consumed.is_set()]
    if not live:
        return
    still = settle_consumed_steers([t.text for t in live], snapshot)
    for ticket in live:
        if ticket.text in still:
            still.remove(ticket.text)
            continue
        ticket.consumed.set()
        forget(slot, ticket)
        try:
            ticket.on_consumed()
        except Exception:
            logger.warning("completion steer settle callback failed", exc_info=True)


def forget(slot: Any, ticket: CompletionSteer) -> None:
    """Drop *ticket* from *slot*'s list."""
    steers = getattr(slot, "_completion_steers", None)
    if steers and ticket in steers:
        steers.remove(ticket)


async def wait_consumed_or_turn_end(ticket: CompletionSteer, turn: Any, timeout: float) -> bool:
    """Wait until *ticket* is consumed or *turn* ends; True when consumed."""
    consumed = asyncio.ensure_future(ticket.consumed.wait())
    try:
        # `asyncio.wait` cancels neither input, so the turn is not shielded.
        await asyncio.wait({consumed, turn}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        if not consumed.done():
            consumed.cancel()
    return ticket.consumed.is_set()


async def steer_into_completion_turn(
    state: Any,
    slot: Any,
    info: Any,
    *,
    announce: str,
    sub_meta: dict[str, Any],
    on_consumed: Callable[[], None],
    deadline: float,
) -> CompletionSteer | None:
    """Steer the completion *announce* into *slot*'s running completion turn.

    The ticket, or None when it was not written or the turn ended first: the caller
    then takes today's path. A consumed ticket (``consumed`` set) means that turn took
    it: *on_consumed* has run (the caller's delivery bookkeeping) and the card row is
    drawn, best effort, so the caller's route ends. The turn counts as one more
    result-bearing turn for the synthesis gate, and one that took the batch's final
    note is marked, so it must still end on reply text written after that note
    before the synthesis is dropped (`queue_cycle._drop_single_turn_synthesis`).

    An unconsumed ticket means *deadline* passed with the turn still running. It
    stays registered: the caller queues today's copy and names it in
    ``queued_as``, so an echo later in the same turn removes that copy once and
    delivers here instead (no second count: the queued path counted it). An echo
    that finds the copy already drained or edited away delivers nothing more, since
    the copy's own turn does. The caller forgets a ticket it did not queue (:func:`forget`).
    """
    from kiro_crew.constants import SUBAGENT_COMPLETION_META_KEY
    from kiro_crew.dashboard.chat_utils_injected_rows import TEXT_INJECTED_META_KEY
    from kiro_crew.dashboard.external_turns import child_report_mark
    from kiro_crew.dashboard.state import (
        SUBAGENT_FINAL_COMPLETION_NOTE,
        _cut_streamed_segment,
        append_and_surface,
    )

    turn = slot.task
    held: list[CompletionSteer] = []

    def _consumed() -> None:
        queued_as = held[0].queued_as if held else ""
        if queued_as:
            # Only the copy as queued: one drained or edited since is its own turn's.
            copy = next((e for e in slot._queue if e.get("id") == queued_as), None)
            if copy is None or copy.get("content") != announce or _edited(copy):
                return
            if slot.queue_remove_by_id(queued_as) is None:
                return
        else:
            # Delivery bookkeeping first: a failed card write must not leave it undone.
            slot._synthesis_completion_turns += 1
        if announce.rstrip().endswith(SUBAGENT_FINAL_COMPLETION_NOTE):
            slot._turn_took_final_completion_steer = True
        try:
            on_consumed()
        finally:
            try:
                # The turn's text so far stays whole above the card.
                _cut_streamed_segment(slot)
                # The card the queued path would have drawn, where the turn took it.
                append_and_surface(
                    state,
                    slot,
                    "subagent",
                    announce,
                    "",
                    meta={
                        SUBAGENT_COMPLETION_META_KEY: sub_meta,
                        TEXT_INJECTED_META_KEY: True,
                        # It joins the running turn, as a steered message does.
                        "steer": True,
                        **child_report_mark(info),
                    },
                )
            except Exception:
                logger.warning("completion steer card failed for %s", info.id, exc_info=True)
            state.push_slots_update()

    ticket = await steer_completion(slot, announce, _consumed, deadline)
    if ticket is None:
        return None
    held.append(ticket)
    try:
        left = max(0.0, deadline - asyncio.get_running_loop().time())
        await wait_consumed_or_turn_end(ticket, turn, left)
    except asyncio.CancelledError:
        forget(slot, ticket)
        raise
    if ticket.consumed.is_set():
        logger.info("Subagent %s → steered into the running turn of %s", info.id, slot.key)
        return ticket
    if turn.done():
        # The turn ended first: no echo of it can come now.
        forget(slot, ticket)
        return None
    return ticket
