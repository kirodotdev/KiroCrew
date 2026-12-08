"""Whether an inbound Slack message's channel is the channel its linked dashboard chat names.

The dashboard's Slack link index (``DashboardState.get_linked_slot``) and the
session store's thread index (``SessionMap.get_session_for_thread``) are keyed by
the bare thread ``ts``. The link itself names one channel, on the slot
(``_slack_channel``, written by ``link_slack``) and in the session store
(``get_slack_link`` on the chat's session key). A message is routed to the chat
only when its channel equals every channel the link names for that thread; the
caller drops a mismatch. A link that names no channel at all (a row stored before
channels were recorded) routes as it always did.

A store row counts only when it names the same thread: a row whose
``slack_thread_ts`` is empty or another thread is bookkeeping (``set_channel``
writes a channel bucket into the same field) and names no Slack link. A
``slack:`` prefix is stripped, as the slot's own hydration does
(``slot_directory``); another surface's prefix never names a Slack channel.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger("kiro_crew.slack.handler")


def note_channel_mismatch(user_id: str, channel: str, thread_ts: str) -> None:
    """Record a dropped reply: a WARNING and a SEL ``denied`` row, never the text."""
    logger.warning(
        "linked thread %s: message from channel %s does not match the link; dropped",
        thread_ts,
        channel,
    )
    from kiro_crew.sel import sel

    try:
        sel().log_api_access(
            caller=user_id,
            operation="slack.message",
            outcome="denied",
            source="slack",
            resources=f"channel={channel},thread_ts={thread_ts}",
            error="channel does not match the linked chat's link",
        )
    except Exception:
        logger.debug("linked thread: SEL record failed", exc_info=True)


def slack_channel_id(raw: Any) -> str:
    """*raw* as a bare Slack channel id: a ``slack:`` prefix stripped, any other kept."""
    from kiro_crew.messaging.link import SLACK_NAMESPACE, split_namespaced_channel_id

    value = str(raw or "")
    namespaced = split_namespaced_channel_id(value)
    if namespaced is None:
        return value
    kind, target = namespaced
    return target if kind == SLACK_NAMESPACE else f"{kind}:{target}"


def _channel_of_row(pair: Any, thread_ts: str) -> str:
    """The channel a ``get_slack_link`` answer names for *thread_ts*, ``""`` when none."""
    if not isinstance(pair, (tuple, list)) or len(pair) != 2:
        return ""
    ts, channel = pair
    if not ts or str(ts) != thread_ts:
        return ""
    return slack_channel_id(channel)


async def _stored_channel(state: Any, slot: Any, thread_ts: str) -> str | None:
    """The channel the store's Slack row for *slot* names; ``None`` when unreadable.

    The row is read off the event loop: ``SessionMap.get_slack_link`` takes the
    map lock, which a worker's ``batched_save`` holds through its file write.
    """
    sessions = getattr(state, "sessions", None)
    getter = getattr(sessions, "get_slack_link", None)
    if not callable(getter):
        return ""
    from kiro_crew.dashboard.chat_utils import effective_session_key

    try:
        pair = await asyncio.to_thread(getter, effective_session_key(slot))
    except Exception:
        logger.debug("linked thread: Slack link row unreadable", exc_info=True)
        return None
    return _channel_of_row(pair, thread_ts)


async def linked_channel_mismatch(state: Any, slot: Any, channel: str, thread_ts: str) -> bool:
    """True when *channel* is not the channel *slot*'s Slack link names (fail closed).

    The slot's own fields are read after the store read returns, on the loop.
    """
    stored = await _stored_channel(state, slot, thread_ts)
    if stored is None:
        return True
    slot_channel = ""
    if str(getattr(slot, "_slack_thread_ts", "") or "") == thread_ts:
        slot_channel = slack_channel_id(getattr(slot, "_slack_channel", ""))
    return any(named and named != channel for named in (slot_channel, stored))


async def closed_owner_channel_mismatch(state: Any, thread_ts: str, channel: str) -> bool:
    """True when a CLOSED dashboard chat owns *thread_ts* through a link naming another channel.

    With the tab closed there is no slot to ask, and plain routing then runs the
    reply under the chat's ``dashboard:`` session, resolved by the same ``ts``. The
    owner's stored link is judged as :func:`linked_channel_mismatch` judges a live
    one; an unreadable store fails closed. A thread with no owner, or a Slack-born
    owner, is not judged here.
    """
    sessions = getattr(state, "sessions", None)
    resolve = getattr(sessions, "get_session_for_thread", None)
    getter = getattr(sessions, "get_slack_link", None)
    if not callable(resolve) or not callable(getter):
        return False

    def _read() -> tuple[bool, Any]:
        owner = resolve(thread_ts)
        if not isinstance(owner, str) or not owner.startswith("dashboard:"):
            return False, None
        return True, getter(owner)

    try:
        judged, pair = await asyncio.to_thread(_read)
    except Exception:
        logger.debug("linked thread: closed owner's Slack link unreadable", exc_info=True)
        return True
    if not judged:
        return False
    named = _channel_of_row(pair, thread_ts)
    return bool(named) and named != channel
