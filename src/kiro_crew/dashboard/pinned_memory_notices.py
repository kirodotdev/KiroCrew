"""The dashboard's writer for the notices a pinned-memory send gives in a chat.

A send (:func:`kiro_crew.pinned_memory.send_block`) runs on a prompt-build thread and
may have to tell the person once that a pinned memory was deleted, replaced, expired
or is too long. When the dashboard holds the chat's live window, the row must go
through that window, on the dashboard's loop, so it renders at once and is saved
with the window; :func:`surface` hands it there. It answers ``False`` when there is
no live window or no loop, and the send then appends to the transcript itself.
"""

from __future__ import annotations

import logging
import weakref
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)


def _append(state: Any, slot: Any, text: str, meta: dict[str, Any]) -> None:
    from kiro_crew import pinned_memory
    from kiro_crew.dashboard.state import append_and_surface

    try:
        append_and_surface(
            state, slot, pinned_memory.ROW_ROLE, text, pinned_memory.ROW_CLASS, meta=meta
        )
    except Exception:
        logger.warning("pinned memory notice not shown in %s", getattr(slot, "key", "?"))


def sink_for(state: Any) -> Callable[[str, str, dict[str, Any]], bool]:
    """The notice writer for *state*, holding it weakly: the sink lives for the process."""
    ref = weakref.ref(state)
    return lambda key, text, meta: surface(ref(), key, text, meta)


def surface(state: Any, session_key: str, text: str, meta: dict[str, Any]) -> bool:
    """Queue the notice on the chat's live window; ``False`` when there is none."""
    from kiro_crew.shared_crew import memory_changes

    slot = memory_changes.slot_for_session(state, session_key)
    loop = getattr(state, "serving_loop", None) if slot is not None else None
    if slot is None or loop is None or loop.is_closed():
        return False
    try:
        loop.call_soon_threadsafe(_append, state, slot, text, meta)
    except RuntimeError:
        # The loop closed between the check and the call.
        return False
    return True


def live_source_for(state: Any) -> Callable[[str], tuple[str | None, bool]]:
    """The reader of a live chat's mode and channel link, holding *state* weakly."""
    ref = weakref.ref(state)
    return lambda key: live_facts(ref(), key)


def live_facts(state: Any, session_key: str) -> tuple[str | None, bool]:
    """``(mode, connected to a channel)`` of the chat the dashboard holds under *session_key*.

    The mode is ``None`` when the dashboard holds no such chat: the transcript then
    says. The link is the session map's mirror link, or the held chat's own.
    """
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.handlers._shared import live_session_memory_mode
    from kiro_crew.history_files import _safe_key
    from kiro_crew.shared_crew import memory_changes

    if state is None:
        return None, False
    # A chat linked to a channel after it pinned: the session map holds the link
    # whether or not the dashboard holds a window for the chat.
    mirrored = state.sessions.get_mirror_link(session_key) is not None
    slot = memory_changes.slot_for_session(state, session_key)
    if slot is None:
        return None, mirrored
    linked = mirrored or bool(
        getattr(slot, "linked_session_key", "")
        or getattr(slot, "channel_origin", False)
        or _safe_key(slot_history_key(slot)) != _safe_key(session_key)
    )
    return live_session_memory_mode(state, session_key), linked
