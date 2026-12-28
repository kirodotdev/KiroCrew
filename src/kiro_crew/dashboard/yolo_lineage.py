"""Which chats a chat's own YOLO reaches besides itself: the ones it had its agent create.

``chat_yolo`` keeps the creation edges and walks them; this module says when one is
recorded (:func:`note_created`) and whether a created chat may take its creator's
grant now (:func:`may_borrow`).
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.dashboard import chat_yolo
from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key, effective_session_key

logger = logging.getLogger(__name__)


def lends_to_created(state: Any, creator: Any, caller_session_key: str) -> bool:
    """Whether a chat *creator*'s agent creates now, calling as *caller_session_key*, is the owner's ask.

    Only from a running turn that follows the creator's mode and sends as the crew
    (``outside_text``): a chat a card's, an app's, a channel's or another person's turn
    opened is not the owner's, so the creator's YOLO never reaches it. Never raises;
    False on an error.

    Read it before the create suspends, and again when it records
    (:func:`note_created`): a turn that ends in between cannot lend the next one's answer.
    """
    from kiro_crew.dashboard.background_tasks import running_wake_takes_no_grant
    from kiro_crew.dashboard.deny_override import turn_follows_chat_mode
    from kiro_crew.dashboard.outside_text import sender_is_outside

    try:
        # ``sender_is_outside`` alone is not enough: under the Shared Crew preview it
        # leaves a turn that takes no mode (a card's) for the receiving chat to judge.
        return (
            creator.running
            and turn_follows_chat_mode(creator)
            and not running_wake_takes_no_grant(creator)
            and not sender_is_outside(state, caller_session_key)
        )
    except Exception:
        logger.warning("Could not read who asked for a new chat", exc_info=True)
        return False


def note_created(
    state: Any, child: Any, creator: Any, caller_session_key: str, *, asked: bool
) -> None:
    """Record that *creator* created *child*, when :func:`lends_to_created` held throughout."""
    if asked and lends_to_created(state, creator, caller_session_key):
        chat_yolo.lend(effective_session_key(child), effective_session_key(creator))


def _chat_of(state: Any, session: str) -> Any:
    """The person's chat whose own session is *session*, with no teammate in it, else None."""
    from kiro_crew.dashboard.deny_override import others_may_steer, slot_takes_chat_mode

    if not session.startswith("dashboard:"):
        return None
    slot = state.get_slot(dashboard_slot_key(session))
    if slot is None or effective_session_key(slot) != session:
        return None
    if not slot_takes_chat_mode(slot) or others_may_steer(slot):
        return None
    return slot


def may_borrow(state: Any, session: str, creator: str) -> bool:
    """Whether the chat on *session* may take the chat on *creator*'s YOLO now. A memory read.

    Both must be open chats of the owner's. A mode picked in the created chat is
    that chat's own, so its creator's YOLO does not override it.
    """
    child = _chat_of(state, session)
    if child is None or child._mode_own_pick:
        return False
    return _chat_of(state, creator) is not None
