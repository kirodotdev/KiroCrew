"""Which chats a chat's own YOLO reaches besides itself: the ones it had its agent create.

The link is kept on the created chat's slot, in memory, and names the creator's slot
object: a restart, or a chat deleted and opened again under the same name, has none.
``chat_yolo`` walks it through :func:`creator_of`. The session-control create and
fork routes record it (:func:`ask`, :func:`note_created`).
"""

from __future__ import annotations

import logging
import weakref
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from kiro_crew.dashboard import chat_yolo

logger = logging.getLogger(__name__)


@dataclass
class Ask:
    """One create or fork request's asking chat and turn, and the chat it then opened."""

    creator: Any
    turn: int
    opened: Any = None


#: The request being served, so :func:`opened` names its chat.
_ASK: ContextVar[Ask | None] = ContextVar("yolo_ask", default=None)


def _asking(state: Any, caller_session_key: str) -> tuple[Any, int] | None:
    """The calling chat and its running turn, when what it opens now is the owner's ask.

    Only the chat's own agent counts, not a sub-agent or a workflow step, in a turn that
    follows the chat's mode, sends as the crew (``outside_text``) and holds no teammate's
    words: a chat a card's, an app's, a channel's or another person's turn opened is not
    the owner's. Never raises.
    """
    from kiro_crew.dashboard.background_tasks import running_wake_takes_no_grant
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.deny_override import turn_follows_chat_mode
    from kiro_crew.dashboard.outside_text import sender_is_outside
    from kiro_crew.dashboard.session_control_parts.caller_access import caller_slot_key
    from kiro_crew.shared_crew.turn_sender import of_turn

    try:
        creator = state._slots.get(caller_slot_key(state, caller_session_key))
        if (
            creator is None
            # A run under the chat can rest on words the running turn never held.
            or effective_session_key(creator) != caller_session_key
            or _chat_of(state, effective_session_key(creator)) is not creator
            or not creator.running
            or not turn_follows_chat_mode(creator)
            or running_wake_takes_no_grant(creator)
            or of_turn(creator)
            # ``sender_is_outside`` alone is not enough: under the Shared Crew preview it
            # leaves a turn that takes no mode (a card's) for the receiving chat to judge.
            or sender_is_outside(state, caller_session_key)
        ):
            return None
        return creator, creator._turn_generation
    except Exception:
        logger.warning("Could not read who asked for a new chat", exc_info=True)
        return None


def ask(state: Any, caller_session_key: str) -> Ask | None:
    """The ask behind a create or fork sent as *caller_session_key*, or None.

    Read before the request first suspends; :func:`note_created` reads the turn again,
    so a turn that ends in between cannot lend the next one's answer.
    """
    asking = _asking(state, caller_session_key)
    asked = Ask(*asking) if asking is not None else None
    _ASK.set(asked)
    return asked


def opened(slot: Any) -> None:
    """*slot* is the chat the request being served opened or handed over."""
    asked = _ASK.get()
    if asked is not None:
        asked.opened = slot


def note_created(state: Any, target: str, asked: Ask | None, caller_session_key: str) -> None:
    """Link the chat opened for *asked* to the chat that asked, when the ask still holds.

    Only the very slot that was opened: a chat that has since taken its name gets nothing.
    """
    if asked is None or _asking(state, caller_session_key) != (asked.creator, asked.turn):
        return
    child = asked.opened
    if child is None or child is asked.creator or state.get_slot(target) is not child:
        return
    child._yolo_creator = weakref.ref(asked.creator)
    chat_yolo.set_creator_reader(lambda session: creator_of(state, session))
    chat_yolo.linked()


def note_closed(slot: Any) -> None:
    """*slot*'s chat closed: drop what it borrowed, and have its borrowers rechecked."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    chat_yolo.unlinked(effective_session_key(slot))
    chat_yolo.linked()


def _chat_of(state: Any, session: str) -> Any:
    """The person's chat whose own session is *session*, with no teammate in it, else None."""
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key, effective_session_key
    from kiro_crew.dashboard.deny_override import others_may_steer, slot_takes_chat_mode

    if not session.startswith("dashboard:"):
        return None
    slot = state.get_slot(dashboard_slot_key(session))
    if slot is None or effective_session_key(slot) != session:
        return None
    if not slot_takes_chat_mode(slot) or others_may_steer(slot):
        return None
    return slot


def creator_of(state: Any, session: str) -> str | None:
    """The session whose YOLO the chat on *session* may take now, or None. A memory read.

    Both must be open chats of the owner's. A mode picked in the created chat is
    that chat's own, so its creator's YOLO does not override it.
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    child = _chat_of(state, session)
    if child is None or child._mode_own_pick:
        return None
    link = child._yolo_creator
    creator = link() if link is not None else None
    if creator is None:
        return None
    key = effective_session_key(creator)
    return key if _chat_of(state, key) is creator else None
