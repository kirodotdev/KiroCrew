"""Whether what a voice provider is about to say is the sentence core asked for.

:func:`says` is rule 2 of the duplex voice contract: a speech-to-speech backend may
read the agent's sentence, and only that. It compares texts, never meanings. The two
must be the same, character for character, after this alone:

* white space collapsed, and typographic quotes and apostrophes made plain;
* the full stop or exclamation mark that ends the sentence may be missing, or a full stop
  be there too much;
* a whole number may be its English words, the first with a capital, where it stands alone:
  beside another number, "and", "no" or an ordinal its words could be heard as others.

A sentence with more in it than words, whole numbers and sentence punctuation goes to
text-to-speech without asking (:func:`readable`). :func:`in_words` says how text-to-speech
reads a sentence. Pure, with no regex and no state.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator
from itertools import groupby

_ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen"
).split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()

#: Beside one of these a number keeps its digits: "20 one", "100 and 5", "No 1", "20 first".
_JOINING = frozenset(
    "hundred thousand million billion and no first second third fourth fifth sixth seventh "
    "eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth "
    "eighteenth nineteenth twentieth thirtieth fortieth fiftieth sixtieth seventieth eightieth "
    "ninetieth hundredth thousandth millionth billionth".split()
).union(_ONES, _TENS)

_DIGITS = "0123456789"
_END_MARKS = ".,?!;:"
_QUOTES = "\"'"
#: Marks of scripts that put no space after them.
_CJK_MARKS = "\u3001\u3002\uff01\uff0c\uff1a\uff1b\uff1f"
#: What parts two words with no space between them.
_APART = str.maketrans(dict.fromkeys("-" + _CJK_MARKS, " "))
#: The marks that end a sentence.
_LAST_MARKS = tuple(".?!\u3002\uff01\uff1f")
_STOPS = (".", "\u3002")
#: What tells a question must be there.
_MAY_MISS = (*_STOPS, "!", "\uff01")
_STRAIGHT = str.maketrans("\u2018\u2019\u201c\u201d", "''\"\"")


def says(sentence: str, spoken: str) -> bool:
    """Whether *spoken* is *sentence*, whole and with nothing added. Never raises: a pair it
    can not decide is no match."""
    try:
        return readable(sentence) and _same(*_pair(_bare(sentence), _bare(spoken)))
    except Exception:
        return False


def readable(sentence: str) -> bool:
    """Whether :func:`says` can accept any reading of *sentence*. Never raises. One that is
    not plain is for text-to-speech, so nobody waits for a provider to read it."""
    try:
        return _plain(sentence.translate(_STRAIGHT)) and any(ch.isalnum() for ch in sentence)
    except Exception:
        return False


def in_words(text: str) -> str:
    """*text* as an English voice reads it: each whole number that stands alone in its words, so
    "1, Pull weeds." is "one, Pull weeds.". Chinese and Japanese, which say them otherwise, stay
    as they are."""
    if any(map(_spaceless, text)):
        return text
    return "".join(
        min(forms, key=lambda form: (len(form), form), default=part) for part, forms in _parts(text)
    )


def _bare(text: str) -> str:
    return " ".join(text.translate(_STRAIGHT).split())


def _pair(sentence: str, spoken: str) -> tuple[str, str]:
    last, end = sentence[-1:], spoken[-1:]
    if last in _MAY_MISS and end not in _LAST_MARKS:
        sentence = sentence[:-1]
    elif last not in _LAST_MARKS and end in _STOPS:
        spoken = spoken[:-1]
    if sentence[:1] in tuple(_DIGITS):
        spoken = spoken[:1].lower() + spoken[1:]
    return sentence, spoken


def _same(sentence: str, spoken: str) -> bool:
    at = {0}
    for part, forms in _parts(sentence):
        at = {n + len(f) for n in at for f in (part, *forms) if spoken.startswith(f, n)}
    return len(spoken) in at


def _parts(text: str) -> Iterator[tuple[str, set[str]]]:
    """The numbers of *text* and what is between them, each with the words it can be said in."""
    start = 0
    for _, run in groupby(text, _DIGITS.__contains__):
        part = "".join(run)
        end = start + len(part)
        number = part[0] in _DIGITS and _alone(text[max(0, start - 40) : start], text[end:][:40])
        yield part, _in_words(part) if number else set()
        start = end


def _alone(left: str, right: str) -> bool:
    """Whether a number between these two texts is still that number in words. "10s" said as
    "tens" is no ten seconds, and "20 5" said as "twenty five" could be 25."""
    if _letter(left[-1:]) or _letter(right[:1]):
        return False
    beside = (*left.translate(_APART).split()[-1:], *right.translate(_APART).split()[:1])
    words = [word.strip(_END_MARKS + _QUOTES).lower() for word in beside]
    return not any(word in _JOINING or word[:1].isdigit() for word in words)


def _plain(text: str) -> bool:
    """Whether *text* holds nothing but words, whole numbers and sentence punctuation."""
    text = " ".join(unicodedata.normalize("NFC", text).split())
    for i, ch in enumerate(text):
        if ch in _DIGITS or ch == " " or _letter(ch):
            continue
        before, after = text[i - 1 : i] if i else "", text[i + 1 : i + 2]
        near = text[:i].rstrip(" ")[-1:], text[i + 1 :].lstrip(" ")[:1]
        if ch in ":\uff1a" and all(near) and near[0] in _DIGITS and near[1] in _DIGITS:
            return False
        # Between two numbers it is a time or a ratio, as an ASCII one is.
        if ch in _CJK_MARKS and not (before in tuple(_DIGITS) and after in tuple(_DIGITS)):
            continue
        if ch in "'-" and _letter(before) and _letter(after):
            continue
        rest = text[i + 1 :].lstrip(_END_MARKS + _QUOTES)
        ends = bool(before.strip()) and (not rest or rest[0] == " ")
        if ch in _END_MARKS and ends:
            continue
        # The end of a quote with Chinese or Japanese right after it: “OK!”就.
        quoted = any(mark in _QUOTES for mark in text[i + 1 : len(text) - len(rest)])
        if ch in _END_MARKS and _letter(before) and quoted and _spaceless(rest[:1]):
            continue
        # Around words alone, so never an inch mark.
        left = text[:i].rstrip(" " + _QUOTES)[-1:]
        right = rest.lstrip(" ")[:1]
        # Chinese and Japanese put no space around them either.
        opens = before in ("", " ", *_QUOTES) or _spaceless(before)
        opens = ch in _QUOTES and opens and _letter(after)
        closes = _letter(before) or (bool(before) and before in _END_MARKS + _CJK_MARKS)
        closes = ch in _QUOTES and closes and (ends or _spaceless(rest[:1]))
        if (opens and left not in tuple(_DIGITS)) or (closes and right not in tuple(_DIGITS)):
            continue
        return False
    return True


def _spaceless(ch: str) -> bool:
    """A letter or a mark of a script that puts no space between words."""
    name = unicodedata.name(ch, "") if ch else ""
    return ch in tuple(_CJK_MARKS) or name.startswith(("CJK UNIFIED", "HIRAGANA", "KATAKANA"))


def _letter(ch: str) -> bool:
    """One letter, or a mark that belongs to one. Not a lookalike of other characters, such
    as a circled or a squared one, a sign drawn around a letter, or a prime (feet, inches)."""
    kind = unicodedata.category(ch) if ch else "-"
    if kind[0] not in "LM" or kind == "Me" or ch in "\u02b9\u02ba":
        return False
    return unicodedata.normalize("NFKC", ch) == ch


def _in_words(digits: str) -> set[str]:
    return (
        set() if (digits[0] == "0" and len(digits) > 1) or len(digits) > 6 else _number(int(digits))
    )


def _number(n: int) -> set[str]:
    """``1606`` as "one thousand six hundred six", with and without an "and"."""
    if n < 20:
        return {_ONES[n]}
    if n < 100:
        ten, one = _TENS[n // 10], n % 10
        return {f"{ten} {_ONES[one]}", f"{ten}-{_ONES[one]}"} if one else {ten}
    unit, word = (1000, "thousand") if n >= 1000 else (100, "hundred")
    head, rest = {f"{h} {word}" for h in _number(n // unit)}, n % unit
    if not rest:
        return head
    joins = (" ", " and ") if rest < 100 else (" ",)
    return {h + j + t for h in head for j in joins for t in _number(rest)}
