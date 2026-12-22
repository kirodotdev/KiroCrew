"""The script a cmd or PowerShell carrier runs, for the always-on rm floor.

``cmd /c <line>`` (or ``/k``, ``/r``) runs the rest of its line, and ``powershell -Command <words>`` (and
``pwsh``) joins the words after the switch into the script it runs. The shared nested-shell
walk reads only POSIX shells, so :mod:`rm_floor` asks here for these payloads too. The
reading only adds payloads: it never removes one the shared walk finds.
"""

from __future__ import annotations

import re

#: PowerShell takes a parameter in any case and by any unique prefix: ``-c``, ``-com``,
#: ``-COMMAND``. A ``/`` or ``--`` lead is read too; each extra spelling only adds.
_PS_COMMAND_RE = re.compile(r"(?i)(?:-{1,2}|/)c(?:o(?:m(?:m(?:a(?:n(?:d)?)?)?)?)?)?")
#: PowerShell 7's ``-CommandWithArgs`` (``-cwa``): its first word is the script, the
#: rest are that script's ``$args``.
_PS_COMMAND_WITH_ARGS_RE = re.compile(r"(?i)(?:-{1,2}|/)(?:commandwithargs|cwa)")
#: ``-File`` (any prefix down to ``-f``): the words after it are a script and its
#: arguments, so a later ``-c`` is the script's own argument.
_PS_FILE_RE = re.compile(r"(?i)(?:-{1,2}|/)f(?:i(?:l(?:e)?)?)?")
#: A program word whose backslashes the POSIX reading already dropped
#: (``C:\Windows\System32\cmd.exe`` arrives as ``C:WindowsSystem32cmd.exe``).
_DRIVE_PROGRAM_RE = re.compile(r"(?i)[a-z]:.*?(cmd|powershell|pwsh)(?:\.exe)?")
_MENTIONS_RE = re.compile(r"(?i)cmd|powershell|pwsh")


#: A character that only reached a dequoted cmd word inside quotes: a blank or an
#: operator would have ended the word or the command otherwise.
_CMD_QUOTED_RE = re.compile(r"[\s&|<>()]")


def _cmd_quoted(word: str) -> str:
    """*word* back in the double quotes cmd kept around it, when it needed them."""
    if not _CMD_QUOTED_RE.search(word):
        return word
    return "'" + word.replace("'", "'\\''") + "'"  # the walk reads it back as this one word


def mentions_carrier(command: str) -> bool:
    """*command* may hold a carrier, so the walk reads carrier payloads too."""
    return _MENTIONS_RE.search(command) is not None


def _carrier(word: str) -> str:
    """``cmd`` or ``powershell`` for a word that names that program, else ``""``."""
    name = re.split(r"[\\/]", word)[-1].lower().removesuffix(".exe")
    if name not in ("cmd", "powershell", "pwsh"):
        # shortcut: a drive-letter word ending in a carrier name is read as the carrier
        # (``C:\tools\mycmd.exe`` too); only a refusal can follow, so it is over-read
        match = _DRIVE_PROGRAM_RE.fullmatch(word)
        name = match.group(1).lower() if match else ""
    return "powershell" if name == "pwsh" else name


def carrier_payloads(words: "list[str]") -> "list[str]":
    """The script that the program *words* starts with runs, when it is cmd or PowerShell.

    *words* is one command's dequoted argv from its program word. cmd's line comes from
    the one cmd switch reader, ``argv_rules._cmd_line_args``. The words after the run
    switch are joined with a space, as both shells join them.
    """
    carrier = _carrier(words[0]) if words else ""
    if carrier == "cmd":
        from .argv_rules import _cmd_line_args  # argv_rules imports rm_floor, which imports this

        rest = _cmd_line_args(words[1:])
        if not rest:
            return []
        if len(rest) == 1:  # ``cmd /c "<line>"``: cmd drops the outer quotes and runs it
            return rest
        # cmd hands a quoted argument on with its quotes, so a word that held a blank or
        # an operator was quoted: it stays one word (``rd /s /q "C:\ Build"``)
        payloads = [" ".join(_cmd_quoted(word) for word in rest)]
        if _CMD_QUOTED_RE.search(rest[0]):
            # a line that opens with a quote may lose its first and last quote to cmd
            # (``cmd /c "<line>" x``), so it is read plainly joined too
            payloads.append(" ".join(rest))
        return payloads
    if carrier != "powershell":
        return []
    for at, word in enumerate(words[1:], 1):
        rest = words[at + 1 :]
        if _PS_FILE_RE.fullmatch(word):
            return []
        if _PS_COMMAND_WITH_ARGS_RE.fullmatch(word):
            return rest[:1]
        if _PS_COMMAND_RE.fullmatch(word):
            return [" ".join(rest)] if rest else []
    return []
