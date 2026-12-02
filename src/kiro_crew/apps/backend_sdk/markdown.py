"""Markdown structure: where a text's fenced code blocks are (seam level 21).

``kiro_crew.messaging.split.iter_fence_spans``, the whole-text view of the fence rule
the gateway's own message splitter runs on, so which run of backticks or tildes closes
which fence is decided once. An app that needs "is this offset inside code?" asks this
instead of carrying a second spelling of the rule, which would drift from the
gateway's on its next CommonMark fix. It reads only the string it is given.
"""

from __future__ import annotations

from collections.abc import Iterator

from kiro_crew.messaging import split

__all__ = ["iter_fence_spans"]


def iter_fence_spans(text: str) -> Iterator[tuple[int, int]]:
    """Yield the ``(start, end)`` character spans of *text* inside fenced code blocks.

    Each span runs from the start of the opener line through the end of the closer
    line, delimiters included; a fence left open runs to the end of *text*. The spans
    come in order and never overlap. Looked up at call time.
    """
    return split.iter_fence_spans(text)
