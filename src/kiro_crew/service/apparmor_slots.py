"""Which AppArmor profile is one account's own, on a computer that several share.

A profile holds the path of one account's program, and AppArmor keys a profile by its
name, so two accounts need two names. The first account gets the plain name
(``kirocrew-userns``, ``kirocrew-launcher``). An account that finds it taken by another
one gets the name with its uid (``kirocrew-userns-1001``), and keeps that one.
"""

from __future__ import annotations

import os
import re
from pathlib import Path


def own_profile(shared: Path, name: str, attached: str | None, uid: int) -> tuple[Path, str]:
    """The file and name of account *uid*'s profile, installed or not.

    *shared* and *name* are the plain ones, and *attached* what the profile installed
    there attaches to, ``None`` when there is none or it cannot be read as one of ours.
    """
    own = shared.with_name(f"{name}-{uid}")
    if os.path.lexists(own) or (attached is not None and _is_anothers(attached, uid)):
        return own, own.name
    return shared, name


def program_owner(program: str | Path | None) -> int:
    """The account *program* belongs to: an install refuses a program of any other one
    (``apparmor.validate_exec_path``). This process's own when it cannot be told."""
    try:
        return os.stat(program).st_uid if program else this_account()
    except OSError:
        return this_account()


def this_account() -> int:
    """This process's uid; 0 on Windows, where no profile exists."""
    return getattr(os, "getuid", lambda: 0)()


def is_profile_of(file_name: str, name: str) -> bool:
    """Whether *file_name* is the profile *name* of any account."""
    return re.fullmatch(re.escape(name) + r"(?:-\d+)?", file_name) is not None


def _is_anothers(attached: str, uid: int) -> bool:
    """Whether the program(s) at *attached* belong to an account other than *uid*.

    A glob is judged by the folder it matches in. A path in a folder this account may not
    enter is another's. One that is gone is nobody's, so its name is free again.
    """
    literal = re.split(r"[*?\[{]", attached, maxsplit=1)[0]
    target = attached if literal == attached else os.path.dirname(literal)
    try:
        return os.stat(target).st_uid != uid
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False
