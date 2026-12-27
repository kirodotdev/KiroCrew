"""The whole command with each Windows-suffixed program word read as Windows runs it.

Windows runs ``curl.exe`` as ``curl``; :mod:`kiro_crew.security.deny_gate` matches this
view after the raw command, for the rows that span a separator. On Windows it also judges
:func:`script_block_view` first, the command with blanks added beside its braces, and
:func:`env_read_view` after the others, the command with its environment reads spelt as
POSIX ones.
Every submodule a function reads, other than ``shell_normalizer``, is imported when the
function runs, so importing this module loads none of them.
"""

from __future__ import annotations

import logging
import re

from .rm_floor import _PS_TOKEN_ENDS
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
# What may stand before a statement's first word. A lone ``&`` is PowerShell's call
# operator and a lone ``|`` pipes into the next command, so neither starts an assignment.
_STATEMENT_START_BEFORE = ";&|(\n{"
# PowerShell's expandable here-string opens with ``@"`` at the end of its line.
_HERE_STRING_OPEN_RE = re.compile(r'@"[ \t]*\r?\n')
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


def _literal(
    lower: str, doubled: "list[bool] | None" = None, hidden: "list[bool] | None" = None
) -> list[bool]:
    """For each character of *lower*, whether PowerShell takes it as plain text.

    *doubled*, when given, is set True for each character inside a ``"..."`` string, and
    *hidden* for each character of a ``#`` line comment or a ``<# ... #>`` block comment
    (both start only where a token starts, as in ``rm_floor``). A comment's text is not
    marked plain, as the POSIX views read it, but nothing in it opens or closes a string.

    An ``@"`` that ends its line and starts a token opens a here-string, read as
    ``"..."`` up to a line that starts ``"@``, so a lone ``"`` inside it closes nothing.

    True inside a ``'...'`` string (``''`` is a quote inside it) and for the character a
    backtick escapes outside one (`` `$env:X `` is text); a ``'`` inside a ``"..."``
    string, and one a backtick escapes, opens no string.
    """
    inside, state, i, n = [False] * len(lower), "", 0, len(lower)
    while i < n:
        ch = lower[i]
        starts = lower[i - 1 : i] in _PS_TOKEN_ENDS
        if state == "@":  # inside ``@"`` + newline, until a line that starts ``"@``
            if doubled is not None:
                doubled[i] = True
            if ch == "`":
                if i + 1 < n:
                    inside[i + 1] = True
                i += 1
            elif ch == '"' and lower.startswith('"@', i) and lower[i - 1 : i] == "\n":
                state, i = "", i + 1
        elif state in ("#", "<#"):
            if state == "#" and ch == "\n":
                state = ""
            else:
                if hidden is not None:
                    hidden[i] = True
                if state == "<#" and lower.startswith("#>", i):
                    if hidden is not None and i + 1 < n:
                        hidden[i + 1] = True
                    state, i = "", i + 1
        elif state == "" and starts and lower.startswith("<#", i):
            if hidden is not None:
                hidden[i] = hidden[i + 1] = True
            state, i = "<#", i + 1  # the opener's ``#`` closes nothing
        elif state == "" and starts and _HERE_STRING_OPEN_RE.match(lower, i):
            state, i = "@", i + 1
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
        elif ch == "#" and state == "" and starts:
            if hidden is not None:
                hidden[i] = True
            state = "#"
        i += 1
    return inside


def _in_hashtable(
    text: str, quoted: list[bool], doubled: list[bool], hidden: list[bool]
) -> list[bool]:
    """For each character of *text*, whether it is inside a PowerShell ``@{...}`` literal.

    A key there is an expression PowerShell evaluates, so ``@{ $env:X = 1 }`` reads X.
    Braces inside a string or a comment, or escaped by a backtick, are not counted.
    """
    keyed, stack, tables = [False] * len(text), [], 0
    for i, ch in enumerate(text):
        keyed[i] = tables > 0
        if quoted[i] or doubled[i] or hidden[i]:
            continue
        if ch == "{":
            table = text[i - 1 : i] == "@" and not quoted[i - 1]
            stack.append(table)
            tables += table
        elif ch == "}" and stack:
            tables -= stack.pop()
    return keyed


def env_read_view(lower: str) -> str:
    """*lower*, already lowercase, with Windows environment reads spelt as POSIX ones.

    PowerShell reads a variable as ``$env:NAME`` or ``${env:NAME}`` and cmd as ``%NAME%``;
    ``$env:NAME`` and ``%NAME%`` are read as ``$NAME`` and ``${env:NAME}`` as ``${NAME}``,
    so a row written for ``echo $AWS_SECRET…`` judges ``echo $env:AWS_SECRET…`` the same
    and each braced spelling as its braced POSIX twin. A ``$env:NAME = v`` assignment, where a
    statement starts and outside ``"..."``, sets the variable and stays as written. ``Get-ChildItem Env:`` lists every variable, as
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
    literal = _literal(lower)
    view, at = "", 0
    for listing in _WIN_LISTER_PIPED_RE.finditer(lower):
        if (
            listing.end() < at
            or literal[listing.start()]  # inside ``'...'``: a search argument, not a listing
            or not _set_prefix_lists_a_secret(listing.group(1))
        ):
            continue
        stop = _pipeline_end(lower, listing.end())
        view += lower[at : listing.end()] + _WIN_FILTER_RE.sub("grep", lower[listing.end() : stop])
        at = stop
    view += lower[at:]
    doubled = [False] * len(view)
    hidden = [False] * len(view)
    quoted = _literal(view, doubled, hidden)
    keyed = _in_hashtable(view, quoted, doubled, hidden)

    def _assigned(m: "re.Match[str]") -> bool:
        # A target is where a statement starts, outside ``"..."`` and ``@{...}``, with a
        # single ``=`` after.
        if doubled[m.start()] or keyed[m.start()] or not _ASSIGNED_RE.match(view, m.end()):
            return False
        j = m.start() - 1
        while j >= 0 and view[j] in " \t":
            j -= 1
        if j < 0:
            return True
        # A backtick before CRLF escapes the whole line end, as before LF.
        crlf = view[j] == "\n" and j > 0 and view[j - 1] == "\r"
        escaped = quoted[j] or hidden[j] or (crlf and quoted[j - 1])
        if view[j] in "&|":  # only ``&&`` / ``||`` start one; ``&`` calls, ``|`` pipes
            k = j
            while k >= 0 and view[k] == view[j]:
                k -= 1
            return j - k == 2 and not escaped
        return view[j] in _STATEMENT_START_BEFORE and not escaped

    def _read(m: "re.Match[str]") -> str:
        if m.group(3) is None and (quoted[m.start()] or _assigned(m)):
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
