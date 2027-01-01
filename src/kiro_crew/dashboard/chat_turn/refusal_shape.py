"""Refusal-shaped replies on harnesses that report a plain ``end_turn``.

A provider safety layer can replace the model's reply with a short canned
sentence and still end the message with ``stop_reason: "end_turn"`` and no
structured refusal. A harness that forwards only the structured signal then
delivers that reply as an ordinary answer: the dashboard turn settle flushes it,
records the turn as a success, and the refusal card, the bell notice and the
configured fallback model never run.

This module owns the pure text-shape verdict ``_turn_settle_answer`` asks for.
It is used in shadow mode only: a hit logs a WARNING with closed fields (no
text) and changes nothing the user sees.

A reply is refusal-shaped when every gate holds:

1. ``short_plain`` -- short (at most :data:`REFUSAL_SHAPE_MAX_CHARS` characters
   and :data:`REFUSAL_SHAPE_MAX_SENTENCES` sentences), one line, no code, list,
   URL, path or markup;
2. ``after_tool_use`` -- the segment was emitted after tool use in this turn;
3. ``not quoted`` -- the normalized text does not occur in a tool output or the
   user message it could be echoing;
4. ``refusal_phrase`` or ``repeated`` -- the text states a refusal, or nearly
   repeats an earlier short assistant reply of the same session.

The caller owns gate 0: ``end_turn`` with no terminal directive applied and no
cancelled/error stop. Nothing here does I/O or logging.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from kiro_crew.sentence_marks import (
    LATIN_SENTENCE_ENDS,
    SPACED_SENTENCE_ENDS,
    SPACELESS_SENTENCE_ENDS,
)

#: Longest reply that still counts as a canned sentence.
REFUSAL_SHAPE_MAX_CHARS = 240

#: Most sentence marks a canned sentence pair carries.
REFUSAL_SHAPE_MAX_SENTENCES = 3

#: Word-set Jaccard similarity at which an earlier short reply counts as repeated.
REFUSAL_SHAPE_REPEAT_JACCARD = 0.8

#: Sentence ends built from :mod:`kiro_crew.sentence_marks`: the Latin and spaced
#: marks end a sentence before whitespace or at the end, the CJK marks wherever
#: they appear.
_SPACED_MARKS = re.escape(LATIN_SENTENCE_ENDS) + SPACED_SENTENCE_ENDS
_REFUSAL_SENTENCE_MARK_RE = re.compile(rf"[{_SPACED_MARKS}]+(?=\s|$)|[{SPACELESS_SENTENCE_ENDS}]+")
_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*•]\s|\d+[.)]\s)")
_BLOCKQUOTE_RE = re.compile(r"^>")
_PATH_OR_URL_RE = re.compile(r"https?://|www\.|[/\\]")
_TAG_OPEN_RE = re.compile(r"<[a-zA-Z/]")
_WORD_RE = re.compile(r"[a-z0-9']+")
_PUNCT_RE = re.compile(r"[\s\W_]+", re.UNICODE)

#: Refusal wording, English and Chinese. Deliberately narrow: this is the tone
#: gate on top of the structural gates, and an ordinary short reply that
#: happens to contain one of these words is still only a shadow-log hit.
_REFUSAL_PHRASE_RE = re.compile(r"""(?xi)
      \b(?:i|we)(?:\s+(?:won(?:'|’)t|will\s+not\b|am\s+unable\s+to)|['’]?m\s+unable\s+to)
    | \b(?:not\s+going\s+to|off\s+the\s+table)\b
    | \bnot\s+something\s+(?:i|we)(?:'|’)?(?:ll|'ll)
    | \b(?:can(?:'|’)t|cannot|unable\s+to)\s+(?:help|assist|comply|answer|provide)\b
    | \brefuse\s+to\b
    | (?:不会|不能|不便|无法|没办法|拒绝)
      (?:帮|回答|提供|重复|讨论|透露|处理|协助|告知|说明|做)
    """)


@dataclass(frozen=True)
class RefusalShapeVerdict:
    """Which gates a final reply segment passed. Booleans only (no text)."""

    matched: bool
    short_plain: bool
    after_tool_use: bool
    quoted: bool
    refusal_phrase: bool
    repeated: bool


def _normalize(text: str) -> str:
    """*text* lowercased with runs of whitespace collapsed to one space."""
    return " ".join(str(text or "").lower().split())


def _word_set(normalized: str) -> frozenset[str]:
    """Comparison units of *normalized*: Latin words, plus each non-Latin word
    character (Chinese, Japanese) so mixed-script text is not reduced to its
    Latin tokens alone."""
    words = set(_WORD_RE.findall(normalized))
    non_latin = frozenset(ch for ch in normalized if not ch.isascii() and not _PUNCT_RE.match(ch))
    if words:
        return frozenset(words) | non_latin
    return non_latin


def _has_markup(text: str) -> bool:
    """True when *text* holds a backtick or a tag (``<`` and a letter or ``/``,
    then a later ``>``). Two linear steps: a single tag regex would rescan the
    rest of the text from every unclosed ``<``."""
    if "`" in text:
        return True
    opened = _TAG_OPEN_RE.search(text)
    return opened is not None and ">" in text[opened.end() :]


def is_short_plain_reply(text: str) -> bool:
    """True when *text* is a short plain single line a canned sentence has."""
    stripped = str(text or "").strip()
    if not stripped or len(stripped) > REFUSAL_SHAPE_MAX_CHARS:
        return False
    if "\n" in stripped or "\r" in stripped:
        return False
    if _LIST_MARKER_RE.match(stripped):
        return False
    if _BLOCKQUOTE_RE.match(stripped):
        return False
    if _PATH_OR_URL_RE.search(stripped) or _has_markup(stripped):
        return False
    marks = _REFUSAL_SENTENCE_MARK_RE.findall(stripped)
    return len(marks) <= REFUSAL_SHAPE_MAX_SENTENCES


def _is_quoted(normalized: str, quoted_texts: Iterable[str]) -> bool:
    """True when *normalized* occurs inside any quoted text (tool output, the
    user message): the reply is an echo, not a generated sentence."""
    if not normalized:
        return True
    for quoted in quoted_texts:
        haystack = _normalize(str(quoted or ""))
        if haystack and normalized in haystack:
            return True
    return False


def _is_repeated(normalized: str, earlier_replies: Iterable[str]) -> bool:
    """True when *normalized* equals, or is near-duplicate of (word-set Jaccard
    >= :data:`REFUSAL_SHAPE_REPEAT_JACCARD`), an earlier short assistant reply."""
    mine = _word_set(normalized)
    if not mine:
        return False
    for reply in earlier_replies:
        other_text = str(reply or "").strip()
        if not other_text or not is_short_plain_reply(other_text):
            continue
        other = _normalize(other_text)
        if other == normalized:
            return True
        theirs = _word_set(other)
        union = mine | theirs
        if union and len(mine & theirs) / len(union) >= REFUSAL_SHAPE_REPEAT_JACCARD:
            return True
    return False


def refusal_shape_verdict(
    text: str,
    *,
    after_tool_use: bool,
    quoted_texts: Iterable[str] = (),
    earlier_replies: Iterable[str] = (),
) -> RefusalShapeVerdict:
    """Judge the turn's final answer text against the refusal-shape gates.

    *text* is the answer text emitted after the last tool boundary (the turn's
    final segment). *quoted_texts* are the tool outputs and user message the
    reply could echo; *earlier_replies* are the session's earlier assistant
    replies. Every gate is reported so a shadow log carries the full shape.
    """
    stripped = str(text or "").strip()
    if not stripped:
        return RefusalShapeVerdict(
            matched=False,
            short_plain=False,
            after_tool_use=bool(after_tool_use),
            quoted=False,
            refusal_phrase=False,
            repeated=False,
        )
    normalized = _normalize(stripped)
    short_plain = is_short_plain_reply(stripped)
    refusal_phrase = bool(_REFUSAL_PHRASE_RE.search(stripped))
    repeated = short_plain and _is_repeated(normalized, earlier_replies)
    # Only a candidate reply needs the echo check: it normalizes every tool
    # output, which an ordinary short reply must not pay for.
    quoted = (short_plain and (refusal_phrase or repeated)) and _is_quoted(normalized, quoted_texts)
    matched = short_plain and bool(after_tool_use) and not quoted and (refusal_phrase or repeated)
    return RefusalShapeVerdict(
        matched=matched,
        short_plain=short_plain,
        after_tool_use=bool(after_tool_use),
        quoted=quoted,
        refusal_phrase=refusal_phrase,
        repeated=repeated,
    )
