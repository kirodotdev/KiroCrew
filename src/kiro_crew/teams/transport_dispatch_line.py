"""The line later messages wait in while an earlier message's file downloads.

``_Line`` is one chat's lock and its ``/stop`` count, ``_Place`` is one message's place in
it, and the constants are what skips the line, how many may wait and what a refused
message is told. ``kiro_crew.teams.transport_dispatch`` imports every name back and keeps
the routing: it takes the places, and its ``_lines`` holds the lines weakly.
"""

from __future__ import annotations

import asyncio

#: Commands that run at once while a file downloads. The others change where a message
#: goes, so they keep their place among the messages around them.
_NEVER_WAITS = frozenset({"stop", "compact", "yolo", "help", "dashboard"})

#: New messages that may wait behind downloads, over all chats; a queued one's replay is
#: not counted. The rest are answered with a note. The client does not count these as
#: in-flight turns (``TeamsClient.waiting``).
_MAX_WAITING = 8
_LINE_FULL = (
    "⏳ An earlier file is not through yet, so this message was not taken. Send it again soon."
)

#: How often a downloaded file's message looks whether its session is held.
_HELD_POLL_SECS = 0.25


class _Line(asyncio.Lock):
    """One chat's line while a file downloads. Held weakly, so it goes with its users."""

    def __init__(self) -> None:
        super().__init__()
        self.stops = 0


class _Place:
    """A message's place in its chat's line, or none when nothing is downloading.

    The message with the file holds the line until its turn holds the session; later
    ones wait in arrival order. A ``/stop`` sent after the message arrived covers it.
    """

    def __init__(self, line: _Line | None = None) -> None:
        self._line = line
        self._stops = line.stops if line is not None else 0
        self.holding = False

    async def wait(self) -> None:
        if self._line is not None:
            await self._line.acquire()
            self.holding = True

    def let_next_in(self) -> None:
        if self._line is not None and self.holding:
            self.holding = False
            self._line.release()

    def leave(self) -> None:
        """Let the next one in and drop the line, which goes with its last user."""
        self.let_next_in()
        self._line = None

    def stopped(self) -> bool:
        return self._line is not None and self._line.stops != self._stops


_NO_LINE = _Place()
