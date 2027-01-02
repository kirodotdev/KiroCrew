"""The screenshot spool's ownership rule, shared by the Linux and macOS spools.

A spool holds pixels of the operator's own windows. Its fixed name sits under a temp
folder other accounts may share, so a spool is used only when it is a real folder this
account owns, and a fallback parent only when no other account can write into it.
"""

from __future__ import annotations

import os
import stat

from kiro_crew import platform_compat

#: ``_CS_DARWIN_USER_TEMP_DIR`` in Darwin's ``<unistd.h>``, which ``os.confstr_names``
#: does not name: the per-user ``/var/folders/.../T/`` folder.
CS_DARWIN_USER_TEMP_DIR = 65537

#: Names the folder :func:`darwin_user_temp` answers, for a test run and the gateways it
#: starts. ``TMPDIR`` does not move that folder, and the age sweep deletes from it.
HARNESS_USER_TEMP_ENV = "KIROCREW_HARNESS_USER_TEMP"


def darwin_user_temp() -> str:
    """The per-user temp folder of a Mac, or ``""``: where its spool falls back to.

    The writer and the age sweep both ask here, so they cannot name different folders.
    """
    named = os.environ.get(HARNESS_USER_TEMP_ENV, "")
    # ``os.confstr`` is POSIX only, and a system other than macOS refuses the number.
    confstr = getattr(os, "confstr", None)
    if named or confstr is None:
        return named
    try:
        return confstr(CS_DARWIN_USER_TEMP_DIR) or ""
    except (ValueError, OSError):
        return ""


def owned_real_dir(st: os.stat_result) -> bool:
    """Whether *st*, an ``lstat`` result, is a real folder (not a link) this user owns."""
    return stat.S_ISDIR(st.st_mode) and platform_compat.stat_owned_by_current_user(st)


def private_dir(path: str) -> bool:
    """Whether *path* is a directory this user owns that no other account can write into."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    return (
        stat.S_ISDIR(st.st_mode)
        and platform_compat.stat_owned_by_current_user(st)
        and not st.st_mode & 0o022
    )


def entries_held(path: str) -> bool:
    """Whether no other account can replace an entry of the folder *path*.

    True when the folder is not group- or world-writable, or carries the sticky bit,
    which keeps an entry to its owner. Windows modes do not say this, so there it is
    True, as the spool always took it.
    """
    if not platform_compat.IS_POSIX:
        return True
    try:
        mode = os.stat(path).st_mode
    except OSError:
        return False
    return not mode & 0o022 or bool(mode & stat.S_ISVTX)
