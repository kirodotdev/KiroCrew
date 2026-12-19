"""The asks past Crew's own tool gate that a live YOLO or "Trust all tools" answers.

Two kinds of card would otherwise wait for a person with YOLO on or the chat
trusted for all tools, stalling long unattended work on a question the person
already answered by turning the grant on:

* a deny-rules **override card** (``deny_override``): no card is drawn and the
  grant allows the call once, every time a call is refused
  (``chat_turn/grant_override.py``). Nothing else changes: the call is judged
  again with only that rule's key waived, the transport floor judges it once
  more, and the waiver writes its ``deny_exception`` audit event or refuses. Every rule the card is
  never offered for (self-guard, governance-pinned, edition overlay) still has
  no card, so no grant reaches it either.
* a **confirm-only MCP elicitation** (a form with no fields, the server asking
  "approve?"): the grant accepts it with empty content and no card, but only for a tool call
  of the agent's own (never a sub-agent's) that a live YOLO or Trust approved on this
  turn (:func:`note_grant_approved_call`). An ask tied to no call, to a call the
  grant did not approve, or to a backend that does not mark sub-agent calls still
  goes to a person, as do a form that asks for values and a URL ask (a sign-in),
  because no grant knows the answer to them.

Both are answered only in a chat a person created and drives from the dashboard
(``deny_override.slot_is_owners``), on a turn the owner sent there
(``turn_is_owners``; for an override card under YOLO, any turn that follows the
chat's mode, ``turn_follows_chat_mode``, and a sub-agent's call too), never on a
card's own turn or under a held Bot limit or an organisation's web ``ask`` (``_no_auto_approve``), and only while the grant
reaches the chat (``yolo_reaches`` for YOLO; ``slot._trust`` with ``slot._trust_owner_set``
for the chat's own "Trust all tools" that the owner set from their own dashboard,
never one an app, a cron, a teammate or inheritance set, and
never an app's scoped grant).

Which mode answers an override card is the rule's own scope stop
(:mod:`kiro_crew.security.deny_scope`): the rule applies, and its card shows, in
every mode from Normal up to its stop; a mode above the stop answers it. A rule
turned on with no stop of its own stops at Trust, so only a live YOLO answers it
(the rules held for a person, :data:`HELD_FOR_A_PERSON_RULE_IDS`, have their own
default constant, also Trust). A rule with no override card (a self-guard key, a
governance pin) is answered by no mode. The rulings are recorded under
``docs/decisions/`` (each deny rule has a scope stop).

A soft-confirm or override card drawn while YOLO was off, where a live YOLO would
have drawn none, carries :data:`YOLO_ANSWERS_META_KEY`; turning YOLO on answers it
as YOLO would have (:func:`yolo_would_answer`).
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew.dashboard.deny_override import (
    call_is_agents_own,
    slot_is_owners,
    turn_follows_chat_mode,
    turn_is_owners,
)
from kiro_crew.security import deny_scope, soft_confirm
from kiro_crew.security.deny_scope import (  # noqa: F401  re-exported names
    HELD_FOR_A_PERSON_PREFIXES,
    HELD_FOR_A_PERSON_RULE_IDS,
    held_for_a_person,
)

#: The grant answering an ask: a live YOLO that reaches the chat.
ANSWERED_BY_YOLO = "yolo"
#: The grant answering an ask: the chat's own "Trust all tools".
ANSWERED_BY_TRUST = "trust"


def grant_answering(
    state: Any, slot: Any, turn: Any, *, per_request: bool = True, chat_mode: bool = False
) -> str:
    """The grant that answers an ask on *slot*'s running *turn*, or ``""``.

    ``"yolo"`` when a live YOLO reaches the chat, else ``"trust"`` when the chat's
    own "Trust all tools" is on, else ``""``. Always ``""`` off a chat the owner
    drives from the dashboard, off a turn the owner did not send there (with
    *chat_mode*, off a turn that does not follow the chat's mode:
    ``deny_override.turn_follows_chat_mode``), and on a turn no auto-approve
    answers (a card's turn, a held Bot limit, a web ``ask``). *per_request* is
    ``False`` for an ask that is not the current permission request, which then
    reads only the turn's card origin.
    Also ``""`` on a turn that reads the end of a workflow run channel content
    started or whose origin was not kept (``_turn_run_from_channel``), and on a turn
    that asks nobody: a background job's wake in a Bot's chat, or a typed turn there
    that reads one (``background_tasks.wake_asks_nobody``).
    """
    if getattr(turn, "_card_origin", False) or _wake_asks_nobody(turn, slot):
        return ""
    if per_request and getattr(turn, "_no_auto_approve", False):
        return ""
    turn_qualifies = turn_follows_chat_mode(slot) if chat_mode else turn_is_owners(slot)
    if not (slot_is_owners(slot) and turn_qualifies):
        return ""
    # Channel content reached this turn through the end of a workflow run it reads.
    if getattr(slot, "_turn_run_from_channel", False) is True:
        return ""
    channel_origin = getattr(turn, "_directive_channel_origin", False) is True
    if state.is_yolo_active() and state.yolo_reaches(slot, channel_origin=channel_origin):
        return ANSWERED_BY_YOLO
    # Only the owner's own Trust stands in for the owner's click: one an app, a
    # cron, a teammate or inheritance set does not.
    if getattr(slot, "_trust", False) is True and getattr(slot, "_trust_owner_set", False) is True:
        return ANSWERED_BY_TRUST
    return ""


#: The grant answering an ask: the chat's own "Approve for me" (a deny rule whose
#: stop is Normal, :mod:`kiro_crew.security.deny_scope`).
ANSWERED_BY_APPROVE_FOR_ME = "approve_for_me"


def _wake_asks_nobody(turn: Any, slot: Any) -> bool:
    # circular import: background_tasks reaches the chat runner, which imports this.
    from kiro_crew.dashboard import background_tasks

    return background_tasks.wake_asks_nobody(turn, slot)


def _chat_mode(state: Any, slot: Any, turn: Any) -> str:
    """The chat's mode, with no owner or turn gate, from the one mode resolver
    (``effective_mode.effective_chat_mode``). A Trust the owner did not set (an
    app's, a cron's, a teammate's) reads as Normal: it never stands in for the
    owner's click.
    """
    from kiro_crew.dashboard.effective_mode import MODE_TRUST, effective_chat_mode

    resolved = effective_chat_mode(state, slot, turn)
    if resolved.mode == MODE_TRUST and not resolved.owner_set:
        return deny_scope.STOP_NORMAL
    return resolved.mode


def deny_rule_mode(state: Any, slot: Any, turn: Any) -> str:
    """The mode a deny-rule refusal on *slot*'s running *turn* is judged in.

    The chat's mode (:func:`_chat_mode`) on a turn :func:`grant_answering` would
    read with the chat's mode; YOLO also on a turn that only follows the chat's
    mode (a background turn), every other mode only on the owner's own turn.
    ``"normal"`` everywhere else: a card's turn, a held Bot limit, a web ask, a
    chat no person drives, a turn the owner did not send, a turn reading the end
    of a run channel content started.
    """
    if getattr(turn, "_card_origin", False) or getattr(turn, "_no_auto_approve", False):
        return deny_scope.STOP_NORMAL
    if _wake_asks_nobody(turn, slot):
        return deny_scope.STOP_NORMAL  # a Bot's job turn, or a typed turn that reads one
    if not (slot_is_owners(slot) and turn_follows_chat_mode(slot)):
        return deny_scope.STOP_NORMAL
    if getattr(slot, "_turn_run_from_channel", False) is True:
        return deny_scope.STOP_NORMAL
    mode = _chat_mode(state, slot, turn)
    if mode != ANSWERED_BY_YOLO and not turn_is_owners(slot):
        return deny_scope.STOP_NORMAL
    return mode


def override_answered_by(
    state: Any, slot: Any, turn: Any, key: str, event: Any, *, stop: str = deny_scope.STOP_YOLO
) -> str:
    """The mode that allows *event*, refused on *key*, once with no card, or ``""``.

    The rule's scope *stop* (``deny_scope.rule_stop``) decides: a mode at or
    below the stop shows the card; a mode above it answers. A live YOLO answers
    for every call whose refusal follows the chat's mode: a sub-agent's call and
    a background turn's too. "Trust all tools" and "Approve for me" answer only
    the agent's own call on the owner's own turn; every other call under them
    gets the card. A missing *stop* reads as YOLO, so no mode answers.
    """
    if not key:
        return ""
    mode = deny_rule_mode(state, slot, turn)
    if deny_scope.applies_in(stop, mode):
        return ""
    if mode != ANSWERED_BY_YOLO and not call_is_agents_own(event):
        return ""
    return mode


#: The card field marking a waiting card a live YOLO would not have drawn: a
#: soft-confirm card, or an override card :func:`override_answered_by` would
#: have answered. Turning YOLO on answers it (``slot_approval``'s sweep).
YOLO_ANSWERS_META_KEY = "yolo_answers"
#: The card field that sweep writes on a card it answered: no person clicked, so
#: the card's own path pins no program identity and audits the call as YOLO's.
YOLO_SWEPT_META_KEY = "answered_by_yolo"
#: The card field marking a waiting card drawn on a turn that takes no auto-approval
#: (``_ChatTurn._card_origin``: a Dashboard card's turn, an app's turn, a channel
#: server message's untrusted turn). A later switch of the chat to Trust or YOLO
#: does not answer it either: ``slot_approval``'s sweep leaves the card open.
CARD_TURN_META_KEY = "card_turn"


def note_yolo_swept(messages: list[Any], request_id: str) -> None:
    """Mark the permission row for *request_id* as answered by turning YOLO on."""
    for msg in reversed(messages):
        if msg.get("role") != "permission":
            continue
        try:
            meta = json.loads(msg.get("cls") or "{}")
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(meta, dict) and meta.get("request_id") == request_id:
            meta[YOLO_SWEPT_META_KEY] = "1"
            msg["cls"] = json.dumps(meta)
            return


def swept_by_yolo(row: Any) -> bool:
    """Whether the permission *row* was answered by turning YOLO on."""
    try:
        meta = json.loads((row or {}).get("cls") or "{}")
    except (json.JSONDecodeError, TypeError, AttributeError):
        return False
    return isinstance(meta, dict) and meta.get(YOLO_SWEPT_META_KEY) == "1"


def yolo_would_answer(slot: Any, turn: Any, event: Any, *, override_card: bool) -> bool:
    """Whether a live YOLO would have drawn no card for this soft-confirm or override card.

    Read when the card is drawn, with YOLO off. Never on a card's turn or under a
    held Bot limit, which keep their card under YOLO. An override card also needs
    the turn :func:`grant_answering` reads and no person-only term but the soft
    one, which YOLO turns off; its rule's scope stop is not read here, since it can
    move while the card waits: the sweep reads it as saved when YOLO is turned on
    (``slot_approval._sweep_pending_approvals``). A soft-confirm card needs a call
    the YOLO rung takes.
    """
    if getattr(turn, "_card_origin", False) or getattr(turn, "_bot_limit_held", True):
        return False
    if override_card:
        return (
            getattr(turn, "_web_ask", "x") in ("", soft_confirm.TERM)
            and slot_is_owners(slot)
            and turn_is_owners(slot)
            # Nor on a turn that reads the end of a run channel content started.
            and getattr(slot, "_turn_run_from_channel", False) is not True
        )
    return getattr(event, "child_unconditional_grant_eligible", False) is True


def note_grant_approved_call(turn: Any, event: Any) -> None:
    """Record that a live grant approved *event*, the agent's own call, on *turn*.

    A call from a sub-agent is never recorded: its ask must not borrow the
    parent's grant. Only a backend whose transport marks sub-agent calls
    (``child_calls_marked``) is trusted to have set those marks.
    """
    tool_call_id = getattr(event, "tool_call_id", "") or ""
    if not tool_call_id or getattr(event, "child_calls_marked", False) is not True:
        return
    if getattr(event, "sub_session_id", "") or getattr(event, "native_child_call", False):
        return
    calls = getattr(turn, "_grant_approved_calls", None)
    if isinstance(calls, set):
        calls.add(tool_call_id)


def is_confirm_only(payload: Any) -> bool:
    """Whether an elicitation *payload* only asks to confirm: a form with no fields.

    KAS's ``user_input`` question always carries a field, so it is never one.
    """
    if not isinstance(payload, dict):
        return False
    if str(payload.get("mode") or "form") != "form" or payload.get("url"):
        return False
    return not payload.get("fields")


def elicitation_answered_by(
    state: Any, slot: Any, turn: Any, payload: Any, tool_call_id: str
) -> str:
    """The grant that accepts a confirm-only elicitation for *tool_call_id*, or ``""``.

    The call must be one the grant approved on this turn
    (:func:`note_grant_approved_call`), and the grant must still reach the turn.
    The turn's ``_no_auto_approve`` belongs to the last permission request, not to
    this ask, so it is not read: the call's own approval already passed it.
    """
    if not is_confirm_only(payload) or not tool_call_id:
        return ""
    if tool_call_id not in (getattr(turn, "_grant_approved_calls", None) or ()):
        return ""
    return grant_answering(state, slot, turn, per_request=False)
