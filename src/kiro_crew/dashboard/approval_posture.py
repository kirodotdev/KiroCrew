"""Whether a slot's trust passes to what it starts, and which waiting cards a mode answered.

Turning a mode on for every chat also answers the cards the gateway's coordinator holds
(``slot_approval.apply_approval_mode``). :func:`note_mode_answer` says so for a card whose
answer is recorded by who gave it, and :func:`take_mode_answer` is read by the approver
that waits on it, which otherwise could not tell the mode's yes from a person's.
"""

from __future__ import annotations

from typing import Any

#: The ``_trust_scope`` prefix of a hub conductor's Trust carried to its bound worker
#: on this crew (rfc-conductor-remote-dispatch §4). It stands in for Trust, so the
#: ceiling's ``trust`` verdict masks it wherever it is honoured.
REMOTE_TRUST_SCOPE_PREFIX = "remote-dispatch:"


def remote_scope_denied(scope: str) -> bool:
    """Whether *scope* is a remote Trust grant the ceiling's ``trust`` verdict denies.

    The one mask every reader of such a grant applies: the approval path, the
    slots poll's Trust label and the hub's ``trust_active``. A memory read.
    """
    if not scope.startswith(REMOTE_TRUST_SCOPE_PREFIX):
        return False
    from kiro_crew.approval_mode_policy import session_mode_permitted

    return not session_mode_permitted("trust")


def trust_reaches_subagents(slot: Any) -> bool:
    """Whether *slot*'s ``_trust`` covers the subagents it spawns.

    Any ``_trust`` does, a Crew Mode card trust ("Trust this crew member",
    ``_trust_card_scoped``) included: trusting a worker trusts the subagents it
    spawns, so its ``spawn_run`` and their tools are not asked on the conductor's
    card. Every writer of a slot's stored ``approval_policy`` (what the spawn gate
    and each subagent read) goes through this; the Slack/background parent-trust
    gate counts the card trust through ``_slot_is_trusted`` like any slot trust. A
    revoke clears ``_trust`` and writes ``""``, so a child spawned after it asks
    again, and one already running loses its ``parent_policy=auto`` grant on its next
    tool request (``subagent_manager.turn_session.parent_trust_revoked``).
    """
    if not getattr(slot, "_trust", False):
        return False
    # A job's wake that takes no Trust on its own calls lends none to its sub-agents.
    from kiro_crew.dashboard.background_tasks import running_wake_takes_no_grant

    return not running_wake_takes_no_grant(slot)


def session_trust_writes_auto(state: Any, session: str) -> bool:
    """Whether a slot on *session* holds a Trust that writes its stored ``"auto"``.

    The Trust half of what ``sync_session_policies`` writes for *session*
    (:func:`trust_reaches_subagents`), read by ``chat_yolo.refuses_auto``, so a mask
    on the chat's own YOLO does not refuse the ``"auto"`` its Trust also wrote.
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return any(
        trust_reaches_subagents(slot)
        for slot in list(state._slots.values())
        if effective_session_key(slot) == session
    )


def mode_answers_card(record: dict[str, Any], mode: str) -> bool:
    """Whether turning *mode* on answers the coordinator's waiting card *record*.

    Every card but one only a person may answer (``person_only``), and YOLO also one of
    those a live YOLO would have drawn no card for (``yolo_answers``): a dangerous cloud
    command's and a held Bot limit's. Never read for an override card, which has its own
    sweep (``child_deny_override.sweep_yolo_override_cards``).
    """
    if not record.get("person_only"):
        return True
    return mode == "yolo" and record.get("yolo_answers") is True


def note_mode_answer(state: Any, approval_id: str, mode: str) -> None:
    """Record that turning *mode* on, not a person, answers the card *approval_id*.

    Only for a card whose answer says who gave it: a first-use AWS card, and one a
    person's yes would cover a kind for the session on (``yolo_answers``). Call it before
    the card is resolved. In memory, and gone once :func:`take_mode_answer` reads it.
    """
    state.__dict__.setdefault("_mode_swept", set()).add(approval_id)
    record = state._pending_approvals.get(approval_id) or {}
    if record.get("aws_first_use") or record.get("yolo_answers"):
        state.__dict__.setdefault("_mode_answers", {})[approval_id] = mode


def was_mode_answered(state: Any, approval_id: str) -> bool:
    """Whether turning a mode on answered *approval_id*, any card's; asked once."""
    swept = state.__dict__.get("_mode_swept")
    if not swept or approval_id not in swept:
        return False
    swept.discard(approval_id)
    return True


def take_mode_answer(state: Any, approval_id: str) -> str:
    """The mode :func:`note_mode_answer` recorded for *approval_id*, once, else ``""``."""
    answers = state.__dict__.get("_mode_answers") if state is not None else None
    return answers.pop(approval_id, "") if answers else ""


def trust_carries(slot: Any) -> bool:
    """Whether *slot*'s ``_trust`` passes to the new sessions, forks and workflows it starts.

    Any ``_trust`` does, a Crew Mode card trust ("Trust this crew member",
    ``_trust_card_scoped``) included: a crew member the owner trusts starts trusted
    workers, as a conductor on Trust does. Every creator posture goes through this.
    """
    return trust_reaches_subagents(slot)
