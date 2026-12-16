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
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger("kiro_crew.config.loader")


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
    if sys.platform != "win32" or _is_under_profile(root):
        return False
    from kiro_crew import platform_compat
    from kiro_crew.config.paths import _is_unsafe_home, scratch_root_owner_refusal

    if _is_unsafe_home(Path(os.path.realpath(str(root)))):
        reason: str | None = "it is a drive root or system folder"
    else:
        reason = scratch_root_owner_refusal(root)
    if reason is None:
        try:
            # Skips a DACL that already matches, so a later boot pays one read.
            platform_compat.restrict_dir_to_owner(root)
        except OSError as exc:
            reason = str(exc)
        else:
            return True
    logger.warning(
        "the workspace root %s is outside your profile and was not made owner-only (%s); "
        "other accounts on this computer may be able to change it. Choose a folder your "
        "account owns (re-run `kirocrew setup` or set KIROCREW_WORKSPACE)",
        root,
        reason,
    )
    return False
