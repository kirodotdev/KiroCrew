"""The line that says another model answered, joined to the first answer text that shows.

``llm_helpers.retry_refused_model`` fills in the line and sends nothing. A channel path passes
its answer text through :meth:`SwitchNotice.join` after its own filters, so the line goes where
the answer goes (a stream, a review draft, the transcript) and a turn that shows no text shows
no line.
"""

from __future__ import annotations

from kiro_crew.constants import strip_control_comments
from kiro_crew.messaging.markup import strip_thinking_tags


def _shows(text: str) -> bool:
    """Whether a reader sees any of *text*, a reply that may still be arriving."""
    answer, _ = strip_thinking_tags(text, hide_partial=True)
    return bool(strip_control_comments(answer, hide_partial=True).strip())


class SwitchNotice:
    """One turn's switch line, and the text held while nothing of it shows yet."""

    __slots__ = ("line", "_due", "_held")

    def __init__(self) -> None:
        self.line = ""
        self._due = False
        self._held = ""

    def arm(self, line: str) -> None:
        """Put *line* in front of the next text that shows."""
        self.line, self._due = line, bool(line)

    def join(self, text: str) -> str:
        """*text* to pass on: behind the line, or ``""`` while it is held."""
        if not self._due or not (self._held or text.strip()):
            return text
        self._held += text
        if not _shows(self._held):
            return ""
        self._due = False
        return f"{self.line}\n\n{self.release()}"

    def release(self) -> str:
        """The held text, without the line: a tool call, a steer or the end breaks it off."""
        held, self._held = self._held, ""
        return held

    def above(self, text: str) -> str:
        """*text*, the provider's own copy of the answer, behind the line when there is one."""
        return f"{self.line}\n\n{text}" if self.line and _shows(text) else text

    def taken_back(self, text: str) -> None:
        """*text* left the chat again: the line it carried goes to the next answer."""
        if self.line and self.line in text:
            self._due = True
