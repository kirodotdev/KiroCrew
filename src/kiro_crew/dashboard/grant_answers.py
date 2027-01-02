"""What a live YOLO or Trust answers on a dashboard turn, and what it leaves to a person.

The owner's rule (``docs/decisions/``, "what Trust and YOLO answer"), read here for a
turn of any chat of theirs: one they typed in, a conductor's worker, a Bot's thread or
worker, a job's wake, a loop or nudge, a cron delivery, a sub-agent's completion:

* YOLO answers everything but a rule held for a person (``deny_scope``: a disk or home
  wipe, a protected push, a reverse shell), whose card shows on every call.
* Trust answers the same, and shows a card for a denied command, a dangerous cloud
  command and a held Bot limit. One yes covers that kind for the session
  (``session_approvals``).

:func:`turn_grant` names the mode in force for the turn's calls. Two asks would
otherwise wait for a person whatever the mode:

* a deny-rules **override card** (``deny_override``): where the mode is above the
  rule's scope stop, or the kind was allowed for the session, no card is drawn and the
  call is allowed once (``chat_turn/grant_override.py``). Nothing else changes: the call
  is judged again with only that rule's key waived, the transport floor judges it once
  more, and the waiver writes its ``deny_exception`` audit event or refuses. Every rule
  the card is never offered for (self-guard, governance-pinned, edition overlay) still
  has no card, so no mode reaches it either.
* a **confirm-only MCP elicitation** (a form with no fields, the server asking
  "approve?"): the mode accepts it with empty content and no card, but only for a call
  it approved on this turn (:func:`note_grant_approved_call`). An ask tied to no call,
  or to a call the mode did not approve, still goes to a person, as do a form that asks
  for values and a URL ask (a sign-in), because no mode knows the answer to them.

Never on a turn whose text an outside page or sender chose (a Dashboard card's reply, an
app's turn, an untrusted channel sender's: ``_card_origin``), on a turn a messaging
channel opened or steered, or on one that reads the end of a workflow run channel content
started. A card that may be answered neither way still shows: an organisation's web
``ask`` (``_no_auto_approve``).

An **owner action** an app's tool asks for (``owner_actions``) is answered as an override
card at the ``approve_for_me`` stop, through :func:`owner_action_answered_by`.

Which mode answers an override card is the rule's own scope stop
(:mod:`kiro_crew.security.deny_scope`): the rule applies, and its card shows, in
every mode from Normal up to its stop; a mode above the stop answers it.

A card drawn while the mode was off, where a live YOLO (or Trust) would have drawn none,
carries :data:`YOLO_ANSWERS_META_KEY` (:data:`TRUST_ANSWERS_META_KEY`); turning that mode
on answers it as the mode would have (:func:`yolo_would_answer`).
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew import person_ask
from kiro_crew.dashboard import answering_mode, session_approvals
from kiro_crew.dashboard.deny_override import (
    call_is_agents_own,
    slot_is_apps,
    slot_takes_chat_mode,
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
ANSWERED_BY_YOLO = answering_mode.YOLO
#: The grant answering an ask: the chat's own "Trust all tools".
ANSWERED_BY_TRUST = answering_mode.TRUST
#: The answer an override card gets from an earlier yes in the session.
ANSWERED_BY_SESSION = answering_mode.SESSION


def turn_grant(state: Any, slot: Any, turn: Any) -> str:
    """The mode that answers *turn*'s tool calls now: ``"yolo"``, ``"trust"`` or ``""``.

    ``""`` on a card's, an app's or an untrusted sender's turn (``_card_origin``) and on
    a job's wake such a turn may stand behind (``background_tasks.wake_takes_no_grant``).
    """
    from kiro_crew.dashboard import background_tasks

    if getattr(turn, "_card_origin", False) or background_tasks.wake_takes_no_grant(turn, slot):
        return ""
    return _mode_of(state, slot, turn)


def _mode_of(state: Any, slot: Any, turn: Any) -> str:
    """The mode *slot*'s chat is on, as its running *turn* reads it."""
    channel_origin = getattr(turn, "_directive_channel_origin", False) is True
    return answering_mode.chat_mode(state, slot, channel_origin=channel_origin)


def on_trust(slot: Any) -> bool:
    """Whether *slot*'s chat is on Trust: its own, a hub conductor's carried to it, or a
    scheduled job's on the turn that hands the job a result (``run_mode.lends_tab``).

    Never an app's expiring grant (``_trust_scope``), which approves ordinary calls alone.
    """
    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard.approval_posture import REMOTE_TRUST_SCOPE_PREFIX

    if getattr(slot, "_trust", False) is True or run_mode.lends_tab(slot):
        return True
    return str(getattr(slot, "_trust_scope", "") or "").startswith(REMOTE_TRUST_SCOPE_PREFIX)


def takes_answers(slot: Any, turn: Any) -> bool:
    """Whether a mode, or an earlier yes in the session, may answer *turn*'s person-only calls.

    That is a denied command, a dangerous cloud command, a held Bot limit, a first use of
    an AWS identity and a confirm-only ask: on a turn that follows the chat's mode
    (``deny_override.turn_follows_chat_mode``), and on none of those this module's
    docstring leaves out.
    """
    from kiro_crew.dashboard import background_tasks

    return not (
        getattr(turn, "_card_origin", False)
        or background_tasks.wake_takes_no_grant(turn, slot)
        or slot_is_apps(slot)
        # Channel content reached this turn through the end of a workflow run it reads.
        or getattr(slot, "_turn_run_from_channel", False) is True
        or not turn_follows_chat_mode(slot)
    )


def grant_answering(state: Any, slot: Any, turn: Any, *, per_request: bool = True) -> str:
    """The mode that answers an ask on *slot*'s running *turn*, or ``""``.

    ``"yolo"`` when a live YOLO reaches the chat, else ``"trust"`` when the chat is on
    Trust, whoever turned it on (the owner's press, a creator's, a Bot's Profile), else
    ``""``. Always ``""`` on a turn that does not follow the chat's mode
    (:func:`takes_answers`), and on one no auto-approve answers (an organisation's web
    ``ask``). *per_request* is ``False`` for an ask that is not the current permission
    request, which then does not read that request's marks.
    """
    if not takes_answers(slot, turn):
        return ""
    if per_request and getattr(turn, "_no_auto_approve", False):
        return ""
    return _mode_of(state, slot, turn)


#: The grant answering an ask: the chat's own "Approve for me" (a deny rule whose
#: stop is Normal, :mod:`kiro_crew.security.deny_scope`).
ANSWERED_BY_APPROVE_FOR_ME = "approve_for_me"


def deny_rule_mode(state: Any, slot: Any, turn: Any) -> str:
    """The mode a deny-rule refusal on *slot*'s running *turn* is judged in.

    The chat's mode (``effective_mode.effective_chat_mode``) on a turn that follows it
    (:func:`takes_answers`), except that Approve for me counts only on the owner's own
    turn. ``"normal"`` everywhere else.
    """
    from kiro_crew.dashboard.effective_mode import effective_chat_mode

    if not takes_answers(slot, turn):
        return deny_scope.STOP_NORMAL
    from kiro_crew.cron_service import run_mode

    mode = effective_chat_mode(state, slot, turn).mode
    if mode != ANSWERED_BY_YOLO and run_mode.routine_trusts(slot):
        return ANSWERED_BY_TRUST
    if mode == ANSWERED_BY_APPROVE_FOR_ME and not turn_is_owners(slot):
        return deny_scope.STOP_NORMAL
    return mode


def _person_only(turn: Any) -> bool:
    """The turn's ``_no_auto_approve`` mark, ``False`` before its first permission request.

    An owner action can be asked from a tool call before the turn ever raised a permission
    request, when the running turn has not bound the mark yet (``turn_locals`` raises).
    """
    try:
        return bool(getattr(turn, "_no_auto_approve", False))
    except UnboundLocalError:
        return False


def override_answered_by(
    state: Any, slot: Any, turn: Any, key: str, event: Any, *, stop: str = deny_scope.STOP_YOLO
) -> str:
    """What allows *event*, refused on *key*, once with no card, or ``""``.

    The rule's scope *stop* (``deny_scope.rule_stop``) decides: a mode at or
    below the stop shows the card; a mode above it answers, a sub-agent's call and a
    background turn's too (Approve for me only the agent's own). At or below the stop,
    while Trust or YOLO is on, an earlier yes to the same kind of rule in the session
    answers (``session_approvals``), and never for a rule held for a person. ``""`` while the
    call is also one only a person may approve (``_no_auto_approve``): one card then
    asks for both. A missing *stop* reads as YOLO, so no mode answers.
    """
    if not key or not takes_answers(slot, turn) or _person_only(turn):
        return ""
    mode = deny_rule_mode(state, slot, turn)
    if not deny_scope.applies_in(stop, mode):
        if mode == ANSWERED_BY_APPROVE_FOR_ME and not call_is_agents_own(event):
            return ""
        return mode
    kept = mode in (ANSWERED_BY_YOLO, ANSWERED_BY_TRUST)
    if kept and session_approvals.covers(slot, session_approvals.deny_kind(key)):
        return ANSWERED_BY_SESSION
    return ""


#: The key an owner action is judged under in :func:`override_answered_by`: an ask that
#: is no deny rule, so no rule's own stop or held set applies to it.
OWNER_ACTION_KEY = "owner-action"
#: Its stop: the card shows in Normal, Reads and "Approve for me", which answer no
#: confirm-only ask either; "Trust all tools" and a live YOLO answer it.
OWNER_ACTION_STOP = deny_scope.STOP_APPROVE_FOR_ME


def owner_action_answered_by(state: Any, slot: Any, turn: Any, event: Any) -> str:
    """The mode that answers an owner action an app's tool asked for, or ``""``.

    The same answer :func:`override_answered_by` gives a refusal at
    :data:`OWNER_ACTION_STOP`, through that one function: a live YOLO or the chat's own
    owner-set "Trust all tools" for every call whose ask follows the chat's mode (a
    sub-agent's and a background turn's too), and nothing on a card's turn, a Bot's job turn, a turn the owner did not send,
    a chat no person drives or a turn reading a channel run's end. *event* says whose
    call it is (``child_calls_marked``, ``sub_session_id``, ``native_child_call``).
    """
    return override_answered_by(state, slot, turn, OWNER_ACTION_KEY, event, stop=OWNER_ACTION_STOP)


#: The card field marking a waiting card a live YOLO would not have drawn: a
#: dangerous cloud command's, a first-use AWS card, a held Bot limit's, or an override
#: card :func:`override_answered_by` would have answered. Turning YOLO on answers it
#: (``slot_approval``'s sweep).
YOLO_ANSWERS_META_KEY = "yolo_answers"
#: The same for Trust, which answers only a first-use AWS card of those.
TRUST_ANSWERS_META_KEY = "trust_answers"
#: The card field that sweep writes on a card it answered: no person clicked, so
#: the card's own path pins no program identity and audits the call as YOLO's.
YOLO_SWEPT_META_KEY = "answered_by_yolo"
#: The card field marking a waiting card drawn on a turn that takes no auto-approval
#: (``_ChatTurn._card_origin``: a Dashboard card's turn, an app's turn, a channel
#: server message's untrusted turn). A later switch of the chat to Trust or YOLO
#: does not answer it either: ``slot_approval``'s sweep leaves the card open.
CARD_TURN_META_KEY = "card_turn"
#: The ``resolved`` values a card gets when a mode was turned on, by its own Trust
#: control or by the mode picker's sweep.
_MODE_RESOLUTIONS = frozenset({ANSWERED_BY_YOLO, ANSWERED_BY_TRUST, "trust_reads"})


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


def answered_by_a_mode(row: Any) -> bool:
    """Whether the permission *row* was settled by a mode turned on, not by its own yes."""
    try:
        meta = json.loads((row or {}).get("cls") or "{}")
    except (json.JSONDecodeError, TypeError, AttributeError):
        return False
    return isinstance(meta, dict) and meta.get("resolved") in _MODE_RESOLUTIONS


def yolo_would_answer(slot: Any, turn: Any, *, override_card: bool) -> bool:
    """Whether a live YOLO would have drawn no card for this person-only or override card.

    Read when the card is drawn, with YOLO off. Never on a card's turn, nor for an
    organisation's web ``ask``, which keep their card under YOLO. All but an
    ordinary call and a plain dangerous cloud command also need a turn a mode may answer (:func:`takes_answers`).
    An override card's rule stop is not read here, since it can move while the card
    waits: the sweep reads it as saved when YOLO is turned on
    (``slot_approval._sweep_pending_approvals``).
    """
    if getattr(turn, "_card_origin", False):
        return False
    term = getattr(turn, "_web_ask", "x")
    if term not in ("", soft_confirm.TERM, *person_ask.MODE_TERMS):
        return False
    if override_card:
        return slot_takes_chat_mode(slot) and takes_answers(slot, turn)
    if term in ("", soft_confirm.TERM) and not getattr(turn, "_bot_limit_held", True):
        return True
    return takes_answers(slot, turn)


def trust_would_answer(slot: Any, turn: Any) -> bool:
    """Whether Trust would have drawn no card for this person-only card: a first use of
    an AWS identity, or a call Kiro Agent's safety check flagged, under no held Bot limit,
    on a turn Trust answers."""
    return (
        getattr(turn, "_web_ask", "") in person_ask.MODE_TERMS
        and not getattr(turn, "_bot_limit_held", True)
        and takes_answers(slot, turn)
    )


def note_grant_approved_call(turn: Any, event: Any) -> None:
    """Record that a live grant approved *event* on *turn*, a sub-agent's call included,
    so the grant also accepts the confirm-only ask that call raises."""
    tool_call_id = getattr(event, "tool_call_id", "") or ""
    calls = getattr(turn, "_grant_approved_calls", None)
    if tool_call_id and isinstance(calls, set):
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
