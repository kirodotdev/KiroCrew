"""The one line that records which file a launcher's ``PATH`` lookup started.

A bare program name (``npx``, ``ssh``, ``git``) is turned into a file by a
``PATH`` lookup and started, and a host with several installs of the same tool
can start a different copy than the one its user expects. Each launcher that
does such a lookup writes this line, so a log shows the file that ran:

``resolved program: command=npx path=C:\\Program Files\\nodejs\\npx.cmd via=path[3]``

``via`` is ``path[<index>]`` for the ``PATH`` entry that matched (``path`` when
the found file's folder matches no entry), ``given`` for a command with a
directory part, ``cwd`` for a Windows hit in the current directory (searched
there before ``PATH``), and ``not_found`` for a miss. The line carries no
arguments and no environment values, and the user's home folder is collapsed to
``~``. Standard library only: the KAS launcher imports it.
"""

from __future__ import annotations

import os
import shutil

VIA_GIVEN = "given"
VIA_NOT_FOUND = "not_found"
VIA_CWD = "cwd"


def home_collapsed(path: str, homes: tuple[str, ...] = (), *, fold_case: bool = True) -> str:
    """*path* with the user's home folder at its front written as ``~``.

    *homes* are the spellings of the home folder to try, by default the one ``~``
    expands to; a home reached through a link also has its resolved spelling. A
    spelling matches only whole leading folders, ended by one of this host's
    separators, and the longest match wins. A home at the file system root holds
    every absolute path. The match ignores case where the host does
    (``os.path.normcase``) unless *fold_case* is false, which keeps apart two
    Windows folders that differ only in case inside a case-sensitive directory.
    """

    def fold(text: str) -> str:
        return os.path.normcase(text) if fold_case else text

    seps = os.sep + (os.altsep or "")
    for home in sorted(homes or (os.path.expanduser("~"),), key=len, reverse=True):
        if not home or home == "~":
            continue
        if fold(path) == fold(home):
            return "~"
        stem = home.rstrip(seps)
        rest = path[len(stem) :]
        if fold(path[: len(stem)]) == fold(stem) and (rest[0] in seps if rest else bool(stem)):
            return "~" + rest
    return path


def _cwd_searched_first(command: str) -> bool:
    """Whether a Windows ``shutil.which(command)`` tries the current directory before ``PATH``.

    Python 3.12+ asks ``NeedCurrentDirectoryForExePathW`` (``shutil``'s own
    ``_win_path_needs_curdir``), which ``NoDefaultCurrentDirectoryInExePath``
    turns off; an older ``which`` always tries it.
    """
    if os.name != "nt":
        return False
    needs_curdir = getattr(shutil, "_win_path_needs_curdir", None)
    return needs_curdir is None or bool(needs_curdir(command, os.F_OK | os.X_OK))


def path_via(command: str, found: str | None, path: str) -> str:
    """The ``via`` of a ``shutil.which(command, path=path)`` answer *found*.

    Attributed by *found*'s folder, never by a second lookup: on Windows a
    ``which`` may try the current directory before ``PATH``, so a hit from that
    folder is ``cwd``. An empty ``PATH`` entry names the current directory too.
    """
    if found is None:
        return VIA_NOT_FOUND
    if os.path.dirname(command):
        return VIA_GIVEN
    folder = os.path.normcase(os.path.dirname(os.path.abspath(found)))
    if _cwd_searched_first(command) and folder == os.path.normcase(os.getcwd()):
        return VIA_CWD
    for index, entry in enumerate(path.split(os.pathsep)):
        if os.path.normcase(os.path.abspath(entry or os.curdir)) == folder:
            return f"path[{index}]"
    return "path"


def resolution_record(command: str, found: str | None, via: str) -> str:
    """The record of a lookup of *command* that answered *found* by way of *via*."""
    shown = "-" if found is None else home_collapsed(found)
    return f"resolved program: command={home_collapsed(command)} path={shown} via={via}"
