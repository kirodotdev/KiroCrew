"""Detector A: known keys in parsed inputs, with a value-shape gate.

The text is lowered once (ASCII only, so indices match the original); ``str.find``
locates each spelling of a known key and the key token's own boundaries are read by set
membership. The token names a row when its normalised name EQUALS one of the row's
keys (design open question M10: equality, not suffix): ASCII case folded and ``_``,
``-``, ``.`` and blanks dropped, so ``DB_PASSWORD``, ``dbPassword`` and
``--db-password`` are one name. A name no row lists is not read.

The input the key sits in decides how the value is read:

- XML element ``<SecretAccessKey>value</SecretAccessKey>``;
- JSON / dict / object member ``"key": value``, also with escaped quotes
  (``\\"key\\": \\"value\\"``), whose value ends before the escaped closing quote;
- CLI flag ``--aws-secret-access-key value`` or ``=value``;
- assignment at a line start (an optional unified-diff marker ``+``, ``-`` or space,
  blanks, optional ``export``/``set``/``setx``/``declare`` word, YAML ``- ``, Markdown
  ``*``), separator ``=`` or ``:``; ``KEY=value`` glued after a blank, ``;``, ``&``,
  ``|``, ``(``, ``,``, a quote, ``[`` or ``{``, or after ``:`` (a log line's
  ``LEVEL:logger:`` lead), an unquoted value only, which also ends at a ``:`` (after
  PowerShell's ``$env:`` drive a quoted one too, read as after ``export``, also with up
  to :data:`LEAD_MAX` blanks on either side of the ``=``);
  ``KEY = value`` after a blank on a longer line; or, for a gate that reads a fixed
  shape (``aws_secret_40``, ``b64_run``), ``KEY: value`` or ``KEY=value`` anywhere on a
  line (a table cell ``| *SecretAccessKey:* ...``, a URL query, an HTML element's text
  ``<td>SecretAccessKey: ...``). Other assignments inside a quoted string on a longer
  line (``"x password: v"``) are not read.

The value gate then decides: ``aws_secret_40`` takes a run of exactly 40
AWS-secret-alphabet characters ending the value; ``b64_run`` takes a base64 run of at
least 100 characters (padding included); ``secret_literal`` takes a written value (the
text inside its quotes, or an unquoted word) of 6 to 512 characters that is not a
placeholder, does not read as code and does not read as words (:func:`_literal_gate`).
A JSON member's value is read to the quote that closes its string, and its length is
counted as JSON decodes it (:func:`_json_value`). While :data:`ESCAPED_QUOTES` is set, a
quoted value is read on past a quote a quoting rule escapes (:func:`_escaped_closes`),
and on a shell line it is the value its whole shell word writes (:func:`_shell_word`).
Only that run is replaced.
"""

from __future__ import annotations

import json
import unicodedata
from bisect import bisect_right
from contextvars import ContextVar

from ..shell_normalizer_walk import _SHELL_WORD_BREAK, _iter_shell_chars
from .charsets import (
    ALNUM,
    B64STD,
    DIGITS,
    KEY_CHARS,
    KEY_MAX,
    ascii_lower,
    breaks_word,
    cached,
    fold_wide,
    run_end,
    run_start,
)
from .checks import is_placeholder, reads_as_example_words
from .headers import raw_len
from .model import PLAN_TAGS, TAIL_B64RUN, Hit
from .table import TABLE, KnownKeyRow

#: Set while a cron's run text is read (``security.redact(escaped_quotes=True)``): a script or
#: command cron's output, failure reason or ``notify()`` text, or the job name and reason
#: ``cron_failure._scrubbed`` reads for a failure, auto-pause or interrupted-run notice. A
#: quoted value is then read on past a quote its own quoting escapes. Unset, a quoted value
#: ends at its first quote, except a JSON member's (:func:`_json_value`).
ESCAPED_QUOTES: ContextVar[bool] = ContextVar("kirocrew_known_key_escaped_quotes", default=False)

LEAD_MAX = 64
MAX_BLANKS = 8
SECRET_LEN = 40
SESSION_MIN = 100
# A session-token run still running after this many characters is decided a Secret
# (fail closed); the stream then discards the rest of the run.
SESSION_FAIL_CLOSED = 4096
LITERAL_MIN = 6
# An elided value (``sk-...``) is documentation only when its head is empty or is a known
# vendor stub, with at most one trailing separator (``sk-``, ``ghp_``).
_ELIDED_STUB_SEPARATORS = "-_.:/=~"
_STUB_SEPARATOR_CHARS = tuple(_ELIDED_STUB_SEPARATORS)
_ELIDED_VENDOR_PREFIXES = frozenset(
    (p[:-1] if p.endswith(_STUB_SEPARATOR_CHARS) else p).lower()
    for row in TABLE.formats
    for p in row.prefixes
    if len(p) >= 3  # a one- or two-character prefix (``M``, ``AC``, a digit) names no vendor
)
LITERAL_MAX = 512
# The most characters a JSON member's value of :data:`LITERAL_MAX` is written in, by its
# closing quote: an escaped surrogate pair is 12, and 14 in a JSON string inside a string;
# then the escape of a quote right after them.
_WRITTEN_MAX = {'"': LITERAL_MAX * 12 + 1, '\\"': LITERAL_MAX * 14 + 2}
# Besides a ``$`` that expands (:data:`_EXPANDS`), what a shell acts on outside quotes or
# inside double quotes. cmd.exe expands ``%NAME%``, so two ``%`` count when text stands between them.
_SHELL_ACTIVE = frozenset(" \t\r\n|;&<>(`")
_OPERATORS = _SHELL_ACTIVE - frozenset(" \t")
# JSON in a JSON string takes two decodings; each one reads the whole rest again.
_DECODES_MAX = 4
# An unquoted literal ends at a blank, a separator another field starts after, or a quote.
_LITERAL_STOPS = frozenset(" \t\r\n;&,\"'")
# Later on a line, other than after ``;``, it also ends at a closing bracket
# (``{user=x, password=...}``, ``(api_key=...)``).
_INLINE_STOPS = _LITERAL_STOPS | frozenset(")]}")
# Glued after a ``:``, it also ends at a ``:``, so a ``sed``/``perl`` ``s:password=.*:...:``
# body is not read as one value.
_COLON_STOPS = _INLINE_STOPS | frozenset(":")
# Glued after a ``:``, a value starting with one of these is not read: a quoted one there is
# a binding or a pattern (``:api-key="apiKey"``, ``s:token="[^"]*":...:``), ``=>`` is a
# Ruby hash key (``{:password=>pw}``) and ``=|`` ends a search's alternative
# (``grep -E 'ERROR:db:password=|ERROR:db:token='``). After PowerShell's ``$env:`` drive a
# quoted value is read as after ``export``, but not a double-quoted whole scoped variable
# (``"$env:OTHER"``), or one the drive's string closes before (:func:`_quoted_on_the_env_drive`).
_AFTER_COLON_UNREAD = frozenset(">|\"'\\")
# An unquoted value holding one of these is an expression (a call, an index, a block).
_CODE_CHARS = frozenset("()[]{}")
# An unquoted value starting with one of these is a reference or an operator, not a literal.
_CODE_HEADS = frozenset("$%@&*")
_IDENT_CHARS = frozenset(ALNUM + "_")
_DIGIT_SET = frozenset(DIGITS)
# A value that opens an armour line is a key block, whose body the armour detector reads.
_ARMOUR_HEAD = "-----"
# How an AWS SigV4 credential scope ends, plain or URL-encoded, read with its ``_``
# dropped as a renderer may (``Credential=<key ID>/<date>/<region>/s3/aws4_request``):
# a key ID, an Identifier, and the scope it signs for.
_SCOPE_TAILS = ("/aws4request", "%2faws4request")
# A type annotation names a type, and a type's name is shorter than a generated value.
_TYPE_NAME_MAX = 20
_BLANKS = " \t"
_CONT = frozenset(ALNUM + "_-.=/+~%")
_LEAD_WORDS = frozenset({"", "export", "set", "setx", "declare", "-"})
_DIFF_MARKS = frozenset("+- ")
_INLINE_BEFORE = frozenset(" \t;&|(,:'\"[{")
# Where a key a fixed-shape gate reads may start on a longer line: a URL query, a path
# segment and an HTML element's text included.
_MIDLINE_BEFORE = frozenset(" \t*|(,;?&/>")
_QUOTES = "\"'"
# A character before a key that an input shape needs as it is (a JSON quote, an XML
# tag), even in its full-width form.
_PREV_READ = frozenset(_QUOTES + "<")
# How the text around an unquoted value reads (:func:`_reads_as_code`): code that names
# variables, a file of written values, or a line-start mapping (YAML, ini).
_CODE = "code"
_LITERAL = "literal"
_YAML = "yaml"
_INI = "ini"
# An assignment later on a line (``q password=...``): code or a free-text query.
_INLINE = "inline"
# The same, glued after a ``:`` (``WARNING:root:api_key=...``).
_AFTER_COLON = "after_colon"
# A JSON / dict member's value (``"key": value``), where a backslash escapes a double quote.
_JSON = "json"
# A ``KEY=value`` or double-quoted ``KEY = "..."`` line a shell or a dotenv file reads
# (:func:`_shell_line`); a ``literal`` or ``ini`` one otherwise.
_SHELL = "shell"
# Where an unquoted value ends, by context (:func:`_literal_gate`).
_UNQUOTED_STOPS = {_INLINE: _INLINE_STOPS, _AFTER_COLON: _COLON_STOPS}


class _More(Exception):
    """The text ends before the unit is decided (non-final scans only)."""


def normalise(name: str) -> str:
    """Casefold ASCII only and drop ``_``, ``-``, ``.`` and blanks."""
    return "".join(ch for ch in ascii_lower(name) if ch not in "_-. ")


def _words(name: str) -> list[str]:
    if "_" in name:
        return [w.lower() for w in name.split("_") if w]
    words: list[str] = []
    for ch in name:
        if ch.isupper() or not words:
            words.append(ch.lower())
        else:
            words[-1] += ch
    return words


def spellings(rows: tuple[KnownKeyRow, ...]) -> tuple[str, ...]:
    """Lower-case search spellings: each key's words joined by ``_``, ``-``, ``.`` or none."""
    out: set[str] = set()
    for row in rows:
        for key in row.keys:
            words = _words(key)
            for sep in ("_", "-", ".", ""):
                out.add(sep.join(words))
    # Searching the longest first lets a shorter spelling inside it be deduplicated.
    return tuple(sorted(out, key=len, reverse=True))


_Prepared = tuple[tuple[str, ...], dict[str, KnownKeyRow]]
# Search strings and lookups depend only on the rows, so they are built once per rows
# tuple (the loaded table's, in practice), not on every call.
_PREPARED: dict[int, tuple[tuple[KnownKeyRow, ...], _Prepared]] = {}
_PREPARED_MAX = 8


def _prepared(rows: tuple[KnownKeyRow, ...]) -> _Prepared:
    got = _PREPARED.get(id(rows))
    if got is not None and got[0] is rows:
        return got[1]
    if len(_PREPARED) >= _PREPARED_MAX:
        _PREPARED.clear()
    every = spellings(rows)
    # A spelling holding another one is found by that one in the same key token.
    search = tuple(sp for sp in every if not any(o != sp and o in sp for o in every))
    known = {normalise(k): row for row in rows for k in row.keys}
    prepared: _Prepared = (search, known)
    _PREPARED[id(rows)] = (rows, prepared)
    return prepared


def gate_words(rows: tuple[KnownKeyRow, ...]) -> tuple[str, ...]:
    """Lower-case words one of which every search string holds.

    A spelling joins the key's words with one separator (or none), so each word appears
    whole in it; the longest word is the most selective test.
    """
    return tuple(sorted({max(_words(key), key=len) for row in rows for key in row.keys}))


def _wide_stop(ch: str) -> bool:
    """CJK punctuation or a CJK blank (``，`` ``。`` ``）`` ``\\u3000``) ends an unquoted
    value: category P or Z in the CJK symbols block or the full-width and half-width
    forms block. Other punctuation (``’``, ``—``, ``§``, the ellipsis) stays in it."""
    o = ord(ch)
    return (0x3000 <= o <= 0x303F or 0xFF00 <= o <= 0xFFEF) and unicodedata.category(ch)[0] in "PZ"


class _Reader:
    """*text* is the copy the readers parse for structure; *orig* is the text as
    written, which every value is read from. In the pass as written the two are one
    text and *cjk* is off; the CJK pass (:func:`detect_known_keys`) reads *text*
    through :func:`.charsets.fold_wide` (one index for one) with *cjk* on. *runs_on*
    keeps the summary of each line a shell string runs on to (:func:`_line_run`), and
    *escaped_quotes* is :data:`ESCAPED_QUOTES` when the reader was made."""

    def __init__(self, text: str, final: bool, orig: str | None = None) -> None:
        self.text = text
        self.orig = text if orig is None else orig
        self.cjk = orig is not None
        self.n = len(text)
        self.final = final
        self.runs_on: dict[_LineEntry, _LineRun] = {}
        self.escaped_quotes = ESCAPED_QUOTES.get()

    def at(self, j: int) -> str:
        if j < self.n:
            return self.text[j]
        if not self.final:
            raise _More
        return ""

    def raw(self, j: int) -> str:
        """:meth:`at` on the text as written."""
        if j < self.n:
            return self.orig[j]
        if not self.final:
            raise _More
        return ""

    def blanks(self, j: int, at_least: int = 0, limit: int = MAX_BLANKS) -> int | None:
        k = j
        while self.at(k) in _BLANKS and self.at(k) != "":
            k += 1
            if k - j > limit:
                return None
        return k if k - j >= at_least else None


def _reads_as_code(value: str, key: str, context: str) -> bool:
    """Whether an UNQUOTED value is a code expression rather than a written literal.

    A call, an index or a block (``getpass()``, ``os.environ["X"]``), a reference
    (``$X``, ``%X%``, ``@x``), a dotted name (``settings.DB_PASSWORD``), the key's own name
    (``password=password``), or, where code names a variable, a bare identifier
    (``password = user_password``, ``f(password=pw)``). A context that names no variable
    takes a bare word as written (*context* ``literal``): an UPPER-case environment key
    (``DB_PASSWORD=...``), a command-line flag (``--password``), a ``key=value`` line with
    no blank around the ``=`` (an env, ini or properties file), and a field of a
    ``;``-separated connection string. A line-start mapping takes a bare word holding a
    digit as written (*context* ``yaml``, ``password: ...``, and ``ini``,
    ``password = ...``), as does an assignment later on a line (*context* ``inline``,
    ``q password=...``, or ``after_colon``, ``WARNING:root:password=...``), and so does
    YAML a word longer than a type's name: a type annotation (``password: SecretStr``)
    names a type, which holds no digit.
    """
    if value[0] in _CODE_HEADS or any(ch in _CODE_CHARS for ch in value):
        return True
    parts = value.split(".")
    if len(parts) > 1 and all(p and set(p) <= _IDENT_CHARS and not p[0].isdigit() for p in parts):
        return True
    if normalise(value) == normalise(key):
        return True
    if context in (_LITERAL, _SHELL) or key.isupper() or key.startswith("-"):
        return False
    if context in (_YAML, _INI, _INLINE, _AFTER_COLON) and not _DIGIT_SET.isdisjoint(value):
        return False
    if context == _YAML and len(value) > _TYPE_NAME_MAX:
        return False
    return set(value) <= _IDENT_CHARS


def _closes(rd: _Reader, e: int, closer: str) -> bool:
    """Whether *closer* closes the value at *e*: a quote (``"``, ``\\"``) closes only as
    the quote that opened it was written, and a closing tag ``</key>`` on a ``<`` as
    written, the rest of it read as the key was (through the fold in the CJK pass)."""
    rest = rd.at if closer.startswith("</") else rd.raw
    return rd.raw(e) == closer[0] and all(rest(e + k) == ch for k, ch in enumerate(closer[1:], 1))


def _doubled_quote(rd: _Reader, e: int, closer: str) -> bool:
    """Whether the ``'`` that closes a single-quoted value at *e* is written twice (``''``):
    one quote inside it in YAML and PowerShell, two joined strings in Python and a shell."""
    return closer == "'" and _closes(rd, e + 1, closer)


def _reading_end(rd: _Reader, vs: int, e: int, closer: str, rule: str) -> int | None:
    """Where a quoted value from *vs*, its first *closer* at *e*, closes under one quoting
    *rule*; None when that is at *e*, or no such closer comes before the line end or
    :data:`LITERAL_MAX`. In ``"..."`` a quote after an odd run of backslashes is escaped,
    and in ``\\"...\\"`` (inside a JSON-encoded string) one after a run of 3 mod 4, an inner
    escaped quote encoded once more. In ``'...'`` a doubled ``''`` stays inside the value
    (:func:`_doubled_quote`); under ``json`` (a JSON / dict member: Python, JS) a quote
    after an odd run of backslashes is escaped first, and under ``yaml`` a backslash is
    literal."""
    k = e
    while k - vs <= LITERAL_MAX and rd.raw(k) not in ("", "\n", "\r"):
        if not _closes(rd, k, closer):
            k += 1
            continue
        if closer != "'" or rule == _JSON:
            # The backslash run before the quote: the closer's own backslash included.
            top = k if closer == '\\"' else k - 1
            b = top
            while b >= vs and rd.raw(b) == "\\":
                b -= 1
            if (top - b) % 4 == 3 if closer == '\\"' else (top - b) % 2 == 1:
                k += 1
                continue
        if _doubled_quote(rd, k, closer):
            k += 2
        else:
            return k if k != e else None
    return None


def _escaped_closes(rd: _Reader, vs: int, e: int, closer: str, context: str) -> list[int]:
    """Where a quoted value from *vs* may close past its first *closer* at *e*, furthest
    first: the close each quoting rule gives (:func:`_reading_end`), both of them read in
    each of three contexts (*context*), a JSON / dict member (``json``, also after a quoted
    YAML key), a line-start ``key:`` line (``yaml``) and a line-start shell or dotenv
    assignment (``shell``, where the ``json`` rule reads ``\\'`` as a dotenv file does).
    The ``json`` and ``yaml`` rules read ``'...'`` differently. Empty unless
    :data:`ESCAPED_QUOTES` is set, in any other context, and for ``\\"...\\"`` outside a
    member."""
    if (
        not rd.escaped_quotes
        or context not in (_JSON, _YAML, _SHELL)
        or (closer == '\\"' and context != _JSON)
    ):
        return []
    rules = (_JSON, _YAML) if closer == "'" else (_JSON,)
    ends = {_reading_end(rd, vs, e, closer, rule) for rule in rules}
    return sorted((k for k in ends if k is not None), reverse=True)


# A separator that may follow the quote a value is read on to (:func:`_ends_value`).
_CLOSE_SEPARATORS = frozenset(",;&|)]}")
# On a shell line, those and a redirection.
_SHELL_FOLLOWERS = _CLOSE_SEPARATORS | frozenset("<>")
# A redirection's operator and the blanks before its target (``>> out.log``, ``>&2``).
_REDIRECT_LEAD = frozenset("<>&| \t")


def _ends_value(rd: _Reader, k: int, closer: str, context: str) -> bool:
    """Whether the text from *k*, just after the quote a value is read on to, ends that
    value as its syntax does: up to :data:`LEAD_MAX` blanks, then the text's or the line's
    end (after ``\\"`` also an encoded ``\\n``, ``\\r`` or ``\\t``), or a ``#`` comment
    after a blank. Off a shell line one of :data:`_CLOSE_SEPARATORS` ends it too, but not
    a ``key:`` line's ``'...'``, as in YAML; on a shell line a blank or one of
    :data:`_SHELL_FOLLOWERS` ends it when the rest of the text from there closes every
    quote it opens (:func:`_rest_closes_quotes`), a ``<`` or ``>`` right after the quote
    unless the line or the text ends within :data:`LEAD_MAX` characters of it with only
    blanks and ``< > & |`` before that (``>out.log`` and ``>&2`` do not). Otherwise
    (``a="b"``) the value is read to its first quote instead."""
    j = k
    while rd.raw(j) in (" ", "\t") and j - k < LEAD_MAX:
        j += 1
    ch = rd.raw(j)
    if ch in ("", "\r", "\n") or (j > k and ch == "#"):
        return True
    if closer == '\\"' and ch == "\\" and rd.raw(j + 1) in ("n", "r", "t"):
        return True
    if context == _SHELL:
        if j == k and ch in ("<", ">"):
            t = j
            while rd.raw(t) in _REDIRECT_LEAD and t - j < LEAD_MAX:
                t += 1
            if rd.raw(t) in ("", "\n", "\r"):
                return False
        return (j > k or ch in _SHELL_FOLLOWERS) and _rest_closes_quotes(rd, k, j)
    return ch in _CLOSE_SEPARATORS and not (closer == "'" and context == _YAML)


def _word_start(t: int, ch: str, active: bool, word: int) -> int:
    """Where the shell word after the step *ch* at *t* starts: past an unquoted, unescaped
    blank, line end, ``; & | ( ) < >`` or backquote (:data:`_SHELL_WORD_BREAK`), else *word*."""
    return t + 1 if active and ch in _SHELL_WORD_BREAK else word


def _rest_closes_quotes(rd: _Reader, k: int, j: int) -> bool:
    """Whether the shell text from *j*, read by the shell's quote machine
    (:func:`_iter_shell_chars`), closes every quote it opens before a line's end outside
    them, the text's end or a ``#`` comment at a word's start (:func:`_word_start`, the
    first word starting at *j*), or runs on past :data:`LITERAL_MAX` of *k*; a string
    opened at a word's start or after ``=``, or inside a word led by ``-`` (``-c'...``),
    runs on to the next line; only a string still open at that bound that ran across a
    line's end itself does not close, nor does a rest that reaches an earlier mask first.
    *j*'s own line is walked from *j*; each later line is read from its summary
    (:func:`_line_run`)."""
    text, state, spans, word = rd.orig, 0, False, j
    for t, raw, ch, active, now, ansi, trailing in _iter_shell_chars(text, 0, False, j):
        # An escaped line end is the line end its backslash stands before.
        if t - k > LITERAL_MAX or (ch in ("\n", "\r") and t + len(raw) - 1 - k > LITERAL_MAX):
            return True
        if trailing and not rd.final:
            raise _More
        if ch == "[" and text.startswith(_MASK_HEAD, t):
            # An earlier mask stands for text whose quotes are not known: not closed.
            return False
        if ch in ("\n", "\r"):
            if not (state and spans):
                return not state
            entry = (t + len(raw), state, ansi, text[word] == "-")
            break
        if now != state:
            spans = not state and (t == word or text[t - 1] == "=" or text[word] == "-")
            state = now
        elif active and ch == "#" and t == word:
            return True
        else:
            word = _word_start(t, ch, active, word)
    else:
        if rd.n - k > LITERAL_MAX:
            return True
        if not rd.final:
            raise _More
        return not state
    bound, runs = k + LITERAL_MAX, rd.runs_on
    while True:
        first, end, then = runs.get(entry) or _line_run(rd, entry)
        if bound < end:
            # The string that ran on is open at the bound unless this line closed it first.
            return first is not None and first <= bound
        if then is None:
            raise _More
        if isinstance(then, bool):
            return then
        entry = then


# A line a string runs on to: its start, quote state, ANSI flag, word led by ``-``.
_LineEntry = tuple[int, int, bool, bool]
# Its summary (:func:`_line_run`).
_LineRun = tuple[int | None, int, bool | _LineEntry | None]


def _line_run(rd: _Reader, entry: _LineEntry) -> _LineRun:
    """The summary of the line at *entry*, walked once per reader and entry by the rules of
    :func:`_rest_closes_quotes`: the offset of its first quote-state change (None when
    none), that of the last character of the step that ends the walk, and what follows
    that step: False (not closed) at an earlier mask, True at a ``#`` comment at a word's
    start, None (:class:`_More`) at a trailing escape in a non-final read; at the line's
    end True when no quote is open, the next line's entry when the open string runs on,
    else False; at the text's end, whose offset is the text's length, None in a non-final
    read, else True when no quote is open."""
    start, state, ansi, dash = entry
    text, final = rd.orig, rd.final
    first: int | None = None
    then: bool | _LineEntry | None = None
    spans, word, end = True, -1, rd.n
    for t, raw, ch, active, now, ansi, trailing in _iter_shell_chars(text, state, ansi, start):
        if trailing and not final:
            end = t
            break
        if ch == "[" and text.startswith(_MASK_HEAD, t):
            end, then = t, False
            break
        if ch in ("\n", "\r"):
            end = t + len(raw) - 1
            led = text[word] == "-" if word >= 0 else dash
            then = (end + 1, state, ansi, led) if state and spans else not state
            break
        if now != state:
            led = text[word] == "-" if word >= 0 else dash
            spans = not state and (t == word or text[t - 1] == "=" or led)
            state = now
            first = t if first is None else first
        elif active and ch == "#" and t == word:
            end, then = t, True
            break
        else:
            word = _word_start(t, ch, active, word)
    else:
        then = not state if final else None
    rd.runs_on[entry] = (first, end, then)
    return first, end, then


# The shell's own rules for the value a word writes, by quoting state (bash's manual, QUOTING
# and EXPANSION), which :func:`_shell_word` follows:
# - outside quotes a backslash writes the character after it; ``'`` opens single quotes,
#   ``"`` and ``$"`` double quotes and ``$'`` an ANSI-C string, the ``$`` writing nothing
#   (``$"..."`` is written as it is wherever no message catalog translates it, the C locale
#   included, and a translation is not in the text to mask);
# - in single quotes every character is written as it is, up to the closing ``'``;
# - in double quotes a backslash is dropped before ``$ ` " \`` and a line end and written
#   before anything else (``"a\q"`` writes ``a\q``);
# - in ``$'...'`` each escape is read with its operand (:func:`_ansi_c`);
# - outside single quotes a backquote, and a ``$`` before a name, a digit, a special
#   parameter (``@ * # ? $ ! -``), ``{``, ``(`` or ``[``, start an expansion; any other ``$``
#   is written as it is (``"ab$"``, ``'ab'$``, ``"a$'b"``).
# An expansion and a line end inside quotes are not read.

# Where a shell word ends outside quotes, besides a line's end, and what ends it too right
# after a closing quote: a list or a comment, not more of the word.
_WORD_ENDS = frozenset(" \t;&|()<>")
_QUOTE_FOLLOWERS = frozenset(",]}#")
_DQ_ESCAPES = frozenset('$`"\\\n')
_EXPANDS = _IDENT_CHARS | frozenset("@*#?$!-{([")
#: The byte each one-letter escape of ``$'...'`` writes.
_ANSI_LETTERS = {
    **dict(zip("abeEfnrtv", b"\a\b\x1b\x1b\f\n\r\t\v")),
    **{ch: ord(ch) for ch in "\\'\"?"},
}
_OCTAL = b"01234567"
_HEX = b"0123456789abcdefABCDEF"
#: How many hex digits ``\x``, ``\u`` and ``\U`` read at most.
_HEX_WIDTH = {"x": 2, "u": 4, "U": 8}


def _digits_end(raw: bytes, i: int, digits: bytes, most: int) -> int:
    """Where a run of at most *most* of *digits* from *i* in *raw* ends."""
    j = i
    while j < len(raw) and j - i < most and raw[j] in digits:
        j += 1
    return j


def _ansi_c(body: str) -> str:
    """The value bash writes for the *body* of a ``$'...'`` string, each
    escape read with its operand as bash's ``ansicstr`` reads it: ``\\a \\b \\e \\E \\f \\n
    \\r \\t \\v \\\\ \\' \\" \\?`` write one character, ``\\nnn`` the byte of one to three
    octal digits, ``\\xHH`` of one or two hex digits, ``\\uHHHH`` and ``\\UHHHHHHHH`` of up to
    four and eight the character below U+0080, ``\\cX`` the control character of ``X``
    (``\\c\\\\`` of a backslash, ``\\c?`` DEL). Before anything else, an ``x``, ``u`` or ``U``
    no hex digit follows and a ``c`` that ends the string, the backslash is written. Where the
    shell or the locale decides, the value read is the longer one, which masks rather than
    shows it: ``\\x{41}``, which only some versions read, is kept as written; a ``\\u`` or
    ``\\U`` from U+0080 up, one character in a UTF-8 locale, is read as the escape a C locale
    writes back (``\\u00E9``); and a NUL, where bash ends the string and zsh does not, is kept
    as a character."""
    raw, out, i = body.encode("utf-8", "surrogatepass"), bytearray(), 0
    while i < len(raw):
        if raw[i] != 0x5C or i + 1 == len(raw):
            out.append(raw[i])
            i += 1
            continue
        esc, op = chr(raw[i + 1]), i + 2
        end = _digits_end(raw, op, _HEX, _HEX_WIDTH.get(esc, 0))
        if esc in _ANSI_LETTERS:
            out.append(_ANSI_LETTERS[esc])
        elif raw[i + 1] in _OCTAL:
            end = _digits_end(raw, op, _OCTAL, 2)
            out.append(int(raw[op - 1 : end], 8) & 0xFF)
        elif end > op:
            code = int(raw[op:end], 16)
            if esc == "x" or code < 0x80:
                out.append(code)
            else:
                out += (b"\\u%04X" if code < 0x10000 else b"\\U%08X") % code
        elif esc == "c" and op < len(raw):
            ctrl = raw[op]
            end = op + 1 + (ctrl == 0x5C and raw[op + 1 : op + 2] == b"\\")
            out.append(0x7F if ctrl == 0x3F else ctrl & 0x1F)
        else:
            end = op
            out += raw[i:op]
        i = end
    return out.decode("utf-8", "surrogateescape")


def _shell_word(rd: _Reader, start: int) -> tuple[int, int, str] | None:
    """The shell word whose first character is at *start*, read by the shell's quote machine
    (:func:`_iter_shell_chars`) and the rules above: every quoted or bare piece up to the
    first blank, line end, CJK punctuation or blank (:func:`_wide_stop`) or ``; & | ( ) < >``
    outside quotes, or ``, ] } #`` right after a closing quote (``'ab'"'"'cd'``, ``"ab"'cd'``,
    ``'ab'cd``, ``'ab'$'cd\\'ef'``, ``ab\\'cd``, but ``"ab",user="cd"`` ends at its comma).
    Returns where the value ends (at the word's last closing quote, or its end after a bare
    piece), where the word ends, and the value it writes. None when it holds what those rules
    do not read (an expansion such as ``$X``, ``${X}``, ``$(...)``, which writes no written
    value), when it runs on past :data:`LITERAL_MAX` characters after its opening quote (the
    one after a leading ``$``) or from a bare *start*, and when the text ends inside a quote."""
    state, end, after, closed, ansi = 0, start, rd.n, -1, -1
    opens = 2 if rd.orig.startswith(("$'", '$"'), start) else int(rd.orig[start] in ("'", '"'))
    top = start + LITERAL_MAX - 1 + opens + bool(opens)
    value: list[str] = []
    for step in _iter_shell_chars(rd.orig, 0, False, start):
        ch, t = step.char, step.offset
        if state and ch in ("\n", "\r"):
            return None
        if not state and (
            ch in ("\n", "\r")
            or _wide_stop(ch)
            or (step.active and (ch in _WORD_ENDS or (t == closed and ch in _QUOTE_FOLLOWERS)))
        ):
            after = t
            break
        if t > top:
            return None
        if step.state != state:
            if ansi >= 0:
                value.append(_ansi_c(rd.orig[ansi:t]))
                ansi = -1
            elif step.state == 1 and step.ansi:
                ansi = t + 1
            if state:
                end, closed = t, t + 1
            state = step.state
        elif ansi >= 0:
            continue  # read whole at its closing quote
        elif state != 1 and ch in "$`" and len(step.text) == 1:
            nxt = rd.raw(t + 1)
            if ch == "$" and not state and nxt in ("'", '"'):
                continue  # the ``$`` that opens ``$'...'`` or ``$"..."`` writes nothing
            if ch == "`" or nxt in _EXPANDS:
                return None
            value.append(ch)
            end = end if state else t + 1
        else:
            kept = state == 2 and len(step.text) == 2 and ch not in _DQ_ESCAPES
            value.append(step.text if kept else ch)
            end = end if state else t + len(step.text)
    else:
        if not rd.final:
            raise _More
        if state:
            return None
    return end, after, "".join(value)


#: How every mask in :data:`PLAN_TAGS` starts.
_MASK_HEAD = "[REDACTED"

_JOINS = frozenset("+&|;.,<>()~{}")


def _joins_strings(piece: str, spaced: bool = False) -> bool:
    """Whether *piece*, between two quotes, is code that joins strings or a command line
    rather than part of a value (``" + pw + "``, ``\\"+pw+\\"``, ``" & echo "``): inside
    any double quotes of the code's own around it, both of its ends are a blank or one of
    ``+ & | ; . , < > ( ) ~ { }``, or with *spaced* both are blanks (``" + pw + "``)."""
    core = piece.strip('"')
    return bool(core) and all(
        c.isspace() or (c in _JOINS and not spaced) for c in (core[0], core[-1])
    )


def _literal_gate(
    rd: _Reader, vs: int, closer: str, key: str, context: str = _CODE
) -> tuple[int, int, str] | None:
    """A written credential value after a credential label (gate ``secret_literal``)."""
    text = rd.orig
    if closer:
        e = vs
        member = context == _JSON and closer in _WRITTEN_MAX
        most = _WRITTEN_MAX[closer] if member else LITERAL_MAX
        while True:
            ch = rd.raw(e)
            if ch in ("", "\n", "\r") or e - vs > most or _closes(rd, e, closer):
                break
            e += 1
        if not _closes(rd, e, closer):
            return None
        shell = rd.escaped_quotes and context == _SHELL and closer in _QUOTES
        word = _shell_value(rd, vs - 1) if shell else None
        if word is None and text.startswith(("$(", "`"), vs):
            return None
        # The value read to the furthest close the shell word (on a shell line) or a quoting
        # rule gives that ends the value as its syntax does and reads as one written value the
        # gate takes, else to the next furthest; otherwise, and always unless
        # :data:`ESCAPED_QUOTES` is set, to its first quote,
        # from where a JSON member's value is read on (:func:`_json_value`).
        for later in _escaped_closes(rd, vs, e, closer, context):
            if word is not None and word[1] >= later:
                break
            if _ends_value(rd, later + len(closer), closer, context) and _reads_on(
                text[vs:later].split(closer[-1]), context == _SHELL, closer == "'"
            ):
                found = _literal_value(rd, vs, later, closer)
                if found is not None:
                    return found
        found = word or _literal_value(rd, vs, e, closer)
        return _json_value(rd, vs, e, closer, found is not None) if member else found
    else:
        e = _unquoted_end(rd, vs, context)
        value = text[vs:e]
        if not value or _reads_as_code(value, key, context):
            return None
    return _literal_value(rd, vs, e, closer)


def _json_value(
    rd: _Reader, vs: int, e: int, closer: str, taken: bool
) -> tuple[int, int, str] | None:
    """The value of a JSON member from *vs*, its first *closer* at *e*, read to the quote
    that closes its string (:func:`_string_end`). The parts before and after the quote at *e*,
    without its escape, are judged as JSON decodes them (:func:`_decoded`). When a shell may
    run the part after (:func:`_may_run`), only the part before is a hit, if the gate takes
    it, and the quote stays escaped. Otherwise the whole value is, if the gate takes the part
    before, or both as one written value (:func:`_reads_on`). A part before that the gate
    takes as written (*taken*) stays a hit. In any other, an operator (:data:`_OPERATORS`)
    may start a command that ends after the quote, so the part after may run then too."""
    text, close, after = rd.orig, _string_end(rd, vs, closer), e + len(closer)
    run = after - 1 - vs - len(text[vs : after - 1].rstrip("\\"))
    end = after - 1 - (run % 2 if closer == '"' else run % 4 if run % 2 else 2)
    before = _decoded(text[vs:end], closer)
    hit = taken or _literal_value(rd, vs, end, closer, before) is not None
    if (
        close is None
        or close == e
        or _may_run(text[after:close])
        or (not taken and _may_run(text[vs:after], _OPERATORS))
    ):
        return (vs, end, "") if hit else None
    if hit:
        return vs, close, ""
    whole = f'{before}"{_decoded(text[after:close], closer)}'
    if _reads_on(whole.split('"'), False, False):
        return _literal_value(rd, vs, close, closer, whole)
    return None


def _string_end(rd: _Reader, vs: int, closer: str) -> int | None:
    """Where the *closer* of the JSON string from *vs* starts: a ``"`` after an even run of
    backslashes, or in ``\\"...\\"`` one after a run of 1 mod 4 (3 mod 4 is an inner quote,
    and an even run ends the string around it). None when the string is not closed on its
    line, or not within :data:`_WRITTEN_MAX`."""
    k, slashes = vs, 0
    stop = vs + _WRITTEN_MAX[closer] + len(closer)
    while k < stop and (ch := rd.raw(k)) not in ("", "\n", "\r"):
        if ch == '"':
            if closer == '"' and slashes % 2 == 0:
                return k
            if closer != '"' and slashes % 4 != 3:
                return k - 1 if slashes % 4 == 1 else None
        slashes = slashes + 1 if ch == "\\" else 0
        k += 1
    return None


def _decoded(value: str, closer: str) -> str:
    """*value* as JSON decodes it, twice in ``\\"...\\"``; as written when it is no JSON
    string."""
    decoded = value
    try:
        for _ in closer:
            decoded = json.loads(f'"{decoded}"', strict=False)
    except ValueError:
        return value
    return decoded


def _may_run(rest: str, signs: frozenset[str] = _SHELL_ACTIVE) -> bool:
    """Whether *rest*, a part of a JSON string, holds what a shell would run or read as
    another word when the JSON is written on a command line: a blank, an operator (*signs*),
    or an expansion, whose text may hold a blank (``$IFS``). The quoting around the JSON is
    not asked: a JSON string and a command line can be the same text. An escape may be one
    the shell decodes too (``$'\\n'``), so *rest* is read as written and as each decoding of
    it, where a quote no backslash escapes is one an earlier decoding wrote, so data. One that
    is no JSON, or still holds an escape after :data:`_DECODES_MAX` decodings, may run."""
    for _ in range(_DECODES_MAX + 1):
        expands = any(rest.split("%")[1:-1]) or any(p[:1] in _EXPANDS for p in rest.split("$")[1:])
        if expands or not signs.isdisjoint(rest):
            break
        if "\\" not in rest:
            return False
        *parts, last = rest.split('"')
        # A quote after an even run of backslashes is bare: escape it.
        parts = [p if (len(p) - len(p.rstrip("\\"))) % 2 else p + "\\" for p in parts]
        try:
            rest = json.loads('"' + '"'.join([*parts, last]) + '"', strict=False)
        except ValueError:
            break
    return True


def _unquoted_end(rd: _Reader, vs: int, context: str) -> int:
    """Where an unquoted value at *vs* ends as every caller reads it: at a stop of its
    *context*, CJK punctuation or a CJK blank in the CJK pass, or one character past
    :data:`LITERAL_MAX`."""
    text, n, e = rd.orig, rd.n, vs
    stops = _UNQUOTED_STOPS.get(context, _LITERAL_STOPS)
    while (
        e < n
        and text[e] not in stops
        and not (rd.cjk and _wide_stop(text[e]))
        and e - vs <= LITERAL_MAX
    ):
        e += 1
    if e == n and not rd.final:
        raise _More
    return e


def _shell_value(rd: _Reader, start: int, head: bool = False) -> tuple[int, int, str] | None:
    """The value gate on the shell word whose first character is at *start*
    (:func:`_shell_word`), masked inside the quote it opens with (``'``, ``"``, ``$'``,
    ``$"``) to its last closing quote, or its end after a bare piece, and a word that opens
    with a bare piece to its end: the text after the word ends the value as its syntax does
    (:func:`_ends_value`), and the value the word writes is 6 characters or more read the
    longest way a shell may write it (the word runs at most :data:`LITERAL_MAX` characters
    past its opening quote, or from its start when none opens it, which bounds what a UTF-8
    locale writes), reads as written (:func:`_written`) and reads as one written value split
    at that quote, one piece when none opens it (:func:`_reads_on`), where every ``$`` and
    backquote is a character the word writes. A word holding an earlier mask is not read
    again, and a rest of the line that reaches one reads as not closing its quotes
    (:func:`_rest_closes_quotes`), so redaction stays a fixed point. With *head*, a word whose rest does not end it is read as
    :func:`_literal_gate` reads a quoted value then, to its first quote: ``$'...'`` and
    ``$"..."`` to the first quote after the opening one, as written, and a word that opens
    with a bare piece and holds no quote the shell reads as one to its end."""
    word = _shell_word(rd, start)
    if word is None or _MASK_HEAD in rd.orig[start : word[1]]:
        return None
    value = word[2]
    if len(value) < LITERAL_MIN or not _written(value):
        return None
    lead = 2 if rd.orig.startswith(("$'", '$"'), start) else int(rd.orig[start] in _QUOTES)
    quote = rd.orig[start + lead - 1] if lead else ""
    if not _reads_on(value.split(quote) if quote else [value], True, quote == "'", literal=True):
        return None
    # Last: the text after the word is walked only for a value the gate takes.
    if _ends_value(rd, word[1], "", _SHELL):
        return start + lead, word[0] if lead else word[1], ""
    if not head or lead == 1:
        return None
    if lead:
        e = rd.orig.find(quote, start + 2, word[1])
        return _literal_value(rd, start + 2, e, quote) if e > 0 else None
    return (start, word[1], "") if _first_quote(rd.orig, start, word[1]) == word[1] else None


def _first_quote(text: str, i: int, end: int) -> int:
    """Where the first quote the shell reads as one lies in ``text[i:end]`` outside quotes
    (one no backslash escapes), else *end*."""
    while i < end and text[i] not in _QUOTES:
        i += 2 if text[i] == "\\" else 1
    return min(i, end)


def _written(value: str, words: bool = True) -> bool:
    """Whether the gate reads *value* as a written credential: not a placeholder, an
    elided example, a key block's armour line, words (when *words*) or an AWS credential
    scope."""
    if is_placeholder(value):
        return False
    # An elided example (``sk-...``) is read as documentation. A token cut by a log's own
    # ellipsis is still a credential and is masked.
    # Only an empty head or a known vendor stub is exempt. Any other elided value
    # (``password=hunter-...``) is a real value with its tail cut off and goes through the
    # ordinary gate below on the full value, dots included.
    if value.endswith(("...", "\u2026")):
        head = value.rstrip(".\u2026")
        if head.endswith(tuple(_ELIDED_STUB_SEPARATORS)):
            head = head[:-1]
        if not head or ascii_lower(head) in _ELIDED_VENDOR_PREFIXES:
            return False
    if value.startswith(_ARMOUR_HEAD) or (words and reads_as_example_words(value)):
        return False
    return not ascii_lower(value).replace("_", "").endswith(_SCOPE_TAILS)


def _reads_on(raw: list[str], shell: bool, single: bool, literal: bool = False) -> bool:
    """Whether a value read past an escaped quote, in *raw* pieces between its quotes,
    reads as one written value. Every piece of 4 characters or more reads as written
    (:func:`_written_piece`), read for words too unless a double quote joins two pieces
    between a letter or digit on each side (``ab\\"cd ef``), as prose never writes it; an
    apostrophe between single quotes (*single*) does (``'it'\\''s a secret'``). A value
    with no piece of :data:`LITERAL_MIN` is a template, not a secret, when it is wrapped
    in escaped quotes (``\\"%-10s\\"``, its first and last piece empty), holds a piece in
    double quotes of its own (``x'\\''"#{pw}"'\\''y``) or a piece led by ``$`` or a
    backtick (``$PW'\\''$X``), unless every ``$`` and backtick in it is one a shell wrote
    (*literal*); any other value is measured whole by
    :func:`_literal_value`. A wrapped value, or one holding a double-quoted piece, is code
    when a piece joins strings (:func:`_joins_strings`); on a shell line (*shell*) so is
    any other value whose piece has blanks at both ends (``\\" + b + \\"``)."""
    pieces = [p.strip("\\") for p in raw]
    wrapped = not (pieces[0] or pieces[-1]) or any(
        len(p) > 1 and p[0] == p[-1] == '"' for p in pieces
    )
    if (wrapped or shell) and any(_joins_strings(p, spaced=not wrapped) for p in pieces):
        return False
    cores = [_core(p) for p in pieces]
    words = single or not any(
        a[-1:].isalnum() and b[:1].isalnum() for a, b in zip(pieces, pieces[1:])
    )
    if not all(_written_piece(p, words) for p, c in zip(pieces, cores) if len(c) >= 4):
        return False
    return any(len(c) >= LITERAL_MIN for c in cores) or not (
        wrapped or (not literal and any(c.startswith(("$", "`")) for c in cores))
    )


def _core(piece: str) -> str:
    """*piece* without its blanks and any double quotes around it: what is judged and
    measured of it."""
    return piece.strip().strip('"')


def _written_piece(piece: str, words: bool) -> bool:
    """Whether a piece between the quotes of a value read past an escaped quote reads as
    written: not a placeholder, words when *words* (:func:`_written`) or a command
    substitution, also inside double quotes (``'\\''"${PW}"'\\''``), and not an earlier
    mask."""
    core = _core(piece)
    return (
        _written(core, words)
        and not core.startswith(("$(", "`"))
        and not any(tag in piece for tag in PLAN_TAGS)
    )


def _literal_value(
    rd: _Reader, vs: int, e: int, closer: str, decoded: str | None = None
) -> tuple[int, int, str] | None:
    """The value gate on ``text[vs:e]``, a value read to *e*, judged as *decoded* when given."""
    text, n = rd.orig, rd.n
    value = text[vs:e] if decoded is None else decoded
    if not LITERAL_MIN <= len(value) <= LITERAL_MAX or not _written(value):
        return None
    if any(text.startswith(tag, vs) for tag in PLAN_TAGS):
        return None  # already replaced, byte for byte: redaction is a fixed point
    if not closer and e < n and text[e] in _QUOTES and (len(value) - len(value.rstrip("\\"))) % 2:
        # The last backslash escapes the quote that closes a JSON string around the
        # value (``\"password=...\"``): it stays, so the text still parses.
        e -= 1
    return vs, e, ""


def _gate(
    rd: _Reader, vs: int, gate: str, closer: str, key: str = "", context: str = _CODE
) -> tuple[int, int, str] | None:
    text, n = rd.orig, rd.n
    if gate == "secret_literal":
        return _literal_gate(rd, vs, closer, key, context)
    if gate == "aws_secret_40":
        e = run_end(text, vs, B64STD, SECRET_LEN + 1)
        if e == n and not rd.final:
            raise _More
        if e - vs != SECRET_LEN:
            return None
        if closer:
            if not _closes(rd, e, closer):
                return None
        else:
            nxt = rd.raw(e)
            # A full stop is outside the secret's alphabet, so it ends the value: a
            # sentence's end, or a file suffix (``...=<secret>.txt``).
            if nxt == ".":
                nxt = ""
            if nxt and nxt in _CONT:
                return None
        if is_placeholder(text[vs:e]):
            return None
        return vs, e, ""
    e = run_end(text, vs, B64STD)
    if e == n and not rd.final:
        if raw_len(text, vs, e) >= SESSION_FAIL_CLOSED:
            return vs, n, TAIL_B64RUN
        raise _More
    if e - vs < SESSION_MIN:
        return None
    p = e
    while p - e < 2 and rd.raw(p) == "=":
        p += 1
    if is_placeholder(text[vs:e]):
        return None
    return vs, p, ""


#: Gates that read a value up to its closing quote.
_QUOTED_GATES = frozenset({"aws_secret_40", "secret_literal"})


def _value_after_sep(
    rd: _Reader, j: int, gate: str, key: str = "", context: str = _CODE
) -> tuple[int, int, str] | None:
    """Read an optional quote, then gate the value."""
    ch = rd.at(j)
    shell = rd.escaped_quotes and context == _SHELL and gate == "secret_literal"
    # A cron's run text reads a shell value as the word it starts, whatever opens it
    # (``$'...'``, ``$"..."``, a backslash, a bare piece; a quote in :func:`_literal_gate`),
    # unless the value keeps every caller's reading (:func:`_keeps_its_reading`), and masks
    # the furthest either reading takes, as the quoting rules do for a quoted value: a dotenv
    # line keeps the ``|`` or ``>`` that ends a shell word inside its value.
    word = _shell_value(rd, j, head=True) if shell and ch and ch not in _QUOTES else None
    if word is not None and _keeps_its_reading(rd, j, word[1], key, context):
        word = None
    found = _value_as_written(rd, j, gate, key, context)
    if word is None or found is None or (word[0] <= found[0] and found[1] <= word[1]):
        return word or found
    return min(word[0], found[0]), max(word[1], found[1]), ""


def _keeps_its_reading(rd: _Reader, j: int, end: int, key: str, context: str) -> bool:
    """Whether the value at *j*, which opens with no quote and whose shell word ends at
    *end*, keeps the reading every caller gives an unquoted value: unless it opens with
    ``$'`` or ``$"``, when its word holds no quote and no backslash (it writes itself), or
    when the value as every caller reads it holds no backslash and reads as code
    (:func:`_reads_as_code`: ``getpass()``, ``settings["demo"]``). A backslash makes the
    bracket after it a character the shell writes (``Tr0ub\\(4dor\\)9``)."""
    if rd.orig.startswith(("$'", '$"'), j):
        return False
    if not any(ch in _QUOTES + "\\" for ch in rd.orig[j:end]):
        return True
    value = rd.orig[j : _unquoted_end(rd, j, context)]
    return bool(value) and "\\" not in value and _reads_as_code(value, key, context)


def _value_as_written(
    rd: _Reader, j: int, gate: str, key: str, context: str
) -> tuple[int, int, str] | None:
    """The value after a separator as every caller reads it: an optional quote, then the gate."""
    ch = rd.at(j)
    # The value closes on its opening quote as written (``"`` on ``"``, ``＂`` on ``＂``).
    if ch and ch in _QUOTES:
        return _gate(rd, j + 1, gate, rd.raw(j) if gate in _QUOTED_GATES else "", key, context)
    if ch == "\\" and rd.at(j + 1) == '"':
        # An escaped quote closes the value too: the escape stays with it.
        closer = rd.raw(j) + rd.raw(j + 1)
        return _gate(rd, j + 2, gate, closer if gate in _QUOTED_GATES else "", key, context)
    return _gate(rd, j, gate, "", key, context)


def _lead_core(lead: str) -> str:
    return lead.strip(_BLANKS).rstrip("*").strip(_BLANKS)


def _line_lead_ok(text: str, ks: int) -> bool:
    lo = max(0, ks - LEAD_MAX)
    nl = text.rfind("\n", lo, ks)
    if nl == -1 and lo > 0:
        return False
    lead = text[nl + 1 : ks].replace("\r", "")
    if _lead_core(lead) in _LEAD_WORDS:
        return True
    # A unified-diff line marker (``+``, ``-`` or one space) before the usual lead.
    return lead[:1] in _DIFF_MARKS and _lead_core(lead[1:]) in _LEAD_WORDS


def _shell_line(text: str, ks: int) -> bool:
    """Whether the line-start key at *ks* opens a shell or dotenv assignment: the key
    starts the line, or ``export`` or ``declare`` alone leads it, after an optional
    unified-diff marker or a shell trace's ``+ ``, and the line before does not end in
    cmd.exe's ``^``, which continues a command onto this line. Not after cmd.exe's
    ``set``/``setx``, YAML's ``- ``, Markdown's ``*`` or a bare indent (an XML attribute on
    its own line). Called after :func:`_line_lead_ok`, so the line starts within
    :data:`LEAD_MAX` of *ks*."""
    nl = text.rfind("\n", max(0, ks - LEAD_MAX), ks)
    if nl > 0 and text[max(0, nl - 2) : nl].rstrip("\r").endswith("^"):
        return False
    lead = text[nl + 1 : ks].replace("\r", "")
    leads = [lead] + ([lead[1:]] if lead[:1] in _DIFF_MARKS else [])
    if lead[:1] == "+":
        leads.append(lead[1:].removeprefix(" "))
    return any(not w or w.strip(_BLANKS) in ("export", "declare") for w in leads)


def _read(rd: _Reader, ks: int, ke: int, key: str, row: KnownKeyRow) -> tuple[int, int, str] | None:
    """:func:`_read_input`, except that in the CJK pass an unquoted value that starts
    with a Han, kana or Hangul character is taken by no key: that is a sentence
    (``token：请参考文档``). A value starting with another non-ASCII character (an
    accented letter, an emoji, a full-width symbol) is read as usual."""
    found = _read_input(rd, ks, ke, key, row)
    if found is None or not rd.cjk or row.gate != "secret_literal":
        return found
    vs = found[0]
    if vs >= rd.n or not _cjk_text(rd.orig[vs]) or rd.text[vs - 1] in _QUOTES:
        return found
    return None


# Han, kana and Hangul: the scripts a CJK sentence is written in.
_CJK_TEXT_RANGES = (
    (0x4E00, 0x9FFF),
    (0x3400, 0x4DBF),
    (0xF900, 0xFAFF),
    (0x20000, 0x2FFFF),
    (0x3040, 0x30FF),
    (0x31F0, 0x31FF),
    (0xFF66, 0xFF9F),
    (0xAC00, 0xD7AF),
    (0x1100, 0x11FF),
    (0x3130, 0x318F),
)


def _cjk_text(ch: str) -> bool:
    """Whether *ch* is a Han, kana or Hangul character."""
    o = ord(ch)
    return any(lo <= o <= hi for lo, hi in _CJK_TEXT_RANGES)


def _closes_its_string(text: str, ks: int, ke: int, prev: str) -> bool:
    """Whether the quote a key is glued after is written again right after its ``=``
    (``"password=" + pw``, or ``\\"password=\\" + pw`` in JSON): that quote closes the
    string the key sits in, so no value is glued to the ``=``."""
    if prev not in _QUOTES:
        return False
    lead = text[ks - 2 : ks] if ks >= 2 and text[ks - 2] == "\\" else prev
    return text.startswith(lead, ke + 1)


def _ends_a_group_opener(text: str, ks: int) -> bool:
    """Whether the ``:`` before a key ends a regex group's opener (``(?:``, ``(?i:``, Perl's
    ``(?^:``): the key then starts the group's pattern (``(?:password=.*?|pwd=.*?)``), not a
    log line's message."""
    i = ks - 2
    while i >= 0 and (text[i] in "-^" or (text[i].isascii() and text[i].isalpha())):
        i -= 1
    return i >= 1 and text[i - 1 : i + 1] == "(?"


def _one_scoped_variable(rd: _Reader, vs: int, closer: str) -> bool:
    """Whether the value at *vs* is one whole scoped variable up to *closer* (``$env:OTHER``,
    ``$global:apiKey``), which a double-quoted string expands: nothing is written there."""
    if rd.at(vs) != "$":
        return False
    e = vs + 1
    while e - vs <= LITERAL_MAX and rd.at(e).isascii() and rd.at(e).isalpha():
        e += 1
    head = rd.at(e + 1) if e > vs + 1 and rd.at(e) == ":" else ""
    if head not in _IDENT_CHARS or head in _DIGIT_SET:
        return False
    e += 2
    while e - vs <= LITERAL_MAX and rd.at(e) in _IDENT_CHARS:
        e += 1
    return _closes(rd, e, closer)


def _on_the_env_drive(text: str, ks: int) -> bool:
    """Whether the ``:`` before the key at *ks* ends PowerShell's ``$env`` drive
    (``$Env``, ``$ENV``)."""
    return ks >= 5 and ascii_lower(text[ks - 5 : ks - 1]) == "$env"


def _quoted_on_the_env_drive(rd: _Reader, ks: int, vs: int) -> bool:
    """Whether the ``:`` before a key ends PowerShell's ``$env`` drive (``$Env``, ``$ENV``)
    and the value at *vs*, after the ``=``, opens with ``'``, ``"`` or ``\\"``
    (``$env:API_KEY='...'``), to be read as after ``export``; not when the drive's string
    closes where the value opens or right after its opening quote (``"$env:PASSWORD=" + pw``,
    ``"$env:API_KEY='" + key``), nor for a double-quoted whole scoped variable such as
    ``"$env:OTHER"``, which is not read."""
    ds = ks - 5
    if not _on_the_env_drive(rd.text, ks):
        return False
    after = rd.at(vs)
    if after == "\\" and rd.at(vs + 1) == '"':
        opener = '\\"'
    elif after in ("'", '"'):
        opener = after
    else:
        return False
    if opener != "'" and _one_scoped_variable(rd, vs + len(opener), opener):
        return False
    ends = (vs - 1, vs - 1 + len(opener))
    return not ds or not any(_closes_its_string(rd.text, ds, e, rd.text[ds - 1]) for e in ends)


def _read_input(
    rd: _Reader, ks: int, ke: int, key: str, row: KnownKeyRow
) -> tuple[int, int, str] | None:
    """The gated value span for the key token ``text[ks:ke]``, from the input it sits in."""
    j: int | None
    k: int | None
    text = rd.text
    prev = text[ks - 1] if ks > 0 else ""
    # In the CJK pass, CJK text or punctuation right before a key separates it as a
    # blank would.
    if rd.cjk and prev and prev not in _PREV_READ and breaks_word(rd.orig[ks - 1]):
        prev = " "
    nxt = rd.at(ke)
    gate = row.gate
    # XML element.
    if "xml_element" in row.inputs and prev == "<" and nxt == ">":
        close = "</" + key + ">"
        if gate == "secret_literal":
            # A written value ends at its own closing tag (``<token>`` in prose is no
            # element).
            found = _gate(rd, ke + 1, gate, close[0], key)
            if found is None or not _closes(rd, found[1], close):
                return None
            return found
        return _gate(rd, ke + 1, gate, close if gate == "aws_secret_40" else "")
    # JSON / dict member, plain or with escaped quotes.
    if "json" in row.inputs and prev and prev in _QUOTES:
        if ks >= 2 and text[ks - 2] == "\\" and nxt == "\\" and rd.at(ke + 1) == prev:
            j = ke + 2
        elif nxt == prev:
            j = ke + 1
        else:
            j = -1
        if j != -1:
            j = rd.blanks(j)
            if j is None or rd.at(j) != ":":
                return None
            j = rd.blanks(j + 1)
            if j is None:
                return None
            return _value_after_sep(rd, j, gate, key, _JSON)
    # CLI flag.
    if "cli_flag" in row.inputs and key.startswith("--"):
        if nxt == "=":
            return _value_after_sep(rd, ke + 1, gate, key)
        j = rd.blanks(ke, at_least=1)
        if j is None:
            return None
        return _value_after_sep(rd, j, gate, key)
    if "assignment" not in row.inputs:
        return None
    # Assignment at a line start.
    if _line_lead_ok(text, ks):
        j = rd.blanks(ke)
        if j is None:
            return None
        sep = rd.at(j)
        if sep not in ("=", ":") or sep == "":
            return None
        after = rd.at(j + 1)
        if after == sep or (sep == ":" and after == "/"):
            return None
        sep_at = j
        j += 1
        if sep == ":" and after == "=":
            j += 1
        k = j
        while rd.at(k) == "*" and k - j < 3:
            k += 1
        k = rd.blanks(k)
        if k is None:
            return None
        flush = sep == "=" and sep_at == ke and k == j
        if sep == ":":
            context = _YAML
        elif (flush or rd.at(k) == '"') and _shell_line(text, ks):
            context = _SHELL
        else:
            context = _LITERAL if flush else _INI
        return _value_after_sep(rd, k, gate, key, context)
    # ``KEY=value`` glued after a blank, a shell separator, a comma, a colon or an opening
    # quote or bracket. Why quotes and brackets are read:
    # docs/decisions/*-redaction-masks-assignments-after-a-quote-or-bracket.md
    if (
        prev in _INLINE_BEFORE
        and nxt == "="
        and rd.at(ke + 1) != "="
        and not (
            prev == ":"
            and (rd.at(ke + 1) in _AFTER_COLON_UNREAD or _ends_a_group_opener(text, ks))
            and not _quoted_on_the_env_drive(rd, ks, ke + 1)
        )
        and not _closes_its_string(text, ks, ke, prev)
    ):
        context = _LITERAL if prev == ";" else (_AFTER_COLON if prev == ":" else _INLINE)
        found = _value_after_sep(rd, ke + 1, gate, key, context)
        if found is not None:
            return found
        # No value glued to the ``=``: the later readers (``KEY = value``, a fixed-shape
        # ``KEY=`` mid-line) still get their turn.
    # ``$env:KEY = '...'``: blanks on either side of the drive's ``=``, each side read on its
    # own, and the quoted value then read as its glued twin (``$env:KEY='...'``) is. The drive
    # is checked first, so another ``:``-led key reads no blank (``ERROR:db:password = ...``).
    if prev == ":" and _on_the_env_drive(text, ks):
        j = rd.blanks(ke, limit=LEAD_MAX)
        k = rd.blanks(j + 1, limit=LEAD_MAX) if j is not None and rd.at(j) == "=" else None
        if k is not None and k > ke + 1 and _quoted_on_the_env_drive(rd, ks, k):
            return _value_after_sep(rd, k, gate, key, _AFTER_COLON)
    # ``aws configure set <key> <value>``: the CLI's own way to write a key.
    if prev in _BLANKS and prev and text[max(0, ks - 64) : ks].rstrip().endswith("configure set"):
        j = rd.blanks(ke, at_least=1)
        if j is not None:
            return _value_after_sep(rd, j, gate, key, _LITERAL)
    # ``KEY = value`` after a blank on a longer line (``User: password = ...``).
    if prev in _BLANKS and prev:
        j = rd.blanks(ke, at_least=1)
        if j is not None and rd.at(j) == "=" and rd.at(j + 1) not in ("=", ""):
            k = rd.blanks(j + 1, at_least=1)
            if k is not None:
                return _value_after_sep(rd, k, gate, key, _INLINE)
    # ``KEY: value`` on a longer line, for a gate whose fixed shape decides the value.
    if gate != "secret_literal" and prev and prev in _MIDLINE_BEFORE:
        j = rd.blanks(ke)
        if j is not None and rd.at(j) in (":", "=") and rd.at(j + 1) not in (":", "=", "/"):
            k = j + 1
            while rd.at(k) == "*" and k - j <= 3:
                k += 1
            k = rd.blanks(k)
            if k is not None:
                return _value_after_sep(rd, k, gate, key)
    return None


def detect_known_keys(
    text: str, rows: tuple[KnownKeyRow, ...], final: bool, low: str | None = None
) -> tuple[list[Hit], list[int]]:
    """Known-key hits and open units in *text*.

    The text is read as written first, exactly as a text with no CJK in it. A text that
    holds a full-width form, or CJK text right before a key, is then read again through
    the fold with the CJK rules (:class:`_Reader`). That pass only adds: every hit as
    written is kept, and a hit of the CJK pass is kept unless it lies inside one hit as
    written, which resolve keeps or drops alike, so the merge drops no character either
    pass reads. Resolve masks overlapping hits as their union, so a text the first pass
    masks is masked at least as far. The open units of both passes hold the stream.
    """
    if not rows:
        return [], []
    if low is None:
        low = ascii_lower(text)
    found: list[tuple[int, Hit]] = []
    opens: list[int] = []
    cjk_before = False
    if _names_a_key(low, rows):
        found, opens, cjk_before = _scan(_Reader(text, final), low, rows)
    hits = [hit for _, hit in found]
    if text.isascii():
        return hits, opens
    wide = fold_wide(text)
    if wide == text and not cjk_before:
        return hits, opens
    wide_low = ascii_lower(wide)
    if not _names_a_key(wide_low, rows):
        return hits, opens
    more, more_opens, _ = _scan(_Reader(wide, final, text), wide_low, rows)
    # Hits as written by start, with the largest end so far: a CJK hit lies inside one
    # of them exactly when some hit starting at or before it reaches its end.
    by_start = sorted(hits, key=lambda h: h.start)
    begins = [h.start for h in by_start]
    reach: list[int] = []
    for h in by_start:
        reach.append(max(reach[-1], h.end) if reach else h.end)
    added: list[Hit] = []
    for _, hit in more:
        i = bisect_right(begins, hit.start) - 1
        if i < 0 or reach[i] < hit.end:
            added.append(hit)
    return hits + added, opens + more_opens


def _names_a_key(low: str, rows: tuple[KnownKeyRow, ...]) -> bool:
    """Gate: no key word in the text means no search string can be there either."""
    return any(word in low for word in cached(rows, gate_words))


def _scan(
    rd: _Reader, low: str, rows: tuple[KnownKeyRow, ...]
) -> tuple[list[tuple[int, Hit]], list[int], bool]:
    """Each key's hit with its key start, the open units, and whether CJK text sits
    right before a key (:func:`.charsets.breaks_word`)."""
    text, final, n = rd.text, rd.final, rd.n
    search, known = _prepared(rows)
    hits: list[tuple[int, Hit]] = []
    opens: list[int] = []
    cjk_before = False
    seen: set[int] = set()
    for sp in search:
        i = low.find(sp)
        while i != -1:
            ks = run_start(text, i, KEY_CHARS, KEY_MAX + 1)
            ke = run_end(text, i + len(sp), KEY_CHARS, KEY_MAX + 1)
            cjk_before = cjk_before or (ks > 0 and breaks_word(text[ks - 1]))
            if ks in seen or ke - ks > KEY_MAX:
                i = low.find(sp, i + 1)
                continue
            if ke == n and not final:
                opens.append(max(0, ks - 2))
                i = low.find(sp, i + 1)
                continue
            seen.add(ks)
            key = text[ks:ke]
            row = known.get(normalise(key))
            if row is not None:
                try:
                    found = _read(rd, ks, ke, key, row)
                except _More:
                    opens.append(max(0, ks - 2))
                    found = None
                if found is not None:
                    vs, ve, tail = found
                    hit = Hit(vs, ve, row.id, row.tier, "known_key", "known_key", tail=tail)
                    hits.append((ks, hit))
            i = low.find(sp, i + 1)
    return hits, opens, cjk_before
