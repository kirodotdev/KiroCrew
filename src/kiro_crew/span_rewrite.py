"""One rewrite for text whose edit spans can overlap.

The markdown image scan (:func:`~kiro_crew.messaging.outbound_files.iter_local_refs`)
reports a reference written inside another's title as well as the outer one, so
the spans a caller rewrites can nest. Replacing such spans one after another cuts
the later one at offsets the earlier replacement already moved: the text keeps a
piece of a replacement, or loses the words after the reference.
:func:`rewrite_spans` applies every edit at its offsets in the text as given, and
``test/test_span_rewrite.py`` fails when code that reads the scan does not
rewrite through it.

Stdlib only, so any module can import it without adding to a boot path.
"""

from __future__ import annotations

from collections.abc import Iterable

__all__ = ["rewrite_spans"]


def rewrite_spans(text: str, edits: Iterable[tuple[int, int, str]]) -> str:
    """*text* with each ``(start, end, replacement)`` edit applied to its span.

    Offsets index *text* as given, so no edit has to account for another. A run
    of overlapping spans is rewritten once: the run's whole extent takes the
    replacement of its first span, which is the outermost when one span holds
    the others. Spans that only touch stay apart, so two references written
    back to back keep one replacement each. *text* itself comes back when there
    is no edit.
    """
    runs: list[tuple[int, int, str]] = []
    for start, end, replacement in sorted(edits, key=lambda edit: (edit[0], -edit[1])):
        if runs and start < runs[-1][1]:
            run_start, run_end, run_replacement = runs[-1]
            runs[-1] = (run_start, max(run_end, end), run_replacement)
        else:
            runs.append((start, end, replacement))
    if not runs:
        return text
    pieces: list[str] = []
    pos = 0
    for start, end, replacement in runs:
        pieces.append(text[pos:start])
        pieces.append(replacement)
        pos = end
    pieces.append(text[pos:])
    return "".join(pieces)
