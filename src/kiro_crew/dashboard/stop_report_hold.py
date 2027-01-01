"""After a person's Stop, a dashboard tab's sub-agent reports wait for its next turn.

``docs/system-specs/modules/subagent.md``, "Dashboard Stop and subagent UI". Stop
ends the parent's turn and leaves its sub-agents running. A person's press on the
stop route holds the tab (:func:`hold`). While it is held, each sub-agent report the
tab is handed waits aside (:func:`set_aside`), so a finishing child starts no turn and
no reader counts its report as work the runner will start; an armed fan-out synthesis
stays armed and does not fire (:func:`holds`). The next turn that is not a re-run, or
a Continue, puts the reports back at the head of the queue (:func:`release`), and that
turn's end delivers them. A discarded conversation drops them and the synthesis they
armed (:func:`drop`); the hold stays for that next turn, since a child of the dropped
conversation may still report. The open approval cards of that conversation close with it.
A tab bound to another session since the Stop drops
what it held at its next drain, report or turn (:func:`end_if_rebound`).
"""

from __future__ import annotations

import json
import logging
from typing import Any

from kiro_crew.constants import SUBAGENT_COMPLETION_PREFIX
from kiro_crew.dashboard import deferred_approvals, pause_cut_note
from kiro_crew.dashboard.chat_runner import (
    _REPLAYS_COMPLETION_KEY,
    settle_drained_subagent_notices,
)
from kiro_crew.dashboard.chat_utils_injected_rows import SUBAGENT_COMPLETION_KIND
from kiro_crew.dashboard.recovery_replays import ENTRY_FAMILIES, replays_of
from kiro_crew.dashboard.slot_queue_repository import MAX_LIVE_QUEUE_ENTRIES

logger = logging.getLogger(__name__)

#: Byte cap on a held tab's sub-agent reports; they stay in memory, never on the line.
HELD_REPORTS_MAX_BYTES = 256_000


def _ledger_replays(slot: Any) -> set[str]:
    """The queue ids the recovery-replay ledger tracks: a Stop that moves the stop
    count revokes those at the drain (``_drop_revoked_replays``)."""
    replays = replays_of(slot)
    return {entry for family in ENTRY_FAMILIES for entry in replays.entry_ids(family)}


def _reports(slot: Any) -> list[dict[str, Any]]:
    """*slot*'s queued reports: completions, and recoveries that replay one verbatim
    (``_a_completion_is_queued``) unless the replay ledger revokes them at the drain."""
    ledger = _ledger_replays(slot)
    return [
        item
        for item in slot._queue
        if item.get("kind") == SUBAGENT_COMPLETION_KIND
        or (item.get(_REPLAYS_COMPLETION_KEY) is True and item.get("id") not in ledger)
    ]


def _flagged(slot: Any) -> bool:
    """Whether a person's Stop set *slot*'s hold (a test double without the field: no)."""
    return getattr(slot, "_reports_held", False) is True


def holds(slot: Any) -> bool:
    """Whether a person's Stop holds *slot*: no report or synthesis starts a turn there.

    A tab bound to another session since the Stop stays held until a drain, a report
    or a turn reaches it (:func:`end_if_rebound`), so nothing the Stop kept for the
    dashboard session fires in the bound one meanwhile.
    """
    return _flagged(slot)


def kept(slot: Any) -> int:
    """How much a person's Stop keeps for *slot*'s next turn: its held reports, and one
    for the synthesis they armed. Quiescence and the idle sweep read it."""
    if not _flagged(slot):
        return 0
    reports = len(getattr(slot, "_held_reports", None) or ())
    return reports + (1 if getattr(slot, "_pending_synthesis", False) else 0)


def _size(item: dict[str, Any]) -> int:
    """An entry's size as the saved queue's budget measures one: its JSON, escaped."""
    return len(json.dumps(item, default=str))


def end_if_rebound(state: Any, slot: Any) -> bool:
    """End the hold of a tab bound to another session since the Stop; whether it did.

    What it held was the dashboard session's, so it is dropped (:func:`release`), and
    the bound session's own reports and synthesis run as they would without a Stop.
    """
    if _flagged(slot) and slot.linked_session_key:
        release(state, slot)
        return True
    return False


def hold(state: Any, slot: Any) -> list[dict[str, Any]] | None:
    """Hold *slot*'s sub-agent reports; the queue as it was, or None if not held here.

    A tab bound to another session (a channel thread, a cron or workflow run) is
    never held: that session's turns can start on its own path, past the dispatch
    gate that ends the hold. The reports already queued are set aside at once.
    """
    if slot.linked_session_key or holds(slot):
        return None
    before = list(slot._queue)
    slot._reports_held = True
    set_aside(state, slot)
    if not slot.running:
        # Else the turn's end does it: the desktop run of this chat is over with the Stop.
        from kiro_crew.computer_use.desktop_agent import hold as desktop_hold
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        desktop_hold.get_hold().turn_ended(effective_session_key(slot))
    return before


def undo(slot: Any, before: list[dict[str, Any]]) -> None:
    """Take back a :func:`hold` that held nothing: the Stop never took effect.

    Called with no await since :func:`hold`, so *before* is still the queue's order.
    """
    slot._queue[:] = before
    slot._held_reports = []
    slot._reports_held = False


def set_aside(state: Any, slot: Any) -> bool:
    """Move a held *slot*'s queued reports aside; whether any moved.

    Past ``MAX_LIVE_QUEUE_ENTRIES`` held reports, the live queue's own count bound, or
    :data:`HELD_REPORTS_MAX_BYTES` of them (each whole entry, as the saved queue
    measures one), the hold ends instead and they go back to the queue. A tab bound
    to another session since the Stop ends its hold here (:func:`end_if_rebound`).
    """
    if end_if_rebound(state, slot) or not holds(slot):
        return False
    reports = _reports(slot)
    count = len(slot._held_reports) + len(reports)
    size = sum(_size(item) for item in [*slot._held_reports, *reports])
    if count > MAX_LIVE_QUEUE_ENTRIES or size > HELD_REPORTS_MAX_BYTES:
        logger.warning(
            "Stop hold on slot %s ended: %d sub-agent reports of %d bytes, past the %d-entry"
            " or %d-byte cap",
            slot.key,
            count,
            size,
            MAX_LIVE_QUEUE_ENTRIES,
            HELD_REPORTS_MAX_BYTES,
        )
        _end(slot)
        return False
    if not reports:
        return False
    slot._held_reports.extend(reports)
    moved = {id(item) for item in reports}
    slot._queue[:] = [item for item in slot._queue if id(item) not in moved]
    return True


def remove(slot: Any, queue_id: str) -> bool:
    """Take the held entry *queue_id* off *slot*, as ``queue_remove_by_id`` does a queued one."""
    kept = [item for item in slot._held_reports if item.get("id") != queue_id]
    removed = len(kept) != len(slot._held_reports)
    slot._held_reports = kept
    return removed


def release(state: Any, slot: Any) -> None:
    """End *slot*'s hold: its reports go back to the head of the queue, in order.

    A tab bound to another session since the Stop (``hold`` refuses a bound one)
    runs there now, so what it held for the dashboard session is dropped instead. Every
    new turn of a bound tab comes through here, so its open approval cards stay.
    """
    if slot.linked_session_key:
        _drop_reports(state, slot, None)
    _end(slot)


def take(slot: Any, queue_ids: set[str] | None = None) -> list[dict[str, Any]]:
    """Take what *slot* holds (only *queue_ids*, when given) for a discarded
    conversation; the caller settles it."""
    held = list(getattr(slot, "_held_reports", ()))
    taken = [item for item in held if queue_ids is None or item.get("id") in queue_ids]
    if not taken:
        return []
    gone = {id(item) for item in taken}
    slot._held_reports = [item for item in slot._held_reports if id(item) not in gone]
    return taken


def drop(state: Any, slot: Any, queue_ids: set[str] | None = None) -> None:
    """A discarded conversation: drop what was held for it (only *queue_ids*, when
    given), settling its delivery as a drained queue's (``settle_drained_subagent_notices``),
    and, once nothing is held, the synthesis it kept armed, as
    ``_drop_single_turn_synthesis`` consumes one. With the whole conversation go its open
    approval cards and the late answers to them."""
    if queue_ids is None:
        deferred_approvals.retire_cut_cards(slot, ())
    _drop_reports(state, slot, queue_ids)


def discard(state: Any, slot: Any) -> None:
    """All of *slot*'s sub-agents were stopped: settle and drop, now, each report
    that waits, queued or held, the notice of one that could not be delivered, the synthesis
    they armed and the open cards. The next turn finds none of them."""
    deferred_approvals.retire_cut_cards(slot, ())
    reports = [*slot._held_reports, *_reports(slot)]
    slot._held_reports = []
    gone = {id(item) for item in reports}
    slot._queue[:] = [item for item in slot._queue if id(item) not in gone]
    # That list also holds what the gateway tells the chat of other things.
    waiting = slot._pending_subagent_failures
    notices = [text for text in waiting if text.startswith(SUBAGENT_COMPLETION_PREFIX)]
    waiting[:] = [text for text in waiting if text not in notices]
    if told := [*(str(item.get("content") or "") for item in reports), *notices]:
        settle_drained_subagent_notices(state, slot, told)
    _drop_synthesis(slot)


def settle_prompt_notices(state: Any, turn: Any) -> None:
    """*turn* ended: settle what its prompt told the agent, if the model read it.

    Otherwise the notices go back to the front, still owed, so they are announced again."""
    if turn._consumed_reported:
        deferred_approvals.note_heard(turn.slot, turn.message)
    if notices := turn._drained_subagent_notices:
        if turn._consumed_reported:
            settle_drained_subagent_notices(state, turn.slot, notices)
        else:
            turn.slot._pending_subagent_failures[:0] = pause_cut_note.still_due(turn.slot, notices)


def _drop_synthesis(slot: Any) -> None:
    slot._pending_synthesis = False
    slot._synthesis_armers.clear()
    slot._synthesis_rechecks = 0
    slot._synthesis_completion_turns = 0
    slot._synthesis_final_turn_ran = False


def _drop_reports(state: Any, slot: Any, queue_ids: set[str] | None) -> None:
    """The part of :func:`drop` that is about the held reports and their synthesis."""
    taken = take(slot, queue_ids)
    if taken:
        settle_drained_subagent_notices(
            state, slot, [str(item.get("content") or "") for item in taken]
        )
    if _flagged(slot) and not slot._held_reports:
        _drop_synthesis(slot)


def _end(slot: Any) -> None:
    """End the hold: the reports go back to the head of the queue, in order."""
    slot._reports_held = False
    if slot._held_reports:
        slot._queue[0:0] = slot._held_reports
        slot._held_reports = []
