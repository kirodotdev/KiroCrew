"""The Slack server's queue as a SEP-3415 events source (``kirocrew_channel_kit.events``).

Two event types, both read with a bot's events key only:

* ``message.received``: every message, reaction, button, Stop and title as now
  (``data.kind`` tells them apart), by poll or push. A poll or a stream opened
  with a cursor acks the queue up to it (``Inbox.ack``).
* ``message.stop``: the host's side query while a message is held, by poll
  only: this bot's Stop presses after the cursor sent, and nothing else. It never
  acks: the cursor it is sent is the held message's, and nothing before that
  message may leave the queue for it.

Each ``message.received`` occurrence carries, in ``_meta`` and so outside
``payloadSchema``, whether this process received the message itself
(:data:`LIVE_META`, ``Inbox.is_live``, from its memory) and the workspace this
token signed in to (:data:`WORKSPACE_META`). The host believes both only under a
MAC of this process's start (``kirocrew_channel_kit.events``' *sign*).
"""

from __future__ import annotations

from kirocrew_channel_kit import inbox_events
from kirocrew_channel_kit.inbox_events import LIVE_META, MESSAGE, STOP, WORKSPACE_META

__all__ = ["LIVE_META", "MESSAGE", "STOP", "WORKSPACE_META", "InboxSource"]


class InboxSource(inbox_events.InboxSource):
    """The Slack server's queue, in Slack's words."""

    RECEIVED = (
        "A Slack message, reaction, button click, Stop press or session rename from someone "
        "this bot hears; data.kind tells them apart. What Kiro Crew's channel host subscribes to."
    )
