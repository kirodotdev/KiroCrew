"""The image cut for a text shown once that a later text may continue.

A Slack step's narration ends where a tool call landed, and the next step's text
goes on from there; the turn's joined narration is what uploads the pictures. So
the step shows its words once, an opener that cannot become an image stays as
written, and a reference the next text may still complete is cut as a live frame
cuts it, so the part of it this text holds never shows before the picture is sent.
"""

from __future__ import annotations

from collections.abc import Iterator

from kiro_crew.messaging.outbound_files import (
    _label_run_end,
    _MarkerReader,
    hide_complete_local_refs,
    hide_local_refs,
    iter_image_destinations,
)
from kiro_crew.messaging.split import iter_fence_spans


def hide_part_local_refs(text: str) -> str:
    """*text* with its complete image references cut, or cut as a live frame is.

    When the last ``![``'s label is still open or ends on a final ``]``, or a
    ``![...](`` with an ``![`` in it that is markup has no valid destination (one
    still arriving, or one that can never be valid), *text* is cut as
    :func:`hide_local_refs` cuts a live frame -- from the first unclosed opener to
    the end -- because the joined reply may complete that reference and upload the
    picture. Otherwise only complete references go, and an opener that cannot
    become an image (``news![1] The``, ``![flow][fig1]``) stays as written. An
    opener that is literal text (escaped, fenced, indented code or inline code) is
    never markup, so it counts for neither.
    """
    reader = _MarkerReader(text, list(iter_fence_spans(text)))
    last = text.rfind("![")
    while last >= 0 and reader.literal(last):
        last = text.rfind("![", 0, last)
    if last >= 0 and _label_run_end(text, last) >= len(text) - 1:
        return hide_local_refs(text)  # the label, or the "](" after it, is still to come
    for opener, dest, _length in iter_image_destinations(text):
        if dest is None and any(
            not reader.literal(i) for i in _openers(text, opener.start, opener.end)
        ):
            return hide_local_refs(text)  # a "![...](" with no valid destination, or none yet
    return hide_complete_local_refs(text)


def _openers(text: str, start: int, end: int) -> Iterator[int]:
    """Each ``![`` in ``text[start:end]``: a match's own and those inside its label."""
    i = text.find("![", start, end)
    while i >= 0:
        yield i
        i = text.find("![", i + 1, end)
