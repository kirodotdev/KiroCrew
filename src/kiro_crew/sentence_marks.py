"""The marks that end a sentence: the Latin ones, the danda, Arabic, Urdu and CJK.

Each core text check splits sentences with its own regex. Those regexes build their
character classes from these sets, so a sentence in any of these scripts ends where
it ends; ``test/test_sentence_marks_scan.py`` fails on a boundary built from ``.!?``
alone.

The danda and double danda ``।॥`` and the Urdu full stop ``۔`` end a sentence as a
``.`` does, and the Arabic question mark ``؟`` as a ``?`` does: wherever a check needs
whitespace after a Latin mark, it needs it after these too, and a quote or bracket
after one is read as it is after a Latin mark. The CJK ``。！？`` and the half-width
``｡`` are written with no space after them, so they end a sentence whatever follows.

A line break ends a sentence at every check too, with or without a mark before it;
each check spells it ``\\n`` in its own regex, so a lone carriage return is no break.
"""

from __future__ import annotations

LATIN_SENTENCE_ENDS = ".!?"
#: The danda, double danda and Urdu full stop, which end a sentence as ``.`` does.
SPACED_FULL_STOPS = "।॥۔"
#: The Arabic question mark, which ends a sentence as ``?`` does.
SPACED_QUESTION_MARKS = "؟"
#: Marks that end a sentence before whitespace, as a Latin mark does.
SPACED_SENTENCE_ENDS = SPACED_FULL_STOPS + SPACED_QUESTION_MARKS
#: Marks that end a sentence whether or not whitespace follows.
SPACELESS_SENTENCE_ENDS = "。！？｡"
