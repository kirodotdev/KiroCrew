"""The script a cmd or PowerShell carrier runs, for the always-on rm floor.

``cmd /c <line>`` runs the rest of its line, and ``powershell -Command <words>`` (and
``pwsh``) joins the words after the switch into the script it runs. The shared nested-shell
walk reads only POSIX shells, so :mod:`rm_floor` asks here for these payloads too. The
reading only adds payloads: it never removes one the shared walk finds.
"""

from __future__ import annotations

import re

#: cmd's switches that run the rest of the line: ``/c`` runs it and exits, ``/k`` and
#: ``/r`` run it too. cmd reads them in any case and with the line glued on (``/cdir``).
_CMD_RUN_RE = re.compile(r"(?is)/[ckr](.*)")
#: PowerShell takes a parameter in any case and by any unique prefix: ``-c``, ``-com``,
#: ``-COMMAND``; PowerShell 7's ``-CommandWithArgs`` (``-cwa``) runs its first word as the
#: script. A ``/`` or ``--`` lead is read too; each extra spelling only adds.
_PS_COMMAND_RE = re.compile(
    r"(?i)(?:-{1,2}|/)(?:c(?:o(?:m(?:m(?:a(?:n(?:d)?)?)?)?)?)?|commandwithargs|cwa)"
)
#: A program word whose backslashes the POSIX reading already dropped
#: (``C:\Windows\System32\cmd.exe`` arrives as ``C:WindowsSystem32cmd.exe``).
_DRIVE_PROGRAM_RE = re.compile(r"(?i)[a-z]:.*?(cmd|powershell|pwsh)(?:\.exe)?")
_MENTIONS_RE = re.compile(r"(?i)cmd|powershell|pwsh")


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

    *words* is one command's dequoted argv from its program word. The words after the run
    switch are joined with a space, as both shells join them.
    """
    carrier = _carrier(words[0]) if words else ""
    if not carrier:
        return []
    for at, word in enumerate(words[1:], 1):
        if carrier == "cmd":
            match = _CMD_RUN_RE.fullmatch(word)
            if match:
                rest = [match.group(1), *words[at + 1 :]] if match.group(1) else words[at + 1 :]
                return [" ".join(rest)] if rest else []
        elif _PS_COMMAND_RE.fullmatch(word):
            # shortcut: any later word that reads as ``-Command`` is taken as the switch,
            # also a ``-File`` script's own argument; that only over-refuses
            rest = words[at + 1 :]
            return [" ".join(rest)] if rest else []
    return []
