"""Where a message sent during a Slack answer landed in it, for ``SlackRenderer``.

The driver sends one ``STEER_CONSUMED`` where a steer entered the running turn.
The reply is held whole until ``on_done``, so the text written before a message
the person steered in (``slack/midturn.py``) and the text that answers it would
read as one run. The next text opens under a short note instead. A steer no
person sent (the driver's own notices) gets none. Composed into ``SlackRenderer``
(``kiro_crew.slack.renderer``), which owns ``_accumulated`` and ``_delivered``.
"""

from __future__ import annotations

from kiro_crew.slack import midturn
from kiro_crew.slack.reply_pieces import _reply_construct_open

#: Put in the reply where a message the person sent during it landed.
STEER_LANDED = "↪ _Your new message came in here._"
_NOTE_BLOCK = f"\n\n{STEER_LANDED}\n\n"


def without_steer_notes(text: str) -> str:
    """*text* as the model wrote it: the notes are the renderer's, not the answer's."""
    return text.replace(_NOTE_BLOCK, "\n\n")


class SteerNote:
    """Marks, in one renderer's held reply, where a steered message landed."""

    _accumulated: str
    #: A steer landed and no text has come since.
    _steer_landed = False

    async def on_steer_consumed(self, summary: str = "") -> None:
        if midturn.take_unmarked_steer():
            self._steer_landed = True

    def _add_reply_text(self, text: str) -> None:
        """Append *text* to the held reply, after the note of a steer that landed first.

        No note when no reply text comes before it, nor inside an open code block,
        options line, widget or ``<thinking>`` block (``_reply_construct_open``),
        which only render whole. A chunk of only whitespace does not place it.
        """
        if self._steer_landed and text.strip():
            self._steer_landed = False
            if self._accumulated.strip() and not _reply_construct_open(self._accumulated):
                self._accumulated = self._accumulated.rstrip() + _NOTE_BLOCK
        self._accumulated += text
