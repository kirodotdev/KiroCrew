"""The refusals a dashboard turn takes over from the transport: their rows, and what the
refusal recovery is owed for them."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.deny_notice import REFUSED_TURN_RESUME_MAX
from kiro_crew.tool_row_prefix import tool_row

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import logger
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import _redact_display_text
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
    sharing its text with one of them.
    """
    unowed = list(turn._unowed_refusals)
    owed = []
    for entry in turn._refusal_reasons:
        if entry in unowed:
            unowed.remove(entry)
        else:
            owed.append(entry)
    return owed
