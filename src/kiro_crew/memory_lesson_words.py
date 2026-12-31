"""The words two lesson rules are compared by when a write decides they are one topic.

:func:`keywords` is a rule's significant words, the one tokenizer
``lessons.lesson_keywords`` serves. :func:`topic_keywords` reads them from a folded copy
(:func:`fold_lesson_text`), so a rule written in full-width letters, with a zero-width
space inside a word or with a dotted capital I has its plain spelling's words. Only the
dedup and supersede checks use the folded form: the write's topic-overlap rule, the
resident candidate index and the JSONL store's preference rule. Request ranking keeps
reading stored lessons and requests as before.

:func:`topic_overlap` is the one overlap rule both stores apply. A rule made only of
stop words and two-letter words ("Use uv") has no keyword at all, so it never
overlapped anything. Such a pair is one topic when, with stop words and directive words
("avoid", "prefer") left out, both rules name exactly the same words: "avoid uv" and
"use uv" do, "pin uv" and "use uv" do not.
"""

from __future__ import annotations

import re
import unicodedata

from kiro_crew.lesson_validation import _NON_WORD_TO_SPACE
from kiro_crew.vector_memory_constants import _DEFAULT_IGNORABLE_RE

#: Words a rule's keyword set leaves out.
STOP_WORDS: frozenset[str] = frozenset(
    {
        "always",
        "never",
        "use",
        "do",
        "dont",
        "don't",
        "the",
        "a",
        "an",
        "to",
        "in",
        "for",
        "and",
        "or",
        "not",
        "is",
        "it",
        "my",
        "i",
        "me",
        "should",
        "must",
        "that",
        "this",
        "with",
        "be",
        "of",
        "on",
        "no",
        "yes",
    }
)

#: Words that say what to do with a subject rather than name one: two short rules
#: that differ only by these state one choice about the same thing.
DIRECTIVE_WORDS: frozenset[str] = frozenset(
    {"avoid", "prefer", "skip", "stop", "forbid", "ban", "allow", "enable", "disable"}
)

#: The share of the larger keyword set two rules must have in common to be one topic.
TOPIC_OVERLAP = 0.5


def _tokens(text: str) -> list[str]:
    """The words of *text*: ``\\W+`` pieces, combining marks kept inside a word."""
    if text.isascii():
        return re.split(r"\W+", text)
    # The shared table spaces an underscore, which ``\w`` keeps inside a word.
    return "_".join(part.translate(_NON_WORD_TO_SPACE) for part in text.split("_")).split()


def keywords(text: str) -> set[str]:
    """A rule's significant words: longer than two code points and not a stop word."""
    return {w for w in _tokens(text) if len(w) > 2 and w not in STOP_WORDS}


def fold_lesson_text(text: str) -> str:
    """*text* lowercased as the dedup checks compare it.

    NFKC folds full-width and other compatibility forms to their plain letters, a
    dotted capital I reads as ``i`` (before or after ``lower()``, which adds a
    combining dot above), and invisible characters are dropped. ``lower()``, not
    ``casefold()``: ``Maße`` and ``Masse`` stay two words. ASCII text is returned
    lowercased and otherwise as is.
    """
    if text.isascii():
        return text.lower()
    text = unicodedata.normalize("NFKC", text).replace("\u0130", "I").lower()
    # Callers pass text already lowered, where the dotted I is ``i`` plus U+0307.
    return _DEFAULT_IGNORABLE_RE.sub("", text.replace("i\u0307", "i"))


def topic_keywords(text: str) -> set[str]:
    """:func:`keywords` of *text* read in its folded form."""
    return keywords(fold_lesson_text(text))


def subject_words(text: str) -> frozenset[str]:
    """A short rule's folded words and flags, excluding stop and directive words."""
    folded = fold_lesson_text(text)
    # Keep flags intact, separate from operands (including single-letter operands),
    # and names whose trailing ``#`` / ``+`` tell them apart (C, C#, C++, F#).
    parts = re.split(r"(?<![\w-])(--?\w+(?:-\w+)*|\w+[#+]+(?![\w#+]))", folded)
    return frozenset(parts[1::2]).union(
        w
        for part in parts[::2]
        for w in _tokens(part)
        if w and w not in STOP_WORDS and w not in DIRECTIVE_WORDS
    )


def topic_overlap(rule: str, rule_words: set[str], other: str, other_words: set[str]) -> float:
    """The share of keywords two rules have in common, against the larger set.

    *rule_words* and *other_words* are the rules' :func:`topic_keywords`. When both are
    non-empty that is the ratio, as before. When either is empty, the pair is one topic
    (``1.0``) only when both rules have the same non-empty :func:`subject_words`, else
    ``0.0``.
    """
    if rule_words and other_words:
        return len(rule_words & other_words) / max(len(rule_words), len(other_words))
    subject = subject_words(rule)
    return 1.0 if subject and subject == subject_words(other) else 0.0
