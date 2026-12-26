"""Two more readings of a text for the credential plan, besides its ignorable-free one.

Each returns ``(view, to_text, struck)`` as ``redaction._ControlReading`` holds them: the
text as a reader that folds or joins it would take it, and a map from a view offset back
to an offset in the text; :func:`joined_reading` adds where it stopped reading. The plan
reads the view with the whole table and moves each hit back onto the text, so a hit
covers every character it was read through.

* :func:`nfkc_reading`: runs of token characters (``A-Za-z0-9_-.``, or what Unicode
  NFKC maps onto them) at least as long as the shortest published token format, read
  in NFKC, default-ignorable characters dropped. So a link token, or any token format
  (``github_pat_``, ``xoxb-``, ``sk_live_``, ...), written in full-width or other
  compatibility characters is read as its ASCII spelling, and masked only where that
  spelling is; a header written in full-width forms is read by ``headers``. Other
  characters stay as written: full-width punctuation (``：``, ``，``) keeps the meaning
  the label rules and the CJK tests give it. Each character is folded once per process
  (:func:`_fold`). The stream holds a run of folding characters as one word
  (``compat.ends_word``), so a hit in the folded run is decided as the whole text
  decides it. It holds a folded ``eyJ`` run (:func:`nfkc_candidates`) until it ends
  or reaches :data:`_MAX_SPAN` raw characters. At that bound it masks the run and
  drops only its continuation, resuming at the first non-token character.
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

import bisect
import functools
import string
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from kiro_crew.default_ignorable import DEFAULT_IGNORABLE_RUN_RE

from .charsets import BACKSLASHES_MAX
from .model import SECRET

Reading = tuple[str, Callable[[int], int], dict[int, int]]

#: The characters of a link token's segments (base64url) and its dot.
_CLS = frozenset(string.ascii_letters + string.digits + "_-")
_TOKEN_CHARS = _CLS | {"."}
_QUOTES = frozenset("\"'+")
#: ``eyJ``, then 96 or more payload characters (the token's derived floor,
#: ``redaction_patterns``), a dot, and exactly 43 signature characters.
_MIN_PAYLOAD = 96
_SIGNATURE = 43
#: The shortest run of token characters the NFKC reading folds: the shortest published
#: token format, a Slack token (``xoxb-`` and 10 characters). A shorter run (a single
#: full-width letter, a word of prose) stays as written.
_MIN_RUN = 15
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
    """Read token runs in NFKC.

    A run needs :data:`_MIN_RUN` characters and a non-ASCII character; shorter runs and
    every other character stay as written. Default-ignorable characters are dropped, as
    in the plan's ignorable-free reading.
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
        fold = j - i >= _MIN_RUN and not raw.isascii()
        for k in range(i, j):
            value = _fold(chars[k]) if fold else chars[k]
            parts.append(value)
            out.extend([origin[k]] * len(value))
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


#: Whether ``engine.scan`` reads a text's JSON strings decoded too; off inside
#: :func:`escapes_as_written`. Task-local, so one caller's scope reaches no other task.
JSON_READING: ContextVar[bool] = ContextVar("kirocrew_redaction_json_reading", default=True)


@contextmanager
def escapes_as_written() -> Iterator[None]:
    """Run the enclosed scans on the text as written only: ``engine.scan`` reads no
    :func:`json_reading` and no escaped member name. For a caller that undoes the escapes
    itself, one level at a time, and decides from what the scan finds in each level and
    in each form it builds (``decisions.scan_text``, ``credential_cut``). Re-entrant."""
    token = JSON_READING.set(False)
    try:
        yield
    finally:
        JSON_READING.reset(token)


#: The character each JSON string escape after its backslash stands for, but ``\u``.
_JSON_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", '"': '"', "\\": "\\"}
_JSON_ESCAPES["/"] = "/"
_HEX = frozenset(string.hexdigits)


def json_reading(text: str, quotes: list[int] | None = None) -> Reading:
    """Read *text* as the JSON strings it holds would decode.

    Each escape (``\\n``, ``\\u00e9``, a surrogate pair, ``\\"``, ``\\\\``, ``\\/``) is the
    one character it stands for. Whether a quote opens or closes a string is read forward,
    line by line (:func:`_read_json`), never guessed from the characters around it. A
    quote that opens a JSON value (after ``:``, ``[`` or ``,``) or a member name (after
    ``{``) is a line break, so the value starts a line as its decoded text does. That
    quote and its delimiter are JSON's own, read as written: an escape there is a
    character of a string, never a delimiter. An escaped quote, ``\\"`` or ``\\u0022``,
    that closes a member name whose value is code is a line break too
    (:func:`_ends_member_name`). An escape maps back onto its last character and
    ``struck`` takes a hit that starts there back to its backslash, so a hit covers each
    whole escape it reads.

    With *quotes*, *text* is such a reading itself and *quotes* the offsets (in text order)
    of the quotes it decoded: an escape is then read only inside a JSON string one of them
    opens, so a JSON string inside a JSON string reads as its own escapes decode. Elsewhere
    a backslash stands for itself, as an escaped backslash and a letter (``\\\\n``) read
    once do.
    """
    view, to_text, struck, _state = _read_json(text, quotes)
    return view, to_text, struck


def json_state(text: str) -> str:
    """The quotes that open the JSON strings still open where *text* ends, as
    :func:`json_reading` reads it forward: ``"`` for a string of the text, then ``\\"``
    for a string of the JSON text inside it. A stream puts them in front of a look-behind
    it cuts after *text*, so its reading of what follows is the whole text's."""
    return _read_json(text, None)[3]


def _read_json(
    text: str, quotes: list[int] | None
) -> tuple[str, Callable[[int], int], dict[int, int], str]:
    """:func:`json_reading` of *text*, and :func:`json_state` of its end.

    The read goes forward. Its own quotes are those of the strings it decodes (each quote
    as written, or the decoded *quotes* given); the quotes it decodes from an escape are
    the next level's (``\\"``, ``\\u0022``, none that a decoded backslash escapes). Each
    quote of a level opens a string or closes the one it opened, and a line break of
    *text* closes every string (JSON writes none inside one), as a quote of the level
    above and a decoded line break close a string of the next level."""
    parts: list[str] = []
    marks: list[int] = []
    lasts: list[int] = []
    shifts: list[int] = []
    struck: dict[int, int] = {}
    at = size = shift = 0
    n = len(text)
    own = None if quotes is None else frozenset(quotes)
    # Whether a string of this level is open, and one of the next level.
    outer = inner = False

    # The backslashes the view ends in: a quote decoded after an odd run of them is one
    # the view escapes, a quote of a JSON string inside a string, never a name's end here.
    tail = 0

    def plain(stop: int) -> None:
        nonlocal at, size, tail, outer, inner
        piece = text[at:stop]
        tail = 0 if piece else tail
        out: list[str] = []
        last = 0
        q = piece.find('"')
        while q != -1:
            if piece.find("\n", last, q) != -1:
                outer = inner = False
            if own is None or at + q in own:
                if not outer and _after_delimiter(text, at + q):
                    out = out or list(piece)
                    out[q] = "\n"
                outer, inner = not outer, False
            last = q + 1
            q = piece.find('"', last)
        if piece.find("\n", last) != -1:
            outer = inner = False
        parts.append("".join(out) if out else piece)
        size += stop - at
        at = stop

    j = text.find("\\")
    while j != -1:
        r = j
        while r < n and text[r] == "\\":
            r += 1
        plain(j)
        if own is not None and not outer:
            j = text.find("\\", r)
            continue
        if r - j >= BACKSLASHES_MAX:
            parts.append(text[j : r - 1])
            size += r - 1 - j
            tail = r - 1 - j
            at = j = r - 1
        while j < r:
            c, k = text[j + 1 : j + 2], 2
            ch = _JSON_ESCAPES.get(c, "")
            if c == "u" and len(hex4 := text[j + 2 : j + 6]) == 4 and set(hex4) <= _HEX:
                ch, k = chr(int(hex4, 16)), 6
                lo = text[j + 8 : j + 12] if text[j + 6 : j + 8] == "\\u" else ""
                if "\ud800" <= ch < "\udc00" and len(lo) == 4 and set(lo) <= _HEX:
                    low = int(lo, 16)
                    if 0xDC00 <= low < 0xE000:
                        ch, k = chr(0x10000 + (ord(ch) - 0xD800) * 0x400 + low - 0xDC00), 12
            if ch == '"' and tail % 2 == 0:
                # A quote of the next level: it closes the string it opened, if any.
                if inner and _ends_member_name(text, j + k):
                    ch = "\n"
                inner = not inner
            elif ch == "\n":
                inner = False
            tail = tail + 1 if ch in ("", "\\") else 0
            if not ch:
                k = 1
                parts.append("\\")
            else:
                parts.append(ch)
                marks.append(size)
                lasts.append(j + k - 1)
                struck[j + k - 1] = j
                shift += k - 1
                shifts.append(shift)
            size += 1
            j += k
            at = j
        j = text.find("\\", at)
    plain(n)
    view = "".join(parts)
    state = ('"' if outer else "") + ('\\"' if inner else "")
    if not marks and view == text:
        return text, lambda offset: offset, {}, state

    def to_text(offset: int) -> int:
        i = bisect.bisect_right(marks, offset) - 1
        if i >= 0 and marks[i] == offset:
            return lasts[i]
        return offset + (shifts[i] if i >= 0 else 0)

    return view, to_text, struck, state


def _after_delimiter(text: str, q: int) -> bool:
    """Whether the quote at ``text[q]``, one that opens a string, follows ``:``, ``[``,
    ``,`` or ``{`` past blanks: a JSON value's or member name's, not a JSON text that is
    one string, nor a quote of prose or code."""
    k = q - 1
    while k >= 0 and text[k] in " \t\r\n":
        k -= 1
    return k >= 0 and text[k] in ":[,{"


def _ends_member_name(text: str, i: int) -> bool:
    """Whether the escaped quote before ``text[i]``, one that closes a string, ends a
    member name (blanks, then ``:`` or ``=``) whose value is source code
    (:func:`_source_expression`). Each of these characters is read as it decodes
    (:func:`_decoded_at`), in any of its spellings."""
    ch, i = _past_blanks(text, i)
    return ch in (":", "=") and _source_expression(text, i)


#: The characters that end a value's first word: blanks, quotes and JSON's and code's
#: punctuation. A backslash that decodes to itself ends it too.
_WORD_ENDS = frozenset(" \t\r\n\"'\\,;:()[]{}<>")
_JSON_LITERALS = ("true", "false", "null")


def _source_expression(text: str, i: int) -> bool:
    """Whether the value from ``text[i]`` on, past blanks, is a source-code expression
    (``{\\"X-API-Key\\": os.environ[...]}``): the one value an escaped member name is read
    apart from, so the code stays as written, as main keeps it. It starts with an ASCII
    letter, ``_`` or ``$``, and its first word is not a JSON literal (``true``, ``false``,
    ``null``) and not a token the table masks by its shape (``ghp_...``). Every other
    value (a number, a sign, a literal, a bracket, a quote, a token) and a value the
    text ends in before its first word ends take the default: the name stays tied to it,
    so it reads as the same JSON written directly does."""
    ch, at = _past_blanks(text, i)
    if not (ch and ch.isascii() and (ch.isalpha() or ch in "_$")):
        return False
    word = []
    while ch and ch not in _WORD_ENDS:
        word.append(ch)
        ch, at = _decoded_at(text, at)
    if not ch:
        return False
    value = "".join(word)
    if value in _JSON_LITERALS:
        return False
    from .engine import resolve, scan  # the engine reads this module: imported on use

    with escapes_as_written():
        hits = resolve(scan(value).hits)
    return not any(h.tier == SECRET and h.start == 0 for h in hits)


def _past_blanks(text: str, i: int) -> tuple[str, int]:
    """The first decoded character from ``text[i]`` on that is not a blank, and where the
    character after it starts."""
    ch, after = _decoded_at(text, i)
    while ch in (" ", "\t"):
        ch, after = _decoded_at(text, after)
    return ch, after


def _decoded_at(text: str, i: int) -> tuple[str, int]:
    """The character ``text[i]`` starts as :func:`json_reading` decodes it, and where the
    next one starts: ``""`` where *text* ends, or ends in what may still become an escape.
    A backslash that starts no escape stands for itself."""
    if text[i : i + 1] != "\\":
        return text[i : i + 1], i + 1
    c = text[i + 1 : i + 2]
    if c == "u":
        hex4 = text[i + 2 : i + 6]
        if set(hex4) <= _HEX:
            return (chr(int(hex4, 16)), i + 6) if len(hex4) == 4 else ("", i)
    if c in _JSON_ESCAPES:
        return _JSON_ESCAPES[c], i + 2
    return ("\\" if c else ""), i + 1
