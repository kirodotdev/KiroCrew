"""The owner-DM predicate's room clause, its Slack clause, and the classifier the store uses.

The owner-DM exemption (:func:`.target_authorization.judge_owner_dm`) admits a chat
whose audience is the configured owner alone. It judges the link the chat has NOW.
These pieces add what its link has been:

* :func:`owner_dm_link` -- the classifier :mod:`kiro_crew.room_facts` calls for
  every link a writer writes, replaces or clears: is it the configured owner's
  verified DM? Slack: the thread carries the gateway's mark
  (:mod:`kiro_crew.owner_dm_mark`) for this session, channel, thread and owner.
  Discord and Telegram: a threadless conversation that the live transport places
  as a DM with the roster's sole owner (``direct_peer_of``), or whose stored
  admission (:mod:`kiro_crew.mirror_admission`) verifies with that owner as its
  peer. Anything else, and any failure to tell, is a room.
* :func:`room_refusal` -- every shape: a session whose link ever pointed at a room
  is never exempt. That covers a chat relinked to the owner's DM mid-turn, an
  answer to a card posted in a room the chat was linked to, and a channel-born DM
  that had a room linked beside it.
* :func:`slack_owner_dm_refusal` -- the dashboard-born Slack shape, which has no
  transport roster to place a DM: the thread must carry the gateway's mark.

They answer with refusals the predicate already uses, so no new wording reaches a
caller.
"""

from __future__ import annotations

import logging
import weakref
from typing import Any

from kiro_crew.messaging.link import CHAT_TYPE_DIRECT, SLACK_NAMESPACE

logger = logging.getLogger("kiro_crew.dashboard.session_control")

#: Reused verbatim from the owner-DM predicate.
NOT_VERIFIED = "the outbound mirror is not on a verified owner-DM surface"
MIRROR_ELSEWHERE = "the outbound mirror points somewhere other than this conversation"


def _slack_mark_valid(state: Any, session_key: str, link: Any, mark: str) -> bool:
    from kiro_crew.owner_dm_mark import verify_owner_dm_mark

    owner = getattr(state, "owner_id", None)
    if not isinstance(owner, str) or not owner:
        return False
    return verify_owner_dm_mark(
        session_key,
        str(getattr(link, "channel_id", "") or ""),
        str(getattr(link, "thread_id", "") or ""),
        owner,
        mark,
    )


def _is_own_origin(state: Any, session_key: str, link: Any) -> bool:
    """Whether *link* is the conversation a channel-born owner DM's dispatcher recorded.

    The dispatcher records the inbound conversation (``set_origin_link``) before it
    binds it as the session's mirror, and only for the DM the key names; the
    predicate's own clauses then judge whether that DM is the sole owner's.
    """
    from kiro_crew.messaging.link import ChannelLink, parse_session_key

    parsed = parse_session_key(str(session_key or ""))
    if parsed is None or parsed.chat_type != CHAT_TYPE_DIRECT or len(parsed.scope) != 1:
        return False
    getter = getattr(getattr(state, "sessions", None), "get_origin_link", None)
    if not callable(getter):
        return False
    try:
        origin = getter(session_key)
    except Exception:
        return False
    return isinstance(origin, ChannelLink) and isinstance(link, ChannelLink) and origin == link


def owner_dm_link(state: Any, session_key: str, link: Any, mark: str = "") -> bool:
    """Whether *link* is the configured owner's verified DM, for *session_key*."""
    from kiro_crew.dashboard.session_control_parts.target_authorization import (
        OWNER_DM_CONDUCTOR_SURFACES,
        _sole_owner,
    )
    from kiro_crew.messaging.transport import DM_TARGET_PREFIX

    surface = str(getattr(link, "channel_type", "") or "")
    if surface == SLACK_NAMESPACE:
        return _slack_mark_valid(state, session_key, link, mark)
    if _is_own_origin(state, session_key, link):
        return True
    if surface not in OWNER_DM_CONDUCTOR_SURFACES or getattr(link, "thread_id", None):
        return False
    transport, owner, why = _sole_owner(state, surface)
    if why or not owner:
        return False
    channel = str(getattr(link, "channel_id", "") or "")
    try:
        peer = str(transport.direct_peer_of(channel) or "")
    except Exception:
        peer = ""
    if not peer:
        # The transport's DM pairing lives in memory; a stored admission the gateway
        # signed for this session and location, naming the owner, places it too.
        from kiro_crew.mirror_admission import verify_mirror_admission

        principal = getattr(link, "principal", None)
        if isinstance(principal, str) and verify_mirror_admission(session_key, link):
            peer = principal
    return bool(peer) and owner == f"{DM_TARGET_PREFIX}{peer}"


def install_classifier(state: Any) -> None:
    """Make :func:`owner_dm_link` against *state* the room-fact classifier."""
    from kiro_crew import room_facts

    ref = weakref.ref(state)

    def _classify(session_key: str, link: Any, mark: str) -> bool:
        live = ref()
        return live is not None and owner_dm_link(live, session_key, link, mark)

    room_facts.set_classifier(_classify)


def room_refusal(session_key: str) -> str:
    """Why *session_key* is not exempt because its link once pointed at a room; ``""`` if not."""
    from kiro_crew import room_facts

    return MIRROR_ELSEWHERE if room_facts.pointed_at_room(session_key) else ""


def is_slack_thread(mirror: Any, slack_thread: str) -> bool:
    """Whether the row's mirror is its Slack thread (the store synthesizes it from the row)."""
    return bool(slack_thread) and str(getattr(mirror, "channel_type", "") or "") == SLACK_NAMESPACE


def slack_owner_dm_refusal(
    state: Any,
    sessions: Any,
    session_key: str,
    mirror: Any,
    slack_thread: str,
    slack_channel: str,
) -> str:
    """Why a dashboard tab's Slack thread is not the owner's DM the gateway opened; ``""`` if it is.

    The mirror row must be the Slack thread itself: any other row beside it is a
    second audience and keeps the ordinary refusal.
    """
    channel = str(getattr(mirror, "channel_id", "") or "")
    if (
        str(getattr(mirror, "thread_id", "") or "") != slack_thread
        or not channel
        or channel != slack_channel
    ):
        return NOT_VERIFIED
    reader = getattr(sessions, "slack_owner_dm_mark", None)
    if not callable(reader):
        return NOT_VERIFIED
    try:
        mark = reader(session_key)
    except Exception:
        logger.debug("owner-DM check: Slack mark unreadable", exc_info=True)
        return "the session store is unreadable"
    if not isinstance(mark, str) or not _slack_mark_valid(state, session_key, mirror, mark):
        return NOT_VERIFIED
    return ""
