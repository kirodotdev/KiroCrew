"""Tool lookup in fixed system folders, never through ``PATH``.

Ported from Kiro Crew's ``kiro_crew.platform_compat_trust`` (``trusted_system_bin``,
``trusted_git_bin``). Standard library only.

A process's ``PATH`` can lead with folders an agent writes (a worktree venv's ``bin``,
``~/.local/bin``), so a bare argv name lets a planted shim run with this process's
environment. These lookups read a fixed folder list and treat a miss as "unavailable".
"""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
from ctypes import wintypes

from ._native import IS_WINDOWS

__all__ = ["trusted_git_bin", "trusted_system_bin", "trusted_system_bin_quiet"]

logger = logging.getLogger("kirocrew_client.host_local")

_TRUSTED_SYSTEM_BIN_DIRS = ("/usr/bin", "/bin", "/usr/sbin", "/sbin", "/run/current-system/sw/bin")

#: Windows argv carries a bare name (``taskkill``) while the file carries an extension,
#: so the lookup tries the suffixes the loader would.
_WINDOWS_BIN_SUFFIXES = ("", ".exe", ".com")

#: Git for Windows' fixed install roots. Literal roots, not ``%ProgramFiles%``: reading
#: the environment would let a poisoned variable point the lookup at a folder the user
#: can write, the hole the lookup exists to close.
_WINDOWS_GIT_DIRS = (
    r"C:\Program Files\Git\cmd",
    r"C:\Program Files (x86)\Git\cmd",
)

#: Names already reported as found on ``PATH`` but not in the fixed folders.
_UNPINNED_TOOL_PROBED: set[str] = set()


def _windows_system_dirs() -> tuple[str, ...]:
    """The Windows folders a system binary may come from.

    ``GetSystemDirectoryW`` first: unlike ``%SystemRoot%`` it is not read from the
    process environment. The environment and the conventional path are used ONLY when
    the API call fails; adding them beside a successful API answer would trust a folder
    the user names (``HKCU\\Environment`` is writable without elevation). Each root
    also contributes its ``WindowsPowerShell\\v1.0`` and ``OpenSSH`` folders.
    """
    dirs: list[str] = []
    try:
        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        written = ctypes.windll.kernel32.GetSystemDirectoryW(  # type: ignore[attr-defined]
            buf, len(buf)
        )
        if 0 < written < len(buf):
            dirs.append(buf.value)
    except Exception:
        pass

    def with_subdirs(roots: list[str]) -> tuple[str, ...]:
        return (
            tuple(roots)
            + tuple(os.path.join(d, "WindowsPowerShell", "v1.0") for d in roots)
            + tuple(os.path.join(d, "OpenSSH") for d in roots)
        )

    if dirs:
        return with_subdirs(dirs)
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    seen: set[str] = set()
    for fallback in (os.path.join(root, "System32"), r"C:\Windows\System32"):
        if fallback.casefold() not in seen:
            seen.add(fallback.casefold())
            dirs.append(fallback)
    return with_subdirs(dirs)


def _trusted_bin_search() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(directories, suffixes)`` the lookup searches on this platform."""
    if IS_WINDOWS:
        return _windows_system_dirs(), _WINDOWS_BIN_SUFFIXES
    return _TRUSTED_SYSTEM_BIN_DIRS, ("",)


def _log_tool_outside_trusted_dirs(name: str, directories: tuple[str, ...]) -> None:
    """Log, once per name, that *name* is on ``PATH`` but not in the fixed folders.

    The ``PATH`` answer is read only to write the line and is never run.
    """
    if name in _UNPINNED_TOOL_PROBED:
        return
    _UNPINNED_TOOL_PROBED.add(name)
    on_path = shutil.which(name)
    if not on_path:
        return
    logger.warning(
        "%s is on PATH at %s but does not resolve under the trusted system "
        "directories (%s), so it is treated as unavailable",
        name,
        on_path,
        ", ".join(directories),
    )


def _is_bare_name(name: str) -> bool:
    """Whether *name* is one file name: no folder, no drive, not ``.`` or ``..``.

    ``os.path.join`` drops the fixed folder for an absolute *name* and walks out of it
    for one with a separator, so a qualified name would be "found" outside the folders.
    """
    if not name or name in (".", "..") or os.path.isabs(name):
        return False
    separators = {os.sep, os.altsep or os.sep, "/", "\\"}
    return not any(sep in name for sep in separators) and ":" not in name


def trusted_system_bin_quiet(name: str) -> str | None:
    """:func:`trusted_system_bin` without its miss line, for an event-loop caller.

    The miss line walks ``PATH``, and a ``PATH`` entry on a stalled mount hangs that
    walk; this is a handful of ``stat`` calls on fixed folders.
    """
    if not _is_bare_name(name):
        return None
    directories, suffixes = _trusted_bin_search()
    for directory in directories:
        for suffix in suffixes:
            candidate = os.path.join(directory, name + suffix)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


def trusted_system_bin(name: str) -> str | None:
    """*name* resolved from the fixed system folders only, or ``None`` ("unavailable").

    Uncached on purpose: caching a miss would pin "absent" for the life of the
    process. A miss is logged once per name when ``PATH`` holds the tool elsewhere. A
    name with a folder or drive in it is never a tool here, and is not looked up.
    """
    if not _is_bare_name(name):
        return None
    found = trusted_system_bin_quiet(name)
    if found is None:
        _log_tool_outside_trusted_dirs(name, _trusted_bin_search()[0])
    return found


def trusted_git_bin() -> str | None:
    """The ``git`` executable from the fixed folders, or ``None``: then do not run git.

    :func:`trusted_system_bin` plus Git for Windows' fixed install roots. Falling back
    to a bare ``"git"`` on ``None`` restores the hazard this exists to close.
    """
    git = trusted_system_bin_quiet("git")
    if git is not None:
        return git
    if IS_WINDOWS:
        for directory in _WINDOWS_GIT_DIRS:
            candidate = os.path.join(directory, "git.exe")
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        _log_tool_outside_trusted_dirs("git", _trusted_bin_search()[0] + _WINDOWS_GIT_DIRS)
        return None
    _log_tool_outside_trusted_dirs("git", _trusted_bin_search()[0])
    return None
