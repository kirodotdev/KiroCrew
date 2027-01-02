"""The whole command with each Windows-suffixed program word read as Windows runs it.

Windows runs ``curl.exe`` as ``curl``; :mod:`kiro_crew.security.deny_gate` matches this
view after the raw command, for the rows that span a separator. On Windows it also judges
:func:`powershell_views` first, the command with blanks added beside its braces and the
strings it hands to ``iex``, ``Invoke-Expression`` or ``[scriptblock]::Create``, and
:func:`env_read_view` after the others, the command with its environment reads spelt as
POSIX ones.
Every submodule a function reads, other than ``shell_normalizer`` and ``deny_gate_nesting``,
is imported when the function runs, so importing this module loads none of them.
"""

from __future__ import annotations

import logging
import re
import shlex
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

from .deny_gate_nesting import _MAX_SUBSTITUTION_DEPTH, _nested_past_cap
from .shell_normalizer import _WIN_PROGRAM_SUFFIXES, _strip_win_program_suffix

logger = logging.getLogger("kiro_crew.security")


def _suffixed_program_words(text: str) -> set[str]:
    """The program words of *text* that end in ``.exe``, ``.cmd`` or ``.bat``.

    The program word of every command (``argv_rules._win_program_index``), at the top level
    and in every nested literal shell payload, as the parser reads it.
    """
    from . import argv_floor, argv_rules
    from . import shell_normalizer as shell

    words: set[str] = set()
    for source in {text, *argv_floor._shell_payload_sources(text)}:
        for piece in shell._CMD_SPLIT_RE.split(source):
            tokens = shell._shell_tokens(piece)
            at = argv_rules._win_program_index(tokens)
            if at is not None and _strip_win_program_suffix(tokens[at]) != tokens[at]:
                words.add(tokens[at])
    return words


def continued_lines_joined(text: str) -> str:
    """*text* with each line that ends in a cmd or PowerShell continuation joined to the next.

    cmd drops a ``^`` that ends a line, with the line end. PowerShell reads a backtick that
    ends a line after a blank, with the line end, as a blank; right after a word, as at the
    end of a code span in a commit message, it escapes the next character (the LF, or the CR
    of a CRLF) into that word instead (Windows PowerShell 5.1). ``kirocrew ^``, or ``kirocrew``
    with a blank and a backtick, with ``stop`` on the next line runs ``kirocrew stop`` there.
    Quotes are not read: a mark that ends a line inside a string is joined too.
    """
    text = text.replace("^\r\n", "").replace("^\n", "")
    out, at = [], 0
    while (i := text.find("`", at)) >= 0:
        end = 2 if text.startswith("\r\n", i + 1) else 1 if text.startswith("\n", i + 1) else 0
        if end and (i == 0 or text[i - 1].isspace()):
            out.append(text[at:i] + " ")
            at = i + 1 + end
        else:
            out.append(text[at : i + 1])
            at = i + 1
    return "".join(out) + text[at:]


def _unsuffixed_whole_views(lower: str) -> list[str]:
    """*lower*, already lowercase, with each Windows-suffixed program word read bare: a
    one-view list, empty when that view is *lower*.

    Each suffixed program word ``_suffixed_program_words`` finds (top level and nested
    literal payloads) is read bare wherever it is written and not followed by a letter,
    digit or ``_``, an argument spelled the same (``curl.exe … -o curl.exe``) included, so
    a nested script's spelling (``bash -c "curl.exe \\"…\\"" | sh``) and a pipe outside it
    read as their bare twins. Where the word goes on (``os.execvp(`` under a program word
    ``os.exe``) it stays as written. The view is matched after the raw string, so it adds
    refusals and never an allow. It is of the whole command because a row that spans a
    separator (``curl .* \\| sh``) is in no segment's view. A failure returns ``[]``: this
    runs in the permission gate, so it costs the view, never the call.
    """
    if not any(s in lower for s in _WIN_PROGRAM_SUFFIXES):
        return []
    view = lower
    try:
        # Longest word first; an occurrence a word character follows keeps its suffix.
        for word in sorted(_suffixed_program_words(lower), key=lambda w: (-len(w), w)):
            bare, parts = _strip_win_program_suffix(word), view.split(word)
            view = parts[0]
            for part in parts[1:]:
                view += (word if part[:1].isalnum() or part[:1] == "_" else bare) + part
    except Exception:
        logger.debug("unsuffixed view failed; raw text only", exc_info=True)
        return []
    return [view] if view != lower else []


# PowerShell ``${env:NAME}`` / ``$env:NAME`` and cmd ``%NAME%``, each read as ``$NAME``.
_ENV_REF_RE = re.compile(
    r"\$\{env:([a-z_][a-z0-9_]*)\}|\$env:([a-z_][a-z0-9_]*)|%([a-z_][a-z0-9_]*)%"
)
# After ``$env:X``: a plain ``=`` (not ``==``) makes it the target of an assignment.
_ASSIGNED_RE = re.compile(r"[ \t]*=(?!=)")
# What may stand before a statement's first word.
_STATEMENT_START_BEFORE = ";&|(\n{"
# shortcut: with any of these (here-strings, comments, hashtables, escapes, subexpressions,
# braced names) before it, a ``$env:NAME = ...`` is a read, since the view cannot tell
# where PowerShell starts a statement after one; a parser would let more plain
# assignments through.
_ASSIGNMENT_BLOCKERS = ('@"', "@'", "<#", "#>", "#", "@{", "`", "$(", "${")
# Before a ``'...'``, any of these lets no quote hide a read (see ``env_read_view``).
_EXPANDING_MARKS = ('@"', "#")


def _first(text: str, marks: "tuple[str, ...]") -> int:
    """Where the first of *marks* starts in *text*, or ``len(text)`` with none."""
    found = [i for i in (text.find(mark) for mark in marks) if i >= 0]
    return min(found, default=len(text))


# The ``env:`` drive with nothing after it lists every variable, as ``env`` does.
_ENV_DRIVE_LIST_RE = re.compile(r"(?<![\w$:-])env:(?=[\s|;&)\"']|\Z)")
# ``env:PATH`` reads one named variable: not a dump, so its ``env`` is not a dump word.
_ENV_DRIVE_NAMED_RE = re.compile(r"(?<![\w$:-])env:(?=[\w*])")
# ``Set-Location`` and the other ``Set-`` cmdlets are not cmd's ``set``.
# Only where a command starts: ``python set-policy.py`` names a file, not a cmdlet.
_SET_CMDLET_RE = re.compile(r"((?:\A|[|;&(\n])[ \t]*)set-(?=\w)")
# cmd's ``findstr`` and PowerShell's ``Select-String`` (alias ``sls``) filter as grep does.
_WIN_FILTER_RE = re.compile(r"(?<![\w-])(?:findstr(?:\.exe)?|select-string|sls)(?![\w-])")
# A Windows lister piped on, where a command starts: cmd's bare ``set``, ``set`` with a
# prefix that can select an AWS name (``set AWS``), or a listing of the bare ``env:``
# drive. Only the filters of that pipeline are read as grep, so
# ``Get-Content env.md | Select-String AWS_`` and ``set PATH | findstr AWS_`` stay what
# they are. The blanks after a start are ``[ \t]``, never a newline, so a start cannot
# overlap the next one's blanks (linear on a run of newlines).
_WIN_LISTER_PIPED_RE = re.compile(
    r"(?:\A|[|;&(\n])[ \t]*(?:cmd(?:\.exe)?[ \t]+/[ck][ \t]+)?[\"']?"
    r"(?:set(?:[ \t]+(\w+))?|(?:get-childitem|gci|ls|dir|get-item|gi)[ \t]+"
    r"(?:-path[ \t]+)?env:)[ \t]*\|"
)
# Secret-bearing AWS name heads, lowercase: ``set <prefix>`` lists them only when the
# prefix is a head of one of these or goes on from one (``set aws_s``, ``set aws_secret_x``).
_AWS_SECRET_HEADS = ("aws_secret", "aws_session", "aws_security", "aws_access")


def _set_prefix_lists_a_secret(prefix: "str | None") -> bool:
    """Whether cmd's ``set <prefix>`` can list a secret-bearing AWS variable."""
    if prefix is None:
        return True
    return any(head.startswith(prefix) or prefix.startswith(head) for head in _AWS_SECRET_HEADS)


# Where the listing's pipeline ends: the next statement or command list separator. A
# newline right after ``|`` (blanks between) goes on with the pipeline, as PowerShell does.
_STATEMENT_END_RE = re.compile(r"[;&\n]")


def _pipeline_end(lower: str, start: int) -> int:
    """Where the pipeline that goes on at *start* ends in *lower*."""
    for end in _STATEMENT_END_RE.finditer(lower, start):
        if end.group() != "\n":
            return end.start()
        j = end.start() - 1
        while j >= 0 and lower[j] in " \t":
            j -= 1
        if j < 0 or lower[j] != "|":
            return end.start()
    return len(lower)


# A ``#`` that starts a word starts a PowerShell line comment.
_COMMENT_START_BEFORE = " \t\n;|&({"


def _literal(lower: str, doubled: "list[bool] | None" = None) -> list[bool]:
    """For each character of *lower*, whether PowerShell takes it as plain text.

    *doubled*, when given, is set True for each character inside a ``"..."`` string.

    True inside a ``'...'`` string (``''`` is a quote inside it) and for the character a
    backtick escapes outside one (`` `$env:X `` is text); a ``'`` inside a ``"..."``
    string, and one a backtick escapes, opens no string. A ``'`` in a ``#`` line comment
    opens no string either; the comment itself is not marked, as the POSIX views read it.
    """
    inside, state, i, n = [False] * len(lower), "", 0, len(lower)
    while i < n:
        ch = lower[i]
        if state == "#":
            if ch == "\n":
                state = ""
        elif state == "'":
            inside[i] = True
            if ch == "'":
                if lower.startswith("''", i):
                    inside[i + 1] = True
                    i += 1
                else:
                    state = ""
        elif ch == "`":
            if i + 1 < n:
                inside[i + 1] = True
            i += 1
        elif ch == '"':
            state = "" if state == '"' else '"'
        elif state == '"':
            if doubled is not None:
                doubled[i] = True
        elif ch == "'" and state == "":
            inside[i], state = True, "'"
        elif ch == "#" and state == "" and (i == 0 or lower[i - 1] in _COMMENT_START_BEFORE):
            state = "#"
        i += 1
    return inside


def env_read_view(lower: str) -> str:
    """*lower*, already lowercase, with Windows environment reads spelt as POSIX ones.

    PowerShell reads a variable as ``$env:NAME`` or ``${env:NAME}`` and cmd as ``%NAME%``;
    ``$env:NAME`` and ``%NAME%`` are read as ``$NAME`` and ``${env:NAME}`` as ``${NAME}``,
    so a row written for ``echo $AWS_SECRET…`` judges ``echo $env:AWS_SECRET…`` the same
    and each braced spelling as its braced POSIX twin. A ``$env:NAME = v`` assignment, where a
    statement starts (after ``;``, a newline, ``&&``, ``||``, ``(`` or ``{``) and outside
    ``"..."``, with none of ``_ASSIGNMENT_BLOCKERS`` before it, sets the variable and
    stays as written; anywhere else it is a read. A ``'$env:X'`` with an ``@"`` or a ``#``
    before it is a read too. ``Get-ChildItem Env:`` lists every variable, as
    ``env`` does, and when such a lister or cmd's ``set`` is piped on, ``findstr`` /
    ``Select-String`` / ``sls`` filter as ``grep`` does, so
    ``Get-ChildItem Env: | Select-String AWS_SECRET`` and ``set | findstr AWS_SECRET`` read
    as the ``env | grep`` dump, while ``Get-Content env.md | Select-String AWS_`` does not.
    ``env:NAME`` reads one variable and ``Set-Location`` is not cmd's ``set``, so neither is
    read as a dump word. A ``$env:X`` inside a PowerShell ``'...'`` string, or after a
    backtick, is text and stays as written, and a listing inside ``'...'`` is no listing; ``%X%`` is read wherever it is, since cmd has no single quote. The caller
    matches this view after the ones it already has, so it can add a refusal, never an allow.
    """
    # shortcut: the listing's pipeline ends at the next ``;`` / ``&`` / newline, quotes
    # not read; a quoted separator ends it early, which can only miss a refusal.
    # shortcut: inside an ``@"`` here-string PowerShell expands ``'$env:X'`` too, and a
    # ``#`` comment (``<#``, or ``#`` after ``)`` / ``}``) may hold an apostrophe the view
    # takes for a quote; the view tracks neither, so after any ``@"`` or ``#`` no
    # ``'...'`` hides a read or a listing. PowerShell reads left to right, so only the
    # text before a read or a listing can change how it is read.
    expanding = _first(lower, _EXPANDING_MARKS)
    literal = _literal(lower)
    view, at = "", 0
    for listing in _WIN_LISTER_PIPED_RE.finditer(lower):
        if (
            listing.end() < at
            or (literal[listing.start()] and expanding >= listing.start())  # a search arg
            or not _set_prefix_lists_a_secret(listing.group(1))
        ):
            continue
        stop = _pipeline_end(lower, listing.end())
        view += lower[at : listing.end()] + _WIN_FILTER_RE.sub("grep", lower[listing.end() : stop])
        at = stop
    view += lower[at:]
    doubled = [False] * len(view)
    quoted = _literal(view, doubled)

    blocked = _first(view, _ASSIGNMENT_BLOCKERS)
    expands = _first(view, _EXPANDING_MARKS)

    def _assigned(m: "re.Match[str]") -> bool:
        # A target is where a statement starts, outside ``"..."``, with a single ``=`` after,
        # with none of ``_ASSIGNMENT_BLOCKERS`` before it.
        if blocked < m.start() or doubled[m.start()] or not _ASSIGNED_RE.match(view, m.end()):
            return False
        j = m.start() - 1
        while j >= 0 and view[j] in " \t":
            j -= 1
        if j < 0:
            return True
        if view[j] in "&|":  # only ``&&`` / ``||`` start one; ``&`` calls, ``|`` pipes
            k = j
            while k >= 0 and view[k] == view[j]:
                k -= 1
            return j - k == 2
        return view[j] in _STATEMENT_START_BEFORE

    def _read(m: "re.Match[str]") -> str:
        if m.group(3) is None and ((quoted[m.start()] and expands >= m.start()) or _assigned(m)):
            return m.group(0)  # ``'$env:X'`` is text, ``$env:X = v`` sets it: no read
        if m.group(1):
            return "${" + m.group(1) + "}"  # judged as POSIX ``${X}`` is
        return "$" + (m.group(2) or m.group(3))

    view = _ENV_REF_RE.sub(_read, view)
    view = _ENV_DRIVE_NAMED_RE.sub("envdrive:", view)
    view = _ENV_DRIVE_LIST_RE.sub("env", view)
    return _SET_CMDLET_RE.sub(r"\1set_", view)


def script_block_view(text: str) -> str:
    """*text* with blanks added beside its braces.

    PowerShell opens a script block at ``{`` and closes it at ``}`` with or without a space,
    so ``&{x}`` runs ``x`` while the shared reader takes ``{x`` for a program word. One pass
    that reads no quotes, comments or here-strings. A backtick with the character after it,
    ``{}``, a ``${name}`` whose name is only letters, digits, ``_`` and ``:``, and the ``${``
    of any other ``${`` stay as written; a ``$`` right after a ``$`` starts no ``${``. Every
    other ``{`` gets a blank after it where it touches a character that is not a blank, and
    one before it only where it touches ``&``, ``.`` or ``$``, the words the shared reader
    would keep it in (``&{x}``, ``.{x}``, ``$${x}``), so ``$HOME/*{a,b}`` keeps its prefix
    as one word; every other ``}`` gets a blank before it where it touches one, and none
    after it.
    """
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "`":
            ch, i = text[i : i + 2], i + 1
        elif text.startswith("${", i) and text[i - 1 : i] != "$":
            end = i + 2
            while end < n and (text[end].isalnum() or text[end] in "_:"):
                end += 1
            if end > i + 2 and text[end : end + 1] == "}":
                ch, i = text[i : end + 1], end
            else:
                ch, i = "${", i + 1
        elif text.startswith("{}", i):
            ch, i = "{}", i + 1
        elif ch in "{}":
            last = out[-1][-1] if out else " "
            before = " " if (last in "&.$" if ch == "{" else not last.isspace()) else ""
            after = " " if ch == "{" and text[i + 1 : i + 2].strip() else ""
            ch = before + ch + after
        out.append(ch)
        i += 1
    return "".join(out)


# PowerShell reads the typographic quotes as the plain ones, and each of these as a blank
# (``IsWhitespace``: the Unicode separators too).
_PS_BLANKS = "\f\v\x85\xa0\u1680\u2028\u2029\u202f\u205f\u3000" + "".join(
    map(chr, range(0x2000, 0x200B))
)
_PS_PLAIN = str.maketrans(
    "\u2018\u2019\u201a\u201b\u201c\u201d\u201e" + _PS_BLANKS, "''''\"\"\"" + " " * len(_PS_BLANKS)
)
_PS_BLANK = r"(?:[ \t]|`\r?\n)"
_PS_DASH = "[-\u2013\u2014\u2015]"
# Any other parameter before the command, abbreviated or not: ``-Verbose`` and ``-Debug`` are
# switches, and every other one a cmdlet takes has a value.
_PS_OTHER = (
    rf"(?:{_PS_BLANK}+{_PS_DASH}(?:[vd]\w*(?::\$?\w+)?"
    rf"|[abe-uw-z]\w*(?::{_PS_BLANK}*|{_PS_BLANK}+)(?:[+$\w]+|'[^'\n]*'|\"[^\"\n]*\")))*"
)
# ``iex`` / ``Invoke-Expression``, or ``[scriptblock]::Create(``, up to its first argument.
_STRING_RUNNER_RE = re.compile(
    r"(?P<quote>['\"]?)(?:microsoft\.powershell\.utility\\)?(?:iex|invoke-expression)(?P=quote)"
    rf"(?={_PS_BLANK}|\(){_PS_OTHER}"
    rf"(?:{_PS_BLANK}+{_PS_DASH}c(?:o(?:m(?:m(?:a(?:nd?)?)?)?)?)?(?=[:'\"(@ \t`]):?)?"
    rf"(?:{_PS_BLANK}|\()*"
    r"|\[(?:system\.management\.automation\.)?scriptblock\]\s*::\s*create\s*\([\s(]*",
    re.IGNORECASE,
)
# What a statement may open with before its command: what it assigns (``[int]$x.y[0] =``, a
# hashtable's ``key =``), ``return``, ``throw`` or ``exit``, or the ``.`` that calls.
_BEFORE_COMMAND_RE = re.compile(
    r"(?:\[[^\]\n]+\][ \t]*)*\$(?:\{[^}\n]+\}|[\w:]+)(?:\.\w+|\[[^\]\n]*\]|[ \t]*,[ \t]*\$[\w:]+)*"
    r"[ \t]*(?:[-+*/%]|\?\?)?=|[\w-]+[ \t]*=|(?:return|throw|exit)\b|\.(?=[ \t(])",
    re.IGNORECASE,
)
# PowerShell starts a comment at a ``#`` after any of these, and ends it with the line.
_PS_COMMENT_BEFORE = _COMMENT_START_BEFORE + ")}\r"
_LINE_END_RE = re.compile(r"[\r\n]|\Z")
# After an argument ``--%`` of any command the rest of the line is text, up to a ``|`` or ``&&``
# outside double quotes.
_VERBATIM_RE = re.compile(r"(?<=\s)--%(?=\s)(?:\"[^\"\n]*(?:\"|(?=\n)|\Z)|[^\"\n|&]|&(?!&))*")
# A token that is or may be a ``--%``, spelled with quotes or escapes too.
_MAYBE_VERBATIM_RE = re.compile(
    r"(?<![^\s'\")\]&,>:}|])(?:(?P<q>['\"])--%(?P=q)(?=[\s;|&(){}]|\Z)"
    r"|`?(?:-|u\{0*2d\})['\"`]*(?:-|u\{0*2d\})['\"`]*(?:%|u\{0*25\})['\"`]*(?=[\s;|&(){},]|\Z))",
    re.IGNORECASE,
)
# Where a command can start, whatever the quotes around it say.
_ANY_START_RE = re.compile(r"(?:\A|[;|&(){}=\n]|#>|\.(?=\s)|\b(?:return|throw|exit)\b)[\s`]*", re.I)
# ``$$``, and a whole ``${name}``, which no quote, ``$(`` or ``}`` in it ends.
_PS_VARIABLE = r"\$\$|\$\{(?:`.|[^`{}])+\}"
_PS_VARIABLE_RE = re.compile(_PS_VARIABLE, re.DOTALL)
_LONE_CR_RE = re.compile(r"\r(?!\n)")
# A string PowerShell takes as written, and what opens one it expands.
_PS_PLAIN_RE = re.compile(
    r"@'[^\S\n]*\n(?:(?P<here>.*?)\r?\n)??'@|'(?P<one>(?:[^']|'')*)'", re.DOTALL
)
_PS_HERE_RE = re.compile(r"@'[^\S\n]*\n")
# A here-string's own newline is left to read: in an empty one it is the closing mark's too.
_PS_OPENS_RE = re.compile(r"@\"[^\S\n]*(?=\n)|\"")
# In an expanding string: an escape, ``""``, or a ``$( )`` that holds nothing but a string; a
# variable stays as written.
# PowerShell 7 reads the ``u{41}`` escape, and Windows PowerShell leaves its text as it is.
_PS_EXPANDS_RE = re.compile(
    rf"{_PS_VARIABLE}|"
    r"`(u\{[0-9a-fA-F]{1,6}\}|.)|(\"\")|\$\(\s*(?:'((?:[^']|'')*)'|\"([^\"`$]*)\")\s*\)",
    re.DOTALL,
)
# A form feed and a vertical tab are blanks to PowerShell.
_PS_ESCAPES = {
    "n": "\n", "r": "\r", "t": "\t", "0": "", "a": "\a", "b": "\b", "f": " ", "v": " "
}  # fmt: skip
_PS_PLUS_RE = re.compile(r"\s*\+\s*")
_PS_GROUP_END_RE = re.compile(r"\s*\)")


# A reading past the substitution cap, which the gate refuses with that cap's note.
_TOO_DEEP = "$(" * (_MAX_SUBSTITUTION_DEPTH + 1)


def _skipped(text: str, at: int) -> int:
    """The length of the string taken as written or the comment at *at*, to the end of *text*
    when nothing closes it; 0 when neither starts there."""
    if text[at] == "'":
        opened, closer = at + 1, "'"
    elif here := _PS_HERE_RE.match(text, at):
        opened, closer = here.end() - 1, "\n'@"
    elif text[at] == "#" and (at == 0 or text[at - 1] in _PS_COMMENT_BEFORE):
        line_end = _LINE_END_RE.search(text, at)
        return (line_end.start() if line_end else len(text)) - at
    elif text.startswith("<#", at):
        opened, closer = at + 2, "#>"
    else:
        return 0
    end = text.find(closer, opened)
    return (len(text) if end < 0 else end + len(closer)) - at


def _string_end(text: str, at: int, closer: str) -> int:
    """Where the expanding string whose text starts at *at* meets its own *closer*, past each
    ``$( )`` in it and the strings and comments that one holds; -1 when nothing closes it."""
    held = [closer]
    while at < len(text):
        top, step = held[-1], 1
        opens = _PS_OPENS_RE.match(text, at) if top == ")" else None
        if text[at] == "`" or top == '"' and text.startswith('""', at):
            step = 2
        elif text.startswith(top, at):
            held.pop()
            if not held:
                return at
            step = len(top)
        elif variable := _PS_VARIABLE_RE.match(text, at):
            step = len(variable[0])
        elif top != ")":
            if text.startswith("$(", at):
                held.append(")")
                step = 2
        elif opens:
            held.append('"' if opens[0] == '"' else '\n"@')
            step = len(opens[0])
        elif text[at] == "(":
            held.append(")")
        elif text[at] in "'@#<":
            step = _skipped(text, at) or 1
        at += step
    return -1


def _undoubled(text: str) -> str:
    """The text of a ``'...'`` string: of each two quotes together, the second."""
    return re.sub("['\u2018-\u201b](['\u2018-\u201b])", r"\1", text)


def _literal_at(
    text: str, at: int, unclosed: "list[int]", written: str, seven: bool
) -> "tuple[str, int] | None":
    """The string literal at *at*, unquoted as PowerShell unquotes it, and where it ends. *text*
    is *written* with plain quotes and blanks: it says where, and *written* says what. *seven*
    reads the escapes only PowerShell 7 has. Where nothing closes it *unclosed* gets a 0, or
    a 1 for a string taken as written: PowerShell runs no script with an open string, and each
    one costs a read to the end of *text*, so past a few 0s no more of them are looked for."""
    if plain := _PS_PLAIN_RE.match(text, at):
        kind = "here" if plain["one"] is None else "one"
        inner = written[slice(*plain.span(kind))] if plain[kind] else ""
        return (inner if kind == "here" else _undoubled(inner)), plain.end()
    if text.startswith("'", at) or _PS_HERE_RE.match(text, at):
        unclosed.append(1)
        return None
    opens = _PS_OPENS_RE.match(text, at)
    if not opens or unclosed.count(0) > 8:
        return None
    closer = '"' if opens[0] == '"' else '\n"@'
    end = _string_end(text, opens.end(), closer)
    if end < 0:
        unclosed.append(0)
        return None

    def value(m: "re.Match[str]") -> str:
        part = written[slice(*(start + edge for edge in m.span(m.lastindex or 0)))]
        if m[1]:
            code = int(part[2:-1], 16) if seven and part[1:] else 0xD800
            known = code < 0xD800 or 0xDFFF < code <= 0x10FFFF
            return chr(code) if known else _PS_ESCAPES.get(part, part)
        if m[2]:
            return part if closer != '"' else part[1]
        return _undoubled(part) if m[3] is not None else part

    here = closer != '"'  # its first newline, and the last with its CR, are not in the value
    start = opens.end() + here
    stop = end - (here and text[start:end].endswith("\r"))
    out, last = [], start
    for m in _PS_EXPANDS_RE.finditer(text[start:stop]):
        out += [written[last : start + m.start()], value(m)]
        last = start + m.end()
    return "".join([*out, written[last:stop]]), end + len(closer)


def _literal_argument(
    text: str, runner: "re.Match[str]", unclosed: "list[int]", written: str, seven: bool
) -> "tuple[str | None, int]":
    """The whole argument after *runner* and where it ends, when it is a literal, or literals
    joined by ``+`` in a group. When PowerShell computes it from anything else, ``None`` and how
    far its literals were read."""
    groups = runner.group().count("(")
    value, at = "", runner.end()
    while literal := _literal_at(text, at, unclosed, written, seven):
        value, at = value + literal[0], literal[1]
        plus = _PS_PLUS_RE.match(text, at) if groups else None
        if plus is None:
            break
        at = plus.end()
    else:
        return None, at
    for _ in range(groups):
        end = _PS_GROUP_END_RE.match(text, at)
        if end is None:
            return None, at
        at = end.end()
    # A member of the string (``'x'.Replace(...)``) is another value; one of the block is not.
    return None if text[at : at + 1] in (".", "[") and runner[0][0] != "[" else value, at


def _strings_at_any_start(text: str, written: str, seven: bool) -> "list[str]":
    """What :func:`_direct_run_strings` returns, for a *text* with a ``--%`` it cannot place: what follows
    one may be text whose quotes pair with nothing, so a runner is read after any separator."""
    found: list[str] = []
    walked = 0
    for start in _ANY_START_RE.finditer(text):
        runner = _STRING_RUNNER_RE.match(text, start.end())
        if not runner:
            continue
        unclosed: list[int] = []
        value, end = _literal_argument(text, runner, unclosed, written, seven)
        if value is not None:
            found.append(value)
        elif unclosed:  # read to the end
            end = len(text)
        walked += end - runner.end()
        if walked > _MAX_SUBSTITUTION_DEPTH // 2 * len(text):
            return [*found, _TOO_DEEP]
    return found


def _run_strings(text: str, seven: bool = False) -> "list[str]":
    """The strings *text* runs (:func:`_direct_run_strings`), and those each of them runs. Each is
    read once. Strings nested past the gate's own substitution cap, or adding up to more than
    twice its command size, are one reading that the gate refuses."""
    from .paths import MAX_SCANNABLE_COMMAND_CHARS

    found: dict[str, None] = {}
    left = 2 * MAX_SCANNABLE_COMMAND_CHARS  # each string is a whole judgement
    queue = [(text, 0)]
    for outer, depth in queue:
        for string in _direct_run_strings(outer, depth, seven):
            if not string or string in found:
                continue
            left -= len(string)
            if left < 0 or depth >= _MAX_SUBSTITUTION_DEPTH:
                return [_TOO_DEEP]
            found[string] = None
            queue.append((string, depth + 1))
    return list(found)


def _direct_run_strings(text: str, depth: int, seven: bool) -> "list[str]":
    """Each string literal *text* itself hands to ``iex``, ``Invoke-Expression`` or
    ``[scriptblock]::Create`` where PowerShell starts a command. *depth* counts the strings
    around *text*.

    One pass that reads PowerShell's strings, comments and backticks, so a runner named in an
    argument (``rg iex "..."``), a string or a comment is not one. A ``$( )`` in a ``"..."``
    string starts a command.
    """
    written, text = text, _LONE_CR_RE.sub("\n", text.translate(_PS_PLAIN))
    unclosed: list[int] = []
    found: list[str] = []
    # shortcut: literals only; a variable's value needs PowerShell's own evaluation.
    held: list[str] = []  # open groups (``(``) and expanding strings (their closing mark)
    strings = depth  # how many of them are strings, with those around *text*
    starts, listed, i, n = True, False, 0, len(text)  # listed: after an argument's comma
    unplaced = False  # whether a ``--%`` stands where it may or may not be one
    while i < n:
        ch, top = text[i], held[-1] if held else ""
        if ch in "-'\"`" and top in ("", "(") and _MAYBE_VERBATIM_RE.match(text, i):
            # PowerShell's ``CommandRule``: an argument of its own, so not what a comma, a
            # redirection or a ``-name:`` takes. Every other one is unplaced.
            line = None if starts or listed or strings > depth else _VERBATIM_RE.match(text, i)
            if line and text[:i].rstrip()[-1:] not in ",>:`":
                i = line.end()
                continue
            unplaced = True
        if ch == "`":
            i += 3 if top in ("", "(") and text.startswith("\r\n", i + 1) else 2
            joins = text[i - 1 : i] in "\r\n"
            starts, listed = starts and joins, listed and joins
            continue
        if top and top != "(":  # inside ``"..."`` or ``@"..."@``
            if text.startswith("$(", i):
                held.append("(")
                starts, i = True, i + 2
            elif text.startswith(top, i):
                held.pop()
                strings -= 1
                i += len(top)
            else:
                variable = _PS_VARIABLE_RE.match(text, i)
                i = variable.end() if variable else i + 1
            continue
        # Each open string around a runner is one more read of it: past the cap no more are looked
        # for there, and a string that closes brings the reader back.
        near = starts and strings <= _MAX_SUBSTITUTION_DEPTH
        runner = _STRING_RUNNER_RE.match(text, i) if near else None
        value, end = (
            _literal_argument(text, runner, unclosed, written, seven) if runner else (None, i)
        )
        if value is not None:
            found.append(value)
            starts, listed, i = False, False, end
            continue
        before = _BEFORE_COMMAND_RE.match(text, i) if starts else None
        if passed := before or _PS_VARIABLE_RE.match(text, i):
            starts, listed = starts and bool(before), False
            i = passed.end()
            continue
        if opens := _PS_OPENS_RE.match(text, i):
            held.append('"' if opens[0] == '"' else '\n"@')
            strings += 1
            starts, listed, i = False, False, opens.end()
            continue
        if skipped := _skipped(text, i):
            starts, listed = starts and ch in "#<", listed and ch in "#<"
            i += skipped
            continue
        if ch == "(":
            held.append("(")
        elif ch == ")" and top:
            held.pop()
        # A ``}`` can end an ``if`` or a function, which a command follows with no separator.
        ends = ch in ";&|({}" or (ch in "\r\n" and not listed)
        listed = ch == "," or (listed and ch.isspace())
        starts = ends or (starts and ch.isspace())
        i += 1
    return found + (_strings_at_any_start(text, written, seven) if unplaced else [])


# shortcut: each string is one more judgement, so past this many in one command the rest share
# readings: as lines, or, with this many that read on past their end, as an ``eval`` each, which
# a rule on the word ``eval`` itself sees. A carrier no rule can name is worth it if one is met.
_READ_ALONE = 32


def _reads_on(text: str) -> bool:
    """Whether the POSIX reader could carry something *text* opens into the line after it."""
    try:
        shlex.split(text)
    except ValueError:  # an open quote, or a last backslash
        return True
    return (
        "<<" in text
        or text.count("`") % 2 == 1
        or any(text.count(a) != text.count(b) for a, b in (("(", ")"), ("{", "}")))
    )


def run_strings_views(text: str) -> "list[str]":
    """The strings *text* hands to a PowerShell string runner, each read exactly as the command
    typed bare (:data:`_READ_ALONE` of them, then the rest together)."""
    if not _STRING_RUNNER_RE.search(text.translate(_PS_PLAIN)) or _nested_past_cap(text):
        return []  # past the cap the command as written is refused
    title = "running: "  # a shell call's title before its command
    text = text[len(title) :] if text[: len(title)].lower() == title else text
    read = _run_strings(text)
    if any("`u{" in string for string in (text, *read)):  # a ``+`` can put one together
        read += _run_strings(text, seven=True)
    strings = list(dict.fromkeys(read))
    if len(strings) <= _READ_ALONE:
        return strings
    whole: list[str] = []
    open_ended: list[str] = []
    for string in strings:
        (open_ended if _reads_on(string) else whole).append(string)
    evals = [f"eval {shlex.quote(s)}" for s in open_ended[_READ_ALONE:]]
    alone = open_ended[:_READ_ALONE]
    alone += whole[: _READ_ALONE - len(alone)]
    lines = [s for s in whole if s not in set(alone)]
    return alone + ["\n".join(rest) for rest in (lines, evals) if rest]


def powershell_views(text: str) -> "dict[str, str]":
    """The readings of *text* as PowerShell runs it that differ from it, each with its name."""
    views = {script_block_view(text): "script_block_view"}
    for strings in run_strings_views(text):
        for view in (strings, script_block_view(strings)):
            views.setdefault(view, "run_strings_view")
    views.pop(text, None)
    return views


def judged(
    judge: "Callable[..., str | None]",
    command: str,
    args: "tuple[Any, ...]",
    kwargs: "dict[str, Any]",
    muted: "ContextVar[bool]",
    reading: "ContextVar[tuple[str, dict[str, bool], str] | None]",
    allowed: "ContextVar[list[str] | None]",
    audit_push: "Callable[[str], None]",
) -> "str | None":
    """*judge*'s answer for *command*, or the refusal of one of its :func:`powershell_views`.

    PowerShell runs ``&{x}`` as ``& { x }`` and ``iex 'x'`` as ``x``, so each view is judged first,
    silently and with no waiver. One that refuses is judged again as the call and, only if all
    allow, *command* as written; the rows, warnings and diagnostics of both readings name the
    command as submitted. A call they all allow writes one ``push_allowed`` row (*audit_push*) when
    the command as written, or a string it runs, is such a push. *muted*, *reading* and *allowed*
    are the gate's ``_AUDIT_MUTED``, ``_READING`` and ``_ALLOWED_PUSHES``.
    """
    outer = reading.get()
    used = outer[1] if outer else {}  # a waived key is audited once over the readings
    pushes: list[str] = []

    def read(text: str, name: str, audited: "dict[str, bool]", **changed: Any) -> "str | None":
        # Within another reading the rows still name the command as submitted.
        submitted, _, name = outer or (command, {}, name)
        named = reading.set((submitted, audited, name))
        noted = allowed.set([] if name == "script_block_view" else pushes)
        try:
            return judge(text, *args, **{**kwargs, **changed})
        finally:
            allowed.reset(noted)
            reading.reset(named)

    views = powershell_views(command)
    silent = muted.set(True)
    try:
        refusing = [(v, n) for v, n in views.items() if read(v, n, {}, waived=frozenset())]
    finally:
        muted.reset(silent)
    answers = (read(v, n, used) for v, n in [*refusing, (command, "")])
    noted = allowed.set(pushes)
    try:
        refused = next(filter(None, answers), None) if refusing else judge(command, *args, **kwargs)
    finally:
        allowed.reset(noted)
    if pushes and refused is None:
        audit_push(command)
    return refused
