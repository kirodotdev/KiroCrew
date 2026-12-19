"""A deny-rule override a live YOLO or the chat's "Trust all tools" answers, with no card.

The turn's grant stands in for the owner's Allow once click
(``grant_answers.override_answered_by`` decides that it may): the call is judged
again with only the offered rule's key waived, PreToolUse hooks run, the transport
floor judges it once more with the same key, and each waiver writes its
``deny_exception`` audit event or refuses. No card is drawn and nothing waits, so
a long unattended run goes on; the transcript says the rule stepped aside and the
SEL row names the grant that answered. Every call is answered again on its own:
no waiver is kept for the session, so turning the grant off ends it at once.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from kiro_crew.dashboard.chat_utils import _broadcast_auto_tool

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        _validate_tool_name,
        sel,
    )
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import (
        _redact_display_text,
        _reject_invalid_tool,
    )
    from kiro_crew.dashboard.chat_turn.pre_tool_gate import _steer_pre_tool_hook_notes
    from kiro_crew.dashboard.chat_turn.tool_approval import (
        _audit_approve_refused,
        _note_override_used,
        _override_waivers,
        _pre_tool_hooks_refused,
        _refuse_overridden_call,
        _rejudge_overridden_call,
    )
    from kiro_crew.dashboard.chat_turn.turn_ledgers import _wt_note_approved
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn, _Flow
    from kiro_crew.dashboard.deny_override import DenyOverrideOffer


async def _answer_override_by_grant(
    turn: _ChatTurn, event: Any, offer: DenyOverrideOffer, answered_by: str
) -> Literal[_Flow.CONTINUE]:
    """Allow *event* once with *offer*'s rule waived, as *answered_by* (``yolo``/``trust``)."""
    offer.scope = "once"
    turn._deny_override = None
    still_denied = await _rejudge_overridden_call(turn, event, offer)
    if still_denied is not None:
        await _refuse_overridden_call(turn, event, still_denied, why="deny_override_still_denied")
        return _Flow.CONTINUE
    try:
        validated_tool = _validate_tool_name(
            event.title, is_shell=event.is_shell, canonical_name=event.tool_name
        )
    except ValueError as e:
        await _reject_invalid_tool(
            turn.client,
            turn.slot,
            event,
            session_key=turn.session_key,
            error=e,
            refusal_notices=turn._refusal_notices,
            state=turn.state,
            refusal_reasons=turn._refusal_reasons,
        )
        return _Flow.CONTINUE
    if await _pre_tool_hooks_refused(turn, event, validated_tool):
        return _Flow.CONTINUE
    approval_sent = await turn.client.approve_tool(
        event.request_id, deny_waivers=_override_waivers(turn, offer)
    )
    if approval_sent is False:
        _audit_approve_refused(turn, sel, event)
        return _Flow.CONTINUE
    _wt_note_approved(turn, event)
    # Written only once the transport took the approval: a call ran with a rule aside.
    _note_override_used(turn.slot, offer)
    # Already redacted for the transcript and the SEL row alike.
    title = _broadcast_auto_tool(turn.state, turn.slot, event)
    sel().log_tool_invocation(
        session_key=turn.session_key,
        agent=turn.slot.agent or "kirocrew",
        source="dashboard",
        tool_name=title,
        tool_kind=event.tool_kind,
        outcome="auto_approved",
        request_id=event.request_id,
        metadata={
            "reason": "deny_override",
            "scope": "once",
            "rule": _redact_display_text(offer.key),
            "answered_by": answered_by,
        },
    )
    await _steer_pre_tool_hook_notes(turn)
    return _Flow.CONTINUE
