"""A path written into a command that a person or an agent will paste into a shell."""

from __future__ import annotations

import os
import shlex
import subprocess

from kiro_crew import platform_compat


def shell_quoted(path: str | os.PathLike[str]) -> str:
    """*path* as one argument of the operator's shell: POSIX quoting, else Windows'.

    A command shown in a message, or handed to an agent as the one to run, is pasted
    as written. On POSIX, ``shlex.quote`` keeps a path holding a space, ``(`` or ``$``
    one literal word. On Windows, a path holding any whitespace is double-quoted with
    ``subprocess.list2cmdline``'s escaping, so it stays one argument in cmd and in
    PowerShell, which also ends a bare word at a non-ASCII space. cmd and PowerShell
    operators inside a Windows path are left as they are.
    """
    text = os.fspath(path)
    if not platform_compat.IS_WINDOWS:
        return shlex.quote(text)
    quoted = subprocess.list2cmdline([text])
    if quoted.startswith('"') or not any(ch.isspace() for ch in text):
        return quoted
    # list2cmdline quotes only for a space or a tab. Inside the quotes added here, a
    # closing run of backslashes is doubled, as list2cmdline doubles it.
    closing = "\\" * (len(quoted) - len(quoted.rstrip("\\")))
    return f'"{quoted}{closing}"'
