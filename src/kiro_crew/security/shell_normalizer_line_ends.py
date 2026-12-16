"""Statement ends the host's shell reads that bash does not.

PowerShell, the shell on a default Windows install, ends a statement at a lone
carriage return (one no line feed follows), while bash reads that character as part
of a word. :func:`_powershell_statements` splits a command there, reading quotes the
way PowerShell does, so the deny gate can judge each statement on its own.
"""

from __future__ import annotations

from .shell_normalizer_walk import _iter_shell_chars


def _powershell_statements(command: str) -> "list[str]":
    """The statements PowerShell runs *command* as, split at each lone carriage
    return outside quotes, on Windows; ``[]`` when there is no such split.

    PowerShell escapes with a backtick and reads a backslash as text, so the shared
    quote walk reads a copy with each backslash made plain and each backtick made the
    escape: ``echo "a\\"`` closes its quote there, and ``echo hi\\`` + CR ends the
    statement. The copy keeps every offset, so the pieces are cut from *command* as
    written. A CRLF pair splits nothing, and off Windows nothing is split: bash keeps
    a lone carriage return inside the word.
    """
    if "\r" not in command:
        return []
    from kiro_crew import platform_compat

    if not platform_compat.IS_WINDOWS:
        return []
    powershell_view = command.replace("\\", "_").replace("`", "\\")
    cuts = [
        step.offset
        for step in _iter_shell_chars(powershell_view)
        if step.active and step.char == "\r" and command[step.offset + 1 : step.offset + 2] != "\n"
    ]
    if not cuts:
        return []
    starts = [0, *(at + 1 for at in cuts)]
    ends = [*cuts, len(command)]
    return [command[a:b] for a, b in zip(starts, ends) if command[a:b].strip()]
