"""The CJK mark pairs a generated chat title keeps when they are part of its name.

``chat_title._clean_title`` trims ``label_guard.TITLE_WRAP_CHARS`` from both ends
of a model's title reply. A 《》, 「」 or 『』 mark the trim took goes back here
when the mark it pairs with sits inside the title: "《三体》读后感" and
"《三体》与《球状闪电》" name a work, they are not wrapped in one. A pair that
wraps the whole title is still trimmed ("《三体》" -> "三体"). Curly and ASCII
quotes keep the plain trim the channel titler shares
(test_label_apology_refusal.py).
"""

from __future__ import annotations

_PAIRED_MARKS = {"《": "》", "「": "」", "『": "』"}
_PAIRED_CLOSERS = {closer: opener for opener, closer in _PAIRED_MARKS.items()}


def keep_paired_marks(line: str, title: str) -> str:
    """*title* (*line* with its wrap marks trimmed) with each trimmed mark whose partner is inside put back."""
    if not title:
        return title
    lo = line.find(title)
    hi = lo + len(title)
    # Widen [lo, hi) over each trimmed mark, innermost first, while its partner
    # is inside: an outer mark's partner may be one just put back.
    while True:
        i = lo - 1
        while i >= 0 and line[i].isspace():
            i -= 1
        if i < 0 or line[i] not in _PAIRED_MARKS or not lo <= _partner(line, i) < hi:
            break
        lo = i
    while True:
        j = hi
        while j < len(line) and line[j].isspace():
            j += 1
        if j == len(line) or line[j] not in _PAIRED_CLOSERS or not lo <= _partner(line, j) < hi:
            break
        hi = j + 1
    return line[lo:hi]


def _partner(line: str, at: int) -> int:
    """Index of the mark that pairs with the paired mark at *at*, by nesting depth; -1 if none."""
    mark = line[at]
    if mark in _PAIRED_MARKS:
        partner, indexes = _PAIRED_MARKS[mark], range(at + 1, len(line))
    else:
        partner, indexes = _PAIRED_CLOSERS[mark], range(at - 1, -1, -1)
    depth = 0
    for k in indexes:
        if line[k] == mark:
            depth += 1
        elif line[k] == partner:
            if depth == 0:
                return k
            depth -= 1
    return -1
