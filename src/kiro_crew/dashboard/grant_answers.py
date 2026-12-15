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
never one an app, a cron, a teammate, inheritance or a restart restore set, and
never an app's scoped grant).

A few rules keep their card for a person under "Trust all tools"
(:data:`HELD_FOR_A_PERSON_RULE_IDS`, :data:`HELD_FOR_A_PERSON_PREFIXES`): a wipe
of the whole disk or the home folder, a push the protected-branch rules refuse,
and a reverse shell that hands the machine to someone else. A live YOLO answers
them too, like every other rule with an override card. The set is the
maintainer's ruling, not a rule for every irreversible command: a cloud delete,
an infrastructure teardown or a dropped table is answered by either grant, which
is what the owner chose when they turned YOLO or "Trust all tools" on. A rule
with no override card (a self-guard key, a governance pin) is answered by no
grant. The rulings are recorded under ``docs/decisions/`` (YOLO and "Trust all
tools" answer an override card and a confirm-only ask; YOLO also answers the
held rules).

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
from kiro_crew.security import soft_confirm
from kiro_crew.security.denied_rules import _rule_id_for_pattern

#: The grant answering an ask: a live YOLO that reaches the chat.
ANSWERED_BY_YOLO = "yolo"
#: The grant answering an ask: the chat's own "Trust all tools".
ANSWERED_BY_TRUST = "trust"

#: Rules whose override card "Trust all tools" never answers (a live YOLO does):
#: a whole-disk or home wipe.
HELD_FOR_A_PERSON_RULE_IDS = frozenset(
    {
        "local-destructive-rm-rf-root",
        "local-destructive-rm-rf-home",
        "local-destructive-mkfs",
        "local-destructive-dd-of-device",
    }
)
#: Rule-id prefixes whose override card "Trust all tools" never answers (a live
#: YOLO does): a push to a
#: protected or unreadable branch lands on a shared remote, and a reverse shell
#: hands the machine to someone else.
HELD_FOR_A_PERSON_PREFIXES = ("git-publish-", "reverse-shell-")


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
    started or whose origin was not kept (``_turn_run_from_channel``).
    """
    if getattr(turn, "_card_origin", False):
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
    # cron, a teammate, inheritance or a restart restore set does not.
    if getattr(slot, "_trust", False) is True and getattr(slot, "_trust_owner_set", False) is True:
        return ANSWERED_BY_TRUST
    return ""


def held_for_a_person(key: str) -> bool:
    """Whether the override card for refusal *key* waits for a person under Trust.

    A live YOLO answers it anyway (:func:`override_answered_by`).
    """
    rule_id = _rule_id_for_pattern(key) or key
    return rule_id in HELD_FOR_A_PERSON_RULE_IDS or rule_id.startswith(HELD_FOR_A_PERSON_PREFIXES)


def override_answered_by(state: Any, slot: Any, turn: Any, key: str, event: Any) -> str:
    """The grant that allows *event*, refused on *key*, once with no card, or ``""``.

    A live YOLO answers every rule the card is offered for, for every call whose
    refusal follows the chat's mode: a sub-agent's call and a background turn's
    too. "Trust all tools" answers only the agent's own call on the owner's own
    turn, and leaves a held rule (:func:`held_for_a_person`) to a person; every
    other call under Trust gets the card.
    """
    if not key:
        return ""
    answered_by = grant_answering(state, slot, turn, chat_mode=True)
    if answered_by == ANSWERED_BY_TRUST and (
        held_for_a_person(key) or not (turn_is_owners(slot) and call_is_agents_own(event))
    ):
        return ""
    return answered_by


#: The card field marking a waiting card a live YOLO would not have drawn: a
#: soft-confirm card, or an override card :func:`override_answered_by` would
#: have answered. Turning YOLO on answers it (``slot_approval``'s sweep).
YOLO_ANSWERS_META_KEY = "yolo_answers"
#: The card field that sweep writes on a card it answered: no person clicked, so
#: the card's own path pins no program identity and audits the call as YOLO's.
YOLO_SWEPT_META_KEY = "answered_by_yolo"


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
    one, which YOLO turns off; a soft-confirm card needs a call the YOLO rung takes.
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
