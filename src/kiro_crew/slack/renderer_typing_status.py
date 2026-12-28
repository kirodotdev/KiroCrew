"""The thread status a Slack turn shows while it reasons, for ``SlackRenderer``.

Reasoning streams in many small chunks, and Slack budgets
``assistant.threads.setStatus`` per app and workspace. So a run of reasoning
chunks sends ``is_typing`` once and, after Slack accepted it, again only once a
refresh window has passed. Composed into ``SlackRenderer``
(``kiro_crew.slack.renderer``), whose ``dispatch`` ends the run on any other
event, because that event may post a reply and a reply clears the status.

shortcut: a message a background task posts mid-run (the tool timer's stream
renewal) does not end the run, so the status can stay cleared for up to one
window; end the run there too if that ever shows.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

logger = logging.getLogger(__name__)

#: Seconds an accepted reasoning status stands before the next reasoning chunk
#: sends it again; well inside the two minutes after which Slack drops it.
_TYPING_REFRESH_S = 10.0


class TypingStatus:
    """Sends one renderer's reasoning status at most once per refresh window."""

    slack: Any
    channel: str
    thread_ts: str | None
    _now: Callable[[], float]
    #: When Slack accepted the status of the current run of reasoning chunks;
    #: None until then, and again once another event ends the run.
    _typing_sent_at: float | None = None

    def _end_typing_run(self) -> None:
        self._typing_sent_at = None

    async def _send_typing_status(self) -> None:
        """Best-effort: MUST NOT raise. A refused status is tried with the next chunk."""
        sent_at = self._typing_sent_at
        if sent_at is not None and self._now() - sent_at < _TYPING_REFRESH_S:
            return
        try:
            if await self.slack.set_thread_status(self.channel, self.thread_ts or "", "is_typing"):
                # The window opens when Slack accepted it, not when the call began.
                self._typing_sent_at = self._now()
        except Exception:
            logger.warning("Slack set_thread_status failed — skipping status", exc_info=True)
