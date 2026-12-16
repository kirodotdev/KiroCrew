"""Statement ends the host's shell reads that bash does not.

PowerShell, the shell on a default Windows install, ends a statement at a lone
carriage return (one no line feed follows), while bash reads that character as part
of a word. :func:`_lone_cr_as_newline` gives the self-protection tokenizer
(:func:`kiro_crew.security.shell_normalizer._self_tokens`) the PowerShell reading on
Windows, so ``echo hi`` + CR + a protected command reads as two statements there.
"""

from __future__ import annotations

import re

_LONE_CR_RE = re.compile(r"\r(?!\n)")


def _lone_cr_as_newline(command: str) -> str:
    """*command* with each lone carriage return read as a line feed, on Windows only.

    A CRLF pair is left alone, so its reading does not change. Elsewhere the text is
    returned as is: bash keeps a lone carriage return inside the word. On Windows the
    harness may still hand the line to bash, where the split reads one statement as
    two; that direction can only add a refusal.
    """
    if "\r" not in command:
        return command
    from kiro_crew import platform_compat

    if not platform_compat.IS_WINDOWS:
        return command
    return _LONE_CR_RE.sub("\n", command)
