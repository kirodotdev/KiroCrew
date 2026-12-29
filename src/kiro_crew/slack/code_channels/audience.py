"""What this process last saw of a code channel's audience: shared, or archived.

The code-channel dispatch exemption
(:mod:`kiro_crew.dashboard.session_control_parts.code_channel_exemption`) lets a
channel's own conductor hand work to workers, and what it reads back lands in the
channel. A channel shared with another organisation -- Slack Connect, or an
invitation to it still pending -- puts that in front of people outside the
organisation, so the exemption is withheld there. A share between workspaces of
this Enterprise org reads as not shared.

The reading comes from ``conversations.info``. The inbound gate calls it for every
directed message (:func:`recognition.classify_channel`), and the exemption asks for
a fresh one itself (:func:`refresh_soon`) whenever the reading it holds is missing or
older than :data:`READING_TTL_SECS` -- a dashboard turn, a patrol wake or a slash
command never passes the inbound gate, and a share can happen between messages.
The reading is held in memory only, because the exemption gate is synchronous and
must not reach Slack, so every one of these reads "unknown" -- the gate's
fail-closed answer -- until a fresh answer lands:

* no reading yet (a restart, an evicted channel);
* a reading older than :data:`READING_TTL_SECS`;
* a lookup that FAILED after an earlier answer (:func:`forget`), so a stale "not
  shared" never outlives a lookup that could not confirm it;
* an answer that did not carry the share flags or the archived flag.

The same reading says whether Slack has the channel archived
(:func:`channel_archived`): an archive made while the gateway was offline sent
no event, so the stored stamp alone cannot show the channel is still open.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import OrderedDict
from typing import Any

logger = logging.getLogger(__name__)

#: Most channels remembered at once (the oldest reading is dropped first).
MAX_CHANNELS = 1024
#: How long one ``conversations.info`` answer about sharing is trusted.
READING_TTL_SECS = 300.0

_lock = threading.Lock()
_shared: OrderedDict[str, tuple[bool, bool, float]] = OrderedDict()
#: Whether the same reading said the channel is private (``is_private``), for a
#: Conductor thread's room check. Kept and dropped with its ``_shared`` entry.
_private: dict[str, bool] = {}
_refreshing: set[str] = set()


def note_channel_info(info: Any) -> None:
    """Record what *info* (a :class:`~.models.ChannelInfo`) says about sharing and archiving.

    A reading that did not carry the share flags or the archived flag forgets the
    channel rather than keeping an older answer.
    """
    channel_id = str(getattr(info, "channel_id", "") or "")
    if not channel_id:
        return
    shared = getattr(info, "shared", None)
    archived = getattr(info, "archived", None)
    with _lock:
        if not isinstance(shared, bool) or not isinstance(archived, bool):
            _shared.pop(channel_id, None)
            _private.pop(channel_id, None)
            return
        _shared[channel_id] = (shared, archived, time.monotonic())
        # ``is_private`` reads False when Slack left it out, so "not private" is
        # all a False here can vouch for: a room check reads it as "refuse".
        _private[channel_id] = getattr(info, "is_private", False) is True
        _shared.move_to_end(channel_id)
        while len(_shared) > MAX_CHANNELS:
            dropped, _entry = _shared.popitem(last=False)
            _private.pop(dropped, None)


def channel_shared(channel_id: str) -> bool | None:
    """``True`` shared with another organisation, ``False`` not, ``None`` unknown or stale."""
    with _lock:
        entry = _shared.get(channel_id)
    if entry is None:
        return None
    shared, _archived, read_at = entry
    if time.monotonic() - read_at > READING_TTL_SECS:
        return None
    return shared


def channel_archived(channel_id: str) -> bool | None:
    """``True`` archived in Slack, ``False`` open, ``None`` unknown or stale (same reading)."""
    with _lock:
        entry = _shared.get(channel_id)
    if entry is None:
        return None
    _shared_flag, archived, read_at = entry
    if time.monotonic() - read_at > READING_TTL_SECS:
        return None
    return archived


def channel_private(channel_id: str) -> bool | None:
    """``True`` Slack said private, ``False`` not confirmed private, ``None`` unknown or stale."""
    with _lock:
        entry = _shared.get(channel_id)
        private = _private.get(channel_id)
    if entry is None or private is None:
        return None
    if time.monotonic() - entry[2] > READING_TTL_SECS:
        return None
    return private


def forget(channel_id: str) -> None:
    """Drop the reading for *channel_id* (it reads "unknown" until the next one)."""
    with _lock:
        _shared.pop(channel_id, None)
        _private.pop(channel_id, None)


def clear() -> None:
    """Forget every reading (tests)."""
    with _lock:
        _shared.clear()
        _private.clear()
        _refreshing.clear()


def refresh_soon(channel_id: str) -> bool:
    """Start one background ``conversations.info`` read for *channel_id*.

    Fire-and-forget on the running loop (the caller is a synchronous gate that has
    just refused for want of a fresh reading); at most one read per channel is in
    flight. Returns whether one was started. Without a loop or a live Slack client
    nothing starts and the channel keeps reading "unknown".
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    with _lock:
        if channel_id in _refreshing:
            return False
        _refreshing.add(channel_id)
    try:
        loop.create_task(_refresh(channel_id))
    except Exception:
        with _lock:
            _refreshing.discard(channel_id)
        return False
    return True


async def _refresh(channel_id: str) -> None:
    try:
        from kiro_crew.slack.code_channels import surface
        from kiro_crew.slack.code_channels.client import CodeChannelsClient

        client = CodeChannelsClient.from_slack(surface.slack())
        if client is None:
            return
        info = await client.channel_info(channel_id)
    except Exception:
        logger.debug("code channel %s: share lookup failed", channel_id, exc_info=True)
        forget(channel_id)
        return
    finally:
        with _lock:
            _refreshing.discard(channel_id)
    note_channel_info(info)
