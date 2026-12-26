"""Named character sets and the scanning helpers built on them.

Every helper reads text with ``str`` methods only (``find``, ``lstrip``, ``rstrip``,
``startswith``), which run in C, so a scan costs a bounded number of linear passes.
"""

from __future__ import annotations

import string
from collections.abc import Callable
from typing import Any

from kiro_crew.default_ignorable import DEFAULT_IGNORABLE

DIGITS = string.digits
UPPER = string.ascii_uppercase
LOWER = string.ascii_lowercase
ALNUM = UPPER + LOWER + DIGITS
#: The characters and the longest length of a known key's name.
KEY_CHARS = ALNUM + "_-."
KEY_MAX = 64

ALPHABETS: dict[str, str] = {
    "base62": DIGITS + UPPER + LOWER,
    "b64url": ALNUM + "-_",
    "b64std": ALNUM + "+/",
    "hex_lower": DIGITS + "abcdef",
    "hex_any": DIGITS + "abcdefABCDEF",
    "upper_digit": UPPER + DIGITS,
    "slack": ALNUM + "-",
    "digits": DIGITS,
    "upper_space": UPPER + " ",
    "hex_any_dash": DIGITS + "abcdefABCDEF-",
}

BOUNDARIES: dict[str, str] = {
    "word": ALNUM + "_",
    "word_dash": ALNUM + "_-",
    "word_dash_dot": ALNUM + "_.-",
    "aws_key_id_left": ALNUM + "+/_-",
    "aws_key_id_right": ALNUM + "+=_-",
    "b64std": ALNUM + "+/",
    "b64std_pad": ALNUM + "+/=",
    "b64url": ALNUM + "-_",
    "b64url_dot": ALNUM + "-_.",
    # Before a Telegram bot id: a digit (the id would be longer), and the ``:`` or ``/``
    # that ends an ARN's account or resource field.
    "telegram_left": DIGITS + ":/",
}

B64STD = ALPHABETS["b64std"]
B64STD_SET = frozenset(B64STD)
B64URL = ALPHABETS["b64url"]
B64URL_SET = frozenset(B64URL)
B64URL_DOT = B64URL + "."
B64URL_DOT_SET = frozenset(B64URL_DOT)
WORD_DASH_SET = frozenset(BOUNDARIES["word_dash"])

#: Non-ASCII letters that case-insensitive matching equates with an ASCII one (dotted
#: and dotless i, long s, Kelvin sign): a name spelled with one reads as the ASCII name,
#: so ``Author\u0131zation`` cannot hide a header. Each folds to ONE character.
_ASCII_FOLDS = {"\u0130": "i", "\u0131": "i", "\u017f": "s", "\u212a": "k"}
_ASCII_LOWER = str.maketrans({**dict(zip(UPPER, LOWER, strict=True)), **_ASCII_FOLDS})

# Lookups derived from a rows tuple, built once per (rows, builder) and reused on every
# call; keyed by identity and checked against the rows object itself.
_CACHE: dict[Callable[..., Any], dict[int, tuple[object, Any]]] = {}
_CACHE_MAX = 16


#: The last (rows, value) each builder returned: the common case is one table, so one
#: lookup and an identity test answer most calls.
_LAST: dict[Callable[..., Any], tuple[object, Any]] = {}


def cached(rows: object, build: Callable[[Any], Any]) -> Any:
    last = _LAST.get(build)
    if last is not None and last[0] is rows:
        return last[1]
    value = _cached(rows, build)
    _LAST[build] = (rows, value)
    return value


def _cached(rows: object, build: Callable[[Any], Any]) -> Any:
    per = _CACHE.get(build)
    if per is None:
        per = _CACHE[build] = {}
    got = per.get(id(rows))
    if got is not None and got[0] is rows:
        return got[1]
    if len(per) >= _CACHE_MAX:
        per.clear()
    value = build(rows)
    per[id(rows)] = (rows, value)
    return value


#: ``A``-``Z`` to ``a``-``z`` over UTF-8 bytes. A byte below 0x80 is only ever an ASCII
#: character there, so no byte of a wider character is changed.
_ASCII_LOWER_BYTES = bytes.maketrans(UPPER.encode(), LOWER.encode())


def ascii_lower(text: str) -> str:
    """Lower ASCII letters (and :data:`_ASCII_FOLDS`), so every index of the copy
    matches the original."""
    if text.isascii():
        # Same result for ASCII text, without a per-character table lookup.
        return text.lower()
    # ``text.translate(_ASCII_LOWER)`` looks each character up one at a time outside
    # ASCII. The same copy, in C: the letters lowered over the UTF-8 bytes, then
    # each fold (one character for one) replaced where it occurs.
    raw = text.encode("utf-8", "surrogatepass").translate(_ASCII_LOWER_BYTES)
    text = raw.decode("utf-8", "surrogatepass")
    for fold, ascii_char in _ASCII_FOLDS.items():
        if fold in text:
            text = text.replace(fold, ascii_char)
    return text


#: The full-width forms block (``！`` to ``～``) and the ideographic space, mapped to the
#: ASCII character NFKC gives each: one character for one, so indices are kept.
_WIDE_FOLD = {**{c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)}, 0x3000: 0x20}
#: The UTF-8 lead pairs of ``U+FF00``-``U+FF3F`` and ``U+FF40``-``U+FF7F``: every
#: full-width form :data:`_WIDE_FOLD` changes starts with one of them.
_WIDE_LEADS = (b"\xef\xbc", b"\xef\xbd")


def _may_fold_wide(text: str) -> bool:
    """Whether *text* may hold a character :data:`_WIDE_FOLD` changes (a C scan)."""
    if "\u3000" in text:
        return True
    raw = text.encode("utf-8", "surrogatepass")
    return any(lead in raw for lead in _WIDE_LEADS)


def fold_wide(text: str) -> str:
    """*text* with full-width ASCII forms (``ｐａｓｓｗｏｒｄ``, ``：``, ``＝``) read as
    ASCII, so every index of the copy matches the original."""
    if text.isascii() or not _may_fold_wide(text):
        return text
    return text.translate(_WIDE_FOLD)


def breaks_word(c: str) -> bool:
    """Whether the non-ASCII character *c* separates words the way a blank does.

    Chinese and Japanese text, and its punctuation, sit where English puts a blank;
    every anchor literal and credential is ASCII, so such a character cannot be inside
    one. A character a label match reads as an ASCII letter or digit stays inside the
    word: ``ſ`` (``s`` under :func:`ascii_lower` and a case-blind regex) and a full-width
    letter (:func:`fold_wide`). So does a default-ignorable character (``U+200B``): it
    renders as nothing, and the credential plan reads a token through it.
    """
    if c.isascii() or ord(c) in DEFAULT_IGNORABLE:
        return False
    wide = fold_wide(c)
    if wide.isascii():
        return not (wide.isalnum() or wide == "_")
    return not any(f.isascii() for f in (ascii_lower(c), c.casefold(), c.lower(), c.upper()))


def run_end(text: str, start: int, chars: str, cap: int | None = None) -> int:
    """End of the run of ``chars`` that starts at ``start``, read at most ``cap`` long."""
    n = len(text)
    limit = n if cap is None else min(n, start + cap)
    pos = start
    while pos < limit:
        stop = min(limit, pos + 4096)
        chunk = text[pos:stop]
        rest = chunk.lstrip(chars)
        if rest:
            return pos + len(chunk) - len(rest)
        pos = stop
    return limit


def run_start(text: str, end: int, chars: str, cap: int) -> int:
    """Start of the run of ``chars`` that ends at ``end``, read at most ``cap`` long."""
    lo = max(0, end - cap)
    chunk = text[lo:end]
    return end - (len(chunk) - len(chunk.rstrip(chars)))


_HEX = frozenset(ALPHABETS["hex_any"])
# The backslashes before an escape are counted up to this odd number, which the
# stream's look-behind holds, so a stream reads a longer run as whole text does.
BACKSLASHES_MAX = 63


def _odd_run(text: str, b: int) -> bool:
    """Whether ``text[b]`` ends an odd run of backslashes, a run of ``BACKSLASHES_MAX``
    or more counting as odd: the next character is escaped."""
    j = b
    while j > b - BACKSLASHES_MAX and j >= 0 and text[j] == "\\":
        j -= 1
    return (b - j) % 2 == 1


def open_json_escape(text: str) -> int:
    """Where *text* ends in what may still become a JSON string escape whose letters
    have not arrived, its backslash: an odd run of backslashes, alone or then ``u`` and
    fewer than four hex digits. ``len(text)`` when it ends in none."""
    b = text.rfind("\\", max(0, len(text) - 5))
    if b == -1:
        return len(text)
    rest = text[b + 1 :]
    may = rest[:1] in ("", "u") and all(c in _HEX for c in rest[1:])
    return b if may and _odd_run(text, b) else len(text)


def _even_run_before(text: str, i: int) -> bool:
    """Whether the run of backslashes right before ``text[i]`` is even (none counts),
    counted whole: a quote after it ends a JSON string."""
    j = i - 1
    while j >= 0 and text[j] == "\\":
        j -= 1
    return (i - 1 - j) % 2 == 0


class StopScanner:
    """``first_of`` for increasing start positions, reusing the stop-free stretch read.

    Anchors inside a run already read start from where that read ended, so each
    character is searched a bounded number of times however many anchors share a run.
    """

    def __init__(self, text: str, stops: str) -> None:
        self._text = text
        self._stops = stops
        self._lo = -1
        self._hi = -1
        self._stopped = False

    def end(self, start: int, limit: int) -> int:
        n = len(self._text)
        limit = min(limit, n)
        if self._lo <= start <= self._hi:
            if self._stopped or self._hi >= limit:
                return min(self._hi, limit)
            begin = self._hi
        else:
            self._lo = start
            begin = start
        found = first_of(self._text, begin, self._stops, limit)
        self._hi = found
        self._stopped = found < limit or found >= n
        return found


def first_of(text: str, start: int, stops: str, limit: int) -> int:
    """Index of the first character of ``stops`` in ``text[start:limit]``, else ``limit``."""
    limit = min(limit, len(text))
    best = limit
    for ch in stops:
        i = text.find(ch, start, best)
        if i != -1:
            best = i
    return best
