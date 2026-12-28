"""Text quoted for a shell: a path a person or an agent will paste, or a batch-file line."""

from __future__ import annotations

import os
import shlex
import subprocess
from collections.abc import Sequence

from kiro_crew import platform_compat

#: Characters cmd or PowerShell reads as syntax in a bare word and as text inside
#: double quotes: ``&``, ``;``, ``'``, ``(``, ``)``, ``,``, ``{``, ``}`` and the
#: typographic single quotes U+2018 to U+201B.
# shortcut: ``$`` and a backtick are not in this set, since PowerShell reads both inside
# double quotes too; upgrade when a caller can name the shell that receives the line.
_WINDOWS_SYNTAX = "&;'(),{}\u2018\u2019\u201a\u201b"

#: The ASCII characters besides letters and digits a batch-file argument may hold unquoted.
_BATCH_BARE = frozenset("#$*+-./:?@\\_")


class WindowsCommandLine(str):
    """A whole Windows command line, already written for the program it starts.

    The resource-limited spawn helpers start this one type of string as written;
    any other ``str`` they are given is an argument sequence like a list.
    """


def shell_quoted(path: str | os.PathLike[str]) -> str:
    """*path* as one argument of the operator's shell: POSIX quoting, else Windows'.

    A command shown in a message, or handed to an agent as the one to run, is pasted
    as written. On POSIX, ``shlex.quote`` keeps a path holding a space, ``(`` or ``$``
    one literal word. On Windows, a path holding any whitespace is double-quoted with
    ``subprocess.list2cmdline``'s escaping, so it stays one argument in cmd and in
    PowerShell, which also ends a bare word at a non-ASCII space. A Windows path holding
    ``&``, ``;``, ``'``, ``(``, ``)``, ``,``, ``{``, ``}`` or one of the typographic
    single quotes U+2018 to U+201B, which PowerShell reads as ``'``, is double-quoted the
    same way, since cmd or PowerShell reads each bare as syntax and inside double quotes
    as text. ``$``, a backtick and ``%`` stay live inside double quotes, so they alone do
    not quote a Windows path.
    """
    text = os.fspath(path)
    if not platform_compat.IS_WINDOWS:
        return shlex.quote(text)
    quoted = subprocess.list2cmdline([text])
    if quoted.startswith('"') or not any(ch.isspace() or ch in _WINDOWS_SYNTAX for ch in text):
        return quoted
    # list2cmdline quotes only for a space or a tab. Inside the quotes added here, a
    # closing run of backslashes is doubled, as list2cmdline doubles it.
    closing = "\\" * (len(quoted) - len(quoted.rstrip("\\")))
    return f'"{quoted}{closing}"'


def windows_batch_command_line(cmd_exe: str, argv: Sequence[str]) -> WindowsCommandLine:
    """The *cmd_exe* line that runs the batch file ``argv[0]`` with ``argv[1:]`` as given.

    CreateProcess starts a ``.cmd`` or ``.bat`` through ``cmd.exe``, which parses the
    line again and does not read the ``\\"`` ``subprocess.list2cmdline`` writes: a quote
    in an argument can end the quoting, and an ``&`` after it starts a second command.
    Here the batch file's path is always quoted and each argument is quoted unless it
    is plain; a quote inside is written ``""``, a
    run of backslashes before a quote is doubled, and each ``%`` becomes ``%%cd:~,%``
    (an empty piece of ``%cd%``), so no variable name forms. A batch file that hands
    ``%*`` on to its program once (AWS CLI v1's ``aws.cmd``) then passes each argument
    through unchanged. This is the quoting Rust's standard library uses for batch files.
    ``/v:OFF`` keeps ``!`` literal and ``/d`` skips AutoRun. Unlike Rust, a CR or LF is
    not refused: it still ends the line, so what follows it is dropped, as it was.
    """
    line = " ".join([_batch_word(argv[0], always=True), *map(_batch_word, argv[1:])])
    return WindowsCommandLine(f'"{cmd_exe}" /e:ON /v:OFF /d /s /c "{line}"')


def _batch_word(word: str, always: bool = False) -> str:
    """One element of :func:`windows_batch_command_line`, quoted when *always* or not plain."""
    quote = (
        always
        or not word
        or word.endswith("\\")
        or not all(ch.isascii() and (ch.isalnum() or ch in _BATCH_BARE) for ch in word)
    )
    out: list[str] = []
    backslashes = 0
    for ch in word:
        if ch == "\\":
            backslashes += 1
            out.append(ch)
            continue
        if ch == '"':
            out.append("\\" * backslashes + '"')
        elif ch == "%":
            out.append("%%cd:~,")
        backslashes = 0
        out.append(ch)
    if not quote:
        return "".join(out)
    return '"' + "".join(out) + "\\" * backslashes + '"'
