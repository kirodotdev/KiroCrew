"""A chat's own YOLO keeps the sessions it created on Trust for as long as it lives.

The grant stays that one chat's, so a worker's deny-rule override cards still ask. The
worker gets a Trust marked with that chat's session (``approval_posture.lend_trust``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from kiro_crew.dashboard import approval_posture, chat_yolo
from kiro_crew.dashboard.approval_inheritance import plan_descendant_postures
from kiro_crew.dashboard.background_tasks import running_asks_nobody, wake_follows_chat_mode
from kiro_crew.dashboard.card_send import card_turn_running
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.deny_override import slot_is_owners, turn_follows_chat_mode
from kiro_crew.dashboard.effective_mode import _from_channel, chat_yolo_reaches
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)


def _passes_on(worker: Any) -> bool:
    """Whether *worker*'s turn, the owner's or its verified creator's, may pass on a lent Trust."""
    if not slot_is_owners(worker) or _from_channel(worker, False):
        return False
    idle = not getattr(worker, "running", False)
    return idle or turn_follows_chat_mode(worker) or wake_follows_chat_mode(worker)


def carry_to_new(child: Any, creator: Any) -> None:
    """Give a just-made *child* the Trust that *creator*'s live YOLO stands for.

    The creator's own YOLO and each one its Trust rests on, on a turn that YOLO reaches:
    never a cron delivery's, a channel's, or a Dashboard card's, whose words a page chose.
    """
    if card_turn_running(effective_session_key(creator)):
        return
    if chat_yolo_reaches(creator) and not running_asks_nobody(creator):
        approval_posture.lend_trust(child, effective_session_key(creator))
    if approval_posture.trust_reaches_subagents(creator) and _passes_on(creator):
        for session in filter(chat_yolo.live, approval_posture.yolo_sessions(creator)):
            approval_posture.lend_trust(child, session)


def hand_down(state: Any, slot: Any, audit_caller: Callable[[str], str]) -> list[Any]:
    """Put the sessions *slot* already created on Trust while its own YOLO is live.

    The walk is a Trust pick's. Returns the slots raised, whose cards the caller answers.
    """
    session = effective_session_key(slot)
    if not chat_yolo.live(session) or not slot_is_owners(slot):
        return []
    plan = plan_descendant_postures(state._slots.values(), slot, may_raise=True, carried="trust")
    asking = [change.slot for change in plan if not change.slot._trust]
    for change in plan:
        approval_posture.lend_trust(change.slot, session)
    raised = [worker for worker in asking if worker._trust]
    if raised:
        try:
            sel().log_api_access(
                caller=audit_caller("dashboard:mode"),
                operation="mode_change:inherited",
                outcome="changed",
                resources=",".join(f"{s.key}=trust" for s in raised) + f"|from_yolo:{slot.key}",
            )
        except Exception:
            logger.warning("SEL audit failed for inherited YOLO trust", exc_info=True)
    return raised


def drop_ended(state: Any) -> None:
    """Forget each ended YOLO, and clear a Trust left resting on none (its held flag too)."""
    for slot in list(state._slots.values()):
        if rests := approval_posture.yolo_sessions(slot):
            if left := frozenset(s for s in rests if not s or chat_yolo.held(s)):
                approval_posture._YOLO_SESSIONS[slot] = left
            else:
                slot._trust = False
