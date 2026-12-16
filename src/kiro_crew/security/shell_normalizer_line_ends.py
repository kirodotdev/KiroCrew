"""Statement ends the host's shell reads that bash does not.

PowerShell, the shell on a default Windows install, ends a statement at a lone
carriage return (one no line feed follows), while bash reads that character as part
of a word. :func:`_lone_cr_as_newline` gives the self-protection tokenizer
(:func:`kiro_crew.security.shell_normalizer._self_tokens`) the PowerShell reading on
Windows, so ``echo hi`` + CR + a protected command reads as two statements there.
"""

from __future__ import annotations

from .shell_normalizer_walk import _iter_shell_chars


def _lone_cr_as_newline(command: str) -> str:
    """*command* with each unquoted lone carriage return read as a line feed, on Windows.

    Only a carriage return the shared quote walk reads as active becomes a line feed,
    the same characters the tokenizer's line-feed split treats as a statement end: a
    quoted or backslash-escaped one stays data, and a CRLF pair is left alone, so its
    reading does not change. Off Windows the text is returned as is: bash keeps a lone
    carriage return inside the word.
    """
    if "\r" not in command:
        return command
    from kiro_crew import platform_compat

    if not platform_compat.IS_WINDOWS:
        return command
    out = []
    for step in _iter_shell_chars(command):
        crlf = command[step.offset + 1 : step.offset + 2] == "\n"
        out.append("\n" if step.active and step.char == "\r" and not crlf else step.text)
    return "".join(out)
