"""What Crew calls a session, for a harness that lists and addresses its sessions by a name.

Crew holds a name for almost every session before the harness starts it: a chat's stored
title, a sub-agent's label or task. A harness given that name needs no model request for
one of its own. :func:`session_label` reads it by session key. The title store
(``ConversationLog``, and the slot save that writes the whole metadata line) calls
:func:`title_stored` after a write that carries a title, and the running session reads its
label again, so it is renamed with its chat, whatever surface named it.
"""

from __future__ import annotations

import logging
import threading
import weakref
from typing import Protocol

from kiro_crew.spawn_label import normalize_spawn_label

logger = logging.getLogger(__name__)


class NamedSession(Protocol):
    """A running session whose harness was given a name by Crew."""

    _session_key: str | None

    def crew_title_stored(self) -> None:
        """Read this session's label again: its chat's stored title can be another one now.
        Called from any thread."""


#: The running sessions to tell of a title. Weak: a session that ended drops out itself.
_FOLLOWERS: weakref.WeakSet[NamedSession] = weakref.WeakSet()
_LOCK = threading.Lock()


def follow_titles(session: NamedSession) -> None:
    """Tell *session* of each title stored from now on under the key it then has."""
    with _LOCK:
        _FOLLOWERS.add(session)


def session_label(session_key: str) -> str | None:
    """What Crew calls the session *session_key*, redacted and cut to one short line.

    The stored title of its chat; for a sub-agent, else the label its caller gave it, else
    the start of its task; else the key, which still tells one session from another. A
    messaging channel's key is not used: it can hold a phone number or an account id. ``""``
    when nothing is left, ``None`` when the files could not be read. Reads files, so call it
    off the event loop. Never raises.
    """
    if not session_key:
        return ""
    try:
        # Call-time imports: the title store imports this module.
        from kiro_crew.history import ConversationLog
        from kiro_crew.messaging.link import is_channel_session_key
        from kiro_crew.subagent_persistence import read_state, subagent_id_from_conversation_key

        stored, readable = ConversationLog().get_metadata_status(session_key)
        if not readable:
            return None
        label = normalize_spawn_label(stored.get("title"))
        run_id = subagent_id_from_conversation_key(session_key)
        if not label and run_id:
            run = read_state(run_id) or {}
            label = normalize_spawn_label(run.get("label") or run.get("task"))
        key = session_key.removeprefix("dashboard:")
        if not label and not is_channel_session_key(key):
            label = normalize_spawn_label(key)
        return label
    except Exception:
        logger.debug("the name of a session could not be read", exc_info=True)
        return None


def title_stored(session_key: str) -> None:
    """Tell the running sessions of *session_key* that its chat's title was written.

    Called by the title store after the write, on whatever thread made it. No title is
    passed on: two writes can be told in the other order, and the one on disk is the last.
    Never raises: a name must not fail the write that carried it.
    """
    with _LOCK:
        named = [session for session in _FOLLOWERS if session._session_key == session_key]
    try:
        for session in named:
            session.crew_title_stored()
    except Exception:
        logger.debug("a running session was not told its chat's new title", exc_info=True)
