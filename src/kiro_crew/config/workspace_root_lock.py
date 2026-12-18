"""Owner-only lock for a Windows workspace root that sits outside the user profile.

The default workspace (``%USERPROFILE%\\workplace\\kirocrew-workspace``) inherits the
profile's ACL, which other standard accounts cannot reach. A root moved elsewhere
(``KIROCREW_WORKSPACE``, the saved ``workspace_dir``) inherits whatever its parent
grants; a secondary NTFS drive grants ``Authenticated Users: Modify``. The session
folders and the outbox are created under the root, so they inherit it too.

The gateway boot locks the root once, in a worker thread, before the task runner
and any session use it (:func:`kiro_crew.workspace_boot_wait.wait_for_saved_workspace`).
``workspace_root()`` itself makes no ACL call: it runs on the event loop, and the
owner check's descriptor read can block on a domain SID lookup while the first lock
of a populated root propagates over every file under it.

The lock takes the relocated scratch root's first two steps
(:func:`kiro_crew.agent_scratch.allocate_scratch`): check the owner, then apply the
inheritable owner-only DACL. The scratch root's ancestor writer check is not taken:
it refuses every root nested under a user-made ``D:\\work``, and the leaf lock
already keeps other accounts out of the root and everything under it. A root that
cannot be locked safely is left as it is, with a warning naming it: a drive root or
Windows system folder (locking one rewrites the whole drive's or the OS's access
list), and a root this account does not own or whose owner cannot be read (a lock
there would not hold). POSIX and a root under the profile are left as they are.

The first lock of a root propagates over every object under it (0.238 ms each), and
the root's own DACL is committed before every child is reached. A finished lock is
recorded in the data home, keyed by the resolved root. Until that record exists the
lock writes in full even when the root's DACL already matches, so a lock the process
did not live to finish is run again at the next boot. :func:`first_lock_is_long`
tells the boot whether this run pays that propagation over existing files, so it can
run it in the background instead of before the dashboard binds.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger("kiro_crew.config.loader")

_RECORD_DIR = ("run", "workspace-root-locks")


def _applies_to(root: Path) -> bool:
    return sys.platform == "win32" and not _is_under_profile(root)


def _record_path(root: Path) -> Path:
    from kiro_crew.config.paths import data_home

    key = os.path.normcase(os.path.realpath(str(root))).encode("utf-8", "surrogatepass")
    return data_home().joinpath(*_RECORD_DIR, hashlib.sha256(key).hexdigest()[:32])


def _lock_is_recorded(root: Path) -> bool:
    try:
        return _record_path(root).is_file()
    except OSError:
        return False


def _record_lock(root: Path) -> None:
    try:
        record = _record_path(root)
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(os.path.realpath(str(root)) + "\n", encoding="utf-8")
    except OSError:
        # Without the record the next boot writes in full again: slower, still locked.
        logger.debug("could not record the workspace root lock for %s", root, exc_info=True)


def first_lock_is_long(root: Path) -> bool:
    """Whether locking *root* now propagates over files already under it.

    True for a root this module locks, with no record of a finished lock, that holds
    at least one entry. An empty or missing root, a recorded one and a root left
    alone answer False: their lock costs a constant read or write. Blocking (one
    directory read): call it off the event loop.
    """
    if not _applies_to(root) or _lock_is_recorded(root):
        return False
    try:
        with os.scandir(root) as entries:
            return next(entries, None) is not None
    except OSError:
        return False


def _is_under_profile(root: Path) -> bool:
    home = os.path.normcase(os.path.realpath(str(Path.home())))
    target = os.path.normcase(os.path.realpath(str(root)))
    try:
        return os.path.commonpath([home, target]) == home
    except ValueError:  # different drives
        return False


def lock_relocated_workspace_root(root: Path) -> bool:
    """Make a Windows workspace *root* outside the profile owner-only.

    Returns whether the root is now owner-only; ``False`` also for a root this
    leaves alone (not Windows, under the profile). Never raises: a root that
    cannot be locked is logged with its reason. Blocking: call it off the event loop.
    """
    if not _applies_to(root):
        return False
    from kiro_crew import platform_compat
    from kiro_crew.config.paths import _is_unsafe_home, scratch_root_owner_refusal

    if _is_unsafe_home(Path(os.path.realpath(str(root)))):
        reason: str | None = "it is a drive root or system folder"
    else:
        reason = scratch_root_owner_refusal(root)
    if reason is None:
        try:
            # Once recorded, a DACL that already matches is skipped: a later boot
            # pays one read. Before that, the write runs in full.
            platform_compat.restrict_dir_to_owner(root, force=not _lock_is_recorded(root))
        except OSError as exc:
            reason = str(exc)
        else:
            _record_lock(root)
            return True
    logger.warning(
        "the workspace root %s is outside your profile and was not made owner-only (%s); "
        "other accounts on this computer may be able to change it. Choose a folder your "
        "account owns (re-run `kirocrew setup` or set KIROCREW_WORKSPACE)",
        root,
        reason,
    )
    return False
