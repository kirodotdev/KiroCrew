"""Where a text may be cut without splitting one visible character in two.

A cutter that counts code points can land inside a grapheme cluster: between a
flag's two regional indicators, inside a ZWJ emoji, before a mark that belongs
to the character before it (Thai SARA AM and Lao AM included, which Unicode
files as letters), or between the two consonants an Indic virama joins into
one conjunct (``क्ष``). Both halves then show broken glyphs. Every cutter asks
:func:`joins_previous` before it cuts, so a rule added here reaches all of
them: the shared chat splitter, iMessage's plain-text rendering, outbound
notifications, chat titles and computer-use output.

Channel-neutral on purpose, so ``messaging`` can use it without importing a
channel package.
"""

from __future__ import annotations

import unicodedata

#: Characters that must never be separated from what precedes them.
_ZWJ = "\u200d"
_VARIATION_SELECTORS = range(0xFE00, 0xFE10)
_VARIATION_SUPPLEMENT = range(0xE0100, 0xE01F0)
_SKIN_TONES = range(0x1F3FB, 0x1F400)
_REGIONAL_INDICATORS = range(0x1F1E6, 0x1F200)
_KEYCAP = 0x20E3
_TAG_RANGE = range(0xE0020, 0xE0080)

#: General categories that carry Grapheme_Extend. ``unicodedata.combining``
#: reports the canonical combining CLASS, which is 0 for a large share of real
#: marks -- every Thai vowel sign above the baseline (U+0E31 MAO EK, U+0E34,
#: U+0E47), Khmer and the Indic matras -- so testing the class alone would cut
#: after those marks and split a grapheme the reader sees as one character. The
#: CATEGORY is the property that holds: a mark belongs to the preceding base
#: whatever its class. Erring wide can only move a cut earlier, never split a
#: cluster, so it keeps the guarantee ("never separate a mark from its base").
_MARK_CATEGORIES = frozenset({"Mn", "Mc", "Me"})

#: The two spacing marks Unicode files as letters (Lo): THAI CHARACTER SARA AM
#: and LAO VOWEL SIGN AM. Their Grapheme_Cluster_Break is SpacingMark (rule
#: GB9a), so ``ทำ`` is one character, but the category test above reads them as
#: letters: a cut before one ends a chunk in a bare ``ท`` and opens the next with
#: ``ำ`` on a dotted circle. U+0E32 SARA AA is a real letter and stays apart.
_SPACING_LETTERS = frozenset("\u0e33\u0eb3")

#: The viramas that link two consonants into one conjunct (Unicode's
#: Indic_Conjunct_Break=Linker: Devanagari, Bengali, Gujarati, Oriya, Telugu and
#: Malayalam). The virama is a mark the rule above keeps on the consonant before
#: it; the consonant AFTER it is a letter, yet it belongs to the same cluster
#: (rule GB9c), so a cut there shows a dead ``क्`` and a bare ``ष``. Each of these
#: scripts has its own 128-code-point block.
_CONJUNCT_LINKERS = frozenset("\u094d\u09cd\u0acd\u0b4d\u0c4d\u0d4d")

#: The consonants a virama links to the one before it
#: (Indic_Conjunct_Break=Consonant). An independent vowel, an avagraha or OM is a
#: letter too, but no virama joins it, so ``तत्अ`` may be cut before the ``अ``.
_CONJUNCT_CONSONANTS = frozenset(
    chr(code)
    for first, last in (
        (0x0915, 0x0939), (0x0958, 0x095F), (0x0978, 0x097F),
        (0x0995, 0x09A8), (0x09AA, 0x09B0), (0x09B2, 0x09B2), (0x09B6, 0x09B9),
        (0x09DC, 0x09DD), (0x09DF, 0x09DF), (0x09F0, 0x09F1),
        (0x0A95, 0x0AA8), (0x0AAA, 0x0AB0), (0x0AB2, 0x0AB3), (0x0AB5, 0x0AB9),
        (0x0AF9, 0x0AF9),
        (0x0B15, 0x0B28), (0x0B2A, 0x0B30), (0x0B32, 0x0B33), (0x0B35, 0x0B39),
        (0x0B5C, 0x0B5D), (0x0B5F, 0x0B5F), (0x0B71, 0x0B71),
        (0x0C15, 0x0C28), (0x0C2A, 0x0C39), (0x0C58, 0x0C5A),
        (0x0D15, 0x0D3A),
    )  # fmt: skip
    for code in range(first, last + 1)
)


def _same_block_consonant(char: str, block: int) -> bool:
    return char in _CONJUNCT_CONSONANTS and ord(char) & ~0x7F == block


def _same_block_letter(char: str, block: int) -> bool:
    """Any letter of the linker's block opens a conjunct, not only a consonant.

    Unicode's rule wants a consonant there, but Bengali writes ``অ্যাপ`` (an
    independent vowel, a virama and YA) and Malayalam writes ``ൻ്റ`` (a chillu, a
    virama and RRA) as one character: erring wide only moves a cut earlier.
    """
    return unicodedata.category(char) == "Lo" and ord(char) & ~0x7F == block


def _links_a_conjunct(text: str, index: int) -> bool:
    """True when a linking virama joins ``text[index]`` to the consonant before it.

    GB9c: Consonant [Extend Linker]* Linker [Extend Linker]* x Consonant, with
    both letters in the linker's own block and any letter of that block read as
    a consonant before the virama. The marks between are read as any nonspacing
    mark or a joiner: erring wide only moves a cut earlier. A space, a
    non-letter or a letter of another script before the virama, or anything but
    a consonant of its block after it, leaves the cut a boundary.
    """
    block = ord(text[index]) & ~0x7F
    if not _same_block_consonant(text[index], block):
        return False
    at, linked = index - 1, False
    while at >= 0:
        char = text[at]
        if char in _CONJUNCT_LINKERS and ord(char) & ~0x7F == block:
            linked = True
        elif char != _ZWJ and unicodedata.category(char) != "Mn":
            break
        at -= 1
    return linked and at >= 0 and _same_block_letter(text[at], block)


def _hangul_class(char: str) -> str:
    """Grapheme_Cluster_Break class of a Hangul character: L, V, T, LV, LVT, or ``""``."""
    code = ord(char)
    if 0x1100 <= code <= 0x115F or 0xA960 <= code <= 0xA97C:
        return "L"
    if 0x1160 <= code <= 0x11A7 or 0xD7B0 <= code <= 0xD7C6:
        return "V"
    if 0x11A8 <= code <= 0x11FF or 0xD7CB <= code <= 0xD7FB:
        return "T"
    if 0xAC00 <= code <= 0xD7A3:
        return "LV" if (code - 0xAC00) % 28 == 0 else "LVT"
    return ""


#: Hangul clusters (UAX #29 GB6-GB8): which class may follow which without a break.
_HANGUL_JOINS = {
    "L": frozenset({"L", "V", "LV", "LVT"}),
    "LV": frozenset({"V", "T"}),
    "V": frozenset({"V", "T"}),
    "LVT": frozenset({"T"}),
    "T": frozenset({"T"}),
}


def joins_previous(text: str, index: int) -> bool:
    """True when cutting at ``index`` would break a grapheme cluster."""
    following = text[index]
    code = ord(following)
    if (
        following == _ZWJ
        or unicodedata.combining(following)
        or unicodedata.category(following) in _MARK_CATEGORIES
        or following in _SPACING_LETTERS
        or code in _VARIATION_SELECTORS
        or code in _VARIATION_SUPPLEMENT
        or code in _SKIN_TONES
        or code in _TAG_RANGE
        or code == _KEYCAP
    ):
        return True
    previous = text[index - 1]
    if previous == _ZWJ:
        return True
    if unicodedata.category(previous) == "Mn" and _links_a_conjunct(text, index):
        return True
    # A flag is an EVEN-length run of regional indicators. Cutting inside a
    # pair turns one flag into two stray letters, so only an even offset from
    # the run's start is a boundary.
    after = _hangul_class(following)
    if after and after in _HANGUL_JOINS.get(_hangul_class(previous), ()):
        return True
    if code in _REGIONAL_INDICATORS and ord(previous) in _REGIONAL_INDICATORS:
        start = index - 1
        while start > 0 and ord(text[start - 1]) in _REGIONAL_INDICATORS:
            start -= 1
        return (index - start) % 2 == 1
    return False
