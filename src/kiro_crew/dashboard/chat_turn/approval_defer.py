"""An approval card its turn does not wait out: the call is declined for now, the agent goes
on, and the answer that comes later reaches the agent and the same call made again."""

from __future__ import annotations

import asyncio
import functools
import json
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import deferred_approvals
from kiro_crew.dashboard.approval_opener import (
    OpenerMarks,
    marks_of,
    marks_to_reopen,
    opener_of,
)
from kiro_crew.dashboard.chat_delivery import EXPANSIONS_OFF_META_KEY
from kiro_crew.dashboard.chat_utils import HOST_DECLINE_CAUSE_META_KEY
from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_META_KEY, override_decision
from kiro_crew.dashboard.grant_answers import (
    ANSWERED_BY_SESSION,
    answered_by_a_mode,
    swept_by_yolo,
)
from kiro_crew.dashboard.state import (
    APPROVAL_ANSWERED_RECOVERY_PREFIX,
    parse_cls_meta,
    row_mid,
)
from kiro_crew.deny_notice import (
    DENY_CAUSE_APPROVAL_DEFERRED,
    REFUSED_TURN_RESUME_MAX,
    host_reject_kwargs,
    steer_notice_into_refused_turn,
)
from kiro_crew.external_message_contract import with_out_of_memory
from kiro_crew.tool_row_prefix import tool_row

if TYPE_CHECKING:
    from collections.abc import Callable

    from kiro_crew.dashboard.chat_runner import _log_task_exception, _run_chat, logger, sel
    from kiro_crew.dashboard.chat_turn.approval_close import _close_approval, _OpenApproval
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import (
        _redact_display_text,
        _reject_attributed,
        _steer_policy_notice,
    )
    from kiro_crew.dashboard.chat_turn.host_refusals import _take_over_refusal
    from kiro_crew.dashboard.chat_turn.tool_rows import _tool_meta
    from kiro_crew.dashboard.chat_turn.turn_entry import (
        _directive_reply_optional,
        _session_stop_generation,
    )
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn

#: What the agent reads as the reason its call did not run yet.
_WAITING_REASON = "waiting for approval"
#: The most of a call's own text the prompt about its answer repeats.
_ANSWER_INPUT_MAX = 2000


async def _defer_approval(
    turn: _ChatTurn,
    event: Any,
    card: _OpenApproval,
    key: str,
    *,
    session_kinds: tuple[str, ...],
    settle_by_session: Callable[[], Any],
    hold_loops_after: float,
) -> None:
    """Let *turn* go on while *card*, for the call *key* names, stays open.

    A yes for the session that covers *session_kinds* still answers it, by
    *settle_by_session* (``session_approvals.answered_with``).
    *hold_loops_after* is how much of the configured approval window is left: a
    monitoring loop on the chat is held once it passes, as it is for an expired card.
    """
    slot = turn.slot
    earlier = turn._call_yeses.pop(event.tool_call_id or "", [])
    from kiro_crew.shared_crew import decisions as shared_decisions

    entry = slot._deferred_approvals[card.request_id] = deferred_approvals.DeferredApproval(
        card.request_id,
        card.future,
        key,
        card.row,
        card,
        card.slot._late_answers,
        # Bound now: the chat's agent can be switched while the card is open.
        _decision_log(turn, event),
        turn._tool_group,
        earlier=earlier,
        asked_by=marks_of(
            turn,
            key,
            asker=shared_decisions.approval_initiator(card.state, slot, card.decision_id),
            # As its retry has it (``turn_ledgers._queue_recovery``): a person who wrote
            # into the turn since is owed the usual mirror.
            reply_only=turn._mirror_reply_only is True
            and (not turn._directive_channel_origin or _directive_reply_optional(turn)),
        ),
    )
    turn._approval_deferred = True
    # Before the first await below: a turn cancelled there still leaves a card someone
    # closes.
    task = asyncio.create_task(
        _finish_deferred(
            turn,
            entry,
            _named_call(event, card, [yes.title for _, yes in earlier]),
            session_kinds=session_kinds,
            settle_by_session=settle_by_session,
            hold_loops_after=hold_loops_after,
        )
    )
    turn.state._background_tasks.add(task)
    task.add_done_callback(turn.state._background_tasks.discard)
    task.add_done_callback(_log_task_exception)
    await _decline_for_now(turn, event)


def _reject_group(turn: _ChatTurn, state: Any, slot: Any, group: object) -> None:
    """A person rejected all of *group*: close its other open cards, and ask for no more of it.

    Both ways a card is waited for end here: "Reject all" on one the turn went on from, and
    on the one it waits at. Once the agent went on to other calls, only the open cards of
    the group are left to reject.
    """
    waiting = [
        (entry.request_id, entry.future)
        for entry in slot._deferred_approvals.values()
        if entry.group is group
    ]
    if group is turn._tool_group and not turn._over:
        slot._batch_rejected = True
        slot._batch_rejected_cause = ""
        turn._batch_cascade_steered = False
        if turn._card_waited is not None:
            waiting.append(turn._card_waited)
    for request_id, future in waiting:
        state.resolve_slot_approval(slot, request_id, False, expected_future=future)


def _hold_yes(
    turn: _ChatTurn,
    event: Any,
    key: str,
    row: dict[str, Any],
    future: asyncio.Future[str],
    late: deferred_approvals.LateAnswer | None,
    by_session: bool,
) -> None:
    """Remember the yes *event* just got, until its call runs or a further ask is put off.

    *late* is the late answer that yes is, when no click just gave it: its hour goes on.
    *by_session*: a yes for the session on another card gave it.
    """
    if key and event.tool_call_id:
        yes = _answer_kept(row, future, future.result(), allowed=True)
        if late is not None:
            yes.expires_at = late.expires_at
        yes.by_mode = yes.by_mode or by_session
        yes.title = _redact_display_text(event.title or "")
        turn._call_yeses.setdefault(event.tool_call_id, []).append((key, yes))


def _answer_kept(
    row: dict[str, Any],
    future: asyncio.Future[str],
    answered: str,
    *,
    allowed: bool,
    reason: str = "",
) -> deferred_approvals.LateAnswer:
    """What the card of *row* was answered with, for the same call made again."""
    from kiro_crew.dashboard import session_approvals

    return deferred_approvals.LateAnswer(
        # The chat's read-only auto-approve is already on: the call needs only its yes.
        outcome="approved" if answered == "approved_trust_reads" else answered,
        allowed=allowed,
        resolved=str((parse_cls_meta(row.get("cls") or "") or {}).get("resolved") or ""),
        # "Trust reads" is also the person's own yes to a call that is no read.
        by_mode=answered != "approved_trust_reads"
        and (swept_by_yolo(row) or answered_by_a_mode(row)),
        session_yes=session_approvals.is_session_yes(future),
        reason=reason,
        expires_at=deferred_approvals.late_answer_deadline(),
    )


def _decision_log(turn: _ChatTurn, event: Any) -> Callable[..., None]:
    """What writes a decision about *event* to the security event log."""
    return functools.partial(
        sel().log_tool_invocation,
        session_key=turn.session_key,
        agent=turn.slot.agent or "kirocrew",
        source="dashboard",
        tool_name=_redact_display_text(event.title or ""),
        tool_kind=event.tool_kind,
        request_id=event.request_id,
    )


def _log_card_end(
    entry: deferred_approvals.DeferredApproval, decided: str, *, by_session: bool, cancelled: bool
) -> None:
    """Log how *entry*'s card ended: the log has its call as declined for now.

    A retired card is logged where it is retired. An approved call is logged once more,
    under its own request, when it is made again.
    """
    if entry.retired:
        return
    stopped = entry.request_id in entry.card.slot._approval_stopped
    if stopped or cancelled:
        why = "stopped" if stopped else "cancelled"
        entry.log(outcome="rejected", metadata={"reason": why, "by": "host"})
        return
    metadata = {"reason": "late_answer"}
    outcome = "rejected_once" if decided == "rejected_once" else "rejected"
    if decided in ("approved", "approved_trust_reads"):
        outcome = "approved"
        granted = "yolo" if swept_by_yolo(entry.row) else ANSWERED_BY_SESSION if by_session else ""
        if granted:
            outcome, metadata["answered_by"] = "auto_approved", granted
    entry.log(outcome=outcome, metadata=metadata)


async def _decline_for_now(turn: _ChatTurn, event: Any) -> None:
    """Decline *event* because its card is still open, and tell the agent so."""
    slot = turn.slot
    title = _redact_display_text(event.title or "")
    _decision_log(turn, event)(
        outcome="rejected", metadata={"reason": DENY_CAUSE_APPROVAL_DEFERRED}
    )
    reason = host_reject_kwargs(event, _WAITING_REASON, cause=DENY_CAUSE_APPROVAL_DEFERRED).get(
        "reason", ""
    )
    steered: list[str] = []
    await _steer_policy_notice(
        turn.client,
        title,
        _WAITING_REASON,
        steered,
        cause=DENY_CAUSE_APPROVAL_DEFERRED,
        reason_sent=bool(reason),
        checkin_slot=slot,
    )
    await _reject_attributed(turn.client, event.request_id, attribution="steered", reason=reason)
    if steered or reason:
        slot.append(
            "tool",
            tool_row("refused", f"{title} ({_WAITING_REASON})"),
            "msg msg-tool",
            meta={
                **(_tool_meta(event) or {}),
                HOST_DECLINE_CAUSE_META_KEY: DENY_CAUSE_APPROVAL_DEFERRED,
            },
        )
        return
    # This backend takes no word during a turn, and may end the turn on the rejection:
    # the refusal recovery tells the agent, within its own cap.
    _take_over_refusal(
        turn,
        title,
        _WAITING_REASON,
        DENY_CAUSE_APPROVAL_DEFERRED,
        owed=slot._refusal_recovery_depth < REFUSED_TURN_RESUME_MAX,
    )


def _named_call(event: Any, card: _OpenApproval, asked: list[str]) -> str:
    """How the prompt about the answer names the call: its title and, when short, its input.

    The first line is what the page shows as approved, so it is this question's own title.
    The next names the call by the questions *asked* about it before: the agent knows it
    by its command, not by the folder it was then asked about.
    The card of an AWS access call shows the account and role the host found, which are the
    person's to read, so that call is named by the arguments the agent gave.
    """
    from kiro_crew.aws_vend import state as aws_state

    title = _redact_display_text(event.title or "")
    if asked:
        title = f"{title}\nIt is a further question about this call: {' · '.join(asked)}"
    shown = str(card.meta.get("tool_input") or "")
    if aws_state.is_access_call(event):
        shown = _redact_display_text(
            json.dumps(aws_state.call_arguments(event) or {}, ensure_ascii=False)
        )
    if not shown or shown == title or len(shown) > _ANSWER_INPUT_MAX:
        return title
    return f"{title}\n{shown}"


async def _finish_deferred(
    turn: _ChatTurn,
    entry: deferred_approvals.DeferredApproval,
    named: str,
    *,
    session_kinds: tuple[str, ...],
    settle_by_session: Callable[[], Any],
    hold_loops_after: float,
) -> None:
    """Wait for *entry*'s answer however long it takes, close its card, and pass it on."""
    cards = entry.card.slot._deferred_approvals
    try:
        kept = await _keep_deferred(
            turn,
            entry,
            named,
            session_kinds=session_kinds,
            settle_by_session=settle_by_session,
            hold_loops_after=hold_loops_after,
        )
    finally:
        # Not before its yes is kept: until then the same call made again is this card's.
        if cards.get(entry.request_id) is entry:
            del cards[entry.request_id]
    if kept is not None:
        card = entry.card
        await _pass_on_answer(
            turn, card.state, card.slot, entry.key, *kept, asked_by=entry.asked_by
        )


async def _keep_deferred(
    turn: _ChatTurn,
    entry: deferred_approvals.DeferredApproval,
    named: str,
    *,
    session_kinds: tuple[str, ...],
    settle_by_session: Callable[[], Any],
    hold_loops_after: float,
) -> tuple[deferred_approvals.LateAnswer, str] | None:
    """Wait for *entry*'s answer, close its card and keep the answer for its call.

    Returns the answer and what the agent is told; ``None`` when nobody answered, or the
    work the card was for has ended.
    """
    from kiro_crew.dashboard import session_approvals

    card, key = entry.card, entry.key
    chat, future = card.slot, card.future
    answered = "rejected"
    cancelled = False
    by_session: list[bool] = []

    def settle() -> None:
        if not future.done():
            settle_by_session()
            by_session.append(future.done())

    try:
        with session_approvals.answered_with(chat, session_kinds, settle):
            done, _ = await asyncio.wait({future}, timeout=max(0.0, hold_loops_after))
            if not done:
                _hold_loops(chat)
                await asyncio.wait({future})
        answered = future.result()
    except asyncio.CancelledError:
        cancelled = True
        raise
    finally:
        # The hour runs from the click, not from the end of the close below.
        expires_at = deferred_approvals.late_answer_deadline()
        # An override card is approved by its own answers alone (``override_decision``).
        is_override = bool(card.meta.get(DENY_OVERRIDE_META_KEY))
        decided = override_decision(answered)[0] if is_override else answered
        # Before the close, which can wait on Slack.
        _log_card_end(entry, decided, by_session=any(by_session), cancelled=cancelled)
        reason, stopped = await _close_approval(
            card, decided, host_cancelled=cancelled or entry.retired
        )
    if entry.retired or stopped:
        # Nobody answered. The row was settled before the future, so the close above told
        # no page: this card has no turn whose end clears it there.
        from kiro_crew.dashboard.interaction_coordinator import native_resolution_target

        card.state.broadcast_ws(
            "approval_resolved",
            {
                "id": card.request_id,
                "approved": False,
                "slot": chat.key,
                **native_resolution_target(row_mid(card.row)),
            },
        )
        card.state.push_slots_update()
        return None
    turn._approval_deferred = False
    allowed = decided in ("approved", "approved_trust_reads")
    if answered == "approved_trust_reads":
        await _trust_reads(card.state, chat)
    if decided == "rejected" and not is_override:
        _reject_group(turn, card.state, chat, entry.group)
    if chat._late_answers is not entry.answers:
        # The work ended after the answer: before this woke, or while the card closed
        # (that can wait on Slack).
        return None
    if allowed and session_approvals.is_session_yes(future) and not is_override:
        # Now, not when the call is made again: it answers the other open cards of the
        # same kinds. An override's scope is kept once its call is judged again.
        session_approvals.remember(chat, session_kinds)
    answer = _answer_kept(card.row, future, answered, allowed=allowed, reason=reason)
    answer.expires_at = expires_at
    answer.by_mode = answer.by_mode or any(by_session)
    earlier = entry.earlier if allowed else []
    # Each yes keeps its own hour: this click answers one question, not the earlier ones.
    for asked, yes in (*earlier, (key, answer)):
        deferred_approvals.keep_late_answer(chat, asked, yes)
    return answer, _answer_text(named, allowed, reason)


def _session_stopped(turn: _ChatTurn) -> bool:
    """Whether a Stop reached *turn*'s session, from any surface, since the turn began.

    Narrower than ``_stop_pressed``: neither a message that cut the turn nor a press that
    was then refused (a "Run now" with a bad body, a Stop during a compaction) ends the
    work the open cards are for.
    """
    return _session_stop_generation(turn) != turn._session_stop_gen_at_entry


def _leave_open_cards(turn: _ChatTurn) -> None:
    """At *turn*'s end, let go of the cards it leaves open; close them when a Stop reached it.

    The dashboard's Stop closed those it found. This is for a Stop from a linked channel,
    which ends the session's turn and never reaches the chat, and for a card drawn between
    the press and the turn's end.
    """
    turn._over = True
    try:
        if not _session_stopped(turn):
            return
        # circular: chat_handlers imports the chat runner
        from kiro_crew.dashboard.chat_handlers import _reject_pending_approvals

        _reject_pending_approvals(turn.slot, open_cards_only=True)
    except Exception:
        logger.warning("Closing the stopped chat's open cards failed", exc_info=True)


def _hold_loops(slot: Any) -> None:
    """Hold a monitoring loop on *slot*: nobody answered for the whole approval window."""
    try:
        from kiro_crew.autonudge import get_instance  # circular: autonudge -> chat_runner

        service = get_instance()
        if service is not None:
            service.notify_approval_stalled(slot.key)
    except Exception:
        logger.debug("autonudge.notify_approval_stalled failed", exc_info=True)


async def _trust_reads(state: Any, slot: Any) -> None:
    """Turn on the chat's read-only auto-approve, as a card's "trust reads" answer asks."""
    slot._trust_reads = True
    # A person chose this slot's mode: its creator's changes stop reaching it.
    slot._posture_inherited = False
    from kiro_crew.dashboard import mode_scope

    # On disk before the approved call runs; a refused write raises the not-saved notice.
    await mode_scope.record_or_notify(state)
    # A Kiro Workflows step that asked under this chat's previous mode is
    # judged again. The answer approves this one request and no other held
    # call, the chat's own or a step's.
    from kiro_crew.dashboard.kas_workflow_triggers import recheck_step_approvals

    await recheck_step_approvals()


def _answer_text(named: str, allowed: bool, reason: str) -> str:
    """What the agent is told about the answer to the call *named*."""
    if allowed:
        return (
            f"{APPROVAL_ANSWERED_RECOVERY_PREFIX}\n"
            f"The person approved the call that was waiting for approval:\n{named}\n\n"
            "It has not run. If you have not made it again since, make the same call now, "
            "with exactly the same arguments, then finish the work that waited for it. If "
            "it already ran, do not run it again."
        )
    why = f"\nThey wrote: {_redact_display_text(reason)}\n" if reason else " "
    return (
        f"{APPROVAL_ANSWERED_RECOVERY_PREFIX}\n"
        f"The person rejected the call that was waiting for approval:\n{named}\n\n"
        f"It did not run.{why}Do not make it again."
    )


async def _pass_on_answer(
    turn: _ChatTurn,
    state: Any,
    slot: Any,
    key: str,
    answer: deferred_approvals.LateAnswer,
    text: str,
    *,
    asked_by: OpenerMarks = OpenerMarks(),
) -> None:
    """Tell the agent about *answer*: inside *turn*, the card's own, else in a turn of its own.

    That turn opens with the marks of *asked_by*, the one *turn*'s cards ask for.

    Another turn that runs now is waited for and told nothing: a person in a linked channel
    may have started it, and the call and the typed reason are not theirs to read. So is
    *turn* itself once such a person's message reached it.
    A turn that has not used an approval by its end is followed by one that can, so an
    approved call is never left waiting for a person's next message. Its hour still counts
    from the click: past it, the call made again draws a new card. A plain rejection
    starts no turn: the agent was already told to do without the call.
    """
    task = slot.task
    told = False
    answers = slot._late_answers
    try:
        if task is not None and not task.done():
            if not turn._over and opener_of(slot, turn) == asked_by.opener:
                told = await steer_notice_into_refused_turn(slot._acp_client, text)
            await asyncio.wait({task})
    finally:
        waits = deferred_approvals.late_answer_waits(slot, key, answer)
        if waits and not answer.allowed:
            # Kept only to see here that no Stop, and no later answer, took its place.
            del answers[key]
    if not waits and not (answer.dropped and slot._late_answers is answers):
        return
    if not answer.allowed and (told or not answer.reason):
        return
    if slot.is_closing or state._slots.get(slot.key) is not slot:
        return
    from kiro_crew.dashboard.chat_utils_injected_rows import APPROVAL_ANSWERED_PROMPT_KIND
    from kiro_crew.dashboard.slot_buffers import flush_restored_hold
    from kiro_crew.shared_crew import turn_gate
    from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY

    # A person's click starts this turn, so a note held for them goes above its row.
    flush_restored_hold(slot, logger=logger)
    marks = marks_to_reopen(slot, asked_by)
    waiting = {item["id"] for item in slot._queue}
    # Started now it is charged to the same person as from the queue (``queue_drain``), and
    # is no part of the turn this task was made in.
    asker = turn_gate.queued_initiator([{"meta": {MESSAGE_AUTHOR_META_KEY: marks.author}}])
    with turn_gate.independent_turn(), turn_gate.initiated_by(asker):
        slot.enqueue_or_run_prompt(
            text,
            functools.partial(
                _run_chat,
                _synthetic_payload=True,
                _text_injected=True,
                # It can hold a person's words, and a skill they name there is only named.
                _expansions_off=True,
                **marks.run_kwargs(),
            ),
            state,
            extra_meta={
                EXPANSIONS_OFF_META_KEY: True,
                **marks.entry_meta(),
                # The call is the asking turn's, whatever the person wrote since.
                **(with_out_of_memory(None) if turn._saves_nothing is True else {}),
            },
            author=marks.author,
            gateway_prompt_kind=APPROVAL_ANSWERED_PROMPT_KIND,
        )
    for item in slot._queue:
        if item["id"] not in waiting:
            marks.stamp(item)
    state.push_slots_update()
