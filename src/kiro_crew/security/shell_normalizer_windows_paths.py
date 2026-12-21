"""Shell text reader: a Windows path in a command's first word, read as PowerShell reads it.

On Windows PowerShell runs the line, and a backslash in a program path separates path
components instead of escaping the next character, so ``C:\\Git\\bin\\bash.exe`` names
``bash.exe``. :func:`_with_backslash_path_separators` gives the line that reading; the
shared payload walk (``shell_normalizer._shell_payload_walk``) reads every frame in it as
well, and ``argv_floor_ssh_bodies`` re-exports it. Linear in the text, ``re`` only.
"""

from __future__ import annotations

import re

# A backslash before a path-name character: on Windows PowerShell runs the line, and
# there it separates path components (``C:\Windows\System32\OpenSSH\ssh.exe``,
# ``.\ssh.exe``) instead of escaping the next character as POSIX shell rules do.
_PATH_SEPARATOR_BACKSLASH_RE = re.compile(r"\\(?=[\w.?*\[-])")
# The word at a command start, past a PowerShell call operator ``&``. A quoted word is
# taken whole (it may hold blanks).
_PROGRAM_WORD_RE = re.compile(r"""[ \t]*(?:&[ \t]*)?('[^']*'|"[^"]*"|[^\s;&|()<>'"]+)""")
_COMMAND_SEPARATORS = frozenset(";&|\n(")


def _with_backslash_path_separators(text: str) -> str:
    """*text* with each backslash before a path-name character read as ``/``, in the
    word where each command starts.

    The tokenizer drops an unquoted backslash and keeps a quoted one, and the program
    basename splits on ``/`` only, so neither reading isolates ``ssh.exe`` at the end of
    a Windows path. A backslash before a quote, a blank, a separator or another
    backslash is left as written, so the quoting the tokenizer reads is unchanged. An
    argument keeps its POSIX reading, so a file operand (``git add tools\\ssh.exe``) is
    not read as a program. A command starts at the line's start or after an unquoted,
    unescaped ``; & | ( newline``, so a separator inside a quoted argument
    (``git commit -m 'a; C:\\x\\ssh.exe'``) starts nothing. One pass, linear in *text*.
    """
    out: list[str] = []
    i, n, quote, at_start = 0, len(text), "", True
    while i < n:
        if at_start:
            at_start = False
            match = _PROGRAM_WORD_RE.match(text, i)
            if match is not None:
                word = match.group(1)
                out.append(text[i : match.start(1)])
                out.append(_PATH_SEPARATOR_BACKSLASH_RE.sub("/", word))
                i = match.end()
                continue
        ch = text[i]
        if quote == '"' and ch == "\\":
            out.append(text[i : i + 2])
            i += 2
            continue
        if quote:
            quote = "" if ch == quote else quote
        elif ch == "\\":
            out.append(text[i : i + 2])
            i += 2
            continue
        elif ch in "'\"":
            quote = ch
        elif ch in _COMMAND_SEPARATORS:
            at_start = True
        out.append(ch)
        i += 1
    return "".join(out)
