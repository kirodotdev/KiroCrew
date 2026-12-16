"""Owner-only lock for a Windows workspace root that sits outside the user profile.

The default workspace (``%USERPROFILE%\\workplace\\kirocrew-workspace``) inherits the
profile's ACL, which other standard accounts cannot reach. A root moved elsewhere
(``KIROCREW_WORKSPACE``, the saved ``workspace_dir``) inherits whatever its parent
grants; a secondary NTFS drive grants ``Authenticated Users: Modify``. The session
folders and the outbox are created under the root, so they inherit it too.

The lock is the same three steps the relocated scratch root takes
(:func:`kiro_crew.agent_scratch.allocate_scratch`): refuse a foreign owner, apply the
inheritable owner-only DACL, then refuse a root a foreign writer can still replace.
The writer check must run AFTER the lock (see
:func:`kiro_crew.config.paths.scratch_root_owner_refusal`). POSIX and a root under the
profile are left as they are.
"""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path


def _is_under_profile(root: Path) -> bool:
    home = os.path.normcase(os.path.realpath(str(Path.home())))
    target = os.path.normcase(os.path.realpath(str(root)))
    try:
        return os.path.commonpath([home, target]) == home
    except ValueError:  # different drives
        return False


def lock_relocated_workspace_root(root: Path) -> None:
    """Make a Windows workspace *root* outside the profile owner-only, or refuse it.

    Raises ``PermissionError`` naming *root* when another account owns it or can
    still replace it after the lock, and lets the lock's own ``OSError`` through.
    Runs whether the folder was just created or already existed.
    """
    if sys.platform != "win32" or _is_under_profile(root):
        return
    # Runs on every resolve: ``restrict_dir_to_owner`` skips a DACL that already
    # matches, and re-checking catches a root swapped since the last call.
    from kiro_crew import platform_compat
    from kiro_crew.config.paths import (
        scratch_root_owner_refusal,
        scratch_root_writer_refusal,
    )

    refusal = scratch_root_owner_refusal(root)
    if refusal is None:
        platform_compat.restrict_dir_to_owner(root)
        refusal = scratch_root_writer_refusal(root)
    if refusal is not None:
        raise PermissionError(
            errno.EACCES,
            f"refusing the workspace root {root}: {refusal}. Choose a folder only your "
            "account can change (re-run `kirocrew setup` or set KIROCREW_WORKSPACE)",
            str(root),
        )
