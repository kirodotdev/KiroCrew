"""An approval card its turn does not wait out: the call is declined for now, the agent goes
on, and the answer that comes later reaches the agent and the same call made again."""

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import deferred_approvals
from kiro_crew.dashboard.approval_opener import (
    marks_of,
    opener_of,
)
from kiro_crew.dashboard.chat_utils import HOST_DECLINE_CAUSE_META_KEY
from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_META_KEY, override_decision
from kiro_crew.dashboard.grant_answers import (
    ANSWERED_BY_SESSION,
    answered_by_a_mode,
    swept_by_yolo,
)
from kiro_crew.dashboard.state import (
    parse_cls_meta,
    row_mid,
)
from kiro_crew.deny_notice import (
    DENY_CAUSE_ANSWER_FAILED,
    DENY_CAUSE_APPROVAL_DEFERRED,
    DENY_CAUSE_NEW_FILE_THERE,
    REFUSED_TURN_RESUME_MAX,
    host_reject_kwargs,
    steer_notice_into_refused_turn,
)
from kiro_crew.tool_row_prefix import tool_row

if TYPE_CHECKING:
    from collections.abc import Callable

    from kiro_crew.dashboard.chat_runner import _log_task_exception, logger, sel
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
_FILE_THERE_REASON = "a new file is in its place"


async def _defer_approval(
    turn: _ChatTurn,
    event: Any,
    card: _OpenApproval,
    key: str,
    *,
    session_kinds: tuple[str, ...],
    settle_by_session: Callable[[], Any],
    hold_loops_after: float,
    creates: list[str],
) -> None:
    """Let *turn* go on while *card*, for the call *key* names, stays open.

    A yes for the session that covers *session_kinds* still answers it, by
    *settle_by_session* (``session_approvals.answered_with``).
    *hold_loops_after* is how much of the configured approval window is left: a
    monitoring loop on the chat is held once it passes, as it is for an expired card.
    *creates* names the files the call creates (``deferred_approvals.look_for_new_files``).
    """
    slot = turn.slot
    earlier = turn._call_yeses.pop(event.tool_call_id or "", [])
    from kiro_crew.dashboard import approval_news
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
        named=_named_call(event, card, [yes.title for _, yes in earlier]),
        turn=turn,
        creates=creates,
        flagged=deferred_approvals.says_flagged(card.meta),
    )
    turn._approval_deferred = True
    # Before the first await below: a turn cancelled there still leaves a card someone
    # closes.
    task = asyncio.create_task(
        _finish_deferred(
            turn,
            entry,
            session_kinds=session_kinds,
            settle_by_session=settle_by_session,
            hold_loops_after=hold_loops_after,
        )
    )
    turn.state._background_tasks.add(task)
    task.add_done_callback(turn.state._background_tasks.discard)
    task.add_done_callback(_log_task_exception)
    approval_news.note_open_cards(turn.state)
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
            yes.holds = late.holds
            yes.flagged = late.flagged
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

    shown = parse_cls_meta(row.get("cls") or "") or {}
    return deferred_approvals.LateAnswer(
        # The chat's read-only auto-approve is already on: the call needs only its yes.
        outcome="approved" if answered == "approved_trust_reads" else answered,
        allowed=allowed,
        resolved=str(shown.get("resolved") or ""),
        # "Trust reads" is also the person's own yes to a call that is no read.
        by_mode=answered != "approved_trust_reads"
        and (swept_by_yolo(row) or answered_by_a_mode(row)),
        session_yes=session_approvals.is_session_yes(future),
        reason=reason,
        expires_at=deferred_approvals.late_answer_deadline(),
        holds=deferred_approvals.holds_of(future),
        flagged=deferred_approvals.says_flagged(shown),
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
    entry: deferred_approvals.DeferredApproval,
    decided: str,
    *,
    by_session: bool,
    cancelled: bool,
    failed: str,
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
    if failed:
        metadata = {"reason": "host_declined", "cause": failed, "by": "host"}
        entry.log(outcome="rejected", metadata=metadata)
        return
    metadata = {"reason": "late_answer"}
    outcome = "rejected_once" if decided == "rejected_once" else "rejected"
    if decided in ("approved", "approved_trust_reads"):
        outcome = "approved"
        granted = "yolo" if swept_by_yolo(entry.row) else ANSWERED_BY_SESSION if by_session else ""
        if granted:
            outcome, metadata["answered_by"] = "auto_approved", granted
    entry.log(outcome=outcome, metadata=metadata)


async def _decline_for_now(turn: _ChatTurn, event: Any, warning: str = "") -> None:
    """Decline *event* because its card is still open, and tell the agent so.

    With *warning* its card is answered, and the agent is told that before the call runs
    (``deferred_approvals.take_warning``)."""
    cause = DENY_CAUSE_NEW_FILE_THERE if warning else DENY_CAUSE_APPROVAL_DEFERRED
    shown, told = (_FILE_THERE_REASON, warning) if warning else (_WAITING_REASON,) * 2
    slot = turn.slot
    title = _redact_display_text(event.title or "")
    _decision_log(turn, event)(outcome="rejected", metadata={"reason": cause})
    reason = host_reject_kwargs(event, told, cause=cause).get("reason", "")
    steered: list[str] = []
    await _steer_policy_notice(
        turn.client,
        title,
        told,
        steered,
        cause=cause,
        reason_sent=bool(reason),
        checkin_slot=slot,
    )
    await _reject_attributed(turn.client, event.request_id, attribution="steered", reason=reason)
    if steered or reason:
        slot.append(
            "tool",
            tool_row("refused", f"{title} ({shown})"),
            "msg msg-tool",
            meta={
                **(_tool_meta(event, refusal=True) or {}),
                HOST_DECLINE_CAUSE_META_KEY: DENY_CAUSE_APPROVAL_DEFERRED,
            },
        )
        return
    # This backend takes no word during a turn, and may end the turn on the rejection:
    # the refusal recovery tells the agent, within its own cap.
    _take_over_refusal(
        turn,
        title,
        told,
        cause,
        owed=slot._refusal_recovery_depth < REFUSED_TURN_RESUME_MAX,
    )


def _named_call(event: Any, card: _OpenApproval, asked: list[str]) -> str:
    """How the prompt about the answer names the call: its title and, when short, its input.

    The first line is what the page shows as approved, so it is this question's own title.
    The next names the call by the questions *asked* about it before: the agent knows it
    by its command, not by the folder it was then asked about.
    """
    title = _redact_display_text(event.title or "")
    if asked:
        title = f"{title}\nIt is a further question about this call: {' · '.join(asked)}"
    shown = str(card.meta.get("tool_input") or "")
    return deferred_approvals.call_text(event, title, shown, _redact_display_text)


async def _finish_deferred(
    turn: _ChatTurn,
    entry: deferred_approvals.DeferredApproval,
    *,
    session_kinds: tuple[str, ...],
    settle_by_session: Callable[[], Any],
    hold_loops_after: float,
) -> None:
    """Wait for *entry*'s answer however long it takes, close its card, and pass it on."""
    from kiro_crew.dashboard import approval_news

    try:
        kept = await _keep_deferred(
            turn,
            entry,
            session_kinds=session_kinds,
            settle_by_session=settle_by_session,
            hold_loops_after=hold_loops_after,
        )
    finally:
        # Not before its yes is kept: until then the same call made again is this card's.
        deferred_approvals.let_go(entry.card.slot, entry)
        approval_news.note_open_cards(entry.card.state)
    if kept is not None:
        card = entry.card
        # No await since the card left the open ones: the chat always shows one or the other.
        card.slot._card_answers_out += 1
        try:
            await _pass_on_answer(turn, card.state, card.slot, entry, *kept)
        finally:
            card.slot._card_answers_out -= 1


async def _keep_deferred(
    turn: _ChatTurn,
    entry: deferred_approvals.DeferredApproval,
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
        failed = DENY_CAUSE_ANSWER_FAILED if session_approvals.is_failed_yes(future) else ""
        _log_card_end(
            entry, decided, by_session=any(by_session), cancelled=cancelled, failed=failed
        )
        if not (cancelled or entry.retired):
            # Now: the close can wait on Slack, and the next prompt may not.
            _tell_ended(entry, decided)
        reason, stopped = await _close_approval(
            card, decided, host_cause=failed, host_cancelled=cancelled or entry.retired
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
        if chat.is_closing:
            from kiro_crew.dashboard import approval_news

            approval_news.tell_closed_chat(card.state, chat)
        return None
    turn._approval_deferred = False
    allowed = decided in ("approved", "approved_trust_reads")
    if answered == "approved_trust_reads":
        await _trust_reads(card.state, chat)
    made: list[str] = []
    if allowed and entry.creates:
        made = await asyncio.to_thread(deferred_approvals.files_made_since, entry.creates)
    if decided == "rejected" and not is_override and not failed:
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
    text = deferred_approvals.answer_text(
        entry.named,
        allowed,
        written=_redact_display_text(reason),
        host_cause=failed,
        by_person=not answer.by_mode,
        made=made,
    )
    if made:
        answer.unheard, answer.passing = text, True
        answer.warning = deferred_approvals.made_meanwhile(made).strip()
    return answer, text


def _tell_ended(entry: deferred_approvals.DeferredApproval, decided: str) -> None:
    """Tell who read that *entry*'s card is open that a Stop or a rejection closed it.

    The chat's own agent hears of a rejection with the answer (:func:`_pass_on_answer`).
    Never raises: the card must still be closed.
    """
    from kiro_crew.dashboard import approval_news

    card = entry.card
    try:
        if card.request_id in card.slot._approval_stopped:
            approval_news.tell_stopped(card.state, card.slot, entry)
            approval_news.tell_conductor(card.state, card.slot, approval_news.BY_STOP)
        elif decided not in ("approved", "approved_trust_reads"):
            approval_news.tell_conductor(card.state, card.slot, approval_news.BY_REJECTION)
    except Exception:
        logger.warning("Telling that an approval card closed failed", exc_info=True)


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
    # A pull request watch on MCP events has no loop here; its wake turn is told.
    from kiro_crew.dashboard.mcp_watch_turns import approval_stalled

    approval_stalled(slot.key)


async def _trust_reads(state: Any, slot: Any) -> None:
    """Turn on the chat's read-only auto-approve, as a card's "trust reads" answer asks."""
    own = slot._own_mode  # the owner's press on the card (``mode_scope.keep_own_mode``)
    slot._trust_reads = True
    slot._own_mode = own if own == "trust_reads" else ""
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


async def _pass_on_answer(
    turn: _ChatTurn,
    state: Any,
    slot: Any,
    entry: deferred_approvals.DeferredApproval,
    answer: deferred_approvals.LateAnswer,
    text: str,
) -> None:
    """Tell the agent about *answer*: inside *turn*, the card's own, else in a turn of its own.

    That turn opens with the marks of *turn* when it asked (``entry.asked_by``).

    Another turn that runs now is waited for and told nothing: a person in a linked channel
    may have started it, and the call and the typed reason are not theirs to read. So is
    *turn* itself once such a person's message reached it.
    A turn that has not used an approval by its end is followed by one that can, so an
    approved call is never left waiting for a person's next message. Its hour still counts
    from the click: past it, the call made again draws a new card. A plain rejection the
    card's turn was not told starts none in an ordinary chat (``approval_news``).
    """
    from kiro_crew.dashboard import approval_news

    if not answer.allowed:
        text = approval_news.ask_for_report(state, slot, text)
    asked_by = entry.asked_by
    task = slot.task
    told = False
    answers = slot._late_answers
    try:
        if task is not None and not task.done():
            # A turn can take a steer and end without reading it, so what the agent must hear
            # before it uses the yes (``answer.unheard``) opens a turn of its own instead.
            tells = not answer.unheard and not turn._over
            if tells and opener_of(slot, turn) == asked_by.opener:
                told = await steer_notice_into_refused_turn(slot._acp_client, text)
            await asyncio.wait({task})
    finally:
        answer.passing = False
        waits = deferred_approvals.late_answer_waits(slot, entry.key, answer)
        if waits and not answer.allowed:
            # Kept only to see here that no Stop, and no later answer, took its place.
            del answers[entry.key]
    if not waits and not (answer.dropped and slot._late_answers is answers):
        return
    if told and not answer.allowed:
        return
    if slot.is_closing or state._slots.get(slot.key) is not slot:
        return
    if not answer.allowed and not answer.reason:
        await approval_news.tell_rejected(state, slot, entry, text)
        return
    approval_news.start_turn(state, slot, text, asked_by, saves_nothing=entry.saves_nothing)
