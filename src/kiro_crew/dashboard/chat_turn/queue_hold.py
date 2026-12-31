"""The user hold a queue drain applies, and the queued entries a turn's end starts."""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from kiro_crew.dashboard.chat_utils_injected_rows import (
    SUBAGENT_COMPLETION_KIND,
    _resumes_signout,
    persons_send,
    released_by_hold,
    teardown_hold_active,
)
from kiro_crew.dashboard.queue_edit_hold import edit_hold_blocks_user_turn
from kiro_crew.dashboard.slot_queue_repository import (
    RESTORED_QUEUE_KEY,
    RESTORED_SEND_CHOSEN_KEY,
    run_now_chosen_id,
)
from kiro_crew.edition_locks import runtime_fabric_on

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import DashboardState, _ChatSlot, effective_session_key
    from kiro_crew.dashboard.chat_turn.queue_drain import subagents_hold_user_messages


class _UserHold(NamedTuple):
    teardown: bool
    edit: bool
    auto_priority: bool
    required_queue_id: str | None
    allow_user: bool
    explicit: bool
    users: bool


def _user_hold(
    state: DashboardState,
    slot: _ChatSlot,
    *,
    allow_user_during_subagents: bool = False,
    signout_drain: bool = False,
    required_queue_id: str | None = None,
    priority_id: str | None = None,
) -> _UserHold:
    """Whether the drain holds the user entries of *slot*'s non-empty queue, and
    which entry it was asked or chose to run."""
    explicit_request = bool(required_queue_id)
    teardown_held = teardown_hold_active(state, slot)
    # An open card editor holds the user entries (``queue_edit_hold``). Read before
    # the promotion below, so only the caller's own Run now passes it.
    edit_held = edit_hold_blocks_user_turn(
        slot, run_now=allow_user_during_subagents, selected=required_queue_id
    )
    head = slot._queue[:1]
    resuming = any(map(_resumes_signout, slot._queue)) and head[0].get("_signout_retained")
    allow_user_during_subagents |= bool(signout_drain or resuming) and any(map(persons_send, head))
    # No automatic promotion under a teardown or editor hold: the promoted id would
    # park the cron or sub-agent entry that hold lets through. Run now still selects.
    auto_priority = bool(
        priority_id and not required_queue_id and not teardown_held and not edit_held
    )
    if auto_priority and any(persons_send(i) and i.get("_signout_retained") for i in slot._queue):
        # A person's held prompts keep their order; only one at the head passes a child.
        auto_priority = False
        allow_user_during_subagents = allow_user_during_subagents or persons_send(slot._queue[0])
    if auto_priority:
        required_queue_id = priority_id
        allow_user_during_subagents = True
    elif (
        not required_queue_id
        and not teardown_held
        and not edit_held
        and (chosen := run_now_chosen_id(slot))
    ):
        # A ``session_run_queued`` choice runs next, as its idle path would run it.
        # Held like the promotion above: the mark stays and runs once the hold lifts.
        required_queue_id, allow_user_during_subagents, explicit_request = chosen, True, True

    # A completion still being handed over or queued counts as a child, so a held
    # user message never runs ahead of it; the hold still drains the completion.
    hold_users = bool(
        (teardown_held and not explicit_request)
        or edit_held
        or (
            not allow_user_during_subagents
            and (
                slot._subagent_deliveries_inflight > 0
                or any(item.get("kind") == SUBAGENT_COMPLETION_KIND for item in slot._queue)
                or subagents_hold_user_messages(state, effective_session_key(slot))
            )
        )
    )
    return _UserHold(
        teardown_held,
        edit_held,
        auto_priority,
        required_queue_id,
        allow_user_during_subagents,
        explicit_request,
        hold_users,
    )


def _throttle_hold(state: DashboardState, slot: _ChatSlot) -> bool:
    """Whether a dispatched worker's throttle retry still waits out its backoff off the turn.

    The worker recovery starts the drain when the hold ends (runtime fabric on only).
    """
    if not runtime_fabric_on():
        return False
    from kiro_crew.dashboard import worker_recovery  # noqa: PLC0415 -- on only

    return worker_recovery.holding(state, slot)


def turn_end_starts(state: DashboardState, slot: _ChatSlot) -> frozenset[str]:
    """Ids of the queued entries the drain at this turn's end may start on its own,
    by the drain's own Pause all, user hold and restored-card rules."""
    # Imported here: this module's functions run on the composing module's globals.
    from kiro_crew import crew_pause
    from kiro_crew.dashboard import responsive_chat
    from kiro_crew.dashboard.chat_utils_injected_rows import WEBHOOK_UNREAD_KEY

    if not slot._queue or crew_pause.holds_queue(slot):
        return frozenset()
    hold = _user_hold(state, slot, priority_id=responsive_chat.first_priority_id(slot))
    if hold.users:
        system_only = hold.teardown or hold.edit
        starts = [i for i in slot._queue if released_by_hold(i, system_only=system_only)]
    else:
        starts = [
            i
            for i in slot._queue
            if (not i.get(RESTORED_QUEUE_KEY) or i.get(RESTORED_SEND_CHOSEN_KEY))
            and not i.get(WEBHOOK_UNREAD_KEY)
        ]
    return frozenset(str(i["id"]) for i in starts if isinstance(i, dict) and i.get("id"))
