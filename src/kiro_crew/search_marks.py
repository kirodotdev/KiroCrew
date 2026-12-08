"""Where a search excerpt holds the words its query matched, for the dashboard to mark.

The gate that lists a message (``history_search_query.needles_match_text``) reads
the query through the search fold, its operators and its CJK needles, so the words
a person typed are not always the text that matched: ``--force`` is a literal term,
``strasse`` matches ``Straße``, and ``内存泄漏`` matches ``内存`` and ``泄漏`` apart.
A page that read the excerpt for the typed words would mark none of that. The
gate's own needles are looked for in the message text itself, in the same fold and
with the same digit boundary, and the spans that fall in the excerpt come back in
the units a browser slices.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable

from kiro_crew.history_search import SearchNeedle, spelling_is_bounded
from kiro_crew.search_fold import fold_clusters


def _worth_marking(spelling: str) -> bool:
    """A spelling of one ASCII character would mark half the excerpt; any other is a word."""
    return len(spelling) > 1 or (len(spelling) == 1 and not spelling.isascii())


def _find(text: str, needles: Iterable[SearchNeedle]) -> list[tuple[int, int]]:
    """The merged ``[start, stop)`` spans of *text* (code points) that hold a needle.

    A match is found in the fold of *text* and mapped back to the run of source
    characters whose fold holds it, so a ``ß`` that folds to ``ss`` is marked whole.
    A digit-bounded needle (a forge reference's spellings) is not marked inside a
    longer number, as :func:`~kiro_crew.history_search.count_needle` does not count it.
    """
    folded, source_starts, folded_starts = fold_clusters(text)
    found: list[tuple[int, int]] = []
    for needle in needles:
        if needle.excluded:
            continue
        for spelling in dict.fromkeys((needle.text, *needle.alts)):
            if not _worth_marking(spelling):
                continue
            at = folded.find(spelling)
            while at >= 0:
                if not needle.digit_bounded or spelling_is_bounded(folded, spelling, at):
                    first = bisect_right(folded_starts, at) - 1
                    last = bisect_right(folded_starts, at + len(spelling) - 1) - 1
                    stop = source_starts[last + 1] if last + 1 < len(source_starts) else len(text)
                    found.append((source_starts[first], stop))
                at = folded.find(spelling, at + 1)
    merged: list[list[int]] = []
    for start, stop in sorted(found):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], stop)
        else:
            merged.append([start, stop])
    return [(start, stop) for start, stop in merged]


def _utf16(text: str, spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """*spans* of *text* with each offset counted in UTF-16 code units, as a browser's ``slice`` counts."""

    def units(index: int) -> int:
        return len(text[:index].encode("utf-16-le", "surrogatepass")) // 2

    return [(units(start), units(stop)) for start, stop in spans]


def match_spans(text: str, needles: Iterable[SearchNeedle]) -> list[tuple[int, int]]:
    """The merged spans of *text* that hold one of *needles*, in UTF-16 code units."""
    return _utf16(text, _find(text, needles))


def _collapse(window: str) -> tuple[str, list[int]]:
    """``" ".join(window.split())`` and, per character of *window*, where it lands in that.

    A character of a whitespace run lands on the single space that stands for the run
    (or on the character after it, at the start).
    """
    out: list[str] = []
    where: list[int] = []
    gap = False
    for char in window:
        if char.isspace():
            where.append(len(out))
            gap = bool(out)
            continue
        if gap:
            out.append(" ")
            gap = False
        where.append(len(out))
        out.append(char)
    return "".join(out), where


def excerpt(
    text: str, start: int, end: int, *, cap: int, needles: Iterable[SearchNeedle] = ()
) -> tuple[str, list[tuple[int, int]]]:
    """The excerpt of ``text[start:end]`` and the spans of it that hold one of *needles*.

    The excerpt has its whitespace collapsed and an ellipsis where the message goes on,
    and is cut to *cap* characters. The needles are looked for in the message itself,
    a little either side of the window, so a digit boundary at the window's edge
    is judged on the real neighbour and an added ellipsis is never marked. Spans count
    UTF-16 code units of the excerpt.
    """
    frag, where = _collapse(text[start:end])
    prefix = "…" if start > 0 else ""
    more = end < len(text)
    shown = prefix + frag + ("…" if more else "")
    body_end = len(prefix) + len(frag)
    if len(shown) > cap:
        # The cap cuts text, so one character stays free for the "…" that says the text goes on.
        shown = (prefix + frag)[: cap - 1] + "…"
        body_end = cap - 1
    elif more:
        body_end = len(shown) - 1
    needles = list(needles)
    longest = max((len(sp) for n in needles for sp in (n.text, *n.alts)), default=0)
    # A match that straddles the window's edge must lie whole in the text read, with its
    # neighbour: a source character folds to at most a few, and a run of marks to fewer.
    reach = 4 * longest + 2
    base = max(0, start - reach)
    spans: list[tuple[int, int]] = []
    for lo, hi in _find(text[base : end + reach], needles):
        lo, hi = max(lo + base, start), min(hi + base, end)
        if lo >= hi:
            continue
        first = where[lo - start] + len(prefix)
        stop = min(where[hi - 1 - start] + 1 + len(prefix), body_end)
        if first < stop:
            spans.append((first, stop))
    return shown, _utf16(shown, spans)
