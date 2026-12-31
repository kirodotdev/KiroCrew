"""Statement ends the host's shell reads that bash does not.

PowerShell, the shell on a default Windows install, ends a statement at a lone
carriage return (one no line feed follows), while bash reads that character as part
of a word. :func:`_powershell_statements` splits a command there, so the deny gate's
self-protection floor can read each statement on its own.
"""

from __future__ import annotations

import re

_HERE_OPENER_TAIL = re.compile(r"[ \t]*[\r\n]")
# PowerShell reads the typographic quotes as quotes too, each the same as its ASCII one.
_SINGLE = frozenset("'\u2018\u2019\u201a\u201b")
_DOUBLE = frozenset('"\u201c\u201d\u201e')
# A ``#`` after these, back to a token start, is inside a plain word (``fix#12``,
# ``core.commentChar=#``): PowerShell starts a comment only where a token starts.
_BAREWORD = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.=:/\\+-")
_TOKEN_START = frozenset(" \t\r\n;|&")


def _mid_bareword(text: str, at: int) -> bool:
    """Whether the ``#`` at *at* follows a plain word with no quote, ``$`` or escape in it."""
    j = at - 1
    while j >= 0 and text[j] in _BAREWORD:
        j -= 1
    # The word must start with a letter, as a command-mode word does: PowerShell reads
    # one whole to the next blank, ``#`` included. One led by a digit, ``.`` or an
    # operator can be an expression (``$a = 1+#``, ``$a =#``), where ``#`` does start
    # a comment, so it stays one.
    return j < at - 1 and (j < 0 or text[j] in _TOKEN_START) and text[j + 1].isalpha()


def _here_opens(text: str, at: int) -> bool:
    """Whether ``@'`` or ``@"`` at *at* opens a here-string: only blanks, then a line
    end, follow it on its line."""
    return _HERE_OPENER_TAIL.match(text, at + 2) is not None


def _statement_cuts(text: str) -> "list[int] | None":
    """The offsets of the lone carriage returns PowerShell reads as statement ends in
    *text*, or ``None`` when a string is left open (PowerShell then runs nothing).

    A frame stack follows PowerShell's lexer as far as quoting goes: single-quoted
    strings (a doubled quote stays inside), double-quoted ones (a doubled quote or a
    backtick escape stays inside, and ``$(`` opens code that runs), and both kinds of
    here-string. A carriage return in code ends a statement. So does one in a comment,
    which ends a ``#`` comment and is cut inside ``<# #>`` too; a quote in a comment
    opens nothing. A ``#`` is read as a comment wherever it stands in code, and a
    backtick before a carriage return does not hide it: either reading can only add
    a cut.
    """
    cuts: "list[int]" = []
    # Each frame: (kind, here, depth). "code" frames opened by ``$(`` carry the depth
    # of their parentheses; the outermost code frame carries -1 and never closes.
    frames: "list[tuple[str, bool, int]]" = [("code", False, -1)]
    i, n = 0, len(text)

    def lone_cr(at: int) -> bool:
        return text[at] == "\r" and text[at + 1 : at + 2] != "\n"

    def braced_end(at: int) -> int:
        """The offset of the ``}`` that closes the braced variable ``${`` at *at* opens,
        or *n*. Quotes in its name are text; a backtick escapes the next character."""
        j = at + 2
        while j < n and text[j] != "}":
            j += 2 if text[j] == "`" else 1
        return min(j, n)

    while i < n:
        kind, here, depth = frames[-1]
        c, nxt = text[i], text[i + 1 : i + 2]
        if c == "$" and nxt == "{" and kind != "sq":
            # ``${"}`` names a variable; its quote opens no string. A lone carriage
            # return inside the name is still cut, which can only add a refusal.
            stop = braced_end(i)
            cuts.extend(at for at in range(i + 2, stop) if lone_cr(at))
            i = stop + 1
            continue
        if kind == "code":
            if lone_cr(i):
                cuts.append(i)
            elif c == "`" and nxt != "\r":
                i += 1
            elif c == "#" and not _mid_bareword(text, i):
                while i + 1 < n and text[i + 1] not in "\r\n":
                    i += 1
            elif c == "<" and nxt == "#":
                end = text.find("#>", i + 2)
                stop = n if end < 0 else end + 2
                cuts.extend(at for at in range(i + 2, stop) if lone_cr(at))
                i = stop - 1
            elif c == "@" and (nxt in _SINGLE or nxt in _DOUBLE) and _here_opens(text, i):
                frames.append(("sq" if nxt in _SINGLE else "dq", True, 0))
                i += 1
            elif c in _SINGLE or c in _DOUBLE:
                frames.append(("sq" if c in _SINGLE else "dq", False, 0))
            elif c == "(" and depth >= 0:
                frames[-1] = (kind, here, depth + 1)
            elif c == ")" and depth >= 0:
                if depth == 0:
                    frames.pop()
                else:
                    frames[-1] = (kind, here, depth - 1)
        else:
            quotes = _SINGLE if kind == "sq" else _DOUBLE
            if kind == "dq" and c == "`":
                i += 1
            elif kind == "dq" and c == "$" and nxt == "(":
                frames.append(("code", False, 0))
                i += 1
            elif here:
                if c in quotes and nxt == "@" and i > 0 and text[i - 1] in "\r\n":
                    frames.pop()
                    i += 1
            elif c in quotes:
                if nxt in quotes:
                    i += 1
                else:
                    frames.pop()
        i += 1
    return cuts if len(frames) == 1 else None


def _powershell_statements(command: str) -> "list[str]":
    """The statements PowerShell runs *command* as, split at each lone carriage
    return it reads as a statement end, on Windows; ``[]`` when there is no such split.

    Quoting is read as PowerShell reads it (:func:`_statement_cuts`), so a carriage
    return inside a quoted value (a commit message, a ``--body``, a ``-Pattern``) cuts
    nothing, while a backslash, which PowerShell reads as text, hides no statement. A
    string left open cuts at every lone carriage return instead, which can only add a
    refusal. A CRLF pair splits nothing, and off Windows nothing is split: bash keeps
    a lone carriage return inside the word.
    """
    if "\r" not in command:
        return []
    from kiro_crew import platform_compat

    if not platform_compat.IS_WINDOWS:
        return []
    cuts = _statement_cuts(command)
    if cuts is None:
        cuts = [
            at for at, c in enumerate(command) if c == "\r" and command[at + 1 : at + 2] != "\n"
        ]
    if not cuts:
        return []
    starts = [0, *(at + 1 for at in cuts)]
    ends = [*cuts, len(command)]
    return [command[a:b] for a, b in zip(starts, ends) if command[a:b].strip()]
