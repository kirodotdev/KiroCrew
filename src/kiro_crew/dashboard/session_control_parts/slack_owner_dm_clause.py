"""The owner-DM predicate's Slack clause: a thread the gateway opened in the owner's DM.

The owner-DM exemption (:func:`.target_authorization.judge_owner_dm`) admits a chat
whose audience is the configured owner alone. Discord and Telegram place a DM through
the live transport's roster; Slack has none. So a dashboard tab's Slack thread is the
owner's DM only when its link row carries the gateway's mark
(:mod:`kiro_crew.owner_dm_mark`), minted for this session, channel, thread and owner
when the gateway itself posted a new anchor to ``open_dm(owner)``.

Only the CURRENT row is read, on every call. Any relink, a link to an existing
thread, a restored row without the mark, or a row whose coordinates differ from the
ones the mark was minted for is not exempt. The refusals are ones the predicate
already uses, so no new wording reaches a caller.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.messaging.link import SLACK_NAMESPACE

logger = logging.getLogger("kiro_crew.dashboard.session_control")

#: Reused verbatim from the owner-DM predicate.
NOT_VERIFIED = "the outbound mirror is not on a verified owner-DM surface"


def _slack_mark_valid(state: Any, session_key: str, link: Any, mark: str) -> bool:
    """Whether *mark* is the gateway's mark for *link* and the owner configured now.

    An owner that cannot be read right now answers ``False`` for this call only:
    nothing here writes, so the row and its mark are unchanged for the next call.
    """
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
