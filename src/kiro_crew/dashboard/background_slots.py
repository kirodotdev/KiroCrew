"""Background sessions: a chat an attested cron job opens that nobody browses.

A cron script opens one with ``ctx.open_session(..., background=True)``, which sends
``background: true`` on ``POST /api/chat/slots``. The flag is set once, at the slot's
birth, and only for a slot that job mints (``slot_create_background``). From then on:

* The slot runs ordinary agent turns: ``send_to_session`` starts them, the transcript
  is written under ``sessions/``, a ``turn_stats`` row is recorded, and
  ``close_session`` closes it.
* It is in no list a person browses. The slot frame leaves it out (:func:`keys`), so the
  Chats sidebar, the Sessions page, the Board, every "waiting on you" count and
  ``ctx.list_sessions()`` never see it; ``history_reads`` leaves its closed transcript
  out of Older sessions. It is also muted: no chime, toast or unread badge.
* The gateway records the transcript and its birth time in its protected vouch
  directory. A metadata line alone cannot designate a background slot.
* It asks nobody. A tool-approval card or an MCP server's question the turn would
  show is declined at once (:data:`DENY_CAUSE_BACKGROUND_NO_ASKER`), never waited
  on: no person can see the card. A call Trust or YOLO answers runs as in any chat.

It stays reachable for debugging: its transcript at
``sessions/dashboard_<slot>.jsonl``, its SEL row ``chat.slot_create_background``
(which names the job and the slot key), and every per-slot route by its key. The
owner sees every one, with its job and approval mode, in the Schedule page's
Background sessions list (``handlers/background_sessions``), built from the births.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.deny_notice import DENY_CAUSE_BACKGROUND_NO_ASKER

#: The metadata line key and the slot attribute.
FIELD = "background"

#: The line the transcript gets for each declined card.
DECLINE_NOTICE = (
    "⚠ This background session needed an approval for its next step. Nobody can see "
    "a background session, so Kiro Crew declined that step instead of waiting."
)

#: The decline's reason, as the tool row and the model's notice name it.
DECLINE_REASON = "a background session a cron job opened has nobody to approve it"


def is_background(slot: Any) -> bool:
    """Whether *slot* is a background session. Never raises; unreadable reads as not."""
    return getattr(slot, FIELD, False) is True


def keys(state: Any) -> frozenset[str]:
    """The slot keys of open background sessions, which no slot list carries.

    The slots are copied before they are read, because the open-tab snapshot asks
    from its own thread.
    """
    return frozenset(k for k, s in list(state._slots.items()) if is_background(s))


__all__ = [
    "DECLINE_NOTICE",
    "DECLINE_REASON",
    "DENY_CAUSE_BACKGROUND_NO_ASKER",
    "FIELD",
    "is_background",
    "keys",
]
