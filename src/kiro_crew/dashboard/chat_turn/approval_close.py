"""Closing one approval card of a dashboard turn: its future, its row, its audit lines and
its copies on other surfaces, whether the turn still waits or went on without the answer."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.slack_reconnect_wait import wait_for_slack_reconnect
from kiro_crew.dashboard.state import _mark_permission_resolved, row_mid
from kiro_crew.shared_crew.decisions import settle_slot_approval
from kiro_crew.slack.handler import resolve_linked_approval

if TYPE_CHECKING:
    import asyncio

    from kiro_crew.dashboard.chat_runner import (
        crew_log_emit,
        finish_worker_approval,
        keep_code_channel_card,
        logger,
    )


@dataclass(eq=False)
class _OpenApproval:
    """One approval card on screen, and what closing it needs once it is decided."""

    state: Any
    slot: Any
    request_id: str
    future: "asyncio.Future[str]"
    #: The card's transcript row and the metadata it was drawn from.
    row: dict[str, Any]
    meta: dict[str, Any]
    decision_id: str
    trace: Any = None
    crew_log_session: str = ""
    crew_log_turn: Any = None
    #: Its copy in the linked Slack thread, and the relay to a conductor's channel.
    slack_channel: str = ""
    slack_ts: str | None = None
    worker_relay: Any = None
    #: The crew log already has this card's end (``deferred_approvals.retire``).
    log_closed: bool = False
    #: Its ``ApprovalRequested`` hook fire, and the request and session it named: the
    #: close fires ``ApprovalDecided`` only for a card that fired the first.
    hook_requested: "asyncio.Task | None" = None
    hook_event: Any = None
    hook_session_key: str = ""


async def _close_approval(
    card: _OpenApproval,
    outcome: str,
    *,
    host_cause: str = "",
    host_cancelled: bool = False,
    asked_again: bool = False,
) -> tuple[str, bool]:
    """Close *card*, decided as *outcome*: ``(typed rejection reason, a Stop decided it)``.

    *host_cause* names the gateway's own decline, and *host_cancelled* says the task that
    waited was cancelled. *asked_again* says a yes ran nothing and a new card follows. Runs once per card, on every path out of its wait: the turn's own, or the one that
    outlives it (``approval_defer``).
    """
    from kiro_crew.tracing import steps as trace_steps

    state = card.state
    slot = card.slot
    _owns_approval = slot.unregister_approval(card.request_id, card.future)
    # Taken on every path out, so a reason never outlives its request.
    rejection_reason = slot.take_rejection_reason(card.request_id, card.future)
    if _owns_approval and card.decision_id:
        settle_slot_approval(state, card.decision_id, card.future, withdrawn=host_cancelled)
    # The decision is final here and nowhere earlier: every path
    # out of the card's wait converges on this call -- the
    # human's answer, the window expiring, the no-budget decline,
    # a failed Slack delivery, and a cancelled turn. Recording it
    # at the one convergence point is what keeps a single request
    # from being closed twice under two seqs.
    #
    # ``by`` is written only for a decision the HOST made, which
    # is the one attribution this site can prove:
    # ``host_cause`` is set exactly by the gateway's own
    # auto-declines, ``host_cancelled`` marks the task being
    # cancelled out from under an open prompt, and
    # ``_approval_stopped`` carries the ids a STOP rejected. A
    # decision that arrived through the future by none of those
    # routes came from a person at the dashboard or in Slack and
    # this site cannot tell which, so it names nobody rather than
    # guessing "user".
    #
    # A stop resolves the future with an ordinary "rejected" and
    # raises nothing, so it is invisible to both flags; the id is
    # recorded where the stop resolves the future instead. Read
    # ONCE and discarded here, so a later human rejection on this
    # slot cannot inherit the host attribution. No ``cause`` is
    # written for it: the cause vocabulary is the user-facing
    # denial-message set whose lookup falls back to the policy
    # text, so borrowing a name from it would put a sentence about
    # policy in front of someone who simply pressed Stop.
    host_stopped = card.request_id in slot._approval_stopped
    slot._approval_stopped.discard(card.request_id)
    #
    # ``decision`` is the coarse ledger enum, not the resolving
    # surface's wording: the future can carry ``approved_trust_reads``
    # (a scoped-trust approval), which the schema does not list, so
    # it folds to ``approved`` here -- the same reading the UI-mark
    # below takes. Emitting an unlisted value is schema-refused and
    # drops the closer entirely. ``rejected_once`` IS in the enum,
    # so it is carried through as itself: the UI-mark below keeps
    # that outcome distinct too, and folding it into ``rejected``
    # would discard a distinction both the schema and this site's
    # own paths hold.
    if asked_again:
        _crew_log_decision = "asked_again"
    elif outcome in ("approved", "approved_trust_reads"):
        _crew_log_decision = "approved"
    elif outcome == "rejected_once":
        _crew_log_decision = "rejected_once"
    else:
        _crew_log_decision = "rejected"
    if not card.log_closed:
        crew_log_emit.on_approval_decided(
            card.crew_log_session,
            card.crew_log_turn,
            approval_id=card.request_id,
            decision=_crew_log_decision,
            by=("host" if (host_cause or host_cancelled or host_stopped) else ""),
            cause=host_cause,
        )
    # Notify-only ``ApprovalDecided``; it runs after the card's ``ApprovalRequested``.
    if card.hook_requested is not None:
        from kiro_crew.hook_approval_events import decision_of, schedule_approval_decided

        schedule_approval_decided(
            state,
            card.hook_event,
            card.hook_requested,
            session_key=card.hook_session_key,
            decision=decision_of(
                outcome,
                host_deny_cause=host_cause,
                # A Stop rejects an open card nobody answered.
                host_cancelled=host_cancelled or host_stopped,
            ),
        )
    trace_steps.approval_closed(
        card.trace,
        approved=_crew_log_decision == "approved",
        by=trace_steps.decided_by(host=host_cancelled or host_stopped, cause=host_cause),
    )
    # The same attribution decides the approval hold: a decision
    # no host route made came from a person, and a loop paused for
    # approval on this slot resumes because someone is back.
    if not (host_cause or host_cancelled or host_stopped):
        from kiro_crew.autonudge import release_approval_hold_for

        release_approval_hold_for(slot.key, why="an approval was answered")
        from kiro_crew.dashboard.mcp_watch_turns import approval_answered

        approval_answered(slot.key)
        # The same person answer is what a worker's "waits on an approval"
        # report asked for: record it on the worker's item, so its "needs
        # you" clears without waiting for the worker's next report.
        from kiro_crew.dashboard.handlers import work_ledger

        work_ledger.note_approval_answered(state, slot.key)
    # Backstop: the future is now gone, so the permission
    # message MUST NOT be left reading pending — the UI would
    # keep rendering an approval bar whose every button answers
    # 404, and a history reload would resurrect it. The primary
    # resolvers (HTTP slot-approve, Slack click) already mark it
    # and record richer decisions like "trust"/"yolo", so only
    # write when still pending. This is the sole marker for the
    # paths that resolve the future in-process: the approval
    # window's end, the
    # Slack-delivery auto-reject branches, and a no-budget
    # decline the pre-check at the row's append did not already
    # write into the row. The ``approval_resolved`` frame below
    # is what retires the card on every window for those paths.
    _approved = outcome in ("approved", "approved_trust_reads")
    # The press already marked the row "approved"; an asked-again card replaces that.
    if _owns_approval and _mark_permission_resolved(
        [card.row],
        card.request_id,
        "asked_again" if asked_again else "approved" if _approved else "rejected",
        only_if_pending=not asked_again,
    ):
        slot._dirty = True
        # Imported here: the runner does not bind this helper.
        from kiro_crew.dashboard.interaction_coordinator import native_resolution_target

        _resolved_mid = row_mid(card.row)
        state.broadcast_ws(
            "approval_resolved",
            {
                "id": card.request_id,
                "approved": _approved,
                # Keys the frame for the slot-scoped WS gate.
                "slot": slot.key,
                # The runner's own request, named by its row.
                **native_resolution_target(_resolved_mid),
            },
        )
        state.push_slots_update()
    elif _owns_approval and "resolved" in card.meta:
        # A row born resolved (the no-budget pre-check at its
        # append) needs neither the mark nor an
        # ``approval_resolved`` frame -- but the future it
        # registered is gone only now, and the slots snapshot
        # that announced pending_approval=true has to be
        # superseded or the Board keeps the session Blocked.
        state.push_slots_update()
    # Clean up the Slack prompt: remove the registry entry and
    # delete the buttons message now the decision is in.
    if card.slack_ts is not None:
        try:
            resolve_linked_approval(card.slack_channel, card.slack_ts)
            # A code-channel card its Trust answered says so in
            # place; every other card goes once decided.
            # A reconnect may have taken the client the card posted with.
            await wait_for_slack_reconnect(state)
            if state.slack_client and not keep_code_channel_card(card.slack_channel, card.slack_ts):
                await state.slack_client.delete_message(card.slack_channel, card.slack_ts)
        except Exception:
            logger.debug(
                "Failed to clean up linked Slack approval message",
                exc_info=True,
            )
    # A relayed worker card says how it was answered (never raises).
    await finish_worker_approval(
        card.worker_relay,
        outcome,
        deny_cause=host_cause,
        host_ended=bool(host_cancelled or host_stopped),
    )
    return rejection_reason, host_stopped
