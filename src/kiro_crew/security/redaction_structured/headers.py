"""Detector H: credentials in HTTP headers, cookies, command lines and ``.netrc``.

Each reader anchors on a literal found in the lowered text with ``str.find`` and reads
the value after it by character sets; only the VALUE is reported, the header name, the
scheme, the cookie name, the flag, the keyword and every other field stay.

- ``header``: ``Authorization: Basic <base64>`` (a row's ``scheme``) and API-key
  headers (``x-api-key: <value>``), plain or JSON-quoted (``"x-api-key": "<value>"``);
  a Basic value whose decoded password is a placeholder (``username:password``), and a
  value the row allows (a published JWT example), is a documented example;
- ``cookie``: in a ``Cookie:`` header every ``name=value`` pair, in ``Set-Cookie:``
  the first, whose name marks a session or a token (a CSRF token grants nothing alone);
- ``curl_user``: the password of ``curl -u user:password`` (also ``--user``), only when
  ``curl`` is the command word on that line or of the quoted string around it;
- ``mysql_password``: ``-p<password>`` glued to its flag (a blank after ``-p`` makes the
  client prompt, and the next word names a database) and ``--password=<password>``;
- ``docker_login``: ``-p <password>`` and ``--password <password>`` (or ``=``) of a
  ``login`` subcommand;
- ``netrc``: ``password <value>`` in a ``.netrc`` entry, after ``machine <host>`` or
  ``default`` with only ``login`` and ``account`` pairs between, on one line or across
  lines.

A command-line reader reads a flag only when one of its row's ``names`` is a word of
the same shell command before it (back to a line break, ``|``, ``;`` or ``&``, within
:data:`_LINE_MAX` characters). A value shorter than ``min_length``, a placeholder,
words (``checks.reads_as_words``) or one still running at the end of a stream window
(reported in ``opens``) is not a hit; a value still running past :data:`_HOLD_MAX` is
one, to the end of its line (:func:`_held`).
"""

from __future__ import annotations

import base64
import binascii
import bisect
import functools
import itertools
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import replace

from kiro_crew.default_ignorable import DEFAULT_IGNORABLE

from .charsets import ALNUM, BACKSLASHES_MAX, ascii_lower, fold_wide, run_start
from .checks import (
    _SHORTCUT_MIN,
    MASK_CHARS,
    PLACEHOLDER_TRIGGER_WORDS,
    _ValueScan,
    cookie_value_is_placeholder,
    is_placeholder,
    reads_as_words,
    session_name,
)
from .model import PLAN_TAGS, TAIL_LINE, Hit
from .readings import json_reading
from .table import HeaderRow

# A name is read where it is not the tail of a longer one: ``x-api-key`` is not ``api-key``,
# ``Set-Cookie`` not ``Cookie``. Punctuation before it is fine (``settled.Authorization``),
# and a scheme header may carry a prefix (``Proxy-Authorization``, ``X-Authorization``).
_NAME_CHARS = frozenset(ALNUM + "-_")
# A space between a scheme and its value: an ASCII blank, a no-break or any other
# Unicode space a copy from a rendered page can carry.
_BLANKS = " \t\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000"
_ASCII_BLANKS = " \t"
_SPACE = frozenset(" \t\r\n")
_QUOTES = "\"'"
_TOKEN = frozenset(ALNUM + "._~+/-=")
_COOKIE_VALUE_STOPS = frozenset(";, \t\r\n\"'")
_WORD_STOPS = frozenset(" \t\r\n\"'")
# A cookie name at most this long is read whole; a longer one (a far ``=`` makes every
# anchor's name reach it) is classified from the line scan without slicing it per anchor.
_NAME_DIRECT_MAX = 256
_CURL_FLAGS = ("-u", "--user")
_MYSQL_FLAGS = ("-p", "--password=")
_DOCKER_FLAGS = ("-p", "--password")
_DOCKER_SUBCOMMAND = "login"
# How far back a command-line reader looks for the command word, and where a shell
# command starts.
_LINE_MAX = 512
_COMMAND_STOPS = "\r\n|;&"
_NETRC_KEYWORD = "password"
_NETRC_ENTRY = "machine"
_NETRC_DEFAULT = "default"
_NETRC_PAIRS = frozenset({"login", "account"})
# Tokens read back from ``password``: ``machine``, its host, two more pairs.
_NETRC_TOKENS = 6
# A Basic value longer than this is not decoded to look for a placeholder.
_BASIC_DECODE_MAX = 512
# How long a value still running at the end of a stream window is held undecided.
_HOLD_MAX = 4096
# The margin :func:`_separator_max` leaves under ``stream.CONTEXT``: a ``Set-Cookie``
# name, a quote on each side, the separator and the ``_=;`` stand-in, so a held name,
# its gap and its separator fit in one look-behind with a stand-in to spare. The names
# the look-behind keeps in front of its raw tail are not counted: a name still waiting
# for its separator is held in the stream's pending text, so the hold fails closed at
# the same blank count whatever is kept in front of it.
_KEPT_PREFIX_MAX = len("set-cookie") + 2 + 1 + len("_=;")


@functools.cache
def _separator_max() -> int:
    """How many blanks and quotes a stream holds after a Cookie name while its separator
    has not arrived yet: what the look-behind (``stream.CONTEXT``) can still carry in
    front of the name, less :data:`_KEPT_PREFIX_MAX`, so the hold fails closed before the
    name could leave the window."""
    from .stream import CONTEXT

    return CONTEXT - _KEPT_PREFIX_MAX


#: ``(window, to_raw)`` while a stream reads ``window`` as its ignorable view:
#: ``to_raw`` maps a view offset back to the raw text the look-behind keeps
#: (``compat._joined_stream_read`` sets it around the view reading).
RAW_OFFSETS: ContextVar[tuple[str, Callable[[int], int]] | None] = ContextVar(
    "kirocrew_structured_raw_offsets", default=None
)
#: ``(wide, text)`` while :func:`detect_headers` reads ``wide``, the full-width fold of
#: the text as written, where a quoted command-line value closes (:func:`_word_value`).
_WRITTEN: ContextVar[tuple[str, str] | None] = ContextVar(
    "kirocrew_structured_written", default=None
)


def _separator_gap_end(text: str, k: int, walk: _Walk, quote: bool) -> int:
    """The end of the blanks and ignorable runs from ``k``: where a Cookie name's
    separator would start, in ``text``'s own (raw) offsets. ``quote``: the name's
    closing quote has not been read yet, so one quote after an ignorable run is skipped
    too, as the ignorable view reads it right after the name."""
    j = walk.nonblank(k)
    if j == len(text) or text[j].isascii():
        return j
    import kiro_crew.security.redaction as redaction

    while j < len(text):
        # shortcut: re-reads the gap per anchor; linear unless many Cookie names share
        # one ignorable gap, upgrade to a shared finder if a cost probe shows it.
        if (run := redaction._IGNORABLE_RE.match(text, j)) is not None:
            j = walk.nonblank(run.end())
        elif quote and text[j] in _QUOTES:
            quote = False
            j = walk.nonblank(j + 1)
        else:
            break
    return j


class _Open(Exception):
    """The text ends before the unit is decided (non-final scans only)."""


def _escape_end(text: str, start: int, end: int, runs: dict[int, int] | None = None) -> int:
    """Where the mask of the unquoted value ``text[start:end]`` ends: *end*, or one
    earlier when the value ends in an odd run of backslashes and a quote follows it. The
    last backslash then escapes the quote that closes a JSON string around the value
    (``\\"Cookie: session=...\\"``): it stays, so the text still parses, as
    ``known_key`` keeps it. Only the span moves: the value was already decided with that
    backslash in it. The characters are read as written, so through the full-width fold
    ``＼`` and ``＂`` escape nothing. *runs* (a walk's) keeps the run length per end, so
    anchors whose values share one far end read that run once."""
    written = _WRITTEN.get()
    src = written[1] if written is not None and written[0] is text else text
    if end >= len(src) or src[end] not in _QUOTES:
        return end
    run = None if runs is None else runs.get(end)
    if run is None:
        # Without a cache the count stops at the value's start: one read of the value.
        j, floor = end, (start if runs is None else 0)
        while j > floor and src[j - 1] == "\\":
            j -= 1
        run = end - j
        if runs is not None:
            runs[end] = run
    return end - 1 if min(run, end - start) % 2 else end


def raw_len(text: str, start: int, end: int) -> int:
    """``end - start`` in the raw text *text* is a view of (:data:`RAW_OFFSETS`): a
    stream bounds a held value by what it holds."""
    raw = RAW_OFFSETS.get()
    if raw is None or raw[0] != text:
        return end - start
    return raw[1](end) - raw[1](start)


def _held(text: str, start: int, end: int, row: HeaderRow, detector: str) -> Hit:
    """A value running to the end of a non-final window: open (:class:`_Open`) below
    :data:`_HOLD_MAX`, then a Secret that runs to the end of its line
    (:data:`~.model.TAIL_LINE`), so a stream emits the mask and drops the rest of the
    line instead of holding the value without bound. It fails closed twice: no
    placeholder check runs on the value, and the text after it on the line goes with
    it. The readers of that text (a later cookie pair, a later ``curl`` flag) read it
    from the line's start, which a stream past the bound does not keep. The bound is
    counted in the raw text a view of *text* is read from (:data:`RAW_OFFSETS`)."""
    if raw_len(text, start, end) < _HOLD_MAX:
        raise _Open
    return Hit(start, end, row.id, row.tier, detector, "known_key", tail=TAIL_LINE)


def _skip(text: str, i: int, chars: str) -> int:
    while i < len(text) and text[i] in chars:
        i += 1
    return i


def _after_name(text: str, end: int) -> int | None:
    """Where the value starts after a header name ending at *end*: ``: v``, ``": "v``,
    or an assignment ``= v`` / ``="v"`` (a header set from a variable or a config)."""
    i = end
    if i < len(text) and text[i] in _QUOTES:
        i += 1
    i = _skip(text, i, _BLANKS)
    if i >= len(text) or text[i] not in ":=":
        return None
    i = _skip(text, i + 1, _BLANKS)
    if i < len(text) and text[i] in _QUOTES:
        i += 1
    return i


def _value(text: str, start: int, stops: frozenset[str] | None) -> int:
    """End of a value run from *start*: token characters, or up to one of *stops*."""
    i = start
    n = len(text)
    while i < n and (text[i] in _TOKEN if stops is None else text[i] not in stops):
        i += 1
    return i


def _keep(text: str, start: int, end: int, row: HeaderRow) -> bool:
    if any(text.startswith(tag, start) for tag in PLAN_TAGS):
        return False
    return end - start >= row.min_length and not is_placeholder(text[start:end])


def _basic_placeholder(value: str) -> bool:
    """A Basic credential whose decoded password is a placeholder (``username:password``)."""
    if len(value) > _BASIC_DECODE_MAX:
        return False
    try:
        decoded = base64.b64decode(value + "=" * (-len(value) % 4), validate=True).decode("utf-8")
    except (binascii.Error, ValueError):
        return False
    _user, colon, password = decoded.partition(":")
    return bool(colon) and is_placeholder(password)


def _header(
    text: str, low: str, at: int, name: str, row: HeaderRow, final: bool, walk: _Walk
) -> Hit | None:
    i = _after_name(text, at + len(name))
    if i is None:
        return None
    if row.scheme:
        if low.startswith(row.scheme, i):
            j = i + len(row.scheme)
            # Blanks, or a line break: a header logged with its value on the next line.
            k = _skip(text, j, _BLANKS)
            if k < len(text) and text[k] in "\r\n":
                k = _skip(text, k, "\r\n")
                k = _skip(text, k, _BLANKS)
            if k == j:
                # The next character decides scheme or longer word. Holding keeps the name in
                # the stream when a blank run before the scheme outgrows its look-behind.
                if j == len(text) and not final:
                    raise _Open
                return None
            i = k
        elif i + len(row.scheme) >= len(text) and not final:
            raise _Open
        else:
            return None
    # ``=`` and ``-`` are token characters, so on ``x-api-key=x-api-key=…`` every anchor's
    # value runs to the same far end: the shared finder and check read that run once.
    end = walk.tokens(i)
    if end == len(text) and not final:
        return _held(text, i, end, row, "header")
    if not _walk_keep(text, i, end, row, walk):
        return None
    # A scheme row's value starts after a blank, which ends any earlier value, so these
    # values never overlap and reading each one whole stays linear.
    if row.scheme == "basic" and _basic_placeholder(text[i:end]):
        return None
    if row.allow_values and text[i:end].rsplit(".", 1)[0] in row.allow_values:
        return None
    return Hit(i, end, row.id, row.tier, "header", "known_key")


class _Next:
    """The first index at or after ``i`` of any of *chars* (``len(text)`` if none).

    Each character keeps its last answer: asks come at rising anchors and walk forward,
    so most land inside a stretch already read, where that character is not, and cost
    nothing; a miss reads once from ``i`` with ``str.find``.
    """

    __slots__ = ("_asked", "_chars", "_found", "_text")

    def __init__(self, text: str, chars: str) -> None:
        self._text = text
        self._chars = chars
        self._asked = [-1] * len(chars)
        self._found = [-1] * len(chars)

    def __call__(self, i: int) -> int:
        best = len(self._text)
        for k, ch in enumerate(self._chars):
            if not 0 <= self._asked[k] <= i <= self._found[k]:
                at = self._text.find(ch, i)
                self._asked[k], self._found[k] = i, (len(self._text) if at == -1 else at)
            best = min(best, self._found[k])
        return best


class _WordNext:
    """The end (start + length) of the earliest of *words* beginning at or after ``i``
    in the lowered text (``len(low) + 1`` if none). ``cookie`` anchors rise, so each word
    keeps its last start and a question inside that stretch costs nothing.

    The words are ASCII (:data:`~.checks.PLACEHOLDER_TRIGGER_WORDS`), so the ASCII-lowered
    ``low`` the engine already built finds them wherever ``str.casefold`` would form one.
    A non-ASCII character can fold to a string holding one of these letters, but only with a
    combining or modifier mark beside it (``\u1e99`` -> ``y``-plus-mark, ``\u0149`` -> ``\u02bcn``),
    so none of these words ever folds together contiguously out of non-ASCII text; and where
    ``low`` differs from ``casefold`` it only misses a fold, which can only send a value to
    the full check, never settle it wrongly.
    """

    __slots__ = ("_asked", "_low", "_start", "_words")

    def __init__(self, low: str, words: tuple[str, ...]) -> None:
        self._low = low
        self._words = words
        self._asked = [-1] * len(words)
        self._start = [-1] * len(words)

    def __call__(self, i: int) -> int:
        n = len(self._low)
        best = n + 1
        for k, word in enumerate(self._words):
            if not 0 <= self._asked[k] <= i <= self._start[k]:
                at = self._low.find(word, i)
                self._asked[k], self._start[k] = i, (n if at == -1 else at)
            if self._start[k] < n:
                best = min(best, self._start[k] + len(word))
        return best


class _RunEnd:
    """The first index at or after ``i`` whose character is not one of *chars* (``_skip``).
    Queries come at rising positions, so the run between two of them is read once in total,
    not once per anchor — the per-anchor ``_skip`` of blanks was quadratic on a line of
    ``name:`` + a long blank run repeated, and the per-anchor token run of a header value on
    ``x-api-key=`` repeated."""

    __slots__ = ("_asked", "_chars", "_found", "_text")

    def __init__(self, text: str, chars: str | frozenset[str]) -> None:
        self._text = text
        self._chars = chars
        self._asked = -1
        self._found = -1

    def __call__(self, i: int) -> int:
        if not 0 <= self._asked <= i <= self._found:
            text = self._text
            chars = self._chars
            n = len(text)
            j = i
            while j < n and text[j] in chars:
                j += 1
            self._asked, self._found = i, j
        return self._found


class _Walk:
    """What one reader's scan (one row and name) shares between its anchors, so the scan
    stays linear. The cookie, header and ``curl -u`` readers use it.

    For a cookie, a walk from a pair start reads the same pairs whatever anchor reached it: the line
    end, the ``final`` flag and every step after are fixed by the position alone. Each
    pair start a walk reads is kept with how the walk ended (``True``: it raised
    :class:`_Open`). A later walk that reaches one stops there, or raises, as that walk
    did; the hits after it are already in the list.

    The finders (``breaks``, ``eqs``, ``semis``, ``stops``, ``masks``, ``words``,
    ``nonblank``, ``tokens``, ``colons``, ``word_stops``), the backslash runs before a
    value end (``escapes``, :func:`_escape_end`) and the per-line
    :class:`~.checks._ValueScan` answer every "read from this anchor to a far point"
    question — the value, the cookie name, the blanks, the command words — from shared
    state, so no part of the reader is re-read once per anchor.
    """

    __slots__ = (
        "_cur_hi",
        "_cur_lo",
        "_head_lo",
        "_head_words",
        "_quoted",
        "_raw",
        "_raw_read",
        "_scan",
        "_spent",
        "breaks",
        "colons",
        "eqs",
        "escapes",
        "masks",
        "nonblank",
        "quoted",
        "semis",
        "stops",
        "text",
        "tokens",
        "walked",
        "word_stops",
        "words",
    )

    def __init__(self, text: str, low: str) -> None:
        self.text = text
        self._raw: Callable[[int], int] | None = None
        self._raw_read = False
        self.breaks = _Next(text, "\r\n")
        self.eqs = _Next(text, "=")
        self.semis = _Next(text, ";")
        self.stops = _Next(text, "".join(sorted(_COOKIE_VALUE_STOPS)))
        self.masks = _Next(text, MASK_CHARS)
        self.words = _WordNext(low, PLACEHOLDER_TRIGGER_WORDS)
        self.nonblank = _RunEnd(text, _BLANKS)
        self.tokens = _RunEnd(text, _TOKEN)
        self.colons = _Next(text, ":")
        self.word_stops = _Next(text, "".join(sorted(_WORD_STOPS)))
        self.quoted = {q: _Next(text, q + "\r\n") for q in _QUOTES}
        self.escapes: dict[int, int] = {}
        self.walked: dict[int, bool] = {}
        self._scan: _ValueScan | None = None
        self._spent = 0
        self._cur_lo = 0
        self._cur_hi = -1
        self._head_lo = -1
        self._head_words: list[tuple[int, int]] = []
        self._quoted: tuple[list[int], list[int]] = ([], [])

    def _enter(self, pos: int) -> None:
        """Make the value's own line current. Lines are entered in rising order and never
        revisited, so the span is recomputed only on crossing into a new line: the forward
        end comes from the amortized ``breaks`` finder, and the backward line-start search is
        bounded below by the previous line's end, so each character is read at most once."""
        if not self._cur_lo <= pos < self._cur_hi:
            text = self.text
            # The previous line's end bounds the backward search only when *pos* is past it,
            # so a question out of line order still gets its own line start.
            lower = self._cur_hi if 0 < self._cur_hi <= pos else 0
            self._cur_lo = max(text.rfind("\n", lower, pos), text.rfind("\r", lower, pos)) + 1
            self._cur_hi = self.breaks(pos)
            self._scan = None
            self._spent = 0

    def _line_scan(self) -> _ValueScan:
        """The current line's scan, built once and shared across its anchors (a cookie value
        or name never crosses a line break). Only the current line's scan is kept, so memory
        stays bounded by the longest line."""
        if self._scan is None:
            self._scan = _ValueScan(self.text[self._cur_lo : self._cur_hi])
        return self._scan

    def raw_gap(self, start: int, end: int) -> int:
        """``end - start`` in the raw text the look-behind keeps, for either reading. The
        view-to-raw mapping (:data:`RAW_OFFSETS`) is matched to this walk's text once.
        *start* is mapped from the character before it: a view offset at a removed run
        maps after that run, so a run right after a name would go uncounted."""
        if not self._raw_read:
            self._raw_read = True
            raw = RAW_OFFSETS.get()
            self._raw = raw[1] if raw is not None and raw[0] == self.text else None
        if self._raw is None:
            return end - start
        raw_start = self._raw(start - 1) + 1 if start > 0 else self._raw(start)
        return self._raw(end) - raw_start

    def after_name(self, end: int) -> int | None:
        """:func:`_after_name` for the cookie path, with the two blank skips bounded by the
        shared ``nonblank`` finder so ``name:`` + a long blank run repeated stays linear."""
        text = self.text
        i = end
        if i < len(text) and text[i] in _QUOTES:
            i += 1
        i = self.nonblank(i)
        if i >= len(text) or text[i] not in ":=":
            return None
        i = self.nonblank(i + 1)
        if i < len(text) and text[i] in _QUOTES:
            i += 1
        return i

    def session(self, i: int, eq: int) -> bool:
        """``session_name(text[i:eq].strip())``. A short name is read whole. A long one goes
        to the full ``session_name`` too (``O(name)`` once, what the pre-change code cost for
        one anchor) under the same per-line budget as :meth:`classify`: only when overlapping
        anchors re-read the same far name past the budget is the line scan built and the name
        answered from it. A scan already built for this line is used straight away."""
        if eq - i <= _NAME_DIRECT_MAX:
            return session_name(self.text[i:eq].strip())
        self._enter(i)
        if self._scan is not None:
            return self._scan.session_name_at(i - self._cur_lo, eq - self._cur_lo)
        self._spent += eq - i
        if self._spent <= 2 * (self._cur_hi - self._cur_lo):
            return session_name(self.text[i:eq].strip())
        return self._line_scan().session_name_at(i - self._cur_lo, eq - self._cur_lo)

    def classify(self, vs: int, ve: int) -> bool:
        """``is_placeholder(text[vs:ve])`` for a long value that holds a mask or placeholder
        feature.

        Values go to the full :func:`~.checks.is_placeholder` (``O(value)`` each, what the
        pre-change code cost) until the total value length checked on the current line passes
        twice the line's length. Values that do not overlap sum to at most the line's length,
        so an ordinary line never builds a scan and matches the old cost. Only overlapping
        values (the same stretch read again from a later anchor, the quadratic shape) push
        past the budget; by then the work spent is already ``O(line)``, so building the line
        scan once and reusing it keeps the whole line linear. A scan already built for this
        line (by a long cookie name) is used straight away."""
        self._enter(vs)
        if self._scan is not None:
            return self._scan.is_placeholder_at(vs - self._cur_lo, ve - self._cur_lo)
        self._spent += ve - vs
        if self._spent <= 2 * (self._cur_hi - self._cur_lo):
            return is_placeholder(self.text[vs:ve])
        return self._line_scan().is_placeholder_at(vs - self._cur_lo, ve - self._cur_lo)

    def runs_curl(self, at: int) -> bool:
        """Whether one of the first three words of ``text[line_start:at]`` (``|`` read as a
        blank) is ``curl`` or ends in ``/curl``, where ``line_start`` follows the last line
        break before *at*, or whether *at* lies in a string of that line that starts with
        ``curl`` (:func:`_quoted_curls`).

        Those words are the line's own first three words, the last one cut at *at*: a blank
        or ``|`` splits the head exactly where it splits the whole line. So the line's first
        three word spans are found once per line (one ``split``), and each anchor reads at
        most three spans instead of slicing and splitting its whole head."""
        self._enter(at)
        lo = self._cur_lo
        if self._head_lo != lo:
            line = self.text[lo : self._cur_hi].replace("|", " ")
            spans: list[tuple[int, int]] = []
            p = 0
            for word in line.split(None, 3)[:3]:
                # A word holds no blank and only blanks come before it, so its first match
                # at or after the previous word's end is where it starts.
                p = line.find(word, p)
                spans.append((lo + p, lo + p + len(word)))
                p += len(word)
            self._head_lo, self._head_words = lo, spans
            self._quoted = _quoted_curls(line)
        text = self.text
        for ws, we in self._head_words:
            if ws >= at:
                break
            e = min(we, at)
            if (e - ws == 4 and text.startswith("curl", ws)) or (
                e - ws >= 5 and text.startswith("/curl", e - 5)
            ):
                return True
        starts, ends = self._quoted
        k = bisect.bisect_left(starts, at - lo)
        return k > 0 and ends[k - 1] > at - lo


def _quoted_curls(line: str) -> tuple[list[int], list[int]]:
    """Where the strings of *line* that start with ``curl`` and a blank begin, in order, and
    for each the furthest end of those up to it. A string ends at its own quote with no more
    backslashes before it than its first quote has, else with the line. One pass per quote."""
    spans: list[tuple[int, int]] = []
    for quote in _QUOTES:
        if quote + "curl " not in line:
            continue
        opened: list[tuple[int, int]] = []  # (start, backslashes), backslashes rising
        at, last = line.find(quote), -1
        while at != -1:
            depth = at - (last + 1) - len(line[last + 1 : at].rstrip("\\"))
            while opened and opened[-1][1] >= depth:
                spans.append((opened.pop()[0], at))
            if line.startswith("curl ", at + 1):
                opened.append((at, depth))
            last, at = at, line.find(quote, at + 1)
        spans.extend((start, len(line)) for start, _ in opened)
    spans.sort()
    return [s for s, _ in spans], list(itertools.accumulate((e for _, e in spans), max))


def _walk_keep(text: str, start: int, end: int, row: HeaderRow, walk: _Walk) -> bool:
    """:func:`_keep` for a value with no line break in it (a cookie, header or ``curl -u``
    value), with the placeholder check bounded per anchor."""
    if any(text.startswith(tag, start) for tag in PLAN_TAGS):
        return False
    if end - start < row.min_length:
        return False
    if end - start < _SHORTCUT_MIN:
        # Short enough that the full check is cheap and bounded; the mask/word lookups it
        # would feed are not worth their per-anchor cost on a line of short cookies.
        return not is_placeholder(text[start:end])
    has_mask = walk.masks(start) < end
    has_trigger = walk.words(start) <= end
    return not cookie_value_is_placeholder(text, start, end, has_mask, has_trigger, walk.classify)


def _cookie_names(text: str, lo: int, hi: int) -> list[tuple[int, int, bool]]:
    """``(name, first pair, is_set)`` of every Cookie header name in ``text[lo:hi]``, in
    order. A ``Set-Cookie`` name counts from its ``Set-``, since the reader reads it as a
    cookie header (first pair only); *is_set* is decided here, in the reading that found
    the name. One forward pass over the line: ``O(hi - lo)``."""
    low = ascii_lower(text[lo:hi])
    names: list[tuple[int, int, bool]] = []
    at = low.find("cookie")
    while at != -1:
        pos = lo + at
        is_set = low.endswith("set-", 0, at) and (pos - 4 == lo or text[pos - 5] not in _NAME_CHARS)
        if is_set:
            pos -= 4
        if pos == lo or text[pos - 1] not in _NAME_CHARS:
            i = _after_name(text, lo + at + len("cookie"))
            if i is not None:
                names.append((pos, i, is_set))
        at = low.find("cookie", at + 1)
    return names


def _open_names(
    reading: str, lo: int, hi: int, cut: int
) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """``(cookies, set_cookies)``: ``(name, first pair)`` of each plain Cookie and each
    Set-Cookie header name one reading of ``text[lo:hi]`` finds, in line order.

    Names are read raw (``X\u200bCookie`` reads ``Cookie``) and in the reading's
    ignorable view mapped back to raw offsets (``Cook\u200bie``), each with the
    Set-Cookie decision of the pass that found it. Only a name that begins before the
    cut and whose pair list is still open where the kept text ends (where the next
    window reads on) counts: a Cookie list runs to the end of the line, a Set-Cookie
    list closes at the reading's ``;`` after its first pair. Two linear passes and one
    ``rfind``: ``O(hi - lo)``."""
    names = set(_cookie_names(reading, lo, hi))
    part = reading[lo:hi]
    if not part.isascii():
        import kiro_crew.security.redaction as redaction

        view = redaction._ignorable_view("", part, 0)[1]
        if len(view) != len(part):
            to_text = redaction._view_to_text(part)
            names.update(
                (lo + to_text(at), lo + to_text(i), is_set)
                for at, i, is_set in _cookie_names(view, 0, len(view))
            )
    # A Set-Cookie list is closed when any ``;`` follows its first pair: the last one on
    # the line answers that for every name in one search, so the call stays linear.
    last_semi = reading.rfind(";", lo, hi)
    # A name read two ways (``Set-\u200bCookie`` is ``Cookie`` raw, ``Set-Cookie`` in
    # the view) keeps the reading that masks more: a plain Cookie, from its own start
    # and first pair; it counts as begun from the earliest reading, so the cut never
    # drops the raw reading the view one overlaps. The readings of one name are keyed
    # by its separator (the last ``:`` or ``=`` before its first pair), which both
    # share whatever blanks, quotes or ignorable characters follow it.
    readings: dict[int, list[tuple[int, int, bool]]] = {}
    for at, i, is_set in names:
        sep = max(reading.rfind(":", at, i), reading.rfind("=", at, i))
        readings.setdefault(sep, []).append((at, i, is_set))
    cookies, set_cookies = [], []
    for _, found in sorted(readings.items()):
        if min(at for at, _, _ in found) >= cut:
            continue
        own = [(at, i) for at, i, is_set in found if not is_set]
        if own:
            cookies.append(min(own))
        else:
            at, i = min(at for at, _, _ in found), max(i for _, i, _ in found)
            if last_semi < i:
                set_cookies.append((at, i))
    return cookies, set_cookies


def _look_behind_names(text: str, lo: int, hi: int, cut: int) -> list[tuple[int, int]]:
    """``(name, first pair)`` of each Cookie header a look-behind keeps for
    ``text[lo:hi]`` cut at *cut*, in line order.

    Each reading of the line keeps its own names (:func:`_open_names`), since two
    readings can find a name in different places (``Set－Cookie`` is ``Cookie`` as
    written, ``Set-Cookie`` through the fold). The text as written keeps its last open
    Cookie, else its last open Set-Cookie. A line the full-width fold changes
    (``Ｃｏｏｋｉｅ：``) is read through the fold too, which keeps its last open Cookie
    and, when one opened after it, its last open Set-Cookie (the Set-Cookie reads its
    first pair, the Cookie every pair after that), else its last open Set-Cookie. A
    header both readings keep is kept once, from the earlier of their starts. At most
    two readings, each linear in the text."""
    line = text[lo:hi]
    cookies, set_cookies = _open_names(text, lo, hi, cut)
    kept = cookies[-1:] or set_cookies[-1:]
    folded = fold_wide(line)
    if folded != line:
        # The fold keeps every index, so its names and separators are in raw offsets too.
        cookies, set_cookies = _open_names(text[:lo] + folded + text[hi:], lo, hi, cut)
        kept += cookies[-1:]
        kept += [name for name in set_cookies[-1:] if not cookies or name[0] > cookies[-1][0]]
    names: list[tuple[int, int]] = []
    for at, i in sorted(kept):
        if names and at < names[-1][1]:
            # One header the two readings read apart (``Set－Cookie``): its text from the
            # earlier start holds both names, each followed by its own first pair.
            names[-1] = (names[-1][0], max(names[-1][1], i))
        else:
            names.append((at, i))
    return names


def _tail_from(text: str, start: int) -> str:
    """``text[start:]``, from the start of the header-name run *start* cuts into, so
    the first kept word is the whole name the whole text reads there (``Set-Cookie``,
    ``MyCookie`` and ``X-Api-Key`` stay themselves). No stand-in character there: any
    one left in front of a cut suffix of a hyphenated table name reads as a longer
    name. The run is read through the full-width fold (``１C|ookie``, ``ＸＣ|ｏｏｋｉｅ``),
    so the tail keeps every character the fold joins to the name and the fold finds no
    name at the cut that the whole text's does not. The move is bounded by the longest
    header name the table reads. A run longer than that cannot be a table name in full,
    so only a suffix of it could anchor: it is cut where it is, behind a stand-in for
    the character before the cut so that suffix stays the tail of a longer name, as in
    the whole text. The stand-in reads as that character does in each reading: ``-``
    after ``-`` and ``_`` after any other ASCII name character, ``－`` after ``－`` and
    ``＿`` after any other character only the fold reads as a name character. Every
    table name fits the bound, so no cut suffix of a run that is one ever takes the
    stand-in."""
    if 0 < start and fold_wide(text[start - 1]) in _NAME_CHARS:
        # On ASCII text the fold changes no character: this is the ASCII walk.
        back = start
        limit = max(0, start - _header_name_max())
        while back > limit and fold_wide(text[back - 1]) in _NAME_CHARS:
            back -= 1
        if back == 0 or fold_wide(text[back - 1]) not in _NAME_CHARS:
            return text[back:]
        before = text[start - 1]
        if before.isascii():
            return ("-" if before == "-" else "_") + text[start:]
        return ("\uff0d" if fold_wide(before) == "-" else "\uff3f") + text[start:]
    return text[start:]


@functools.cache
def _header_name_max() -> int:
    """The longest name a header row of the table reads."""
    from .table import TABLE

    return max(len(name) for row in TABLE.headers for name in row.names)


def _skippable(ch: str) -> bool:
    """A blank or default-ignorable character: the look-behind reads past both."""
    return ch in _BLANKS or ord(ch) in DEFAULT_IGNORABLE


def _kept_name(text: str, at: int, i: int, line_start: int) -> str:
    """The Cookie name at *at* with its quotes and separator up to its first pair *i*,
    without their blanks or ignorable characters: a bounded prefix that reads the same
    way, raw and in the ignorable view. A character before it that only the fold reads
    as a name character (``１Cookie``) stays in front: each reading then finds the name
    where the whole text does."""
    kept = "".join(ch for ch in text[at:i] if not _skippable(ch))
    before = text[at - 1] if at > line_start else ""
    if before and before not in _NAME_CHARS and fold_wide(before) in _NAME_CHARS:
        kept = before + kept
    return kept


def cookie_look_behind(text: str, keep: int) -> str:
    """A stream's look-behind: the last *keep* characters of the raw *text* it has let
    go, except that while a Cookie header line is still running, the names and
    separators its readings read on from are kept in front of them. A later pair is then
    read from those names as the whole text reads it, without the stream holding the
    line, so each feed reads only new text.

    A line holding a backslash is read as its JSON strings decode
    (:func:`.readings.json_reading`), as the whole text reads it: a Cookie line after an
    escaped line break keeps its names, and the cut moves back to the start of the
    escape it falls in, so the tail holds each escape whole."""
    n = len(text)
    if n <= keep:
        return text
    cut = n - keep
    line_start = max(text.rfind("\n"), text.rfind("\r")) + 1
    # Each kept name by its offset: where its first pair starts and the name as kept.
    found: dict[int, tuple[int, str]] = {}
    if line_start < cut:
        for at, i in _look_behind_names(text, line_start, n, cut):
            found[at] = (i, _kept_name(text, at, i, line_start))
    if text.find("\\", line_start) != -1:
        view, to_text, struck = json_reading(text)

        def raw(v: int) -> int:
            return n if v == len(view) else struck.get(to_text(v), to_text(v))

        # Back to the start of a backslash run the cut falls in, then of the escape it
        # falls in or right after (whose letter would glue to a name), so the tail holds
        # each escape whole and counts the run as the whole text does.
        v = (
            bisect.bisect_right(
                range(len(view) + 1), run_start(text, cut, "\\", BACKSLASHES_MAX + 1), key=raw
            )
            - 1
        )
        v -= 0 < v and text[raw(v - 1) : raw(v)] != view[v - 1]
        cut = raw(v)
        start = max(view.rfind("\n"), view.rfind("\r")) + 1
        if view != text and start < v:
            for at, i in _look_behind_names(view, start, len(view), v):
                # The escape the view reads as the line break before the name stays in
                # front of it, so each reading of the next window finds the name where
                # the whole text does.
                lead = text[raw(at - 1) : raw(at)] if at else ""
                lead = lead if lead != view[at - 1 : at] else ""
                got = found.get(raw(at))
                if got is None or got[0] < raw(i):
                    found[raw(at)] = (raw(i), lead + _kept_name(view, at, i, start))
    if not found:
        return _tail_from(text, cut)
    names = sorted(found.items())
    # Every kept name but the last closes on a placeholder pair (``_=``), so each
    # reading reads the tail's pairs on from every name it keeps.
    prefix = "".join(kept + "_=" for _, (_, kept) in names[:-1])
    i, kept = names[-1][1]
    prefix += kept
    # The raw tail stays whole, so every other unit keeps the look-behind it had. A
    # tail that starts inside a pair is read as the value of a placeholder pair (``_=``)
    # up to the next separator, never as a cookie name; a pair a later window can still
    # decide is held whole past the look-behind (a running name or value is held from its pair start). A tail that starts at
    # the first pair follows the bare name and separator, so that pair is read as is.
    start = max(i, cut)
    if start > i:
        # The placeholder names where the cut fell. Inside a value, ``_=`` makes the
        # tail that value. Between pairs (only blanks back to a ``;`` or ``；``), ``_=``
        # and that separator as written, so each reading reads the next pair as the
        # whole text does. Inside a name it cannot fall: an open pair is held
        # whole from its pair start (``_held``), so the cut stays before its name. The
        # back-scan reads the blanks to the separator, never to a budget: *text* is the
        # look-behind plus the text just let go, so it stays linear.
        j = start
        while j > i and _skippable(text[j - 1]):
            j -= 1
        between = j > i and fold_wide(text[j - 1]) == ";"
        prefix += ("_=" + text[j - 1]) if between else "_="
    # The raw tail keeps the full *keep* budget: the bounded prefix rides in front of
    # it, so every other anchor (an ``Authorization`` label) keeps the look-behind it
    # has without a Cookie line.
    return prefix + _tail_from(text, start)


def _cookies(text: str, at: int, name: str, row: HeaderRow, final: bool, walk: _Walk) -> list[Hit]:
    i = walk.after_name(at + len(name))
    if i is None:
        # The window ends between the name and its separator: the separator still
        # decides whether the line is a Cookie header, so the name is held, bounded by
        # :func:`_separator_max`; past it the rest of the line is masked (fail closed).
        end = at + len(name)
        k = end + 1 if end < len(text) and text[end] in _QUOTES else end
        if final:
            return []
        n = len(text)
        # The bound is counted in raw offsets, ignorable runs included: the look-behind
        # keeps raw text, so a gap the ignorable view reads as short can still carry the
        # name out of it. The as-written reading skips the runs here; the view reading
        # maps its offsets back (``_Walk.raw_gap``).
        j = _separator_gap_end(text, k, walk, k == end)
        if j == n:
            # A view that ends at the name (the rest was removed as ignorable runs) is
            # held: its masked rest would start after those runs.
            if end == n or walk.raw_gap(end, n) <= _separator_max():
                raise _Open
            return [Hit(end, n, row.id, row.tier, "cookie", "known_key", tail=TAIL_LINE)]
        if (
            j > walk.nonblank(k)
            and text[j] in ":="
            and walk.breaks(j) == n
            and walk.raw_gap(end, j) > _separator_max()
        ):
            # The separator came past the bound across ignorable runs, line still open:
            # held from the name up to ``_HOLD_MAX``, then masked from its end.
            if n - at <= _HOLD_MAX:
                raise _Open
            return [Hit(end, n, row.id, row.tier, "cookie", "known_key", tail=TAIL_LINE)]
        return []
    n = len(text)
    line_end = walk.breaks(i)
    end = at + len(name)
    k = end + 1 if end < n and text[end] in _QUOTES else end
    if not final and line_end == n and walk.raw_gap(end, walk.nonblank(k)) > _separator_max():
        # The separator arrived past the bound while the line is still open: the
        # look-behind could not carry the name to the line's later pairs, so the line
        # is held from the name, bounded by ``_HOLD_MAX``; past it the rest of the line
        # is masked from the name's end (fail closed).
        if n - at <= _HOLD_MAX:
            raise _Open
        return [Hit(end, n, row.id, row.tier, "cookie", "known_key", tail=TAIL_LINE)]
    hits: list[Hit] = []
    first_only = name == "set-cookie"
    seen: list[int] = []
    try:
        while i < line_end:
            if not first_only:
                if i in walk.walked:
                    if walk.walked[i]:
                        raise _Open
                    break
                seen.append(i)
            eq = walk.eqs(i)
            if eq >= line_end:
                if line_end == n and not final:
                    # A pair whose name is still running at the end of the window is
                    # held whole from its start, as a running value is (``_held``, the
                    # same 4 KiB bound, fail closed past it), so the stream's
                    # look-behind never cuts inside a name the whole text reads as one.
                    hits.append(_held(text, i, n, row, "cookie"))
                elif line_end - i >= _HOLD_MAX:
                    # The whole text applies the same bound: a pair name that runs
                    # past it is masked to the end of its line, as the stream masks
                    # it, so both read the line alike.
                    hits.append(Hit(i, line_end, row.id, row.tier, "cookie", "known_key"))
                break
            if eq - i >= _HOLD_MAX:
                # A pair name whose ``=`` arrives only past the bound: the stream had
                # already masked it to the end of its line, so the whole text does too.
                # On a line still open in a stream window the hit drops the rest of
                # the line (``_held``), so the stream never holds it without bound.
                if line_end == n and not final:
                    hits.append(_held(text, i, n, row, "cookie"))
                else:
                    hits.append(Hit(i, line_end, row.id, row.tier, "cookie", "known_key"))
                break
            vs = eq + 1
            ve = walk.stops(vs)
            if ve == n and not (final or line_end < n):
                hits.append(_held(text, vs, ve, row, "cookie"))
                break
            if walk.session(i, eq) and _walk_keep(text, vs, ve, row, walk):
                # Decided from its name: the anchor keeps that name buffered with the
                # value, so the look-behind never cuts inside it.
                mask_end = _escape_end(text, vs, ve, walk.escapes)
                hits.append(Hit(vs, mask_end, row.id, row.tier, "cookie", "known_key", anchor=i))
            if first_only:
                break
            semi = walk.semis(ve)
            if semi >= line_end:
                break
            i = walk.nonblank(semi + 1)
    except _Open:
        walk.walked.update(dict.fromkeys(seen, True))
        raise
    walk.walked.update(dict.fromkeys(seen, False))
    return hits


def _curl_user(text: str, at: int, row: HeaderRow, final: bool, walk: _Walk) -> Hit | None:
    """``curl ... -u user:password``: the flag at *at* follows ``curl`` on its line."""
    if not walk.runs_curl(at):
        return None
    flag_end = at + (2 if text.startswith("-u", at) else len("--user"))
    if flag_end < len(text) and text[flag_end] == "=":
        i = flag_end + 1
    else:
        i = _skip(text, flag_end, _BLANKS)
        if i == flag_end:
            return None
    quote = text[i] if i < len(text) and text[i] in _QUOTES else ""
    if quote:
        i += 1
    # Stops: the closing quote or a line break, else a blank or a quote. On ``-u=-u=…``
    # every anchor's value runs to the same far stop, so the shared finders read it once.
    end = (walk.quoted[quote] if quote else walk.word_stops)(i)
    colon = walk.colons(i)
    if end == len(text) and not final:
        start = colon + 1 if colon < end else i
        return _held(text, start, end, row, "curl_user")
    if colon >= end or not _walk_keep(text, colon + 1, end, row, walk):
        return None
    if not quote:
        end = _escape_end(text, colon + 1, end, walk.escapes)
    return Hit(colon + 1, end, row.id, row.tier, "curl_user", "known_key")


def _command_words(text: str, at: int) -> list[str]:
    """The words of the shell command before *at* (module docstring)."""
    lo = max(0, at - _LINE_MAX)
    start = max(text.rfind(ch, lo, at) for ch in _COMMAND_STOPS) + 1
    return text[max(start, lo) : at].split()


def _runs(words: list[str], names: tuple[str, ...]) -> bool:
    return any(w.rsplit("/", 1)[-1] in names for w in words)


def _word_value(text: str, i: int, row: HeaderRow, final: bool, detector: str) -> Hit | None:
    """The word at *i*, or the text inside the quotes there, as a Secret hit."""
    if i >= len(text):
        if not final:
            raise _Open
        return None
    if text[i] not in _QUOTES:
        end = _value(text, i, _WORD_STOPS)
        found = _word_hit(text, i, end, row, final, detector)
        if found is not None and (kept := _escape_end(text, i, end)) != end:
            found = replace(found, end=kept)
        return found
    # The full-width pass closes the value at its opening quote as written first
    # (``"ab＂cd"``), then, if that value is not kept, at the first quote it folds to.
    written = _WRITTEN.get()
    sources = (written[1], text) if written is not None and written[0] is text else (text,)
    for end in dict.fromkeys(_value(s, i + 1, frozenset(s[i] + "\r\n")) for s in sources):
        found = _word_hit(text, i + 1, end, row, final, detector)
        if found is not None:
            return found
    return None


def _word_hit(
    text: str, i: int, end: int, row: HeaderRow, final: bool, detector: str
) -> Hit | None:
    """``text[i:end]`` as a Secret hit, held while it runs to the end of the window."""
    if end == len(text) and not final:
        return _held(text, i, end, row, detector)
    if not _keep(text, i, end, row) or reads_as_words(text[i:end]):
        return None
    return Hit(i, end, row.id, row.tier, detector, "known_key")


def _flag(text: str, at: int, flags: tuple[str, ...], final: bool) -> str | None:
    """The flag of *flags* at *at* (case as written), and the text after it is there."""
    for flag in flags:
        if text.startswith(flag, at):
            if at + len(flag) >= len(text):
                if not final:
                    raise _Open
                return None
            return flag
    return None


def _mysql_password(text: str, at: int, row: HeaderRow, final: bool) -> Hit | None:
    """``mysql ... -p<password>`` or ``--password=<password>`` (module docstring)."""
    flag = _flag(text, at, _MYSQL_FLAGS, final)
    if flag is None:
        return None
    i = at + len(flag)
    if text[i] in _SPACE or not _runs(_command_words(text, at), row.names):
        return None
    return _word_value(text, i, row, final, "cli_password")


def _docker_login(text: str, at: int, row: HeaderRow, final: bool) -> Hit | None:
    """``docker login ... -p <password>`` or ``--password <password>`` (also ``=``)."""
    flag = _flag(text, at, _DOCKER_FLAGS, final)
    if flag is None:
        return None
    i = at + len(flag)
    if text[i] == "=":
        i += 1
    elif text[i] in _ASCII_BLANKS:
        i = _skip(text, i, _ASCII_BLANKS)
    elif flag != "-p":
        return None  # a longer flag (``--password-stdin``)
    words = _command_words(text, at)
    if _DOCKER_SUBCOMMAND not in words or not _runs(words, row.names):
        return None
    if i < len(text) and text[i] in _SPACE:
        return None
    return _word_value(text, i, row, final, "cli_password")


def _netrc_entry(text: str, at: int) -> bool:
    """Whether the tokens before *at* are a ``.netrc`` entry's (module docstring)."""
    tokens = text[max(0, at - _LINE_MAX) : at].split()[-_NETRC_TOKENS:]
    k = len(tokens)
    while k > 0:
        if tokens[k - 1] == _NETRC_DEFAULT:
            return True
        if k < 2:
            return False
        keyword = tokens[k - 2]
        if keyword == _NETRC_ENTRY:
            return True
        if keyword not in _NETRC_PAIRS:
            return False
        k -= 2
    return False


def _netrc(text: str, at: int, row: HeaderRow, final: bool) -> Hit | None:
    """``password <value>`` in a ``.netrc`` entry (module docstring)."""
    if not text.startswith(_NETRC_KEYWORD, at) or (at > 0 and text[at - 1] not in _SPACE):
        return None
    i = at + len(_NETRC_KEYWORD)
    if i >= len(text):
        if not final:
            raise _Open
        return None
    if text[i] not in _ASCII_BLANKS:
        return None
    i = _skip(text, i, _ASCII_BLANKS)
    if not _netrc_entry(text, at):
        return None
    if i < len(text) and text[i] in _SPACE:
        return None
    return _word_value(text, i, row, final, "netrc")


_Reader = Callable[[str, int, HeaderRow, bool], "Hit | None"]
#: Readers that anchor on their own fixed literals, and those literals. ``curl_user`` also
#: anchors on its flags but shares a :class:`_Walk`, so ``detect_headers`` calls it itself.
_FIXED: dict[str, tuple[tuple[str, ...], _Reader]] = {
    "mysql_password": (_MYSQL_FLAGS, _mysql_password),
    "docker_login": (_DOCKER_FLAGS, _docker_login),
    "netrc": ((_NETRC_KEYWORD,), _netrc),
}
#: Readers that share one :class:`_Walk` between the anchors of a row's name.
_WALKED = frozenset({"header", "cookie", "curl_user"})


def detect_headers(
    text: str, rows: tuple[HeaderRow, ...], final: bool, low: str
) -> tuple[list[Hit], list[int]]:
    hits: list[Hit] = []
    opens: list[int] = []
    for row in rows:
        fixed = _FIXED.get(row.reader)
        names: tuple[str, ...]
        if row.reader == "curl_user":
            names = _CURL_FLAGS
        else:
            names = fixed[0] if fixed is not None else row.names
        for name in names:
            walk: _Walk | None = None
            at = low.find(name)
            while at != -1:
                left_ok = (
                    at == 0
                    or text[at - 1] not in _NAME_CHARS
                    or (bool(row.scheme) and text[at - 1] == "-")
                )
                try:
                    if left_ok and row.reader in _WALKED:
                        if walk is None:
                            walk = _Walk(text, low)
                        if row.reader == "cookie":
                            hits += _cookies(text, at, name, row, final, walk)
                        else:
                            found = (
                                _header(text, low, at, name, row, final, walk)
                                if row.reader == "header"
                                else _curl_user(text, at, row, final, walk)
                            )
                            if found is not None:
                                hits.append(found)
                    elif left_ok and fixed is not None:
                        found = fixed[1](text, at, row, final)
                        if found is not None:
                            hits.append(found)
                except _Open:
                    opens.append(at)
                at = low.find(name, at + 1)
    if text.isascii() or (wide := fold_wide(text)) == text:
        return hits, opens
    # A header, cookie or command line written in full-width forms
    # (``Ａｕｔｈｏｒｉｚａｔｉｏｎ：Ｂｅａｒｅｒ``, ``Cookie：``, a full-width value) is read again
    # through the fold, one index for one, as ``known_key`` reads a full-width label.
    # That read only adds hits and holds. ``curl -u`` is read as written only.
    rows = tuple(row for row in rows if row.reader != "curl_user")
    # The fold keeps every index, so a stream's view-to-raw mapping of *text* holds for it.
    raw = RAW_OFFSETS.get()
    token = RAW_OFFSETS.set((wide, raw[1])) if raw is not None and raw[0] == text else None
    written = _WRITTEN.set((wide, text))
    try:
        more, more_opens = detect_headers(wide, rows, final, ascii_lower(wide))
    finally:
        _WRITTEN.reset(written)
        if token is not None:
            RAW_OFFSETS.reset(token)
    seen = {(hit.start, hit.end) for hit in hits}
    return hits + [hit for hit in more if (hit.start, hit.end) not in seen], opens + more_opens
