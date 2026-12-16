"""Statement ends the host's shell reads that bash does not.

PowerShell, the shell on a default Windows install, ends a statement at a lone
carriage return (one no line feed follows), while bash reads that character as part
of a word. :func:`_powershell_statements` splits a command there, so the deny gate's
self-protection floor can read each statement on its own.
"""

from __future__ import annotations

import re

_LONE_CR_RE = re.compile(r"\r(?!\n)")


def _powershell_statements(command: str) -> "list[str]":
    """*command* cut at every lone carriage return, on Windows; ``[]`` when there is none.

    The cut ignores quotes and comments on purpose. PowerShell reads both its own
    way (a backslash is text, a backtick escapes, ``#`` opens a comment that a
    carriage return ends), and a cut that tried to follow them would let any spelling
    it misreads hide a statement. Cutting inside a quoted value can only add a
    refusal. A CRLF pair splits nothing, and off Windows nothing is split: bash keeps
    a lone carriage return inside the word.
    """
    if "\r" not in command:
        return []
    from kiro_crew import platform_compat

    if not platform_compat.IS_WINDOWS or not _LONE_CR_RE.search(command):
        return []
    return [piece for piece in _LONE_CR_RE.split(command) if piece.strip()]
