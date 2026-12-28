"""The fold every transcript-search surface compares text in.

A leaf module with no imports from the search family, so the index, the query
parser, the shown-title helpers and the snippet builders can all use one
definition without importing each other.
"""

from __future__ import annotations

import unicodedata


def fold_text(text: str) -> str:
    """*text* as every search surface compares it: NFKC, case fold, NFKC again.

    Normalizing first lets text stored decomposed (``e`` plus U+0301, ``テ`` plus
    U+3099) match a composed query and the reverse, and folds width and
    compatibility variants (``Ａ``, ``ﾃ``) onto their plain forms, the same fold
    ``memory_v2`` applies. The second NFKC closes it: a case fold can produce
    marks or letters that normalization would recompose (``İ``, U+0345), and
    without it folding an already folded string, as a query does when it is
    parsed twice, would change it again. The stored fold and the query fold MUST
    both come from here: normalizing one side alone leaves the mismatch it was
    meant to remove.
    """
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", text).casefold())


#: The zero-width non-joiner and joiner: they shape the two letters of one word they stand between.
_JOINERS = "\u200c\u200d"


def is_mark(char: str) -> bool:
    """Whether *char* belongs to the letter before it: a combining mark or a joiner."""
    return char in _JOINERS or unicodedata.category(char).startswith("M")


def letter_start(text: str, at: int) -> int:
    """*at*, or the start of the letter whose marks a cut of *text* there would leave."""
    while 0 < at < len(text) and is_mark(text[at]):
        at -= 1
    return at


def _starts_cluster(seg: str, char: str) -> bool:
    """Whether *char* starts a new run of source characters that fold on their own.

    A combining mark attaches to the run before it, however many marks sit between
    them, so only a character that normalizes to a starter can begin a run. Even a
    starter composes into the run before it in places (conjoining Hangul jamo,
    some Indic vowel signs), so a run folds on its own only where normalizing
    the pieces separately gives what normalizing them together does.
    """
    if char.isascii() and seg.isascii():
        return True
    normalize = unicodedata.normalize
    normal = normalize("NFKC", char)
    if unicodedata.combining(normal[:1]):
        return False
    return normalize("NFKC", seg + char) == normalize("NFKC", seg) + normal


def fold_clusters(text: str, stop: int | None = None) -> tuple[str, list[int], list[int]]:
    """``(fold_text(text), source_starts, folded_starts)``.

    Normalization does not fold one character at a time, so the position of a
    match in the fold cannot be read off by adding up per-character lengths.
    ``source_starts[i]`` and ``folded_starts[i]`` are where the i-th run of source
    characters that fold on their own starts in *text* and in the fold; a folded
    offset belongs to the last run starting at or before it.

    With *stop*, the walk ends at the run holding that folded offset, so a caller
    that needs one position does not pay for the rest of a long text; the lists
    then end at that run.

    shortcut: a case fold that yields a combining mark (``İ``, U+0345) can leave
    the runs' folds a character or two off the fold of the whole text; the run
    starts are then scaled onto the real fold, so a match there is anchored to
    within a few characters. Upgrade if an exact map is ever needed there.
    """
    folded = fold_text(text)
    source_starts: list[int] = []
    folded_starts: list[int] = []
    seg = ""
    seg_start = 0
    size = 0
    for index, char in enumerate(text):
        if seg and _starts_cluster(seg, char):
            source_starts.append(seg_start)
            folded_starts.append(size)
            size += len(fold_text(seg))
            if stop is not None and size > stop:
                return folded, source_starts, folded_starts
            seg, seg_start = "", index
        seg += char
    if seg:
        source_starts.append(seg_start)
        folded_starts.append(size)
        size += len(fold_text(seg))
    if size != len(folded):
        folded_starts = [start * len(folded) // size for start in folded_starts]
    return folded, source_starts, folded_starts
