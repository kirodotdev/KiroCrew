"""The refusals a dashboard turn takes over from the transport: their rows, what the
refusal recovery is owed for them, and whether a refused turn still keeps the ordinary
end-of-turn recoveries off. Also the refusal of a call an override card was offered for."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import turn_credit_cap
from kiro_crew.dashboard.state import should_queue_refusal_recovery
from kiro_crew.deny_notice import (
    DENY_CAUSE_ANSWER_FAILED,
    DENY_CAUSE_POLICY,
    REFUSED_TURN_RESUME_MAX,
    host_reject_kwargs,
)
from kiro_crew.tool_row_prefix import tool_row

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import logger, sel
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import (
        _redact_display_text,
        _reject_attributed,
        _steer_policy_notice,
    )
    from kiro_crew.dashboard.chat_turn.tool_rows import _tool_meta
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn


def _fold_host_refusals(turn: _ChatTurn) -> None:
    """Take over the refusals the transport made itself and could not explain in-band.

    The session handle refuses some requests before this turn sees them (a reused
    call id, a zero-tool spec, an unreadable MCP identity). On a backend with no
    refusal steer (codex) the model then reads a user's denial, and codex ends the
    turn ``cancelled``, so without this the person sees an idle turn and the model
    is told nothing. Each refusal gets the same refused row a policy refusal gets,
    and its reason joins ``_refusal_reasons``, so the existing refusal recovery
    delivers it. Bounded: a turn that is already the ``REFUSED_TURN_RESUME_MAX``-th
    refusal recovery in a row shows the rows and owes no further recovery. Its
    reasons still join ``_refusal_reasons``, because every automatic retry reads
    that list to tell a refused turn from an empty one; ``_unowed_refusals`` is
    what keeps them out of the recovery (:func:`_owed_refusal_reasons`).
    """
    refusals = getattr(turn.client, "undelivered_host_refusals", ())
    if not isinstance(refusals, tuple) or not refusals:
        return
    slot = turn.slot
    owed = slot._refusal_recovery_depth < REFUSED_TURN_RESUME_MAX
    for title, reason, cause in refusals:
        _take_over_refusal(turn, title, reason, cause, owed=owed)
    if not owed:
        logger.info(
            "slot %s: %d host refusal(s) shown without a recovery: %d refusal recoveries in a row",
            slot.key,
            len(refusals),
            slot._refusal_recovery_depth,
        )


def _take_over_refusal(turn: _ChatTurn, title: str, reason: str, cause: str, *, owed: bool) -> None:
    """Show one refusal its model was not told of, and owe it the refusal recovery.

    It gets the refused row and activity line a policy refusal gets, and its reason
    joins ``_refusal_reasons`` with *cause*, so the recovery says what that cause
    means, not the policy wording. Past the recovery cap (*owed* False) it is
    shown and joins ``_unowed_refusals`` too (:func:`_owed_refusal_reasons`).
    """
    slot = turn.slot
    shown_title = _redact_display_text(title) or "unnamed tool call"
    shown_reason = _redact_display_text(reason)
    slot.append("tool", tool_row("refused", f"{shown_title} — {shown_reason}"), "msg msg-tool")
    turn.state.broadcast_ws(
        "activity_event",
        {
            "slot": slot.key,
            "kind": "permission",
            "text": f"Blocked: {shown_title} — {shown_reason}",
        },
    )
    turn._refusal_reasons.append((shown_title, shown_reason))
    turn._refusal_causes[(shown_title, shown_reason)] = cause
    if not owed:
        turn._unowed_refusals.append((shown_title, shown_reason))


def _owed_refusal_reasons(turn: _ChatTurn) -> list[tuple[str, str]]:
    """The ``_refusal_reasons`` entries a refusal recovery is owed for.

    That is every entry except the ones ``_fold_host_refusals`` recorded past the
    recovery cap, each removed once, so a policy refusal is never dropped for
    sharing its text with one of them. None for the one continuation of a cancelled
    turn, which no automatic prompt follows.
    """
    if turn_credit_cap.cancel_continued(turn):
        return []
    unowed = list(turn._unowed_refusals)
    owed = []
    for entry in turn._refusal_reasons:
        if entry in unowed:
            unowed.remove(entry)
        else:
            owed.append(entry)
    return owed


def _open_refusal_reasons(turn: _ChatTurn) -> list[tuple[str, str]]:
    """The ``_refusal_reasons`` entries that still keep the ordinary recoveries off.

    An end-of-turn recovery stands down for a refused turn because the refusal
    recovery explains the block instead. Once the model read an in-band notice for
    every refusal, that recovery is not queued, so none of them stands down either:
    a turn neither side takes ends in an idle chat with no card. The answer comes
    from the refusal recovery's own gate. A refusal past the recovery cap
    (``_unowed_refusals``) had no notice, so it stays open and the turn stops there, as
    the cap intends. A gate that asks whether a call was refused at all, such as the
    false-blocker replay, reads ``_refusal_reasons`` itself.
    """
    if turn_credit_cap.cancel_continued(turn):
        return []
    pending = len(turn._refusal_notices)
    unexplained = should_queue_refusal_recovery(
        turn._refusal_reasons,
        False,
        user_stopped=False,
        notices_sent=pending + turn._refusal_notices_settled,
        notices_pending=pending,
    )
    return turn._refusal_reasons if unexplained else []


async def _refuse_overridden_call(
    turn: _ChatTurn, event: Any, reason: str, *, why: str, persons: str | None = None
) -> None:
    """Refuse a call an override card was offered for, as the policy refusal it was.

    *why* is the audit row's reason; ``approval_not_kept`` (no room for a Computer Use yes)
    is no policy's refusal. *persons*: what a person's Reject says ("" if bare).
    """
    cause = DENY_CAUSE_ANSWER_FAILED if why == "approval_not_kept" else DENY_CAUSE_POLICY
    client = turn.client
    slot = turn.slot
    _refusal_notices = turn._refusal_notices
    _refusal_reasons = turn._refusal_reasons
    title, said = _redact_display_text(event.title), _redact_display_text(reason)
    sel().log_tool_invocation(
        session_key=turn.session_key,
        agent=slot.agent or "kirocrew",
        source="dashboard",
        tool_name=title,
        tool_kind=event.tool_kind,
        outcome="denied",
        request_id=event.request_id,
        error="hook_deny" if cause == DENY_CAUSE_POLICY else "host_declined",
        metadata={"reason": why},
    )
    host = host_reject_kwargs(event, said, cause=cause) if persons is None else {}
    sent = persons or host.get("reason", "")
    await _steer_policy_notice(
        client, title, said, _refusal_notices, slot, turn.state, cause=cause, reason_sent=bool(host)
    )
    await _reject_attributed(client, event.request_id, attribution="steered", reason=sent)
    slot.append(
        "tool",
        tool_row("refused", f"{title} — {said}"),
        "msg msg-tool",
        meta=_tool_meta(event, refusal=True),
    )
    turn.state.broadcast_ws(
        "activity_event",
        {"slot": slot.key, "kind": "permission", "text": f"Blocked: {title} — {said}"},
    )
    _refusal_reasons.append((title, said))
    turn._refusal_causes[(title, said)] = cause
