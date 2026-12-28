"""Cutting a channel's text to a length without leaving part of a credential.

A cut is taken once, on the whole text as the channel sent it. The text is redacted
only to find where its credentials are, by the rule the transcript writes a person's
row with (``history_append._redact_at_write_boundary``): the host's composed policy, or
the baseline pass when that cannot be composed. What is kept is the text as written.
"""

from __future__ import annotations

import os
from collections.abc import Callable

#: How often one cut may move back before the redacted text is cut instead.
_MAX_MOVES = 32


def redact_row(text: str) -> str:
    """*text* as the transcript would write it in a person's row."""
    # Deferred: ``history`` reaches the channel modules that call this.
    from kiro_crew.history import _redact_at_write_boundary

    return _redact_at_write_boundary("user", text)


def cut_text(text: str, limit: int, redact: Callable[[str], str] = redact_row) -> str:
    """The start of *text*, at most *limit* characters, ending inside no credential.

    A start is safe when *redact* reads it as it reads the same stretch of the whole
    text, and nothing redacted runs on past it. From *limit* the cut moves back to
    such a place, so a credential that ends by it is kept as written and one that
    crosses it is left out. When the text starts with a credential longer than
    *limit*, nothing is safe and the cut is taken on the redacted text.
    """
    if len(text) <= limit:
        return text
    whole = redact(text)

    def read(end: int) -> tuple[str, int]:
        """The start up to *end* redacted, and how much of it *whole* starts with."""
        seen = redact(text[:end])
        return seen, len(os.path.commonprefix([seen, whole]))

    end = limit
    for _ in range(_MAX_MOVES):
        if end <= 0:
            break
        seen, same = read(end)
        if same < len(seen):
            # The start of the parted credential is in the open: step back over it.
            end -= len(seen) - same
        elif seen.endswith(text[end - 1]) or redact(text[end:]) == whole[same:]:
            # A plain character, or a credential that ends here: the rest reads alone
            # as it does after it.
            return text[:end]
        else:
            # The end adds nothing to what is read. Find where that starts: after the
            # last plain character, or where the part is no credential by itself.
            low, high = 0, end
            while high - low > 1:
                middle = (low + high) // 2
                if read(middle)[1] < same:
                    low = middle
                else:
                    high = middle
            plain = high < end and read(high)[0].endswith(text[high - 1])
            end = high if plain else low
    return whole[:limit]
