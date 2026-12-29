"""The WeCom server's queue as a SEP-3415 events source (``kirocrew_channel_kit.inbox_events``).

``message.received`` is each one-to-one message from a listed sender; WeCom has no
Stop button, so ``message.stop`` always answers none. Each occurrence's
``io.kirocrew/workspace`` is the AI bot's Bot ID.
"""

from __future__ import annotations

from kirocrew_channel_kit import inbox_events


class InboxSource(inbox_events.InboxSource):
    """The WeCom server's queue, in WeCom's words."""

    RECEIVED = (
        "A WeCom one-to-one message from a sender this bot hears, with its files. "
        "What Kiro Crew's channel host subscribes to."
    )
    STOPPED = "WeCom has no Stop button: always none. Acks nothing."
