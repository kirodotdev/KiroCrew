"""Shell text reader: escape and quote-literal decoding.

Decodes the escape forms a shell or a printer computes before the program sees its
argv: ``printf`` / ``echo -e`` escapes, ANSI-C (``$'...'``) and locale (``$"..."``)
quoting, and the numeric escape widths bash reads.

Part of :mod:`kiro_crew.security.shell_normalizer`, which re-exports every name a
caller imports from it; it imports nothing from that module. New escape forms belong
here.
"""

from __future__ import annotations

import functools
import re
import shlex
import unicodedata
from collections.abc import Callable

from .call_views import once_per_call
from .shell_normalizer_walk import _EMPTY_QUOTE_RE

_PRINTF_ESCAPES = (("\\n", " "), ("\\t", " "), ("\\r", " "), ("\\v", " "), ("\\f", " "))


# ``printf`` / ``$'…'`` numeric escapes: octal (``\\NNN``, ``\\0NNN``), hex
# (``\\xHH``) and Unicode (``\\uHHHH``, ``\\UHHHHHHHH``).
#
# The Unicode widths are EXACT and CASE-SENSITIVE, as bash defines them: ``\\u``
# consumes at most 4 hex digits and ``\\U`` at most 8, so ``$'\\u0072f'`` is ``r``
# followed by a literal ``f`` -- NOT a 5-digit code point.  Reading more digits than
# the spelling allows is a bypass, because the wrong character replaces the two the
# shell actually passes.  The pattern therefore carries no ``re.IGNORECASE`` (which
# would conflate the two widths) and spells its own classes; ``\\x`` keeps accepting
# either case, as it always did.
#
# This requires the caller to have preserved case: see ``_deny_segment_views``,
# which decodes BEFORE lowercasing for exactly this reason.
_NUMERIC_ESCAPE_RE = re.compile(
    r"\\(?:[xX]([0-9a-fA-F]{1,2})"
    r"|u([0-9a-fA-F]{1,4})"
    r"|U([0-9a-fA-F]{1,8})"
    r"|0?([0-7]{1,3}))"
)


# ANSI-C quoting (``$'...'``) spells octal as ``\nnn`` -- one to three octal digits
# TOTAL, where a leading zero is simply one of the three.  The ``\0nnn`` form above
# (zero plus up to three more digits) belongs to ``echo -e``/``printf %b`` ONLY;
# sharing that pattern here consumed a fourth digit, so ``$'\06777'`` -- which bash
# reads as ``\067`` ('7') followed by the literal ``77``, i.e. ``777`` -- decoded to
# a single non-ASCII byte and the deny view diverged from what the shell runs.
# Group order matches _NUMERIC_ESCAPE_RE so
# ``_numeric_escape_code`` reads either match.
_ANSI_C_NUMERIC_ESCAPE_RE = re.compile(
    r"\\(?:[xX]([0-9a-fA-F]{1,2})" r"|u([0-9a-fA-F]{1,4})" r"|U([0-9a-fA-F]{1,8})" r"|([0-7]{1,3}))"
)


def _escape_code_is_inert(code: int) -> bool:
    """True for a code point that must be left ENCODED rather than decoded.

    A NUL cannot appear in an argv the shell builds.  A LONE SURROGATE is refused
    for a second reason: it is not a character bash can pass either, and a decoded
    one would travel into the SEL audit record, whose JSON encoder raises on it --
    turning a denial into a crash.
    """
    return code == 0 or code > 0x10FFFF or 0xD800 <= code <= 0xDFFF


def _numeric_escape_code(match: "re.Match[str]") -> "int | None":
    """The code point an octal / hex / Unicode escape resolves to, or None.

    Split out so :func:`_numeric_escape_char` and :func:`_decode_ansi_c_body` cannot
    disagree about what a match means -- the body decoder has to recognise a NUL to
    truncate at it, and re-deriving that separately is how two code paths drift.

    Octal is masked to ONE BYTE, which is bash's semantics and was measured rather
    than assumed: ``$'\\555'`` is ``m`` (0o555 & 0xFF == 0x6D), ``$'\\777'`` is
    0xFF, and ``$'\\400'`` masks to a NUL.  Converting the full value instead gave
    ``$'r\\555'`` the character ``u``-breve where bash passes ``rm``, so
    ``$'r\\555' -rf /`` ran while the view matched nothing.
    """
    hex_digits, u4_digits, u8_digits, octal_digits = match.groups()
    digits = hex_digits or u4_digits or u8_digits
    try:
        return int(digits, 16) if digits else (int(octal_digits, 8) & 0xFF)
    except (TypeError, ValueError):  # pragma: no cover - the pattern admits only digits
        return None


def _numeric_escape_char(match: "re.Match[str]") -> str:
    """One decoded character for an octal, hex or Unicode escape."""
    code = _numeric_escape_code(match)
    if code is None or _escape_code_is_inert(code):
        return match.group(0)
    return chr(code)


def _decode_printf_escapes(text: str) -> str:
    """Turn literal ``\\n``-style escapes into whitespace.

    ``printf 'kirocrew token\\n' | bash`` carries the newline as two characters, so
    re-tokenizing the payload glues the escape onto the verb and the comparison misses.
    ``printf`` (and ``echo -e``) expand these before the shell sees them, so the payload
    is decoded the same way first.

    Numeric escapes are decoded too, not just the named ones: ``\\040`` and ``\\x20`` are
    both a SPACE, so leaving them literal reopens exactly the separator gap the named
    escapes closed, and ``\\x6b`` can spell a character of the program name itself.  What
    the shell will actually run is the decoded text, so the comparison is made against
    that.

    The Unicode forms (``\\uHHHH``, ``\\UHHHHHHHH``) are decoded for the same reason and
    were missing: ``$'\\u0074\\u006f\\u006b\\u0065\\u006e'`` is the same word as the
    ``\\x``-spelled form this already caught, so the argv-structural floors compared
    against an encoded string and a spelling of a self-protection verb slipped past
    while its hex twin was refused.
    """
    for esc, sub in _PRINTF_ESCAPES:
        text = text.replace(esc, sub)
    return _NUMERIC_ESCAPE_RE.sub(_numeric_escape_char, text)


# ANSI-C (``$'…'``) and locale (``$"…"``) quoting.  Both are QUOTING forms whose
# value the shell computes before the program sees it, so they are resolved as part
# of tokenization.  Matched on the RAW text rather than after ``shlex``, which is
# what makes it safe: ``shlex`` removes the quotes but leaves the ``$`` glued to the
# content, and at that point ``$'/'`` -> ``$/`` is indistinguishable from a variable
# reference like ``$HOME``, so stripping the ``$`` post-hoc would eat real variables.
# Requiring the quote character here means a bare ``$HOME`` never matches.
#
# The negated classes EXCLUDE the backslash, and that is a ReDoS fix, not a style
# choice.  With ``[^']`` a backslash could match either alternative -- ``\\.`` (two
# characters) or the class (one) -- the textbook ambiguous quoted-string pattern, so
# an unterminated ``$'`` followed by a run of backslashes forces the engine through
# ~1.618**n tilings of that run.  This regex runs inside the PreToolUse gate on the
# full, uncapped command, so that is a hang, not a slowdown (measured: 9 ms at 24
# backslashes, growing ~1.6x per character).  Excluding the backslash makes the
# alternation unambiguous -- a backslash is always consumed by ``\\.`` -- while
# accepting exactly the same language.
_ANSI_C_QUOTE_RE = re.compile(r"\$'((?:\\.|[^'\\])*)'|\$\"((?:\\.|[^\"\\])*)\"", re.DOTALL)

# Single-character ANSI-C escapes that stand for a LITERAL character.  These are
# the ones bash resolves and a matcher must therefore see resolved: without them
# ``$'rm -rf \"/\"'`` keeps its backslashes and the rule does not match, while bash
# passes the plain quotes.
_ANSI_C_LITERAL_ESCAPES = {"\\": "\\", "'": "'", '"': '"', "?": "?"}
# Escapes that stand for a control character.  Mapped to a SPACE rather than the
# character itself, which is what ``_decode_printf_escapes`` has always done for
# this family: the value of resolving them here is that a token boundary appears
# where the shell puts one, and a literal control byte in a matched view would
# only travel into the audit record.  Deliberate, and the reason this decoder is
# not simply "what bash produces".
_ANSI_C_SPACE_ESCAPES = frozenset("abefnrtvE")


def _join_utf8_byte_runs(parts: "list[tuple[str, bool]]") -> str:
    """Join decoded pieces; a run of byte escapes (``\\xHH``, octal) >= 0x80 reads as UTF-8.

    bash passes each such escape as ONE BYTE and the program reads the run as UTF-8,
    so ``$'\\xe2\\x84\\xaa'`` is the one character U+212A, not three Latin-1 ones. A run
    that is not valid UTF-8 keeps one character per byte, as before.
    """
    out: list[str] = []
    run = bytearray()
    for text, is_byte in parts:
        if is_byte:
            run.append(ord(text))
            continue
        if run:
            out.append(_utf8_or_latin1(run))
            run.clear()
        out.append(text)
    if run:
        out.append(_utf8_or_latin1(run))
    return "".join(out)


def _utf8_or_latin1(raw: "bytearray") -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _decode_ansi_c_body(body: str) -> str:
    """Resolve the escapes inside one ``$'…'`` body, in a SINGLE left-to-right pass.

    One pass is the whole point.  Sequential ``str.replace`` calls let one
    substitution's OUTPUT be re-read as another's input: ``$'\\\\n'`` is an escaped
    backslash followed by the letter ``n`` (two characters), but a chain that
    resolves ``\\\\`` first and then looks for ``\\n`` collapses it to whitespace and
    invents a separator bash never passed.  Consuming each escape atomically here
    makes that impossible -- the same failure mode as the Unicode-width guess this
    file already carries a note about.

    Numeric forms keep bash's exact widths (``\\xHH``, ``\\nnn`` octal, ``\\uHHHH``,
    ``\\UHHHHHHHH``) and the inert guard, so a NUL or lone surrogate stays encoded.
    An unrecognised escape keeps both characters, as bash does.
    """
    out: list[tuple[str, bool]] = []
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if ch != "\\" or i + 1 >= n:
            out.append((ch, False))
            i += 1
            continue
        nxt = body[i + 1]
        if nxt in _ANSI_C_LITERAL_ESCAPES:
            out.append((_ANSI_C_LITERAL_ESCAPES[nxt], False))
            i += 2
            continue
        if nxt in _ANSI_C_SPACE_ESCAPES:
            out.append((" ", False))
            i += 2
            continue
        if nxt == "c" and i + 2 < n and body[i + 2].isascii():
            # ``\cX`` is a CONTROL character, and ``\cI`` is a TAB -- so
            # ``bash -c $'rm\\cI-rf /'`` hands the inner shell a tab-separated
            # ``rm -rf /`` and it runs (measured,
            # the inner shell does split on it).  The mapping is MEASURED rather
            # than derived: ``ord(upper(X)) & 0x1F``, with ``?`` special-cased to
            # 0x7F -- an XOR-0x40 guess gets ``\\c0`` wrong (bash gives 0x10, not
            # ``p``).  The result is always a control character, so it takes the
            # same normalization to a SPACE as the named family above, which is
            # what puts a token boundary where the shell puts one.
            #
            # Restricted to a single ASCII character, because ``str.upper()`` is
            # not length-preserving outside it: ``"ß".upper()`` is ``"SS"``, and
            # ``ord`` of that raised ``TypeError`` straight out of the permission
            # gate on ``echo $'\\cß'`` -- a crash where a security decision belongs
            # (also BLOCKING, same lane).  A non-ASCII target falls through to the
            # unrecognised branch and keeps both characters, as bash does for a
            # spelling it does not define.
            target = body[i + 2]
            code = 0x7F if target == "?" else (ord(target.upper()) & 0x1F)
            if code == 0:
                # ``\c@`` is a NUL, and bash TRUNCATES the word there -- see the
                # numeric branch below for the measurement.
                return _join_utf8_byte_runs(out)
            out.append((" ", False))
            i += 3
            continue
        match = _ANSI_C_NUMERIC_ESCAPE_RE.match(body, i)
        if match:
            # A NUL TRUNCATES the word -- bash cannot place one in an argv, and what
            # it does instead is stop there.  Measured on every spelling that can
            # reach zero: ``$'AA\\0junk'``, ``$'AA\\400junk'``, ``$'AA\\x00junk'``,
            # ``$'AA\\u0000j'`` and ``$'AA\\c@junk'`` all yield ``AA``, and
            # ``$'\\0AA'`` yields the empty word.  Leaving the escape encoded instead
            # was a bypass: ``$'dd\\0junk' if=/dev/zero of=/dev/sda`` ran the
            # destructive command while the view held ``dd\\0junk if=`` and matched
            # nothing.  The OTHER inert codes -- out
            # of range, lone surrogate -- keep the escape rather than truncating,
            # because bash does not produce them at all and guessing what it would do
            # is what the measurements above exist to avoid.
            numeric_code = _numeric_escape_code(match)
            if numeric_code == 0:
                return _join_utf8_byte_runs(out)
            char = _numeric_escape_char(match)
            # A hex or octal escape >= 0x80 is one byte of a possibly multi-byte character.
            is_byte = 0x80 <= ord(char[0]) <= 0xFF and not match.group(2) and not match.group(3)
            out.append((char, is_byte and len(char) == 1))
            i = match.end()
            continue
        # Unrecognised: bash keeps the backslash and the character.
        out.append((body[i : i + 2], False))
        i += 2
    return _join_utf8_byte_runs(out)


# ---------------------------------------------------------------------------
# Escape-decoded readings of a command, taken on the text AS SUBMITTED.
#
# The self-protection floors match lowercased ASCII text. A language that reads escapes
# inside a string literal (Python source, ``printf``, ``echo -e``, ``$'...'``) can spell
# any character with a numeric or named escape, and lowercasing rewrites ``\\N{...}`` and
# ``\\U0000006b`` into other escapes, so the decode runs before it. A floor judges the text
# as written and then each reading, so a reading can only add refusals.
# ---------------------------------------------------------------------------

#: Rounds of decoding. A backslash run of any length is read in one round, so a round
#: is not a level of nesting; it is one more escape whose OUTPUT is another escape.
_MAX_ROUNDS = 4
_HEX = frozenset("0123456789abcdefABCDEF")
_OCTAL = frozenset("01234567")
#: Characters that set the quoting or the command structure of a shell line. An escape
#: that decodes to one stays as written, so a reading keeps the quoting of the line as
#: submitted. A shell that does decode it there (``$'...'``, ``printf`` piped to a shell)
#: is read by the tokenizer and the payload checks.
_STRUCTURAL = frozenset("'\"`;&|$()<>\n")
#: A decoded backslash is kept only before an escape body, where it starts the escape
#: the next round reads (``\\x5cx69``) and quotes nothing the shell would split on.
_ESCAPE_BODY_START = frozenset("xuUN") | _OCTAL


def _digits(text: str, start: int, allowed: "frozenset[str]", most: int) -> str:
    end = start
    while end < len(text) and end - start < most and text[end] in allowed:
        end += 1
    return text[start:end]


def _named(text: str, start: int) -> "tuple[str, int] | None":
    """``(character, end)`` for ``{NAME}`` at *start*, else None."""
    if start >= len(text) or text[start] != "{":
        return None
    close = text.find("}", start, start + 100)
    if close < 0:
        return None
    try:
        character = unicodedata.lookup(text[start + 1 : close])
    except KeyError:
        return None
    return (character, close + 1) if len(character) == 1 else None


def _read_escape(text: str, at: int) -> "tuple[int, int | None] | None":
    """``(end, code point or byte)`` of the escape that starts at ``text[at]``.

    ``None`` when the text is not a numeric or named escape. Widths are exact, as
    Python reads them: ``\\xHH``, ``\\uHHHH``, ``\\UHHHHHHHH``, one to three octal digits.
    A code below 0x100 from ``\\x`` or octal is a BYTE, which the caller may join
    with its neighbours as UTF-8.
    """
    kind = text[at + 1] if at + 1 < len(text) else ""
    body = at + 2
    if kind == "x":
        digits = _digits(text, body, _HEX, 2)
        return (body + 2, int(digits, 16)) if len(digits) == 2 else None
    if kind in ("u", "U"):
        width = 4 if kind == "u" else 8
        digits = _digits(text, body, _HEX, width)
        if len(digits) != width:
            return None
        code = int(digits, 16)
        return (body + width, code) if code <= 0x10FFFF else None
    if kind == "N":
        named = _named(text, body)
        return (named[1], ord(named[0])) if named else None
    if kind in _OCTAL:
        digits = _digits(text, at + 1, _OCTAL, 3)
        return at + 1 + len(digits), int(digits, 8) & 0xFF
    return None


def _kept_as_written(code: int, text: str, end: int) -> bool:
    """True when the escape ending at *end* stays as written: NUL, lone surrogate, ``_STRUCTURAL``."""
    if code == 0 or 0xD800 <= code <= 0xDFFF:
        return True
    if code == 0x5C:
        return end >= len(text) or text[end] not in _ESCAPE_BODY_START
    return code < 0x80 and chr(code) in _STRUCTURAL


def _one_round(text: str) -> "tuple[str, bool]":
    """*text* with every numeric or named escape read, and whether any was.

    An escape that decodes to a quote, a separator or another ``_STRUCTURAL`` character
    stays as written, so a reading never changes how the shell splits the line.

    A run of backslashes before an escape body is read as that escape whatever its
    length: each level of string nesting doubles the backslashes, so ``\\\\x69`` is
    the ``\\x69`` of a string two levels down. Matching the run's length to a level
    would make the depth a payload picks decide whether it is read.
    """
    out: list[str] = []
    pending = bytearray()  # a run of \x / octal bytes >= 0x80, read together as UTF-8
    decoded = False

    def flush() -> None:
        if pending:
            try:
                out.append(bytes(pending).decode("utf-8"))
            except UnicodeDecodeError:
                out.append(bytes(pending).decode("latin-1"))
            pending.clear()

    i = 0
    n = len(text)
    while i < n:
        if text[i] != "\\":
            flush()
            out.append(text[i])
            i += 1
            continue
        run_end = i
        while run_end < n and text[run_end] == "\\":
            run_end += 1
        end, code = _read_escape(text, run_end - 1) or (run_end, None)
        if code is None or _kept_as_written(code, text, end):
            flush()
            out.append(text[i:run_end])
            i = run_end
            continue
        decoded = True
        if code >= 0x80 and text[run_end] in "01234567x":
            pending.append(code)
        else:
            flush()
            out.append(chr(code))
        i = end
    flush()
    return "".join(out), decoded


def escape_views(text: str) -> "list[str]":
    """The readings of *text* after each round of escape decoding that changed it.

    Empty when the text holds no escape that decodes, which is nearly every command.
    A second round reads what the first produced (``\\x5cx69`` is a backslash, then
    ``\\x69``), up to ``_MAX_ROUNDS``.
    """
    views: list[str] = []
    current = text
    while "\\" in current and len(views) < _MAX_ROUNDS:
        current, decoded = _one_round(current)
        if not decoded:
            break
        views.append(current)
    return views


def reads_escapes(predicate: "Callable[..., bool]") -> "Callable[..., bool]":
    """*predicate* (``text_lower, *, raw_text``) judged on the text as written, then on each reading."""

    @functools.wraps(predicate)
    def wrapper(text_lower: str, *, raw_text: "str | None" = None) -> bool:
        if predicate(text_lower, raw_text=raw_text):
            return True
        for view in escape_views(text_lower if raw_text is None else raw_text):
            if predicate(view.lower(), raw_text=view):
                return True
        return False

    return wrapper


def _decode_shell_quoted_literals(cmd: str) -> str:
    """Resolve each ``$'…'`` span, and reduce each ``$"…"`` to plain double quotes.

    ``rm -rf $'/'`` runs exactly what ``rm -rf /`` runs, and ``$'\\x2d\\x76'`` is
    ``-v``, so a matcher that has not resolved these is reading a spelling the
    shell never hands over.  An ANSI-C value is re-quoted with ``shlex.quote`` so a
    value containing whitespace or a quote stays ONE token through ``shlex.split``.

    ``$"…"`` is LOCALE TRANSLATION, and it is NOT ANSI-C -- measured, because
    treating the two alike is a bypass.  Bash
    gives ``$"\\r\\mAA"`` the word ``\\r\\mAA``, byte-identical to plain
    ``"\\r\\mAA"``: inside double quotes a backslash escapes only ``$``, `````,
    ``"``, ``\\`` and a newline, so ``\\r`` is a literal backslash-r and NOT a
    carriage return.  Decoding it as ANSI-C turned that ``\\r`` into whitespace and
    the command vanished from the view, while the inner shell of
    ``bash -c $"\\r\\m -rf /"`` resolves the backslashes in its OWN lexing pass and
    runs the destructive command (measured: it executes ``rmAA`` for
    ``bash -c $"\\r\\mAA"``).  So the ``$`` is dropped and the double-quoted text is
    left for ``shlex`` to resolve by double-quote rules -- which also keeps
    ``rm -rf $"/"`` reaching the rule, since bash's operand there is ``/``.
    """

    def _replace(match: re.Match[str]) -> str:
        ansi_c_body = match.group(1)
        if ansi_c_body is not None:
            return shlex.quote(_decode_ansi_c_body(ansi_c_body))
        return '"' + (match.group(2) or "") + '"'

    return _ANSI_C_QUOTE_RE.sub(_replace, cmd)


@once_per_call(fresh=list)
def _shell_tokens(cmd: str) -> list[str]:
    """Tokenize *cmd* the way a POSIX shell hands argv to a program.

    Quote removal, backslash de-escaping (``shlex`` POSIX mode), ANSI-C / locale
    quoting (``$'…'``, ``$"…"`` -- see :func:`_decode_shell_quoted_literals`),
    empty-string concatenation (``g""it`` -> ``git``) and whitespace-run collapsing
    -- and NOTHING else: no tilde, no ``$HOME``, no path resolution.  This is the
    shared core of two callers that need the same token identity but must stop at
    different points:

    * :func:`normalize_shell_command` continues on to expand ``~``/``$HOME``,
      because it feeds path matchers that decide FILE identity.
    * :func:`_deny_segment_views` stops here, because expansion is
      platform-dependent and would land the operator's real home path in the
      audit trail -- see that function.

    On parse failure (unbalanced quotes) falls back to whitespace splitting with
    quote/backslash stripping, so a hostile unterminated quote yields a degraded
    view rather than no view.
    """
    if not cmd or not cmd.strip():
        return []
    cmd = _decode_shell_quoted_literals(cmd)
    try:
        tokens = shlex.split(cmd, posix=True)
    except ValueError:
        # Unbalanced quotes or other parse errors — fall back to basic split.
        tokens = [t.strip("\"'\\") for t in cmd.split()]
    # Strip empty-string concatenation artifacts: ca""t -> cat, g''it -> git
    return [_EMPTY_QUOTE_RE.sub("", token) for token in tokens]
