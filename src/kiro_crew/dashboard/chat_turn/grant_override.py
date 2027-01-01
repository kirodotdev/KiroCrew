"""A deny-rule override a mode, or an earlier yes in the session, answers with no card.

The turn's grant stands in for the owner's Allow once click
(``grant_answers.override_answered_by`` decides that it may): the call is judged
again with only the offered rule's key waived, PreToolUse hooks run, the transport
floor judges it once more with the same key, and each waiver writes its
``deny_exception`` audit event or refuses. No card is drawn and nothing waits, so
a long unattended run goes on; the transcript says the rule stepped aside (once, for a
kind the owner allowed for the session) and the SEL row names what answered. Every call
is answered again on its own: a mode keeps no waiver, so turning it off ends it at once.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from kiro_crew.dashboard.chat_utils import _broadcast_auto_tool
from kiro_crew.dashboard.deny_override import (
    DenyOverrideOffer,
    as_it_came,
    override_offer_scoped,
    slot_takes_chat_mode,
)
from kiro_crew.dashboard.grant_answers import ANSWERED_BY_SESSION, override_answered_by
from kiro_crew.executors import run_in_tool_gate_pool
from kiro_crew.security.deny_waiver import deny_key_description

if TYPE_CHECKING:
    from collections.abc import Callable

    from kiro_crew.dashboard.chat_runner import (
        _validate_tool_name,
        sel,
    )
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import (
        _redact_display_text,
        _reject_invalid_tool,
    )
    from kiro_crew.dashboard.chat_turn.host_refusals import _refuse_overridden_call
    from kiro_crew.dashboard.chat_turn.override_card import (
        _note_deny_kind,
        _note_override_used,
        _override_waivers,
    )
    from kiro_crew.dashboard.chat_turn.pre_tool_gate import _steer_pre_tool_hook_notes
    from kiro_crew.dashboard.chat_turn.tool_approval import (
        _audit_approve_refused,
        _no_override_offer,
        _pre_tool_hooks_refused,
        _rejudge_overridden_call,
    )
    from kiro_crew.dashboard.chat_turn.turn_ledgers import _wt_note_approved
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn, _Flow
    from kiro_crew.hooks import ToolHookResult


async def _judge_past_rules(
    turn: _ChatTurn, event: Any, offer: DenyOverrideOffer, answers: Callable[[str, str], str]
) -> tuple[ToolHookResult | None, DenyOverrideOffer | None]:
    """Judge *event* with *offer*'s rule waived, and with each further rule *answers* allows.

    A command can break several rules, and the gate names one at a time. *answers* is
    asked with each next rule's key and scope stop; what it says is ``""`` for a rule
    that needs its own yes. ``(None, None)`` when the call now passes, else the refusal
    left, with the offer for the rule it names when that rule may be overridden at all.
    Each rule passed is waived for this request alone (``turn._session_deny_waivers``), so
    each round waives one more, and one that names a rule already waived ends it.
    """
    from kiro_crew.dashboard import background_grant_end

    while True:
        denied = await _rejudge_overridden_call(turn, event, offer)
        if denied is None:
            turn._session_deny_waivers = _override_waivers(turn, offer)
            return None, None
        found = await run_in_tool_gate_pool(
            override_offer_scoped, denied, turn.slot, event, on_queue_timeout=_no_override_offer
        )
        if found is None or found[0] in _override_waivers(turn, offer):
            return denied, None
        key, stop = found
        turn._session_deny_waivers = _override_waivers(turn, offer)
        offer = DenyOverrideOffer(
            key=key,
            reason=_redact_display_text((denied.reason or "blocked").strip()),
            detail=deny_key_description(key),
            stop=stop,
        )
        if not answers(key, stop):
            return denied, offer
        background_grant_end.note_denied_call(turn.slot, event.tool_call_id, key, stop)


async def _answer_override_by_grant(
    turn: _ChatTurn, event: Any, offer: DenyOverrideOffer, answered_by: str
) -> Literal[_Flow.CONTINUE] | None:
    """Allow *event* once with *offer*'s rule waived, as *answered_by* (a mode, or ``session``).

    ``None`` when the command also breaks a rule neither answers: that rule's card is
    drawn, with the ones already passed waived for the call.
    """
    offer.scope = "once"
    turn._deny_override = None

    def _answers(key: str, stop: str) -> str:
        return override_answered_by(turn.state, turn.slot, turn, key, event, stop=stop)

    denied, left = await _judge_past_rules(turn, event, offer, _answers)
    if left is not None and slot_takes_chat_mode(turn.slot):
        turn._deny_override = left
        _note_deny_kind(turn, left.key)
        return None
    if denied is not None:
        reason = (denied.reason or "blocked").strip()
        await _refuse_overridden_call(turn, event, reason, why="deny_override_still_denied")
        return _Flow.CONTINUE
    try:
        sent = as_it_came(event)
        validated_tool = _validate_tool_name(
            sent.title,
            is_shell=sent.is_shell,
            canonical_name=event.tool_name or event.harness_tool_id,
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
    if answered_by != ANSWERED_BY_SESSION:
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
