"""Argv tests for the Windows disk, shadow-copy, boot and permission rows.

Each test reads one program's own arguments, as :mod:`kiro_crew.security.argv_rules`
hands them over: the words after the program, in the case they were written in.
The rows are in :mod:`kiro_crew.security.denied_rules_catalog_windows`.

A path is read two ways, because the shell reader drops an unquoted backslash
(``C:\\Windows\\System32`` arrives as ``C:WindowsSystem32``) and keeps a quoted one
(``"C:\\Program Files"``). Both spellings name the same folder here.
"""

from __future__ import annotations

import re
from collections.abc import Callable

#: A drive letter alone (``D:``, ``d:\\``), the target ``format`` takes.
_DRIVE = re.compile(r"[a-z]:/?")

#: A drive root, or a path at or under the Windows folder or a Program Files folder,
#: written from a drive letter or through the variable that names it.
#: shortcut: the reader may have dropped the backslash, so a folder name glued to the
#: drive (``c:windowssystem32``) is read as a prefix and ``C:\\WindowsApps`` counts
#: too; read the raw text instead if that ever refuses a real user folder.
_WIN_SYSTEM_PATH = re.compile(
    r"(?:[a-z]:|%systemdrive%|\$env:systemdrive)/?(?:\s|$)"
    r"|(?:[a-z]:|%systemdrive%|\$env:systemdrive)/?(?:windows|program files)"
    r"|(?:%|\$env:)(?:systemroot|windir|programfiles)"
)

#: ``icacls`` switches that change an ACL; the others only read or save one.
_ICACLS_CHANGES = (
    *("/grant", "/deny", "/remove", "/reset", "/setowner"),
    *("/setintegritylevel", "/inheritance", "/restore", "/substitute"),
)

#: ``bcdedit`` switches that change the boot store; ``/enum``, ``/v`` and ``/export`` do not.
_BCDEDIT_CHANGES = frozenset(
    {
        *("/set", "/deletevalue", "/delete", "/create", "/copy", "/import", "/default"),
        *("/timeout", "/bootsequence", "/displayorder", "/toolsdisplayorder", "/bootems"),
        *("/ems", "/emssettings", "/bootdebug", "/debug", "/dbgsettings", "/event"),
        *("/eventsettings", "/hypervisorsettings", "/mirror", "/sysstore", "/createstore"),
    }
)


def _norm(word: str) -> str:
    return word.lower().replace("\\", "/").strip("\"'")


def is_system_path(word: str) -> bool:
    """True when *word* names a drive root, the Windows folder or Program Files."""
    return _WIN_SYSTEM_PATH.match(_norm(word)) is not None


def _formats_a_drive(_program: str, args: "list[str]") -> bool:
    return any(_DRIVE.fullmatch(_norm(a)) for a in args)


def _any_call(_program: str, args: "list[str]") -> bool:
    return not {"/?", "-?"} & set(args)


def _wipes_free_space(_program: str, args: "list[str]") -> bool:
    return any(_norm(a).startswith("/w") for a in args)


def _deletes_shadows(_program: str, args: "list[str]") -> bool:
    words = [_norm(a) for a in args if not a.startswith(("/", "-"))]
    return words[:1] in (["delete"], ["resize"])


def _wmic_deletes_shadows(_program: str, args: "list[str]") -> bool:
    words = {_norm(a) for a in args}
    return "delete" in words and any("shadowcopy" in w for w in words)


def _changes_boot_store(_program: str, args: "list[str]") -> bool:
    return any(_norm(a) in _BCDEDIT_CHANGES for a in args)


def _icacls_changes_system(_program: str, args: "list[str]") -> bool:
    paths = [a for a in args if not a.startswith("/")][:1]
    # ``C:\\ /grant`` arrives as the one word ``C: /grant``: its backslash escaped the blank.
    changes = any(w.startswith(_ICACLS_CHANGES) for a in args for w in _norm(a).split())
    return changes and any(is_system_path(p) for p in paths)


def _takeown_takes_system(_program: str, args: "list[str]") -> bool:
    return any(
        _norm(flag) == "/f" and is_system_path(path) for flag, path in zip(args, args[1:])
    )


#: rule id -> (the program it is about, the test on that program's arguments).
WINDOWS_PREDICATES: dict[str, tuple[str, Callable[[str, list[str]], bool]]] = {
    "local-destructive-win-format": ("format", _formats_a_drive),
    "local-destructive-win-diskpart": ("diskpart", _any_call),
    "local-destructive-win-clear-disk": ("clear-disk", _any_call),
    "local-destructive-win-format-volume": ("format-volume", _any_call),
    "local-destructive-win-cipher-wipe": ("cipher", _wipes_free_space),
    "local-destructive-win-vssadmin-delete": ("vssadmin", _deletes_shadows),
    "local-destructive-win-wmic-shadowcopy-delete": ("wmic", _wmic_deletes_shadows),
    "local-destructive-win-bcdedit-change": ("bcdedit", _changes_boot_store),
    "local-destructive-win-icacls-system": ("icacls", _icacls_changes_system),
    "local-destructive-win-takeown-system": ("takeown", _takeown_takes_system),
}
