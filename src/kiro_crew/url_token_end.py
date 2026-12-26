"""Where a raw link written in prose ends, for the characters past ASCII.

A link scanner ends a ``https://`` run at whitespace and at its own ASCII stop
characters. CJK prose puts a fullwidth mark such as 。 or （ straight after a
link, with no space between, so a scanner that stops only there reads the link
and the sentence after it as one address. This module holds the non-ASCII half
of the rule, with no project import, so the cron history, the chat history
search and the dashboard's source links read the same rule.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator

#: Text cut short ends with one of these, so a link cut inside its path keeps
#: running into it and never reads as a shorter, different address.
_ELLIPSES = "‥…"


def ends_url_at(char: str) -> bool:
    """Does the non-ASCII *char* end a raw link?

    A punctuation mark or a space (Unicode category P or Z) does, except an
    ellipsis. Every ASCII character answers False: the caller's own stop
    characters decide those.
    """
    if char.isascii():
        return False
    return char not in _ELLIPSES and unicodedata.category(char)[0] in "PZ"


def url_runs(pattern: re.Pattern[str], text: str) -> Iterator[tuple[int, int]]:
    """``(start, end)`` of every link *pattern* finds in *text*, front to back.

    *pattern* is the caller's own link pattern. A match made only of ASCII
    characters is yielded as it stands. Any other match also ends at the first
    character :func:`ends_url_at` accepts, and the text past that character is
    searched again one stretch at a time, so a run holding several links yields
    each of them and every character is read once. A stretch that holds only
    the scheme is no link.
    """
    for match in pattern.finditer(text):
        start, end = match.span()
        if match.group(0).isascii():
            yield start, end
            continue
        stretch = start
        for index in range(start, end + 1):
            if index == end or ends_url_at(text[index]):
                for part in pattern.finditer(text, stretch, index):
                    yield part.span()
                stretch = index + 1
