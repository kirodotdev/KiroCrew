"""Redact a support-bundle value kept under a credential name the shared table does not list.

The shared redaction reads a credential under a name its table lists, matched by
equality, and ``diagnostics._EXTRA_REDACTIONS`` adds a fixed header list. A bundle is
meant for a public issue, so :func:`redact_names` also redacts the value of:

- an ``X-...`` header whose name ends in a credential word, such as ``X-Acme-Key``;
- an ``env``, ``headers`` or ``*_headers`` (``http_headers``) object, as an MCP
  server's settings write it;
- an upper-case name with a credential suffix, such as ``ACME_CLIENT_KEY`` or
  ``_ACME_TOKEN``;
- a quoted member named ``passphrase`` or ending in ``_token``, ``_secret``,
  ``_password`` or ``_passwd``, such as ``"bot_token"`` or ``b'bot_token'``;
- the ``key=`` URL parameter after ``?``, ``&`` or ``;`` (so also after ``&amp;``,
  ``&#38;`` or ``&#x26;``), or after ``x26`` or ``u0026`` (``\\x26``, ``\\u0026``).

A quoted name is read whole, to the next quote of its kind on its line, and only its
suffix (and a header's ``X-``) is tested, so a blank or an escape in it does not hide it.
The rules then read again, taking no name that holds a quote and a separator, so a member
inside a quoted span of the other quote kind is found too. Every rule reads one separator
after its name: ``:``, ``=`` or ``=>``, also ``:=``, ``::=``, ``?=`` and ``+=`` (``==``
compares when a blank, a quote, another ``=`` or the line end follows it; after ``key`` a
bare ``=`` always sets). A quoted name may close a subscript before a separator that does
not start with ``:`` (``os.environ["ACME_TOKEN"] = ...``). A blank may be an escaped tab,
and around a quoted name's separator a line break, raw or escaped, may come, so its value
can be on the next line.
Every rule, and every rule of ``_EXTRA_REDACTIONS`` the caller passes, reads the text as
written, and all their values are replaced together.

A value starts after the separator and the blanks. After a quoted name, a value that is
one clear item is replaced alone: a string, not empty, with no quote or backslash, or a
bare number, ``null``, ``true`` or ``false`` (``None``, ``True``, ``False``). It is one
item when blanks, commas and closing brackets alone follow it to its line end (raw or
escaped) and then, past any lines of brackets and commas alone, the text ends, or the
next line that is not blank starts a log record or starts a member past its blanks and
any opening brackets. A member is a quoted name, both its quotes raw or after the same
backslashes, then blanks, a ``:`` and a blank, a raw line break, one escaped at the
quotes' depth, or the text end. Any other next line continues the item, as YAML folds a
scalar. Any item is one item too when its name, in ``"`` it does not escape, is a member
of the JSON its line holds from its first ``{`` or ``[``. After a replaced bare item, only
blanks (also escaped ones such as ``\\t``), commas, closing brackets, line breaks (raw or
escaped) and bracket-only lines stay, never a character of the item.
Any other value, under any name, is replaced to the end of its log record: up to the next
line that starts a record (:func:`starts_record`: past any colour codes, a time, a date, a
``[LEVEL]`` tag, a kiro-cli JSON event or the line of ``=`` that opens a crash report), or
to the end of the text. A value starts on a later line only after one that
:func:`opens_value` accepts: a line that ends with a separator and blanks, or holds only
blanks. After a quoted name, a replacement with no quotes of its own is written in the
name's quotes. An env or headers object is replaced from its ``{`` to its record end; one
whose ``{`` ends its line, or an empty ``{}``, is not matched.
A ``key=`` value runs to the next blank, ``"`` or escaped ``"``, or the text end, whatever
it holds.

A bare number or literal is replaced like a string: as one item when it is the whole
value, else to its record end. Every name rule keeps an earlier pass's tag and a one-line
value the shared classifier reads whole as an Identifier, such as an AWS access key ID,
except a URL (``url.structure``, ``commit.permalink``) and a Git object name
(``git.object_name``).
Inside a longer replaced value, such an Identifier that is the whole of a quoted string
stays and the parts around it are replaced, as the shared redaction never redacts one.
A rule of ``_EXTRA_REDACTIONS`` or ``key=`` keeps none of them, nor does a value that
overlaps one of their matches. The count is of the values replaced; a value that still
holds an earlier pass's tag (``Bearer [REDACTED: credential]``) is replaced but not counted.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.security.redaction_structured.table import ArmourRow

_TAG = "[REDACTED"
_REPLACEMENT = "[REDACTED]"
_QUOTES = "\"'"
_TAG_ONLY = re.compile(r"\[REDACTED[^\[\]\n]*\]")
_URL_RULES = frozenset({"url.structure", "commit.permalink"})  # whole-URL rows; see _keeps
#: A quote after 0, 1, 3 or 7 backslashes opens a string 0 to 3 serialisations deep.
_MAX_ESCAPES = 7


def _identifiers(value: str) -> list[tuple[int, int]]:
    """Where the shared classifier reads an Identifier in *value* that a name rule keeps."""
    # Deferred: the package builds its rule table on first use (see its docstring).
    from kiro_crew.security.redaction_structured import IDENTIFIER, redact
    from kiro_crew.security.redaction_structured.model import LABEL_BEATS_RULES

    # A row in LABEL_BEATS_RULES reads only an alphabet and a length, and a credential
    # label beats it; every rule here read such a label, and under one a URL is the secret.
    beaten = LABEL_BEATS_RULES | _URL_RULES
    return [
        (s, e) for s, e, rule, tier in redact(value)[1] if tier == IDENTIFIER and rule not in beaten
    ]


def _keeps(value: str) -> bool:
    """Whether a value stays as written: an empty one, an earlier pass's tag, or a
    one-line Identifier (see the module docstring)."""
    if not value or _TAG_ONLY.fullmatch(value):
        return True
    if "\n" in value:
        return False  # not one Identifier, so the classifier is not asked
    return (0, len(value)) in _identifiers(value)


class _Redactor:
    """Collects the replacements the rules find in one text, and counts them. A value may
    be added inside or across one added before: values that overlap are replaced as one."""

    def __init__(self, text: str) -> None:
        self.text = text
        #: ``(start, -end, quote, forced)``; *forced* marks a :meth:`span`.
        self._spans: list[tuple[int, int, str, bool]] = []

    def value(self, start: int, end: int, quote: str = "") -> None:
        """Replace ``text[start:end]``, inside *quote* when the value had none of its own."""
        if not _keeps(self.text[start:end]):
            self._spans.append((start, -end, quote, False))

    def span(self, start: int, end: int) -> None:
        """Replace ``text[start:end]`` whatever it holds."""
        self._spans.append((start, -end, "", True))

    def _merged(self) -> list[tuple[int, int, str, bool]]:
        merged: list[tuple[int, int, str, bool]] = []
        for start, neg_end, quote, forced in sorted(self._spans):
            if merged and start < merged[-1][1]:
                last = merged[-1]
                merged[-1] = (last[0], max(last[1], -neg_end), last[2], last[3] or forced)
                continue
            merged.append((start, -neg_end, quote, forced))
        return merged

    def _kept(self, start: int, end: int) -> list[tuple[int, int]]:
        """The Identifiers in ``text[start:end]`` that stay, each the whole of a quoted
        string. With no quote in the span, the only such string is the whole value, which
        :func:`_keeps` already read."""
        text = self.text
        if not any(q in text[start:end] for q in _QUOTES):
            return []
        kept = []
        for s, e in _identifiers(text[start:end]):
            s, e = s + start, e + start
            quote = text[s - 1] if s else ""
            if quote not in ('"', "'"):
                continue
            before = text[max(0, s - 1 - _MAX_ESCAPES) : s - 1]
            escapes = "\\" * (len(before) - len(before.rstrip("\\")))
            if text.startswith(escapes + quote, e):
                kept.append((s, e))
        return kept

    @property
    def count(self) -> int:
        return sum(_TAG not in self.text[start:end] for start, end, _, _ in self._merged())

    def result(self) -> str:
        parts: list[str] = []
        done = 0
        for start, end, quote, forced in self._merged():
            parts.append(self.text[done:start])
            # A span that a rule of _EXTRA_REDACTIONS or key= took a part of keeps nothing.
            kept = [] if forced else self._kept(start, end)
            if not kept:
                parts.append(quote + _REPLACEMENT + quote)
            at = start
            for s, e in kept:
                parts += [_REPLACEMENT] * (s > at) + [self.text[s:e]]
                at = e
            if kept and at < end:
                parts.append(_REPLACEMENT)
            done = end
        return "".join(parts) + self.text[done:]


#: A blank, or a tab escaped as a JSON string writes it (``\t``, ``\\t`` one string deeper).
_BLANK = rf"(?:[ \t]|\\{{1,{_MAX_ESCAPES}}}t)"
#: ``==`` compares when a blank, a quote, another ``=`` or the line end follows it.
_COMPARES = rf"=(?:[ \t\r\n=\"']|\\{{1,{_MAX_ESCAPES}}}[\"'nrt]|$)"
#: The one separator every rule reads after a name, so no rule misses one another reads.
_SEPARATOR = rf"(?:=>|::=|[:?+]?=(?!{_COMPARES})|:)"
#: ``"env": {...}`` / ``'headers': {...}`` / ``http_headers = {...}``.
_CONFIG_OBJECT = re.compile(
    r"(?i)(?:(?<![\w-])|(?<=\\[nrt]))(?:env|(?:\w*_)?headers)"
    rf"\\{{0,{_MAX_ESCAPES}}}[\"']?{_BLANK}*{_SEPARATOR}{_BLANK}*\{{"
    rf"(?!(?:{_BLANK}|\\{{1,{_MAX_ESCAPES}}}[nr]|\r)*(?:\}}|\n|\Z))"
)
#: A ``key`` parameter, its separator or a bare ``=`` (a URL compares nothing), and its value
#: (group ``v``), which ends at a blank, a ``"`` or the backslashes before one; an earlier
#: pass's tag in it is read whole.
_KEY_PARAM = re.compile(
    rf"(?i:(?:(?<=[?&;])|(?<=x26)|(?<=u0026))key)(?:{_SEPARATOR}|=)"
    rf"(?P<v>(?:{_TAG_ONLY.pattern}|[^\s\"\\]|(?>\\+)(?!\"))+)"
)


def _line_end(text: str, at: int) -> int:
    end = text.find("\n", at)
    return len(text) if end < 0 else end


def _json_end(text: str, at: int) -> int:
    """Where *at*'s line ends when it parses as JSON from its first ``{`` or ``[``, which
    comes before *at*; else 0."""
    start, end = text.rfind("\n", 0, at) + 1, _line_end(text, at)
    for i in (text.find(c, start, at) for c in "{["):
        try:
            if i >= 0:
                json.loads(text[i:end])
                return end
        except (ValueError, RecursionError):
            pass
    return 0


def _trimmed(text: str, at: int, end: int) -> int:
    """*end* less the whitespace before it, back to *at*."""
    return at + len(text[at:end].rstrip())


def _named(name: str, flags: int = 0) -> re.Pattern[str]:
    """*name*, its optional closing quote (group ``nq``) and a subscript's ``]`` after it
    when a separator that does not start with ``:`` follows, the separator (group ``sep``)
    and blanks around it; around a quoted name's separator, line breaks too, raw or escaped."""
    breaks = rf"(?:\s|\\{{1,{_MAX_ESCAPES}}}[nrt])*"
    gap = rf"(?(nq){breaks}|{_BLANK}*)"
    return re.compile(
        rf"{name}(?:(?P<nq>\\{{0,{_MAX_ESCAPES}}}[\"'])"
        rf"(?:{_BLANK}*\](?={breaks}(?!:){_SEPARATOR}))?)?"
        rf"{gap}(?P<sep>{_SEPARATOR}){gap}",
        flags,
    )


#: A quoted header or member name starts outside a word or after ``\n``, ``\r``, ``\t``;
#: ``b'`` may lead.
_NAME_START = r"(?:(?<![\w-])|(?<=\\[nrt]))(?:[bBrRuU]{1,2}(?=\\?[\"']))?"
#: A character of an HTTP field name (RFC 9110 ``tchar``).
_TCHAR = r"[a-z0-9!#$%&'*+.^_`|~-]"
_CREDENTIAL_WORD = "(?:auth|authorization|key|token|secret|password|signature)"
#: A character of a quoted name (group ``q``). The whole reading takes any character but
#: the closing quote. The inner reading also refuses a quote that a separator follows, so
#: it takes no name that holds a member, and finds that member on its own.
_SPAN_CHAR = r"(?:(?!(?P=q))[^\r\n])"
_NAME_CHAR = rf"(?:(?!(?P=q)|[\"']{_BLANK}*{_SEPARATOR})[^\r\n])"


def _header(name_char: str) -> re.Pattern[str]:
    """A quoted ``X-`` header name, read with *name_char*."""
    return _named(
        rf"{_NAME_START}\\?(?P<q>[\"'])x-{name_char}*?{_CREDENTIAL_WORD}(?=\\{{0,7}}(?P=q))",
        re.IGNORECASE,
    )


#: An unquoted ``X-`` header name, in tchars, read in its own pass so that a quoted name
#: holding one does not hide it. It starts where a run of tchars does, and its ``X-`` is the
#: last one after a punctuation tchar (``foo.X-Acme-Key``), taken atomically: each run is
#: read once, whatever its length.
_UNQUOTED_HEADER = _named(
    rf"(?:(?<!{_TCHAR})|(?<=\\[nrt]))(?>(?:{_TCHAR}*[!#$%&'*+.^`|~])?x-)"
    rf"{_TCHAR}*{_CREDENTIAL_WORD}(?!(?!\+=){_TCHAR})",
    re.IGNORECASE,
)


def _member(name_char: str) -> re.Pattern[str]:
    """A quoted member name read with *name_char*."""
    return _named(
        _NAME_START + rf"\\?(?P<q>[\"'])(?:passphrase|{name_char}*"
        r"_(?:secret|password|passwd|token))(?=\\{0,7}(?P=q))",
        re.IGNORECASE,
    )


_UPPER_CASE = _named(
    r"(?<![A-Z0-9_])\\?[\"']?_*[A-Z][A-Z0-9_]*"
    r"_(?:KEY|PASS|PASSWD|PASSWORD|PASSPHRASE|SECRET|TOKEN|CREDENTIALS?|AUTH)(?![A-Za-z0-9_])",
)
#: The name rules in order: the quoted names are read whole, then with the inner reading;
#: an unquoted header and an upper-case name are read once.
_NAME_RULES = (
    _header(_SPAN_CHAR),
    _UNQUOTED_HEADER,
    _UPPER_CASE,
    _member(_SPAN_CHAR),
    _header(_NAME_CHAR),
    _member(_NAME_CHAR),
)


#: A member: a quoted name, both its quotes raw or after the same backslashes (groups
#: ``mb`` and ``mq``), blanks, a ``:``, then a blank, a raw line break, one escaped at
#: the quotes' depth, or the text end. The name holds no quote or backslash, so its run
#: stops at the first.
_MEMBER_START = (
    rf"(?P<mb>\\{{0,{_MAX_ESCAPES}}})(?P<mq>[\"'])[^\"'\\\r\n]*(?P=mb)(?P=mq){_BLANK}*:"
    rf"(?:[ \t\r\n]|(?P=mb)(?<=\\)[nrt]|\Z)"
)
_BREAK = rf"(?:\r\n?|\n|\\{{1,{_MAX_ESCAPES}}}[nr])"
_INDENT = rf"(?:[^\S\r\n]|\\{{1,{_MAX_ESCAPES}}}t)*"
#: Line breaks, raw or escaped, and the blanks that lead the lines after them.
_LINE_BREAKS = rf"(?>(?:{_BREAK}{_INDENT})+)"
#: A line of brackets and commas alone, from its first one to its line end.
_BRACKET_LINE = rf"[\[{{,)\]}}](?:{_BLANK}|[\[{{,)\]}}])*(?=[\r\n]|\\{{1,{_MAX_ESCAPES}}}[nr]|\Z)"
#: What may follow an item that is the whole value: blanks, commas and closing brackets to
#: its line end, then lines of brackets and commas alone, then the text end, a line that
#: starts a member past any opening brackets, or one after a raw line break (group
#: ``line``) that starts a log record. Any other next line continues the item.
_ITEM_END = re.compile(
    rf"(?:{_BLANK}|[,)\]}}])*(?>(?:{_LINE_BREAKS}{_BRACKET_LINE})*)"
    rf"(?:\Z|{_LINE_BREAKS}(?:\Z|(?>[\[{{]*){_MEMBER_START}|(?<=\n)(?P<line>)))"
)
#: One clear item: a string with no quote or backslash in it (group ``s``), or a bare
#: number, ``null``, ``true`` or ``false``, also Python's ``None``, ``True`` or ``False``
#: (group ``b``).
_CLEAR = re.compile(
    r"(?P<q>\\*[\"'])(?P<s>[^\"'\\\r\n]*)(?P=q)"
    r"|(?P<b>-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|False|None|True|false|null|true)"
)
#: Colour codes at a line's start, with their ESC or without it (the scrub removes it).
_COLOUR = re.compile(r"^(?:\x1b?\[[0-9;]*m)+")
#: A gateway.log time of day, a kiro-chat.log ``[LEVEL]`` tag, or the line of 72 ``=``
#: that opens a crash.log report.
_RECORD_LEAD = re.compile(r"\d{2}:\d{2}:\d{2}[ \t,.]|\[[A-Z]+\] |={72}\r?\Z")


def starts_record(line: str) -> bool:
    """Whether *line*, one line of a log with or without its ``\\n``, starts a log record."""
    # Imported here: diagnostics imports this module.
    from kiro_crew.diagnostics import _record_timestamp

    line = _COLOUR.sub("", line.removesuffix("\n"), count=1)
    return bool(_RECORD_LEAD.match(line)) or _record_timestamp(line) is not None


def _record_end(text: str, at: int) -> int:
    """The line break before the next line that starts a log record, or the text end."""
    end = _line_end(text, at)
    while end < len(text):
        after = _line_end(text, end + 1)
        if starts_record(text[end + 1 : after]):
            break
        end = after
    return end


#: A line's blanks, raw or escaped, read from its end.
_TRAILING_BLANKS = re.compile(rf"(?>(?:\s|[nrt]\\{{1,{_MAX_ESCAPES}}}(?!\\))*)")
#: What a cut leaves at a line's start of an escaped blank, of ``=>`` or of a character, read
#: from its end.
_SPLIT_START = re.compile(r"[nrt]\\*|>|\ufffd+")
#: A line, its trailing blanks left off, that ends with a separator.
_ENDS_IN_SEPARATOR = re.compile(rf"(?:{_SEPARATOR})\Z")


def opens_value(line: str, cut: bool = False) -> bool:
    """Whether a value may start after *line*: it ends with ``:``, ``=`` or ``=>`` and
    blanks, raw or escaped, or it holds only blanks, so where a name on it ends is unknown.
    With *cut* its start is lost, so blanks after what a cut may have split (an ``n``, ``r``
    or ``t`` after backslashes alone, a ``>`` alone or replacement characters alone) are not
    judged either."""
    rev = line[::-1]
    blanks = _TRAILING_BLANKS.match(rev)
    at = blanks.end() if blanks else 0
    return (
        at == len(rev)
        or _ENDS_IN_SEPARATOR.search(line, 0, len(line) - at) is not None
        or (cut and _SPLIT_START.fullmatch(rev, at) is not None)
    )


def _marker(lead: str, row: ArmourRow) -> str:
    kind = f"[{re.escape(row.type_chars)}]{{0,{row.type_max}}}" if row.type_max else ""
    return re.escape(lead) + kind + re.escape(row.suffix)


def _markers(rows: tuple[ArmourRow, ...]) -> tuple[re.Pattern[str], int]:
    begins = "|".join(_marker(row.begin, row) for row in rows)
    ends = "|".join(_marker(row.end, row) for row in rows)
    return re.compile(f"(?P<begin>{begins})|{ends}"), 4 * max(row.max_block for row in rows)


def _key_markers() -> tuple[re.Pattern[str], int]:
    """The BEGIN (group ``begin``) and END lines of a private key, PEM or PGP, from the
    shared rule's own rows, and how many characters after a cut or an END line another END
    line may still be a cut key's: the longest block that rule reads, four times over,
    since each key line can be a record of its own."""
    # Deferred, as in `_identifiers`: importing the table builds it.
    from kiro_crew.security.redaction_structured.charsets import cached
    from kiro_crew.security.redaction_structured.table import TABLE

    return cached(TABLE.armour, _markers)


def holds_key_begin(line: str) -> bool:
    """Whether a private key's BEGIN line is on *line*."""
    return any(m["begin"] for m in _key_markers()[0].finditer(line))


def dropped_with_a_key(lines: Iterable[str]) -> tuple[int, tuple[int, int] | None]:
    """What goes with the first of *lines*, which the trim drops: ``(count, begin)``.

    The shared rule finds a key by its BEGIN line, so the rest of a key whose BEGIN line is
    dropped would stay. Which END line is that key's cannot be told, since keys can be logged
    into each other, so the first *count* lines go, up to and with the last END line of any
    kind in reach (:func:`_key_markers`) of the start or of the END line before it. The reach
    says which lines are read, never how much of one: a line that starts in it is read whole,
    since every marker on a dropped line goes with it. When a BEGIN among them has no later
    END of its own kind there, the first such one is *begin*, its line and column: the window
    starts at it, and the shared rule replaces what follows up to that key's END, or to the
    end of the text. The cost is the ordinary lines before and between keys. Each line is
    read once.
    """
    markers, reach = _key_markers()
    count = 1
    since = 0
    opened: dict[str, tuple[int, int]] = {}  # each kind's first BEGIN with no END after it
    for i, line in enumerate(lines):
        if since >= reach:
            break
        ended = False
        for m in markers.finditer(line):
            kind = m[0].split(" ", 1)[1]
            if m["begin"]:
                opened.setdefault(kind, (i, m.start()))
            else:
                ended = True
                opened.pop(kind, None)
        if ended:
            count = i + 1
        since = 0 if ended else since + len(line)
    return count, min((at for at in opened.values() if at[0] < count), default=None)


def _ends_item(text: str, at: int) -> bool:
    """Whether an item that ends at *at* is the whole value by :data:`_ITEM_END`."""
    m = _ITEM_END.match(text, at)
    return m is not None and (
        m["line"] is None or starts_record(text[m.end() : _line_end(text, m.end())])
    )


def _named_pass(text: str, rule: re.Pattern[str], redactor: _Redactor) -> None:
    """Add one rule's values to *redactor*; a name whose value starts in one already
    taken is passed over."""
    # parsed: where the last line tried as JSON ends; json_end: the same, when it is JSON.
    done = parsed = json_end = 0
    for m in rule.finditer(text):
        at = m.end()
        if at <= done:
            continue
        quote = m["nq"] or ""
        clear = _CLEAR.match(text, at) if quote else None
        if clear and not _ends_item(text, clear.end()):
            # Each line is parsed once, JSON or not.
            if quote == '"' and m.start() >= parsed:
                parsed, json_end = _line_end(text, m.start()), _json_end(text, m.start())
            if not (quote == '"' and at < json_end):
                clear = None
        if clear and (clear["s"] or clear["b"]):
            # A string keeps its own quotes; a bare item is written in the name's.
            item = "s" if clear["b"] is None else "b"
            redactor.value(*clear.span(item), "" if item == "s" else quote)
            done = clear.end()
            continue
        done = _record_end(text, at)
        redactor.value(at, _trimmed(text, at, done), quote)


#: The caller's ``(pattern, replacement)`` rules, ``diagnostics._EXTRA_REDACTIONS``.
_Rules = tuple[tuple[re.Pattern[str], str], ...]


def _shared_spans(text: str, extra: _Rules) -> list[tuple[int, int]]:
    """Where :func:`diagnostics._scrub` replaces *text* with the rules *extra*. A rule there
    reads the text the rules before it wrote, so here it passes over a match that starts
    in a span an earlier rule took and searches again from that span's end."""
    taken: list[tuple[int, int]] = []
    for pattern, _ in extra:
        found: list[tuple[int, int]] = []
        k = at = 0
        while (m := pattern.search(text, at)) is not None:
            while k < len(taken) and taken[k][1] <= m.start():
                k += 1
            if k < len(taken) and taken[k][0] <= m.start():
                at = taken[k][1]
                continue
            found.append((m.end(1) if pattern.groups else m.start(), m.end()))
            at = max(m.end(), m.start() + 1)
        merged: list[tuple[int, int]] = []
        for start, end in sorted(taken + found):
            if merged and start < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        taken = merged
    return taken


def redact_names(text: str, extra: _Rules = ()) -> tuple[str, int]:
    """Apply the rules in the module docstring and *extra*; return ``(clean, values redacted)``.

    *extra* are the caller's rules (``diagnostics._EXTRA_REDACTIONS``): each match, past
    its first group when it has one, is replaced whatever it holds. Every rule reads the
    text as given, so a replacement to a record end cannot remove a name that
    another rule reads with its value on a later line."""
    redactor = _Redactor(text)
    for start, end in _shared_spans(text, extra):
        redactor.span(start, end)
    done = 0
    for m in _CONFIG_OBJECT.finditer(text):
        if m.start() < done:
            continue
        done = _record_end(text, m.end())
        redactor.value(m.end(), _trimmed(text, m.end(), done))
    for rule in _NAME_RULES:
        _named_pass(text, rule, redactor)
    for m in _KEY_PARAM.finditer(text):
        redactor.span(*m.span("v"))
    return redactor.result(), redactor.count
