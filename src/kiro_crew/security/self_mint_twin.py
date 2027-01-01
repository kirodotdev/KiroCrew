"""The credential-mint floor judges a quote-literal twin beside the text.

A quote character bash reads as a literal (a ``'`` inside double quotes, a ``"`` inside
single quotes, an escaped quote, any quote in a comment, at any substitution, expansion
or here-document depth) cannot change what the shell runs. Swapped for a plain letter it
leaves every command, word boundary and expansion where it was, and the flat readers no
longer mistake it for an open quote. The floor refuses when it refuses the text as
written OR that twin, so it keeps every refusal it makes today and refuses a lone-quote
mint exactly as it refuses the same command without the quote.
"""

from __future__ import annotations

import re
import shlex
from typing import Callable

from .call_views import second_reading
from .self_mint_twin_frames import (  # noqa: F401  re-exported
    _READ_LEADING_KEYWORDS,
    _STDIN_PATH_RE,
    _VARIABLE_USE_RE,
    _defines_self_function,
    _frame_program_index,
    _frame_words,
    _is_stdin_path,
    _MintFrame,
    _MintFrameView,
    _payload_mentions_self,
    _payload_missing_bindings,
    _read_bindings,
    _resolve_direct_text,
    _shell_reads_stdin,
    _starts_self_function,
    _variable_uses,
)

_NEUTRAL = "x"
# shortcut: here-document bodies are twinned to this depth; deeper bodies keep their quotes,
# which is the floor's own reading of them. Raise it if a deeper chain is seen.
_BODY_DEPTH = 3
# Extra shell frames (eval, -c, sourced stdin) read per command, and their total size
# against the root's. Past either cap the floor fails closed (_TwinCapReached).
_EXTRA_FRAME_CAP = 64
_EXTRA_SIZE_FACTOR = 4
_WORD_BREAK = " \t\n;&|()<>"


class _TwinCapReached(Exception):
    """A here-document body is too deep to twin. The floor fails closed on it."""


def _heredoc_word(text: str, at: int) -> "tuple[str, bool, int] | None":
    """The delimiter of the here-document word at *at* (``<<``), whether ``-`` strips
    tabs, and where the word ends. The shell removes quotes from the delimiter, so
    ``<<'E'F`` closes on ``EF`` and ``<<E\"O\"F`` on ``EOF``."""
    j = at + 2
    strip = j < len(text) and text[j] == "-"
    if strip:
        j += 1
    while j < len(text) and text[j] in " \t":
        j += 1
    chars: list[str] = []
    started = False
    while j < len(text):
        c = text[j]
        if c in " \t\n;&|()<>":
            break
        started = True
        if c == "\\" and j + 1 < len(text):
            if text[j + 1] != "\n":
                chars.append(text[j + 1])
            j += 2
            continue
        if c == "'":
            end = text.find("'", j + 1)
            if end < 0:
                chars.append(text[j + 1 :])
                j = len(text)
                break
            chars.append(text[j + 1 : end])
            j = end + 1
            continue
        if c == '"':
            j += 1
            while j < len(text) and text[j] != '"':
                if text[j] == "\\" and j + 1 < len(text):
                    if text[j + 1] == "\n":
                        j += 2
                        continue
                    if text[j + 1] in '$`"\\':
                        chars.append(text[j + 1])
                        j += 2
                        continue
                chars.append(text[j])
                j += 1
            if j < len(text):
                j += 1
            continue
        if c == "$" and j + 1 < len(text) and text[j + 1] == "'":
            j += 2
            while j < len(text) and text[j] != "'":
                if text[j] == "\\" and j + 1 < len(text):
                    chars.append(text[j + 1])
                    j += 2
                    continue
                chars.append(text[j])
                j += 1
            if j < len(text):
                j += 1
            continue
        chars.append(c)
        j += 1
    if not started:
        return None
    return "".join(chars), strip, j


# ``case`` arm syntax is shell syntax, not a subshell: a pattern's ``)`` closes the arm,
# not the ``$(...)`` or ``(...)`` around it. The scanner tracks ``case`` so such a ``)``
# does not pop the context stack.
_KEYWORD_BREAK = _WORD_BREAK + "`{}!"
_COMMAND_WORDS = frozenset(
    {"then", "do", "else", "elif", "if", "while", "until", "time", "coproc", "!", "{", "}"}
)


def _may_hold_literal_quote(text: str) -> bool:
    """Whether *text* can hold a quote bash reads as a literal: an escaped quote, both
    kinds of quote, or a quote or backtick with a ``#`` that may start a comment."""
    if "\\" in text and ("'" in text or '"' in text):
        return True
    if "'" in text and '"' in text:
        return True
    return "#" in text and ("'" in text or '"' in text or "`" in text)


def _is_continuation(text: str, at: int) -> bool:
    """Whether *text[at]* is an unescaped backslash immediately before a newline."""
    if at < 0 or at + 1 >= len(text) or text[at] != "\\" or text[at + 1] != "\n":
        return False
    slashes = 0
    j = at - 1
    while j >= 0 and text[j] == "\\":
        slashes += 1
        j -= 1
    return slashes % 2 == 0


def _word_break_before(
    text: str, at: int, escaped: "set[int]", word_ends: "set[int]", break_chars: str
) -> bool:
    """Whether *at* starts a word in the text bash reads: past blanks and removed
    backslash-newlines, and not after an expansion close (*word_ends*)."""
    j = at - 1
    while True:
        while j >= 0 and text[j] in " \t":
            if j not in escaped:
                return True
            j -= 1
        if j >= 1 and _is_continuation(text, j - 1):
            j -= 2
            continue
        break
    if j < 0:
        return True
    return j not in escaped and j not in word_ends and text[j] in break_chars


def _single_quote(text: str, at: int) -> str:
    """The context a ``'`` at *at* opens: ANSI-C quoting after an odd run of ``$``
    (``$'...'``), where a backslash escapes, else plain single quoting."""
    run = 0
    while at - run - 1 >= 0 and text[at - run - 1] == "$":
        run += 1
    slashes = 0
    while at - run - slashes - 1 >= 0 and text[at - run - slashes - 1] == "\\":
        slashes += 1
    if run and slashes % 2:  # ``\$``: the first ``$`` is a literal, not an expansion
        run -= 1
    return "ansi" if run % 2 else "sq"


def _paren_closes(text: str) -> "dict[int, int]":
    """Each ``(`` of *text* mapped to its matching ``)``, in one pass. A ``(`` still open
    at a quote, a backslash or the end has no entry: its reading is in doubt."""
    closes: dict[int, int] = {}
    open_at: list[int] = []
    for j, c in enumerate(text):
        if c in "'\"`\\":
            open_at.clear()
        elif c == "(":
            open_at.append(j)
        elif c == ")" and open_at:
            closes[open_at.pop()] = j
    return closes


def _opens_arithmetic(text: str, at: int, closes: "dict[int, int]") -> bool:
    """Whether the ``((`` ending just before *at* opens arithmetic, as bash reads it: only
    when the inner ``(``'s matching close is followed by the outer one's, ``))``.
    Otherwise bash reads ``(`` and a ``(`` subshell. A quote, a backslash or no close
    leaves it open to doubt, and the subshell reading, which twins the quotes inside,
    is taken. *closes* is :func:`_paren_closes` of *text*."""
    j = closes.get(at - 1)
    return j is not None and text.startswith("))", j)


def _starts_word(text: str, at: int, escaped: "set[int]", word_ends: "set[int]") -> bool:
    """Whether bash starts a new word at *at*: after a blank or an operator that no
    backslash escapes, past any removed backslash-newline, and not after the close of
    an expansion (*word_ends*), which the word goes on past."""
    return _word_break_before(text, at, escaped, word_ends, _WORD_BREAK)


def _keyword_at(text: str, at: int, word: str, escaped: "set[int]", word_ends: "set[int]") -> bool:
    """Whether the shell reserved word *word* starts at *at*: a word start, the exact
    spelling, and no word character after it. Backslash-newlines are removed as bash
    removes them, including inside the word."""
    if not _word_break_before(text, at, escaped, word_ends, _KEYWORD_BREAK):
        return False
    k = at
    for char in word:
        while _is_continuation(text, k):
            k += 2
        if k >= len(text) or text[k] != char:
            return False
        k += 1
    while _is_continuation(text, k):
        k += 2
    return not (k < len(text) and (text[k].isalnum() or text[k] == "_"))


def _word_before_span(text: str, at: int) -> "tuple[str, int]":
    """The shell-ish word ending before *at*, past blanks, and where it starts."""
    j = at - 1
    while j >= 0 and text[j] in " \t":
        j -= 1
    end = j + 1
    while j >= 0 and (text[j].isalnum() or text[j] in "_-"):
        j -= 1
    return text[j + 1 : end], j + 1


def _word_before(text: str, at: int) -> str:
    """The shell-ish word ending before *at*, past blanks, or ``""``."""
    return _word_before_span(text, at)[0]


def _word_before_joined(text: str, at: int) -> "tuple[str, int]":
    """The shell-ish word ending before *at*, past blanks and removed
    backslash-newlines, and where it starts in *text*."""
    j = at - 1
    while True:
        while j >= 0 and text[j] in " \t":
            j -= 1
        if j >= 1 and _is_continuation(text, j - 1):
            j -= 2
            continue
        break
    parts: list[str] = []
    while True:
        end = j + 1
        while j >= 0 and (text[j].isalnum() or text[j] in "_-"):
            j -= 1
        parts.append(text[j + 1 : end])
        if j >= 1 and _is_continuation(text, j - 1):
            k = j - 2
            while k >= 1 and _is_continuation(text, k - 1):
                k -= 2
            if k >= 0 and (text[k].isalnum() or text[k] in "_-"):
                j = k
                continue
        break
    return "".join(reversed(parts)), j + 1


def _case_in_keyword(text: str, at: int, escaped: "set[int]", word_ends: "set[int]") -> bool:
    """Whether ``in`` at *at* is the ``case`` keyword, not the word being cased
    (``case in in x)``)."""
    if not _keyword_at(text, at, "in", escaped, word_ends):
        return False
    word, start = _word_before_joined(text, at)
    if word != "case":
        return True
    return _word_before_joined(text, start)[0] == "case"  # ``case case in``: the word is ``case``


def _token_break_after(text: str, at: int) -> bool:
    """Whether the token at *at* ends before a shell word break, past any removed
    backslash-newlines."""
    j = at + 1
    while _is_continuation(text, j):
        j += 2
    return j >= len(text) or text[j] in _WORD_BREAK


def _command_position(text: str, at: int, escaped: "set[int]") -> bool:
    """Whether a reserved word at *at* stands where bash accepts one: after a control
    operator, an opening paren or backtick, a newline, a keyword that opens a command, a
    ``function`` or ``coproc`` name, or ``time`` with its options. An ``echo case`` or
    ``echo esac`` argument is not one. The prefix walk is iterative: a command may hold
    thousands of ``!`` words, and a recursive walk hits Python's stack limit."""
    while True:
        j = at - 1
        while True:
            while j >= 0 and text[j] in " \t":
                j -= 1
            if j >= 1 and _is_continuation(text, j - 1):
                j -= 2
                continue
            break
        if j < 0:
            return True
        if j in escaped:
            return False
        if text[j] == "!":
            if not _token_break_after(text, j):
                return False
            at = j
            continue
        if text[j] in ";|&(\n`{})":
            return True
        word, start = _word_before_joined(text, at)
        if word in _COMMAND_WORDS:
            return True
        while word in ("-p", "--"):
            word, start = _word_before_joined(text, start)
        if word == "time":
            at = start
            continue
        if word:
            before, before_start = _word_before_joined(text, start)
            if before in ("function", "coproc"):
                at = before_start
                continue
        return False


def _arithmetic_command(text: str, at: int, escaped: "set[int]") -> bool:
    """Whether ``((`` at *at* opens an arithmetic command. Bash accepts one at a
    command position, including directly after ``if``, ``while`` or ``for``."""
    if at == 0 or text[at - 1] in _WORD_BREAK:
        return True
    if _command_position(text, at, escaped):
        return True
    return _word_before_span(text, at)[0] == "for"


def _delimiter_lines(text: str) -> "dict[tuple[str, bool, str], list[int]]":
    """Each line start of *text* under the keys a here-document delimiter search reads.

    ``("=", strip, line)`` holds lines equal to a tag, ``(")", strip, prefix)`` lines
    whose text before their first ``)`` is a tag; *strip* drops leading tabs. Starts
    are kept in order, as the delimiter search visits them."""
    index: "dict[tuple[str, bool, str], list[int]]" = {}
    start = 0
    n = len(text)
    while start <= n:
        end = text.find("\n", start)
        end = n if end == -1 else end
        line = text[start:end]
        for strip, body_line in ((False, line), (True, line.lstrip("\t"))):
            index.setdefault(("=", strip, body_line), []).append(start)
            close = body_line.find(")")
            if close > 0:
                index.setdefault((")", strip, body_line[:close]), []).append(start)
        start = end + 1
    return index


def _next_delimiter(
    index: "dict[tuple[str, bool, str], list[int]]",
    tag: str,
    strip: bool,
    closes_with_paren: bool,
    at: int,
) -> "int | None":
    """The first line start at or after *at* that can close a body opened by *tag*."""
    import bisect

    found: "int | None" = None
    keys = [("=", strip, tag)]
    if closes_with_paren and tag:
        keys.append((")", strip, tag))
    for key in keys:
        starts = index.get(key, ())
        k = bisect.bisect_left(starts, at)
        if k < len(starts) and (found is None or starts[k] < found):
            found = starts[k]
    return found


def literal_quotes_off(text: str, _depth: int = 0, _data_quotes: bool = False) -> str:
    """*text* with each quote character bash reads as a literal replaced by a letter.

    Same length, so every offset stays valid. Backslash-newlines are read where bash
    removes them: between and inside words, but not in a comment, single quotes or a
    quoted here-document body. With *_data_quotes*, a here-document body closed by a
    ``)`` is also read as data: every single quote in it is a letter, because the
    command reading the body may be ``cat`` rather than a shell."""
    if not _data_quotes and not _may_hold_literal_quote(text):
        return text
    out = list(text)
    n = len(text)
    # Each context: "code", "paren", "subst", "arith", "arith$", "bt", "sq", "ansi", "dq",
    # "param", "param-dq", and the ``case`` states "case-head" (past ``case``), "case-arm"
    # (at a pattern list's start), "case-pat", "case-open" (the arm's optional ``(``),
    # "case-paren" (an extglob) and "case-body". "subst" and
    # "arith$" are expansions: a word goes on past them.
    stack = ["code"]
    pending: list[tuple[str, bool, bool]] = []  # here-document tags the next newline starts
    delimiters: "dict[tuple[str, bool, str], list[int]] | None" = None  # built on first use
    next_arith = -1  # offset of the next ``((`` at or after the last unclosed body
    closes = _paren_closes(text) if "((" in text else {}
    escaped: set[int] = set()  # characters a backslash makes literal
    word_ends: set[int] = set()  # closes of an expansion, which do not end a word
    i = 0
    while i < n:
        c = text[i]
        top = stack[-1]
        if top in ("case-arm", "case-pat", "case-open", "case-paren") and not (
            c == "\n" and pending
        ):
            # A newline with a here-document waiting starts its body here, even in a
            # case state.
            if top == "case-arm":
                if c in " \t\n":
                    i += 1
                    continue
                if c == "\\" and _is_continuation(text, i):
                    i += 2  # a removed backslash-newline before the pattern
                    continue
                if c == "#" and _starts_word(text, i, escaped, word_ends):
                    stop = text.find("\n", i)
                    stop = n if stop == -1 else stop
                    for j in range(i, stop):
                        if out[j] in "'\"`":
                            out[j] = _NEUTRAL
                    i = stop
                    continue
                if c == "e" and _keyword_at(text, i, "esac", escaped, word_ends):
                    stack.pop()  # an empty ``case x in esac``
                    i += 4
                    continue
                stack[-1] = "case-pat"
                if c == "(":
                    stack.append("case-open")  # the arm's optional ``(``
                    i += 1
                    continue
                top = "case-pat"
            if c == "\\" and i + 1 < n:
                if text[i + 1] in "'\"`":
                    out[i + 1] = _NEUTRAL
                escaped.add(i + 1)
                i += 2
                continue
            if c == "'":
                stack.append(_single_quote(text, i))
            elif c == '"':
                stack.append("dq")
            elif c == "`":
                stack.append("bt")
            elif text.startswith("$((", i) and _opens_arithmetic(text, i + 3, closes):
                stack.append("arith$")
                i += 3
                continue
            elif text.startswith("$[", i):
                stack.append("arith-bracket")
                i += 2
                continue
            elif text.startswith("$(", i):
                stack.append("subst")
                i += 2
                continue
            elif text.startswith("${", i):
                stack.append("param")
                i += 2
                continue
            elif c == "(":
                stack.append("case-paren")  # an extglob
            elif c == ")":
                if top == "case-open":
                    stack.pop()
                    stack[-1] = "case-body"
                elif top == "case-paren":
                    stack.pop()
                else:
                    stack[-1] = "case-body"
            elif c == "#" and _starts_word(text, i, escaped, word_ends):
                stop = text.find("\n", i)
                stop = n if stop == -1 else stop
                for j in range(i, stop):
                    if out[j] in "'\"`":
                        out[j] = _NEUTRAL
                i = stop
                continue
            i += 1
            continue
        if top == "ansi":  # ``$'...'``: a backslash escapes the next character
            if c == "\\" and i + 1 < n:
                if text[i + 1] in "'\"`":
                    out[i + 1] = _NEUTRAL
                i += 2
                continue
            if c == "'":
                stack.pop()
            elif c in '"`':
                out[i] = _NEUTRAL
            i += 1
            continue
        if top == "sq":
            if c == "'":
                stack.pop()
            elif c in '"`':
                out[i] = _NEUTRAL
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            if text[i + 1] in "'\"`":  # escaped, or ``"\'"``: a backslash and a literal
                out[i + 1] = _NEUTRAL
            escaped.add(i + 1)
            i += 2
            continue
        if top in ("dq",):
            if c == '"':
                stack.pop()
            elif c == "'":
                out[i] = _NEUTRAL
            elif text.startswith("$((", i) and _opens_arithmetic(text, i + 3, closes):
                stack.append("arith$")
                i += 3
                continue
            elif text.startswith("$[", i):
                stack.append("arith-bracket-dq")
                i += 2
                continue
            elif text.startswith("$(", i):
                stack.append("subst")
                i += 2
                continue
            elif text.startswith("${", i):
                stack.append("param-dq")
                i += 2
                continue
            elif c == "`":
                stack.append("bt")
            i += 1
            continue
        if top in ("param", "param-dq"):
            if c == "}":
                stack.pop()
            elif c == '"':
                stack.append("dq")
            elif c == "'":
                if top == "param-dq":
                    out[i] = _NEUTRAL  # bash keeps it: ``"${U:+"'"}"`` passes ``'``
                else:
                    stack.append(_single_quote(text, i))
            elif text.startswith("$((", i) and _opens_arithmetic(text, i + 3, closes):
                stack.append("arith$")
                i += 3
                continue
            elif text.startswith("$[", i):
                stack.append("arith-bracket-dq" if top == "param-dq" else "arith-bracket")
                i += 2
                continue
            elif text.startswith("$(", i):
                stack.append("subst")
                i += 2
                continue
            elif text.startswith("${", i):
                stack.append(top)
                i += 2
                continue
            elif c == "`":
                stack.append("bt")
            i += 1
            continue
        if top in ("arith-bracket", "arith-bracket-dq"):  # ``$[...]`` arithmetic
            dq = top == "arith-bracket-dq"
            if c == "\\" and i + 1 < n:
                if text[i + 1] in "'\"`":
                    out[i + 1] = _NEUTRAL
                escaped.add(i + 1)
                i += 2
                continue
            if c == "'":
                if dq:
                    out[i] = _NEUTRAL  # a single quote inside double quotes is literal
                else:
                    stack.append(_single_quote(text, i))
            elif c == '"':
                stack.append("dq")
            elif c == "`":
                stack.append("bt")
            elif text.startswith("$((", i) and _opens_arithmetic(text, i + 3, closes):
                stack.append("arith$")
                i += 3
                continue
            elif text.startswith("$(", i):
                stack.append("subst")
                i += 2
                continue
            elif text.startswith("${", i):
                stack.append("param-dq" if dq else "param")
                i += 2
                continue
            elif text.startswith("$[", i):
                stack.append("arith-bracket-dq" if dq else "arith-bracket")
                i += 2
                continue
            elif c == "[":
                stack.append(top)
            elif c == "]":
                stack.pop()
            i += 1
            continue
        if top in ("arith", "arith$"):
            if text.startswith("))", i):
                if stack.pop() == "arith$":
                    word_ends.add(i + 1)
                i += 2
                continue
            if c == "(":
                stack.append("paren")
            i += 1
            continue
        if top == "case-head":
            if c == "i" and _case_in_keyword(text, i, escaped, word_ends):
                stack[-1] = "case-arm"
                i += 2
                continue
        if top == "case-body":
            if c == ";" and text.startswith(";;&", i):
                stack[-1] = "case-arm"
                i += 3
                continue
            if c == ";" and (text.startswith(";;", i) or text.startswith(";&", i)):
                stack[-1] = "case-arm"
                i += 2
                continue
            if (
                c == "e"
                and _keyword_at(text, i, "esac", escaped, word_ends)
                and _command_position(text, i, escaped)
            ):
                stack.pop()
                i += 4
                continue
        if (
            top in ("code", "paren", "bt", "subst", "case-body")
            and c == "c"
            and _keyword_at(text, i, "case", escaped, word_ends)
            and _command_position(text, i, escaped)
        ):
            stack.append("case-head")
            i += 4
            continue
        # code, paren or backtick: shell syntax
        if c == "'":
            stack.append(_single_quote(text, i))
        elif c == '"':
            stack.append("dq")
        elif c == "`":
            if top == "bt":
                stack.pop()
            else:
                stack.append("bt")
        elif (
            text.startswith("$((", i)
            or (text.startswith("((", i) and _arithmetic_command(text, i, escaped))
        ) and _opens_arithmetic(text, i + (3 if c == "$" else 2), closes):
            stack.append("arith$" if c == "$" else "arith")
            i += 3 if c == "$" else 2
            continue
        elif text.startswith("$[", i):
            stack.append("arith-bracket")
            i += 2
            continue
        elif text.startswith("$(", i):
            stack.append("subst")
            i += 2
            continue
        elif text.startswith("${", i):
            stack.append("param")
            i += 2
            continue
        elif c == "(":
            process = i > 0 and text[i - 1] in "<>" and i - 1 not in escaped
            stack.append("subst" if process else "paren")  # ``<(...)`` is a word
        elif c == ")":
            if top in ("paren", "subst") and stack.pop() == "subst":
                word_ends.add(i)
        elif c == "#" and _starts_word(text, i, escaped, word_ends):
            stop = text.find("\n", i)
            stop = n if stop == -1 else stop
            for j in range(i, stop):
                if out[j] in "'\"`":
                    out[j] = _NEUTRAL
            i = stop
            continue
        elif c == "<" and text.startswith("<<<", i):
            i += 3  # a here-string word is shell text, not a here-document tag
            continue
        elif c == "<" and text.startswith("<<", i) and not text.startswith("<<<", i):
            parsed = _heredoc_word(text, i)
            if parsed:
                tag, strip, end = parsed
                # Inside a substitution or subshell, bash also ends the body at a
                # delimiter line followed by the ``)`` that closes it.
                closes_with_paren = any(s in ("subst", "bt", "paren") for s in stack)
                pending.append((tag, strip, closes_with_paren))
                i = end
                continue
        elif c == "\n" and pending:
            at = i + 1
            unclosed = False
            for tag, strip, closes_with_paren in pending:
                body_start = at
                fast = ")" not in tag
                if fast and delimiters is None:
                    delimiters = _delimiter_lines(text)
                while at <= n:
                    if fast:
                        # Jump to the next line that can close this body, so a run of
                        # unclosed openers reads each line once rather than per opener.
                        assert delimiters is not None
                        found = _next_delimiter(delimiters, tag, strip, closes_with_paren, at)
                        if found is None:
                            at = n + 1
                            continue
                        at = found
                    end = text.find("\n", at)
                    end = n if end == -1 else end
                    line = text[at:end]
                    body_line = line.lstrip("\t") if strip else line
                    if body_line == tag:
                        body = text[body_start:at]
                        if _depth < _BODY_DEPTH:
                            out[body_start:at] = literal_quotes_off(body, _depth + 1, _data_quotes)
                        elif _may_hold_literal_quote(body):
                            raise _TwinCapReached
                        at = end
                        break
                    if (
                        closes_with_paren
                        and tag
                        and body_line.startswith(tag)
                        and body_line[len(tag) :].startswith(")")
                    ):
                        body = text[body_start:at]
                        if _depth < _BODY_DEPTH:
                            body_twin = literal_quotes_off(body, _depth + 1, _data_quotes)
                            if _data_quotes and any(q in body for q in "'\"`"):
                                body_twin = (
                                    body_twin.replace("'", _NEUTRAL)
                                    .replace('"', _NEUTRAL)
                                    .replace("`", _NEUTRAL)
                                )
                            out[body_start:at] = body_twin
                        elif _may_hold_literal_quote(body):
                            raise _TwinCapReached
                        at += len(line) - len(body_line) + len(tag)
                        break
                    at = end + 1
                else:
                    unclosed = True
                    at = body_start
                    break
            if unclosed:
                # The rest is one unclosed body. Scan it here as a fresh shell text
                # rather than recursing, so a chain of misread openers cannot spend
                # the nesting cap.
                stack = ["code"]
                pending = []
                escaped = set()
                word_ends = set()
                if next_arith < at:
                    found_arith = text.find("((", at)
                    next_arith = n + 1 if found_arith == -1 else found_arith
                closes = _paren_closes(text[at:]) if next_arith <= n else {}
                if closes:
                    closes = {k + at: v + at for k, v in closes.items()}
                i = at
                continue
            pending = []
            i = at
            continue
        i += 1
    return "".join(out)


def _glob_is_active(text: str) -> bool:
    """Whether *text* has an unquoted glob or tilde character."""
    from .shell_normalizer import _iter_shell_chars  # imports this module

    return any(step.active and step.char in "*?[~" for step in _iter_shell_chars(text))


def _unquoted_brace_words(text: str) -> "frozenset[str]":
    """Unquoted brace groups, such as ``{,}`` or ``{pod,}``."""
    from .shell_normalizer import _iter_shell_chars  # imports this module

    found: "set[str]" = set()
    for step in _iter_shell_chars(text):
        if step.char != "{" or not step.active:
            continue
        end = text.find("}", step.offset + 1)
        if end != -1:
            found.add(text[step.offset : end + 1])
    return frozenset(found)


def _subcommand_word_role(word: str, brace_words: "frozenset[str]", glob_active: bool) -> str:
    """How *word* reads in a subcommand slot.

    ``safe`` advances past a literal non-mint subcommand, ``pod`` and ``token``
    enter their minting slots, and ``stay`` keeps an expansion, substitution,
    brace or glob unresolved so the twin's refusal stands."""
    if "$" in word or "`" in word:
        return "stay"
    if "{" in word or "}" in word:
        if brace_words:
            return "stay"
        return "safe"
    if glob_active and any(char in word for char in "*?[~"):
        return "stay"
    return word if word in {"pod", "token"} else "safe"


def _mask_shell_frames(text: str) -> str:
    """*text* with shell-wrapper payloads blanked, for the non-shell payload walk.

    ``eval``/``source``/``bash`` payloads are read execution-aware by
    :func:`_extra_shell_frames`; leaving them in this text would also return
    their globally-resolved form as a base frame.
    """
    from .shell_commands import read_commands

    spans: "list[tuple[int, int]]" = []
    for command in read_commands(text, heredocs=True):
        words = _frame_words(command)
        index = _frame_program_index(words)
        if index >= len(words):
            continue
        program = words[index].rsplit("/", 1)[-1]
        if program not in {"eval", "source", ".", "bash", "sh"}:
            continue
        if command.words:  # type: ignore[attr-defined]
            argv = command.argv  # type: ignore[attr-defined]
            start = argv[index].start if index < len(argv) else command.words[0].start  # type: ignore[attr-defined]
            spans.append((start, command.words[-1].end))  # type: ignore[attr-defined]
        for doc in command.heredocs:
            spans.append((doc.start, doc.tail if doc.tail >= 0 else doc.end))
    if not spans:
        return text
    chars = list(text)
    for start, end in spans:
        for offset in range(max(0, start), min(len(chars), end)):
            if chars[offset] != "\n":
                chars[offset] = " "
    return "".join(chars)


def _data_bodies_blanked(raw: str) -> str:
    """*raw* with each quoted-tag heredoc body blanked, for finding nested frames.

    A backtick or ``$(`` in a ``<<'EOF'`` body is text: bash expands nothing
    there. A body a shell runs (``bash <<'EOF'``, ``| sh``, sourced stdin) is
    its own frame source and is still read whole; the root frame keeps it too."""
    if "<<" not in raw:
        return raw
    from .shell_commands import read_commands

    spans = [
        (doc.start, doc.end)
        for command in read_commands(raw, heredocs=True)
        for doc in command.heredocs
        if doc.quoted and not doc.arith_held
    ]
    if not spans:
        return raw
    chars = list(raw)
    for start, end in spans:
        for offset in range(max(0, start), min(len(chars), end)):
            if chars[offset] != "\n":
                chars[offset] = " "
    return "".join(chars)


def _extra_shell_frames(
    sources: "list[str]", commands: "dict[str, list[object]]"
) -> "tuple[list[str], list[str], list[bool], bool, bool]":
    """Source/heredoc bodies the ordinary payload walk does not expose.

    A ``source`` body and a heredoc piped into a shell are shell code, not data.
    The former also runs in the enclosing shell, so its function definitions and
    bindings belong to that shell's frame. Literal eval and shell ``-c`` payloads
    are added from the parsing frame's own argv, before an outer quote or a
    misbound variable can hide them.
    """
    from .shell_commands import read_commands
    from .shell_normalizer import _nested_shell_payloads
    from .shell_normalizer_walk import _dequote_token

    seen = set(sources)
    seen_frames: "set[tuple[str, str]]" = set()
    binding_reads = 0
    extra: "list[str]" = []
    extra_bound: "list[str]" = []
    extra_shell: "list[bool]" = []
    source_runs = False
    shell_fed = False
    queue: "list[tuple[str, dict[str, str]]]" = [(source, {}) for source in sources]
    extra_size = 0
    size_cap = _EXTRA_SIZE_FACTOR * sum(len(source) for source in sources) + 4096

    def add(
        body: str,
        source: str,
        position: int,
        source_commands: "list[object]",
        inherited: "dict[str, str]",
        shell: bool,
        walk: bool = True,
        child: bool = False,
    ) -> None:
        if not body or body in seen:
            return
        names = set(inherited)
        names.update(match.group(1) or match.group(2) for match in _VARIABLE_USE_RE.finditer(body))
        if names:
            # Each binding read rescans the source, so bound how many run.
            nonlocal binding_reads
            binding_reads += 1
            if binding_reads > _EXTRA_FRAME_CAP:
                raise _TwinCapReached
            bindings = _bindings_before(source, position, names, inherited, source_commands, child)
        else:
            # A body that reads no variable binds nothing.
            bindings = {}
        bound = _bind_frame_source(body, bindings)
        # One body run at two call sites can see two bindings, so a frame is
        # its body with the values bound where it runs.
        if (body, bound) in seen_frames:
            return
        seen_frames.add((body, bound))
        nonlocal extra_size
        extra_size += len(body)
        if len(extra) >= _EXTRA_FRAME_CAP or extra_size > size_cap:
            # A chain such as ``eval eval eval ...`` re-reads each suffix;
            # bound the work and keep the refusal instead.
            raise _TwinCapReached
        extra.append(body)
        extra_bound.append(bound)
        extra_shell.append(shell)
        if walk:
            queue.append((body, bindings))
        if body not in commands:
            commands[body] = list(read_commands(body, heredocs=True))

    while queue:
        source, inherited = queue.pop(0)
        source_commands = commands[source]
        from .argv_floor_self import _self_frames

        masked = _mask_shell_frames(_data_bodies_blanked(source) if source in sources else source)
        for nested, _tokens in _self_frames(masked)[1:]:
            # The ordinary payload walk already read every nested frame below
            # this one, so queueing it again re-reads the same suffix once per
            # frame (quadratic in a never-closing substitution). Keep it in the
            # frame list, but only walk payloads this pass discovers itself.
            add(
                nested,
                source,
                max(0, source.find(nested)),
                source_commands,
                inherited,
                False,
                walk=False,
            )
        for index, command in enumerate(source_commands):
            words = _frame_words(command)
            program_index = _frame_program_index(words)
            if program_index >= len(words):
                continue
            position = command.words[0].start if command.words else 0  # type: ignore[attr-defined]
            program = words[program_index].rsplit("/", 1)[-1]
            if program in {"source", "."}:
                # A sourced file's stdin is data unless the file itself is
                # stdin (``source /dev/stdin``), where the redirect supplies
                # the script. Only that stdin form marks the context unsafe.
                targets = [word for word in words[program_index + 1 :] if not word.startswith("-")]
                if targets and _is_stdin_path(targets[0]):
                    source_runs = True
                    for doc in command.heredocs:  # type: ignore[attr-defined]
                        add(doc.body, source, position, source_commands, inherited, True)
                    for operator, target in command.redirects:  # type: ignore[attr-defined]
                        if target is not None and operator.raw.startswith("<<<"):
                            add(
                                _dequote_token(target.raw),
                                source,
                                position,
                                source_commands,
                                inherited,
                                True,
                            )
            if program == "eval":
                add(
                    " ".join(words[program_index + 1 :]),
                    source,
                    position,
                    source_commands,
                    inherited,
                    True,
                )
            if program in {"bash", "sh"}:
                # A heredoc is the script only when the shell reads its
                # program from stdin; with a script operand it is data.
                if _shell_reads_stdin(command):
                    for doc in command.heredocs:  # type: ignore[attr-defined]
                        add(
                            doc.body, source, position, source_commands, inherited, True, child=True
                        )
                        shell_fed = True
                try:
                    payloads = _nested_shell_payloads(words)
                except Exception:
                    payloads = []
                for payload in payloads:
                    add(payload, source, position, source_commands, inherited, True, child=True)
            if not command.heredocs:  # type: ignore[attr-defined]
                continue
            following = index
            while following + 1 < len(source_commands) and source_commands[
                following
            ].separator in {  # type: ignore[attr-defined]
                "|",
                "|&",
            }:
                following += 1
                if _shell_reads_stdin(source_commands[following]):
                    for doc in command.heredocs:  # type: ignore[attr-defined]
                        add(
                            doc.body, source, position, source_commands, inherited, True, child=True
                        )
                        shell_fed = True
    return extra, extra_bound, extra_shell, source_runs, shell_fed


def _binding_info(
    text_lower: str,
    sources: "list[str]",
    read_bindings: "dict[str, str]",
) -> "tuple[dict[str, str], frozenset[str], dict[str, str]]":
    """Literal bindings, all bound names, and direct literal bindings.

    The first two drive frame-local resolution. The third leaves out computed and
    appended values, so a dynamic function name is only trusted when a plain
    assignment or a ``read`` supplies it.
    """
    from .shell_normalizer import (
        _SHELL_ASSIGN_RE,
        _resolve_local_assignments,
        _self_tokens,
    )

    twin = literal_quotes_off(text_lower)
    tokens = _self_tokens(twin, resolve=False)
    names = {
        match.group(1) or match.group(2)
        for source in [twin, *sources]
        for match in _VARIABLE_USE_RE.finditer(source)
    }
    bindings: "dict[str, str]" = {}
    if names:
        ordered = sorted(names)
        probes: "list[str]" = []
        for name in ordered:
            probes.extend((f"${name}", ";"))
        resolved = second_reading(lambda: _resolve_local_assignments(tokens + [";", *probes]))
        tail = resolved[-(2 * len(ordered) + 1) :]
        for index, name in enumerate(ordered):
            value = tail[1 + 2 * index]
            if value != f"${name}":
                bindings[name] = value
    bound = set(bindings)
    direct: "dict[str, str]" = {}
    assigned_tokens = list(tokens)
    # sources[0] is the root, already tokenized as *tokens* through its twin.
    for source in sources[1:]:
        assigned_tokens.extend(_self_tokens(source, resolve=False))
    for token in assigned_tokens:
        match = _SHELL_ASSIGN_RE.match(token)
        if match is None:
            continue
        name, plus, value = match.groups()
        bound.add(name)
        if plus:
            continue
        literal = value.rstrip(";&|")
        if literal and not any(char in literal for char in "$`"):
            direct[name] = literal.strip("\"'")
    for name, value in read_bindings.items():
        bound.add(name)
        bindings[name] = value
        direct[name] = value
    return bindings, frozenset(bound), direct


def _bind_frame_source(source: str, bindings: "dict[str, str]") -> str:
    """*source* with its enclosing literal bindings prefixed as assignments."""
    names = sorted(
        {match.group(1) or match.group(2) for match in _VARIABLE_USE_RE.finditer(source)}
    )
    prefix = "".join(
        f"{name}={shlex.quote(bindings[name])}; "
        for name in names
        if name in bindings and bindings[name]
    )
    return prefix + source if prefix else source


def _bindings_before(
    source: str,
    position: int,
    names: "set[str]",
    inherited: "dict[str, str]",
    source_commands: "list[object]",
    child: bool = False,
) -> "dict[str, str]":
    """Bindings visible at *position* in *source*.

    For a *child* shell (``bash -c``, a shell fed a heredoc) a ``read`` value
    reaches the child only when the name is exported (or ``set -a`` is on).

    Assignments resolve over the text before the frame's command. A ``read``
    then overrides a name only when it runs after that name's last assignment,
    so a later reassignment still wins and an earlier one cannot move an
    ``eval``'s value.
    """
    from .shell_commands import read_commands
    from .shell_normalizer import (
        _SHELL_ASSIGN_RE,
        _resolve_local_assignments,
        _self_tokens,
    )

    bindings = dict(inherited)
    twin_source = literal_quotes_off(source)
    prefix = twin_source[:position]
    ordered = sorted(names)
    if ordered:
        tokens = _self_tokens(prefix, resolve=False)
        probes: "list[str]" = []
        for name in ordered:
            probes.extend((f"${name}", ";"))
        resolved = second_reading(lambda: _resolve_local_assignments(tokens + [";", *probes]))
        tail = resolved[-(2 * len(ordered) + 1) :]
        for index, name in enumerate(ordered):
            value = tail[1 + 2 * index]
            if value != f"${name}":
                bindings[name] = value
    assigned_at: "dict[str, int]" = {}
    reads: "list[tuple[int, str, str]]" = []
    depth = 0
    conditional = False
    piped = False
    unreachable = False
    for command in read_commands(twin_source, heredocs=True):
        if not command.words:
            if command.separator == "(":
                depth += 1
            elif command.separator == ")":
                depth = max(0, depth - 1)
            continue
        start = command.words[0].start
        if start >= position:
            break
        if (
            depth == 0
            and conditional
            and not piped
            and not unreachable
            and command.separator not in {"|", "|&"}
        ):
            # A read on the right of &&/|| may run in this shell: bind it, so any
            # reachable value is judged, but let no assignment or unset there drop
            # an earlier one.
            for name, value in _read_bindings([command]).items():
                reads.append((start, name, value))
        if depth == 0 and not conditional:
            end = command.words[-1].end
            for token in _self_tokens(twin_source[start:end], resolve=False):
                match = _SHELL_ASSIGN_RE.match(token)
                if match is not None:
                    assigned_at[match.group(1)] = start
            words = _frame_words(command)
            if words and words[0] == "unset":
                # An unconditional unset drops any earlier read of the name.
                for word in words[1:]:
                    if not word.startswith("-"):
                        assigned_at[word] = start
            if command.separator not in {"|", "|&"}:
                # A read feeding a pipe runs in a subshell; the parent keeps its value.
                for name, value in _read_bindings([command]).items():
                    reads.append((start, name, value))
        # A read on the right of &&/|| or in a pipeline does not definitely
        # run in this shell; a subshell's read never writes the parent.
        conditional = command.separator in {"&&", "||", "|", "|&"}
        piped = command.separator in {"|", "|&"}
        # ``false && x`` and ``true || x`` never run x.
        words_now = _frame_words(command)
        unreachable = (words_now == ["false"] and command.separator == "&&") or (
            words_now in (["true"], [":"]) and command.separator == "||"
        )
    exported: "set[str] | None" = None
    if child:
        exported = _exported_names(twin_source[:position])
    for read_at, name, value in reads:
        if exported is not None and "*" not in exported and name not in exported:
            # Bash keeps an unexported read value in the parent shell.
            continue
        if read_at >= assigned_at.get(name, -1):
            bindings[name] = value
    return bindings


def _exported_names(prefix: str) -> "set[str]":
    """Names *prefix* marks for export; ``*`` when ``set -a`` may export all."""
    import re

    if re.search(r"\bset\s+(?:-\w*a|-o\s+allexport)", prefix):
        return {"*"}
    names: "set[str]" = set()
    for match in re.finditer(r"\b(?:export|declare|typeset|local|readonly)\b([^;&|\n]*)", prefix):
        for word in match.group(1).split():
            names.add(word.split("=", 1)[0])
    return names


# Any spelling of the name PATH. Each match keeps the twin's refusal unless it is
# proven harmless: a path segment, or a bare argument of a command that writes no
# variable. Anything else (an array element, a nameref target, an indirect or
# computed name) fails closed.
_PATH_NAME_RE = re.compile(r"(?<![\w$])path\b")
_SUBSTITUTED_PATH_RE = re.compile(r"(?:\$\(|<\(|`)[^)`]*(?<![\w$/])path\b")
# Programs whose bare ``path`` operand can still name or reach a variable.
_NAME_REACHERS = frozenset(
    {
        "hash",
        "enable",
        "alias",
        "eval",
        "source",
        ".",
        "env",
        "exec",
        "command",
        "builtin",
        "bash",
        "sh",
        "export",
        "declare",
        "typeset",
        "local",
        "readonly",
    }
)


def _harmless_path_segment(text: str, start: int, end: int) -> bool:
    """Whether the ``path`` at *start*..*end* is a segment of a file path."""
    return (start > 0 and text[start - 1] == "/") or text[end : end + 1] in ("/", ".")


def _path_name_count(text: str) -> int:
    """How many PATH names *text* holds outside a file-path segment."""
    return sum(
        1
        for m in _PATH_NAME_RE.finditer(text)
        if not _harmless_path_segment(text, m.start(), m.end())
    )


# Wrappers that only run the program named next when given no option or
# assignment, so that program decides whether a ``path`` operand is harmless.
_STATIC_WRAPPERS = frozenset({"command", "env", "builtin"})


def _past_static_wrappers(words: "list[str]", index: int) -> int:
    """The index of the program a bare ``command``/``env``/``builtin`` chain runs."""
    while index < len(words) and words[index] in _STATIC_WRAPPERS:
        following = words[index + 1 : index + 2]
        if not following or not re.fullmatch(r"[a-z_][\w.-]*", following[0]):
            # An option, an assignment or an expansion: not statically resolved.
            return index
        index += 1
    return index


def _unproven_path_names(text_lower: str, commands: "list[object]") -> bool:
    """Whether *text_lower* names PATH anywhere not proven harmless."""
    names = [
        m
        for m in _PATH_NAME_RE.finditer(text_lower)
        if not _harmless_path_segment(text_lower, m.start(), m.end())
    ]
    # A split spelling (``P'ATH'``, ``PA\\TH``) names PATH only after quote
    # removal, as a nameref target or an indirect name's value does.
    split = 0
    for command in commands:
        for word, arg in zip(_frame_words(command), command.argv):  # type: ignore[attr-defined]
            split += max(_path_name_count(word) - _path_name_count(arg.raw.lower()), 0)
    if not names and not split:
        return False
    # A ``path`` printed inside a substitution can become a name, so it is never
    # proven harmless.
    if _SUBSTITUTED_PATH_RE.search(text_lower):
        return True
    harmless = 0
    for command in commands:
        words = _frame_words(command)
        index = _frame_program_index(words)
        if index >= len(words):
            continue
        index = _past_static_wrappers(words, index)
        if index >= len(words):
            continue
        program = words[index].rsplit("/", 1)[-1]
        if program in _NAME_WRITERS or program in _NAME_REACHERS:
            continue
        # A bare ``path`` operand cancels only the one name it adds: its raw
        # match, or its split spelling counted above.
        harmless += sum(1 for word in words[index + 1 :] if word == "path")
    return len(names) + split > harmless


# A word that assigns PATH: a prefix or export/declare operand, ``let`` or
# arithmetic, or a ``${PATH:=...}`` default.
_PATH_WRITE_RE = re.compile(r"(?<![\w$.-])path\s*[-+*/%^|&]?=(?!=)|\$\{path:?=")
# Builtins whose bare operand names a variable they write (or unset).
_NAME_WRITERS = frozenset(
    {
        "read",
        "export",
        "declare",
        "typeset",
        "local",
        "readonly",
        "unset",
        "printf",
        "getopts",
        "mapfile",
        "readarray",
        "for",
        "select",
        "let",
    }
)


def _writes_path(words: "list[str]", program_index: int) -> bool:
    """Whether one parsed command can change PATH, so a CLI lookup can resolve elsewhere."""
    if any(_PATH_WRITE_RE.search(word) for word in words):
        return True
    if program_index >= len(words):
        return False
    program = words[program_index].rsplit("/", 1)[-1]
    if program in _NAME_WRITERS and "path" in words[program_index + 1 :]:
        return True
    return False


def _rebinds_lookup(program: str, operands: "list[str]") -> bool:
    """Whether ``hash -p`` or ``enable -f`` binds a name that can be the CLI."""
    flag = {"hash": "-p", "enable": "-f"}.get(program)
    if flag is None or not any(word.startswith("-") and flag[1] in word for word in operands):
        return False
    from .vocabulary import _SELF_NAME_RE

    return any(
        "$" in word or _SELF_NAME_RE.search(word) for word in operands if not word.startswith("-")
    )


def _mint_frame_view_uncached(text_lower: str, raw_text: "str | None" = None) -> _MintFrameView:
    """One cached frame-local view for the mint predicate and its carve-out.

    Each frame is read with the quote removal of the shell that parses it. A
    frame the ordinary payload walk misses -- a ``source`` body or a heredoc
    fed to a shell -- is added here. Bindings come from the quote-literal twin,
    so a lone quote cannot misbind a value the nested shell expands. The
    submitted text is read beside its lowercase form when it is given, so
    case-distinct Bash names stay distinct in a frame's prefix.
    """
    from .shell_commands import read_commands
    from .vocabulary import _SELF_NAME_RE, _SELF_PROGRAM_RE

    submitted = raw_text if raw_text is not None and raw_text.lower() == text_lower else text_lower
    raw_base_sources: "list[str]" = [submitted]
    raw_commands: "dict[str, list[object]]" = {
        source: list(read_commands(source, heredocs=True)) for source in raw_base_sources
    }
    raw_extra, raw_extra_bound, extra_shell, source_runs, shell_fed = _extra_shell_frames(
        raw_base_sources, raw_commands
    )
    base_sources: "list[str]" = [text_lower]
    extra = [source.lower() for source in raw_extra]
    sources = [*base_sources, *extra]
    commands: "dict[str, list[object]]" = {
        source: list(read_commands(source, heredocs=True)) for source in sources
    }
    if len(sources) == 1:
        # No nested frame reads an enclosing binding, so the binding pass would
        # only re-tokenize the root text the payload walk already read.
        bindings: "dict[str, str]" = {}
        bound: "frozenset[str]" = frozenset()
        direct: "dict[str, str]" = {}
    else:
        read_bindings = _read_bindings(
            [command for source in sources for command in commands[source]]
        )
        bindings, bound, direct = _binding_info(text_lower, sources, read_bindings)
    if submitted == text_lower:
        raw_bindings = bindings
    elif len(sources) == 1:
        raw_bindings = {}
    else:
        raw_sources = [submitted, *raw_extra]
        for source in raw_sources:
            if source not in raw_commands:
                raw_commands[source] = list(read_commands(source, heredocs=True))
        raw_read_bindings = _read_bindings(
            [command for source in raw_sources for command in raw_commands[source]]
        )
        raw_bindings = _binding_info(submitted, raw_sources, raw_read_bindings)[0]

    # A parsed write to PATH (a prefix, export, read, declare...) can put another
    # program behind the literal CLI word, so the carve-out does not apply; the
    # word ``path`` as an argument or a directory name writes nothing.
    danger = (
        source_runs
        or shell_fed
        or _unproven_path_names(
            text_lower, [command for source in sources for command in commands[source]]
        )
    )
    context_sources = [
        sources[0],
        *[source for source, shell in zip(extra, extra_shell) if shell],
    ]
    for index, source in enumerate(context_sources):
        source_commands = commands[source]
        if index == 0:
            if _defines_self_function(source_commands):
                danger = True
        elif _starts_self_function(source_commands):
            # The parent eval/source/bash payload decides whether this frame's
            # function can run; the frame itself is not a simple command.
            continue
        for command in source_commands:
            words = _frame_words(command)
            program_index = _frame_program_index(words)
            if _writes_path(words, program_index):
                danger = True
                break
            if program_index >= len(words):
                continue
            program = words[program_index].rsplit("/", 1)[-1]
            if _rebinds_lookup(program, words[program_index + 1 :]):
                # A lookup rebind can name the CLI through a variable.
                danger = True
            if program == "alias":
                for word in words[program_index + 1 :]:
                    # Only an alias whose name can be the CLI word, or whose
                    # text names the CLI, can change what the literal word runs.
                    name = word.split("=", 1)[0]
                    if "$" in name or _SELF_NAME_RE.search(_resolve_direct_text(word, direct)):
                        danger = True
            sourced = (
                words[program_index + 1 : program_index + 2]
                if program in {"builtin", "command"}
                else [program]
            )
            if any(word in {"source", "."} for word in sourced):
                # A sourced file is unread code: it can define the CLI's name.
                danger = True
            if program in {"eval", "source", "."}:
                payload = " ".join(words[program_index + 1 :])
                if _payload_mentions_self(payload, direct) or _payload_missing_bindings(
                    payload, bound
                ):
                    danger = True
            if program in {"bash", "sh"}:
                from .shell_normalizer import _nested_shell_payloads

                try:
                    payloads = _nested_shell_payloads(words)
                except Exception:
                    payloads = []
                for payload in payloads:
                    if _payload_mentions_self(payload, direct) or _payload_missing_bindings(
                        payload, bound
                    ):
                        danger = True
            if danger:
                break
            for word_index, word in enumerate(words):
                if _SELF_PROGRAM_RE.fullmatch(word):
                    if word_index != program_index:
                        danger = True
                        break
                    raw = command.argv[word_index].raw  # type: ignore[attr-defined]
                    if any(char in raw for char in "'\"\\"):
                        # The carve-out is for a literal program word. A quoted
                        # spelling still names the CLI, but keeps the full refusal.
                        danger = True
                        break
                elif _SELF_NAME_RE.search(word):
                    danger = True
                    break
            if danger:
                break
        if danger:
            break

    bound_sources = [submitted, *raw_extra_bound]
    frames = tuple(
        _MintFrame(
            source,
            bound_sources[index],
            True if index == 0 else extra_shell[index - len(base_sources)],
        )
        for index, source in enumerate(sources)
    )
    view = _MintFrameView(frames, not danger, len(base_sources), raw_bindings)
    return view


def _mint_frame_view(text_lower: str, raw_text: "str | None" = None) -> _MintFrameView:
    """The frame view. A reader that raises surfaces as _TwinCapReached, which fails closed."""
    from .shell_commands import _CALL_VIEWS

    memo = _CALL_VIEWS.get()
    key = ("mint_frame_view", text_lower, raw_text)
    if memo is not None and key in memo:
        return memo[key]
    try:
        view = _mint_frame_view_uncached(text_lower, raw_text)
    except Exception as exc:  # judged() skips a root-only view: take the cap's verdict
        raise _TwinCapReached from exc
    if memo is not None:
        memo[key] = view
    return view


def _argument_only_variables(text_lower: str) -> "frozenset[str]":
    """Names of variables *text_lower* uses only as arguments after a selected subcommand.

    The twin resolves a variable the raw reading cannot. That may add a refusal only
    where the variable supplies the program or the subcommand; after a subcommand the
    word is an argument, and reading it as the mint verb turns a log query into a mint.
    A name that also stands in a program or subcommand position, or any ``$( )`` word
    there, is left out so its refusal stands."""
    from .argv_floor_self import (  # imports this module
        _self_module_flag_scan,
        _self_program_index,
    )
    from .argv_floor_self_cli import _WORD_STOP
    from .shell_normalizer import (
        _REDIRECT_START_RE,
        _is_self_program,
        _redirect_consumes_next,
        _self_tokens,
        _strip_redirect,
    )

    if "$" not in text_lower:
        return frozenset()
    if "\r" in text_lower:
        # A CR reads differently in bash, cmd.exe and PowerShell; no exemption.
        return frozenset()
    if text_lower.startswith("running: running: "):
        # Only one kiro-cli title prefix is read past.
        return frozenset()
    view = _mint_frame_view(text_lower)  # _TwinCapReached reaches judged(), which fails closed
    if not view.context_safe:
        return frozenset()
    frame_sources = [
        view.frames[0].source,
        *(frame.source for frame in view.frames[1:] if frame.shell),
    ]
    tokens: "list[str]" = []
    for source in frame_sources:
        if tokens:
            tokens.append(";")
        tokens.extend(_self_tokens(source, resolve=False))
    scan = _self_module_flag_scan(tokens)
    brace_words = _unquoted_brace_words(text_lower)
    glob_active = _glob_is_active(text_lower)
    program: "set[str]" = set()
    argument: "set[str]" = set()
    argument_uses: "dict[str, set[int]]" = {}
    unknown = False

    def name_of(word: str) -> "str | None":
        m = re.fullmatch(r"\$\{?([a-z_]\w*)\}?", word)
        return m.group(1) if m else None

    for i, _token in enumerate(tokens):
        prog_idx = _self_program_index(tokens, i, scan)
        if prog_idx is None or not _is_self_program(tokens[prog_idx]):
            # Only a CLI word written as such opens the argument exemption; the
            # `python -m kiro_crew` form keeps the floor's whole reading.
            continue
        if any(char in "*?[" for char in tokens[prog_idx]):
            # A glob program can expand to the CLI; it is not a written CLI word.
            continue
        position = 0
        skip_target = False
        selected = ""
        selected_word = ""
        argument_safe = False
        unresolved = False
        pod_unresolved = False
        chat_tail_bad = False
        saved_argument = set(argument)
        saved_argument_uses = {name: set(uses) for name, uses in argument_uses.items()}
        for offset, word in enumerate(tokens[prog_idx + 1 :], start=prog_idx + 1):
            bare = word.rstrip(";|&)")
            boundary = bare
            if "$(" in bare or "`" in bare:
                unknown = True
            if selected_word == "chat" and position >= 1 and name_of(word) is None:
                # `chat` keeps its exemption only when every later word is a
                # plain argument. A redirection, an operator, `!` or a CR ends
                # it, as `_only_arguments_follow` decides for the written form.
                if any(char in _WORD_STOP for char in word) or "!" in word or "\r" in word:
                    chat_tail_bad = True
            if skip_target:
                # A separate redirection target is a filename, not an argv word.
                skip_target = False
            else:
                is_redirect, expects_target = _redirect_consumes_next(bare)
                if is_redirect:
                    skip_target = expects_target
                    bare = "" if _REDIRECT_START_RE.match(bare) else _strip_redirect(bare)
                if bare:
                    if bare.startswith("-") and name_of(bare) is None:
                        pass
                    elif position == 0:
                        name = name_of(bare)
                        if unresolved:
                            # An expansion in the subcommand slot fails closed;
                            # a later literal cannot make it safe.
                            if name is not None:
                                program.add(name)
                            argument_safe = False
                        else:
                            role = _subcommand_word_role(bare, brace_words, glob_active)
                            if role in {"pod", "token"}:
                                if name is not None:
                                    program.add(name)
                                position = 1
                                selected = role
                                selected_word = bare
                                argument_safe = False
                            elif role == "safe":
                                if name is not None:
                                    program.add(name)
                                position = 1
                                selected_word = bare
                                argument_safe = True
                            else:
                                unresolved = True
                                if name is not None:
                                    program.add(name)
                                argument_safe = False
                    elif position == 1 and selected == "token":
                        # The top-level token command mints with any arguments,
                        # so no later variable is only an argument.
                        name = name_of(bare)
                        if name is not None:
                            program.add(name)
                        position += 1
                    elif position == 1 and selected == "pod":
                        role = _subcommand_word_role(bare, brace_words, glob_active)
                        name = name_of(bare)
                        if name is not None:
                            # The variable is the pod token verb candidate.
                            program.add(name)
                            pod_unresolved = True
                        elif role == "safe":
                            position = 2
                            # `pod exec` forwards the rest as the pod's own kirocrew
                            # argv, so a variable there can supply its verb; the
                            # other pod subcommands take plain arguments. Once the
                            # subcommand itself is unresolved, no later word is a
                            # plain argument either.
                            argument_safe = not pod_unresolved and bare != "exec"
                        elif role in {"pod", "token"}:
                            pod_unresolved = True
                            position = 2
                            argument_safe = False
                        else:
                            # A brace or glob pod subcommand stays unresolved; the
                            # pod name after it is not a literal safe subcommand.
                            pod_unresolved = True
                    else:
                        name = name_of(bare)
                        if name is not None:
                            if argument_safe:
                                argument.add(name)
                                argument_uses.setdefault(name, set()).add(offset)
                            else:
                                program.add(name)
                        position += 1
            if word != boundary or word.endswith("\n"):
                break
        if chat_tail_bad:
            argument = saved_argument
            argument_uses = saved_argument_uses
    if unknown:
        return frozenset()
    # A variable word that is the program itself is a mint position too.
    for token in tokens:
        name = name_of(token)
        if name is not None and name not in argument:
            program.add(name)
    # Replacing every use of a name is safe only when the text has no other use
    # of it: an assignment value, another command's argv, a quoted shell body or
    # a here-string is a place a mint verb can stand.
    uses = _variable_uses(text_lower)
    return frozenset(
        name for name in argument - program if uses.get(name, 0) == len(argument_uses.get(name, ()))
    )


def _without_variables(text: str, names: "frozenset[str]") -> str:
    """*text* with each use of the named variables replaced by a plain word."""
    for name in names:
        text = re.sub(r"\$\{" + re.escape(name) + r"\}|\$" + re.escape(name) + r"\b", "x", text)
    return text


def _may_name_mint(text_lower: str) -> bool:
    """Cheap necessary condition for a credential mint, for the fail-closed path.

    A heredoc too deep to twin may hide the name or the verb behind quoting, so the name
    or the verb with its quotes and backslashes taken off is enough to keep refusing.
    A command that holds neither cannot mint, so it stays allowed."""
    stripped = re.sub(r"[\"'\\]", "", text_lower)
    return any(word in stripped for word in ("kiro", "token"))


def _data_bodies_kept(raw: str, raw_twin: str) -> str:
    """*raw_twin* with each here-document body the mint floor's data view blanks in
    *raw* put back as written: a body the command as written reads as data stays data
    (a Python ``\\'`` is not a shell quote). Every other body stays twinned."""
    if raw_twin == raw or "<<" not in raw:
        return raw_twin
    lower = raw.lower()
    # The mint floor's own guard: it takes no data view of such a text.
    if "\r" in lower or any("<<" in line and line.endswith("\\") for line in lower.split("\n")):
        return raw_twin
    from .argv_floor_self import _heredoc_data_view  # imports this module

    view = _heredoc_data_view(raw)
    if len(view) != len(raw):
        return raw_twin
    return "".join(r if v != r else t for r, v, t in zip(raw, view, raw_twin))


def _double_quote_unescape(text: str) -> str:
    """*text* with the backslashes bash removes inside double quotes removed.

    A ``bash -c "..."`` payload reaches the inner shell without the backslash
    before ``$``, a backtick, ``"``, ``\\`` or a newline. ``_self_frames`` keeps
    those backslashes, so a frame from a double-quoted payload is twinned from
    the text the inner shell actually parses.
    """
    out: "list[str]" = []
    i = 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text) and text[i + 1] in '$`"\\\n':
            if text[i + 1] != "\n":
                out.append(text[i + 1])
            i += 2
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def twinned(predicate: "Callable[..., bool]") -> "Callable[..., bool]":
    """*predicate* over the text, then over each shell frame's own quote-literal twin.

    A nested ``bash -c`` payload is parsed by the inner shell after the outer
    shell has removed its quoting, so twinning the whole command first changes
    the program the inner shell runs. The frame extractor owns that boundary:
    each frame's source is twinned on its own and judged as one shell layer.
    """

    def variants(source: str, raw_source: "str | None") -> "list[tuple[str, str | None]]":
        base = raw_source if raw_source is not None else source
        out: "list[tuple[str, str | None]]"
        if raw_source is None:
            out = [(literal_quotes_off(base), None)]
        else:
            raw_twin = _data_bodies_kept(base, literal_quotes_off(base))
            out = [(raw_twin.lower(), raw_twin)]
        if "<<" in source and "'" in source:
            if raw_source is None:
                out.append((literal_quotes_off(base, _data_quotes=True), None))
            else:
                data_raw = _data_bodies_kept(base, literal_quotes_off(base, _data_quotes=True))
                out.append((data_raw.lower(), data_raw))
        unescaped = _double_quote_unescape(source)
        if unescaped != source:
            if raw_source is None:
                out.append((literal_quotes_off(unescaped), None))
            else:
                raw_unescaped = _double_quote_unescape(raw_source)
                raw_twin = _data_bodies_kept(raw_unescaped, literal_quotes_off(raw_unescaped))
                out.append((raw_twin.lower(), raw_twin))
        return out

    def judged(
        text_lower: str,
        *args: object,
        raw_text: "str | None" = None,
        _skip_argument_carve: bool = False,
        **kw: object,
    ) -> bool:
        names: "frozenset[str] | None" = None

        def argument_names() -> "frozenset[str]":
            nonlocal names
            if names is None:
                # The root text's context governs every frame: a function or a
                # re-fed CLI line in an outer frame changes what an inner one runs.
                names = _argument_only_variables(text_lower)
            return names

        def argument_only_allows(text: str, raw: "str | None", frame_only: bool) -> bool:
            """Whether removing the argument-only variable uses lifts the refusal."""
            used = argument_names()
            if not used:
                return False
            plain = _without_variables(text, used)
            if plain == text:
                return False
            plain_raw = None if raw is None else _without_variables(raw, used)
            return not second_reading(
                lambda: predicate(plain, *args, raw_text=plain_raw, frame_only=frame_only, **kw)
            )

        def holds(
            twin: str,
            raw_twin: "str | None",
            original: str,
            frame_only: bool,
        ) -> bool:
            if twin == original:
                return False
            if not second_reading(
                lambda: predicate(twin, *args, raw_text=raw_twin, frame_only=frame_only, **kw)
            ):
                return False
            # The refusal stands unless it comes only from a variable that is an
            # argument after a selected subcommand.
            return not argument_only_allows(twin, raw_twin, frame_only)

        # Every refusal the as-written reading makes stands; the argument-only
        # carve-out may lift only a refusal the twin adds (in holds()).
        if predicate(text_lower, *args, raw_text=raw_text, **kw):
            return True

        try:
            raw_twin = None
            if raw_text is not None and raw_text.lower() == text_lower:
                # Twin the submitted text, then lower it: lowering can change the length
                # (``İ`` is two code points lowered), so the two strings need no offset map.
                raw_twin = _data_bodies_kept(raw_text, literal_quotes_off(raw_text))
                twin = raw_twin.lower()
            else:
                twin = literal_quotes_off(text_lower)
                if raw_text is not None and len(raw_text) == len(text_lower):
                    raw_twin = literal_quotes_off(raw_text)
            if holds(twin, raw_twin, text_lower, False):
                return True
            if "<<" in text_lower and "'" in text_lower:
                # The body may be shell code to the command that reads it, or data
                # (cat, a commit message). Judge the data reading beside the code one.
                if raw_text is not None and raw_text.lower() == text_lower:
                    data_raw = _data_bodies_kept(
                        raw_text, literal_quotes_off(raw_text, _data_quotes=True)
                    )
                    data_twin = data_raw.lower()
                else:
                    data_twin = literal_quotes_off(text_lower, _data_quotes=True)
                    data_raw = None
                    if raw_text is not None and len(raw_text) == len(text_lower):
                        data_raw = _data_bodies_kept(
                            raw_text, literal_quotes_off(raw_text, _data_quotes=True)
                        )
                if data_twin != twin and holds(data_twin, data_raw, text_lower, False):
                    return True

            view = _mint_frame_view(text_lower, raw_text)
            sources = [frame.bound.lower() for frame in view.frames]  # raw frames keep case
            raw_sources = None
            if raw_text is not None and raw_text.lower() == text_lower:
                # Local: argv_floor_self imports this module for _is_credential_mint.
                from .argv_floor_self import _self_frames

                candidate: "list[str]" = []
                try:
                    candidate = list(dict.fromkeys(source for source, _ in _self_frames(raw_text)))
                except Exception:
                    # The raw-source alignment is an optimisation. A reader that
                    # raises leaves the frame view's fail-closed verdict in force.
                    candidate = []
                if candidate and len(candidate) == view.base_count:
                    raw_sources = candidate
            for i, source in enumerate(sources):
                if i == 0:
                    # The first holds() already judged the root frame in full.
                    continue
                raw_source = (
                    raw_sources[i] if raw_sources is not None and i < len(raw_sources) else None
                )
                if raw_source is not None:
                    raw_source = _bind_frame_source(raw_source, view.bindings)
                    if raw_source.lower() != source:
                        raw_source = None
                if (
                    i >= view.base_count
                    and second_reading(
                        lambda: predicate(source, *args, raw_text=raw_source, frame_only=True, **kw)
                    )
                    and not argument_only_allows(source, raw_source, True)
                ):
                    return True
                for frame_twin, frame_raw in variants(source, raw_source):
                    if holds(frame_twin, frame_raw, source, True):
                        return True
            return False
        except _TwinCapReached:
            return _may_name_mint(text_lower)

    judged.__wrapped__ = predicate  # type: ignore[attr-defined]
    return judged
