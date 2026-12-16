"""Argv tests for the Windows disk, shadow-copy, boot and permission rows.

Each test reads one program's own arguments, as :mod:`kiro_crew.security.argv_rules`
hands them over: the words after the program, in the case they were written in.
The rows are the ``local-destructive-win-*`` rows of
:mod:`kiro_crew.security.denied_rules_catalog`.

The POSIX shell reader drops an unquoted backslash, so ``C:\\Windows\\System32``
would arrive as ``C:WindowsSystem32``. :func:`with_path_backslashes_as_slashes` gives
the reading these rows are matched on, where each backslash before a path-name
character is a ``/``, as it is to the Windows tools.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from .shell_normalizer_windows_paths import _PATH_SEPARATOR_BACKSLASH_RE

#: A drive letter alone (``D:``, ``d:\\``), the target ``format`` takes.
_DRIVE = re.compile(r"[a-z]:/?")

#: A drive root, or a path at or under the Windows folder or a Program Files folder,
#: written from a drive letter or through the variable that names it. Each folder
#: name ends at a ``/`` or the end of the word, so ``C:\\WindowsTools`` is not one.
#: A drive root may end in a blank: ``C:\\ /grant`` is one word, its backslash
#: having escaped the blank.
_WIN_SYSTEM_PATH = re.compile(
    r"(?:(?:[a-z]:|%systemdrive%|\$env:systemdrive)/?(?:\s|$)"
    r"|(?:[a-z]:|%systemdrive%|\$env:systemdrive)/(?:windows|program files(?: \(x86\))?)"
    r"(?:/|$)"
    r"|(?:%(?:systemroot|windir|programfiles(?:\(x86\))?)%"
    r"|\$env:(?:systemroot|windir|programfiles))(?:/|$))"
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


def with_path_backslashes_as_slashes(text: str) -> str:
    """*text* with each backslash before a path-name character read as ``/``.

    A backslash before a blank, a quote or a separator is left as the shell's escape.
    """
    return _PATH_SEPARATOR_BACKSLASH_RE.sub("/", text)


def _norm(word: str) -> str:
    """*word* lowercased, unquoted, with a leading ``-`` switch written as ``/``.

    The Windows tools here take ``-set`` as well as ``/set``.
    """
    low = word.lower().replace("\\", "/").strip("\"'")
    return "/" + low[1:] if low.startswith("-") else low


def is_system_path(word: str) -> bool:
    """True when *word* names a drive root, the Windows folder or Program Files."""
    return _WIN_SYSTEM_PATH.match(_norm(word)) is not None


def _switch_words(args: "list[str]") -> "list[str]":
    """Each argument's blank-separated words, normalized by :func:`_norm`.

    ``D:\\ /q`` arrives as the one word ``D: /q``: its backslash escaped the blank. The
    switch and drive tests read its words; the path tests read the whole word, since a
    quoted path holds blanks.
    """
    return [_norm(w) for a in args for w in a.split()]


def _formats_a_drive(_program: str, args: "list[str]") -> bool:
    return any(_DRIVE.fullmatch(w) for w in _switch_words(args))


def _any_call(_program: str, args: "list[str]") -> bool:
    return "/?" not in _switch_words(args)


def _wipes_free_space(_program: str, args: "list[str]") -> bool:
    return any(w.startswith("/w") for w in _switch_words(args))


def _deletes_shadows(_program: str, args: "list[str]") -> bool:
    words = [w for w in _switch_words(args) if not w.startswith("/")]
    return words[:1] in (["delete"], ["resize"])


def _wmic_deletes_shadows(_program: str, args: "list[str]") -> bool:
    words = set(_switch_words(args))
    return "delete" in words and any("shadowcopy" in w for w in words)


def _changes_boot_store(_program: str, args: "list[str]") -> bool:
    return any(w in _BCDEDIT_CHANGES for w in _switch_words(args))


def _icacls_changes_system(_program: str, args: "list[str]") -> bool:
    paths = [a for a in args if not _norm(a).startswith("/")][:1]
    changes = any(w.startswith(_ICACLS_CHANGES) for w in _switch_words(args))
    return changes and any(is_system_path(p) for p in paths)


def _takeown_takes_system(_program: str, args: "list[str]") -> bool:
    return any(_norm(flag) == "/f" and is_system_path(path) for flag, path in zip(args, args[1:]))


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
