"""Statement ends the host's shell reads that bash does not.

PowerShell, the shell on a default Windows install, ends a statement at a lone
carriage return (one no line feed follows), while bash reads that character as part
of a word. :func:`_lone_cr_as_newline` gives the self-protection tokenizer
(:func:`kiro_crew.security.shell_normalizer._self_tokens`) the PowerShell reading on
Windows, so ``echo hi`` + CR + a protected command reads as two statements there.
"""

from __future__ import annotations

from .shell_normalizer_walk import _iter_shell_chars

# What follows the carriage return of a CRLF pair: the line feed, or the ``\x03`` the
# payload walk masks a line feed after a backslash with.
_CRLF_TAIL = ("\n", "\x03")


def _lone_cr_as_newline(command: str) -> str:
    """*command* with each unquoted lone carriage return read as a line feed, on Windows.

    A carriage return outside quotes becomes a line feed the tokenizer's line-feed
    split treats as a statement end. One after a backslash does too, with the
    backslash kept as a literal character: PowerShell does not escape with a
    backslash, so ``echo hi\\`` + CR + a protected command is two statements there.
    A quoted carriage return stays data, and a CRLF pair is left alone, so its reading
    does not change. Off Windows the text is returned as is: bash keeps a lone
    carriage return inside the word.
    """
    if "\r" not in command:
        return command
    from kiro_crew import platform_compat

    if not platform_compat.IS_WINDOWS:
        return command
    out = []
    for step in _iter_shell_chars(command):
        end = step.offset + len(step.text)
        lone = step.char == "\r" and command[end : end + 1] not in _CRLF_TAIL
        if lone and step.active:
            out.append("\n")
        elif lone and step.state == 0 and step.text == "\\\r":
            out.append("\\\\\n")
        else:
            out.append(step.text)
    return "".join(out)
