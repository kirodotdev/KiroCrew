"""Two more readings of a text for the credential plan, besides its ignorable-free one.

Each returns ``(view, to_text, struck)`` as ``redaction._ControlReading`` holds them: the
text as a reader that folds or joins it would take it, and a map from a view offset back
to an offset in the text; :func:`joined_reading` adds where it stopped reading. The plan
reads the view with the whole table and moves each hit back onto the text, so a hit
covers every character it was read through.

* :func:`nfkc_reading`: long runs of token characters (``A-Za-z0-9_-.``, or what
  Unicode NFKC maps onto them) read in NFKC from their first boundary-valid ``eyJ``
  anchor, default-ignorable characters dropped. Other folded credentials are outside
  this reading's scope; a header written in full-width forms is read by ``headers``.
  Other characters stay as written: full-width punctuation (``：``, ``，``) keeps the
  meaning the label rules and the CJK tests give it. Each character is folded once per
  process (:func:`_fold`). The stream holds a folded ``eyJ`` run (:func:`nfkc_candidates`)
  until it ends or reaches :data:`_MAX_SPAN` raw characters. At that bound it masks
  the run and drops only its continuation, resuming at the first non-token character.
* :func:`joined_reading`: a two-segment link token (``eyJ`` ... ``.`` signature) broken by
  line breaks, blanks, a backslash continuation, or the quotes and ``+`` of a string
  concatenation is read joined. Only a candidate shaped like the token is joined, so the
  text around it, and a token's own end, stay as written. A candidate ends at a
  separator before another ``eyJ`` and after a middle piece shorter than a wrap
  (:data:`_MIN_PIECE`), so the work is linear in the text. A candidate that overlaps a
  joined one is not joined: its own stretch is unexamined and the plan replaces that
  stretch alone. A text without a dot is not scanned. A candidate that reaches
  :data:`_MAX_SPAN` characters unfinished is not a token. The stream shares this parser
  with ``final=False`` to hold an unfinished candidate until it ends, completes or
  reaches that bound.

The credential plan reads a held candidate when it ends as it reads any committed
window. A folded run at its span bound is withheld even when the whole text keeps it:
other credential detectors can still mask a run longer than the link-token limit.

Neither reads an encoding of a token (base64, hex, percent: ``encoded.py``), a reversal,
or a split by a separator that is a token character. No regular expression: this package
reads text with ``str`` methods.
"""

from __future__ import annotations

import functools
import string
import unicodedata
from collections.abc import Callable, Iterator

from kiro_crew.default_ignorable import DEFAULT_IGNORABLE_RUN_RE

Reading = tuple[str, Callable[[int], int], dict[int, int]]

#: The characters of a link token's segments (base64url) and its dot.
_CLS = frozenset(string.ascii_letters + string.digits + "_-")
_TOKEN_CHARS = _CLS | {"."}
_QUOTES = frozenset("\"'+")
#: ``eyJ``, then 96 or more payload characters (the token's derived floor,
#: ``redaction_patterns``), a dot, and exactly 43 signature characters.
_MIN_PAYLOAD = 96
_SIGNATURE = 43
#: The shortest run of token characters the NFKC reading folds: the link token is far longer.
#: shortcut: a shorter credential spelled in full-width characters is not read; widen the
#: reading once the label rules can read a folded label's value as the CJK tests need.
_MIN_RUN = 40
_MAX_PAYLOAD = 2400
#: The longest raw stretch read for a joined candidate or held for a folded run.
_MAX_SPAN = 8192
#: The shortest piece of a joined candidate between two separators: a wrapped token's
#: middle lines are a full wrap width each, and a word of prose is shorter.
#: shortcut: a token hard-wrapped narrower than this is not joined; lower it if such a
#: wrap turns up.
_MIN_PIECE = 16


@functools.lru_cache(maxsize=4096)
def _fold(c: str) -> str:
    """The character *c* in NFKC."""
    return unicodedata.normalize("NFKC", c)


def folds_to_token_char(c: str) -> bool:
    """Whether NFKC maps the non-ASCII character *c* onto token characters only."""
    folded = _fold(c)
    return bool(folded) and all(f in _TOKEN_CHARS for f in folded)


def nfkc_reading(text: str) -> Reading:
    """Read long token runs in NFKC only from their first boundary-valid ``eyJ``.

    A run needs :data:`_MIN_RUN` characters and a non-ASCII character. Its prefix,
    unanchored runs and shorter runs (labels among them) stay as written. Default-
    ignorable characters are dropped, as in the plan's ignorable-free reading.
    """
    chars: list[str] = []
    origin: list[int] = []
    at = 0
    for run in [*DEFAULT_IGNORABLE_RUN_RE.finditer(text), None]:
        stop = run.start() if run else len(text)
        chars.extend(text[at:stop])
        origin.extend(range(at, stop))
        at = run.end() if run else stop
    parts: list[str] = []
    out: list[int] = []
    i, n = 0, len(chars)
    while i < n:
        j = i
        while j < n and _is_token_char(chars[j]):
            j += 1
        if j == i:
            j = i + 1  # not a token character: kept as written
        raw = "".join(chars[i:j])
        folded_run = "".join(map(_fold, raw)) if j - i >= _MIN_RUN and not raw.isascii() else raw
        anchor = folded_run.find("eyJ")
        while anchor > 0 and folded_run[anchor - 1] in _CLS:
            anchor = folded_run.find("eyJ", anchor + 1)
        changed = folded_run != raw
        offset = 0
        for k in range(i, j):
            folded = _fold(chars[k]) if changed else chars[k]
            value = folded if anchor >= 0 and offset >= anchor else chars[k]
            parts.append(value)
            out.extend([origin[k]] * len(value))
            offset += len(folded)
        i = j
    return "".join(parts), lambda offset: out[offset] if offset < len(out) else len(text), {}


def nfkc_candidates(text: str) -> Iterator[tuple[int, int]]:
    """``(start, stop)`` in *text* of each folded token run from an ``eyJ`` anchor, for
    stream holds: at most one per run, ending at its end or the raw span bound.
    Candidate discovery checks that bound before copying a candidate and skips later
    anchors in the same run. At overflow it stops discovery: the stream masks the run
    and drops its continuation without collecting the remaining anchors.

    Runs unchanged by the reading stay with the existing detectors. Default-ignorable
    characters the reading drops are held with the run, within the bound the stream's
    ignorable-free reading keeps on them (``compat._join``).
    """
    if text.isascii():
        return
    view, to_text, _ = nfkc_reading(text)
    pos = view.find("eyJ")
    while pos != -1:
        if pos and view[pos - 1] in _CLS:
            pos = view.find("eyJ", pos + 1)
            continue
        start = to_text(pos)
        end = pos + 3
        while end < len(view) and view[end] in _TOKEN_CHARS and to_text(end) - start < _MAX_SPAN:
            end += 1
        stop = min(to_text(end), start + _MAX_SPAN)
        if text[start:stop] != view[pos:end]:
            yield start, stop
            if stop - start == _MAX_SPAN:
                return  # The stream drops this run's continuation without more candidates.
        # The first anchor covers every later anchor in this run. Decide it only once.
        while end < len(view) and view[end] in _TOKEN_CHARS:
            end += 1
        pos = view.find("eyJ", end)


@functools.lru_cache(maxsize=4096)
def _is_token_char(c: str) -> bool:
    return c in _TOKEN_CHARS or (not c.isascii() and folds_to_token_char(c))


def _candidate(
    text: str, start: int, *, final: bool = True
) -> tuple[int | None, list[tuple[int, int]]]:
    """``(end, separators)`` of a token-shaped candidate at *start* (its ``eyJ``):
    ``end`` is None when it is not one.

    A final read needs a complete token with a separator. A stream's read (``final``
    false) also keeps a candidate still open at the end of *text*, a partial backslash
    continuation included, as ending there. A candidate that reaches :data:`_MAX_SPAN`
    unfinished is none in either read. Separators are ``(start, end)`` offsets.
    """
    n = len(text)
    pos = start + 3
    payload = signature = 0
    # The length of the piece being read; 0 inside a run of separators.
    piece = 3
    dot = False
    seps: list[tuple[int, int]] = []
    while pos < n and pos - start < _MAX_SPAN:
        c = text[pos]
        step = 1
        if c in _CLS or c == ".":
            piece += 1
        if c in _CLS:
            if dot:
                signature += 1
                if signature == _SIGNATURE:
                    end = pos + 1
                    if (end < n and text[end] in _CLS) or not seps or payload < _MIN_PAYLOAD:
                        return None, seps
                    return end, seps
            else:
                payload += 1
                if payload > _MAX_PAYLOAD:
                    return None, seps
        elif c == "." and not dot and payload >= _MIN_PAYLOAD:
            dot = True
        elif c == "\\":
            step = (
                2
                if text.startswith("\n", pos + 1)
                else 3 if text.startswith("\r\n", pos + 1) else 0
            )
            if not step:
                if not final and text[pos:] in ("\\", "\\\r"):
                    pos = n
                    break
                return None, seps
        elif not (c.isspace() or c in _QUOTES):
            return None, seps
        if c not in _TOKEN_CHARS:
            # A separator. A middle piece shorter than a wrap, or a next piece that
            # starts its own anchor, ends the candidate: no scan reads into the next
            # anchor's stretch, so each character is read a bounded number of times.
            if (piece and seps and piece < _MIN_PIECE) or text.startswith("eyJ", pos + step):
                return None, seps
            piece = 0
            seps.append((pos, pos + step))
        pos += step
    if not final and pos - start < _MAX_SPAN:
        return n, seps
    return None, seps


def joined_candidates(
    text: str, *, final: bool = True
) -> Iterator[tuple[int, int, list[tuple[int, int]]]]:
    """Bounded candidate reads, including incomplete tails when ``final`` is false.

    A final text without a dot cannot contain a link token. A scan stops before the next
    anchor it meets after a separator, so scans overlap only where one reads past its
    dot into the anchor that starts its signature: the work is linear in the text.
    """
    if final and "." not in text:
        return
    pos = text.find("eyJ")
    while pos != -1:
        if pos == 0 or text[pos - 1] not in _CLS:
            end, seps = _candidate(text, pos, final=final)
            if end is not None:
                yield pos, end, seps
        pos = text.find("eyJ", pos + 1)


def joined_reading(
    text: str,
) -> tuple[str, Callable[[int], int], dict[int, int], tuple[tuple[int, int], ...]]:
    """*text* with the separators inside each token-shaped candidate removed, and the
    ``(start, end)`` of each candidate it did not read."""
    parts: list[str] = []
    origin: list[int] = []
    at = 0
    unexamined: list[tuple[int, int]] = []
    for start, end, seps in joined_candidates(text):
        # Joining an outer candidate can hide the boundary of an inner token.
        if start < at:
            unexamined.append((start, end))
            continue
        cut = at
        for sep_start, sep_end in [*seps, (end, end)]:
            parts.append(text[cut:sep_start])
            origin.extend(range(cut, sep_start))
            cut = sep_end
        at = end
    parts.append(text[at:])
    origin.extend(range(at, len(text)))
    view = "".join(parts)
    return (
        view,
        lambda offset: origin[offset] if offset < len(origin) else len(text),
        {},
        tuple(unexamined),
    )
