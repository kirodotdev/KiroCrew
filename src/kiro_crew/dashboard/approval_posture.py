"""The two decisions on whether a slot's trust passes to what it starts."""

from __future__ import annotations

import weakref
from typing import Any

from kiro_crew.dashboard import chat_yolo

#: The ``_trust_scope`` prefix of a hub conductor's Trust carried to its bound worker
#: on this crew (rfc-conductor-remote-dispatch §4). It stands in for Trust, so the
#: ceiling's ``trust`` verdict masks it wherever it is honoured.
REMOTE_TRUST_SCOPE_PREFIX = "remote-dispatch:"

#: By slot, the sessions whose own YOLO its ``_trust`` rests on; ``""`` is a Trust of its own.
_YOLO_SESSIONS: weakref.WeakKeyDictionary[Any, frozenset[str]] = weakref.WeakKeyDictionary()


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
    # A Bot's job turn asks nobody, so its Trust reaches no sub-agent it starts either;
    # an idle Bot's standing Trust carries as before.
    from kiro_crew.dashboard.background_tasks import running_asks_nobody

    return not running_asks_nobody(slot)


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


def trust_carries(slot: Any) -> bool:
    """Whether *slot*'s ``_trust`` passes to the new sessions, forks and workflows it starts.

    It does for a trust a person set on the slot itself. It does not for a Crew Mode
    card trust (``_trust_card_scoped``): that covers the crew member and the subagents
    it spawns (:func:`trust_reaches_subagents`), not other sessions it opens, which
    are born asking on the conductor's card. Every creator posture goes through this.
    Nor for a Trust that rests on a creator's YOLO alone (:func:`only_lent`): a copy
    would outlive that YOLO, so ``yolo_inheritance.carry_to_new`` passes it on marked.
    """
    if only_lent(slot):
        return False
    return trust_reaches_subagents(slot) and (
        getattr(slot, "_trust_card_scoped", False) is not True
    )


def yolo_sessions(slot: Any) -> frozenset[str]:
    """What *slot*'s ``_trust`` rests on (``_YOLO_SESSIONS``), empty when no YOLO was lent."""
    try:
        return _YOLO_SESSIONS.get(slot, frozenset())
    except TypeError:  # not a chat slot: no weak reference, or no hash
        return frozenset()


def only_lent(slot: Any) -> bool:
    """Whether *slot*'s ``_trust`` rests on creators' YOLOs and nothing else."""
    rests = yolo_sessions(slot)
    return bool(rests) and "" not in rests


def lend_trust(slot: Any, session: str) -> None:
    """Rest *slot*'s Trust on *session*'s YOLO too, beside what a standing one rests on."""
    rests = (yolo_sessions(slot) or frozenset({""})) if slot._trust else frozenset[str]()
    if not rests:
        slot._trust = True
        slot._trust_owner_set = slot._trust_card_scoped = False
    _YOLO_SESSIONS[slot] = rests | {session}  # last: a ``_trust`` write drops it


def yolo_trust_ended(slot: Any) -> bool:
    """Whether *slot*'s ``_trust`` rests only on YOLOs none of which is live. A memory read."""
    return only_lent(slot) and not any(chat_yolo.live(s) for s in yolo_sessions(slot))


def lent_slots(session: str) -> list[Any]:
    """The slots on *session* whose Trust a YOLO was lent to."""
    # circular import: chat_utils_slots imports state, whose chat_slot imports this module.
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    slots = [slot for ref in _YOLO_SESSIONS.keyrefs() if (slot := ref()) is not None]
    return [slot for slot in slots if effective_session_key(slot) == session]


def lent_auto_ended(session: str) -> bool:
    """Whether a slot on *session* stored ``"auto"`` for a Trust whose YOLO is not live now."""
    return any(map(yolo_trust_ended, lent_slots(session)))
