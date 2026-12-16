"""Owner-only lock for a Windows workspace root that sits outside the user profile.

The default workspace (``%USERPROFILE%\\workplace\\kirocrew-workspace``) inherits the
profile's ACL, which other standard accounts cannot reach. A root moved elsewhere
(``KIROCREW_WORKSPACE``, the saved ``workspace_dir``) inherits whatever its parent
grants; a secondary NTFS drive grants ``Authenticated Users: Modify``. The session
folders and the outbox are created under the root, so they inherit it too.

The lock takes the relocated scratch root's first two steps
(:func:`kiro_crew.agent_scratch.allocate_scratch`): refuse a foreign owner, then apply
the inheritable owner-only DACL. The scratch root's third step, the ancestor writer
check, is not taken: a workspace is the user's persistent work, and refusing every
root nested under a user-made ``D:\\work`` would move or stop it, while the leaf lock
already keeps other accounts out of the root and everything under it. A drive root
or a Windows system folder is refused before any lock, since locking one would
rewrite the access list of the whole drive or of the OS. A FAT/exFAT root, or one
whose descriptor cannot be read, is refused by the owner check, fail-closed. POSIX
and a root under the profile are left as they are.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import sys
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

# Held while a check started from the event loop runs, so two never overlap.
_BACKGROUND_LOCK = threading.Lock()

# Roots an off-loop pass in this process checked and locked, by normalized path.
# An event-loop resolve reads only this, so it does no Windows ACL call at all
# (a descriptor read can block on a domain SID lookup). Tests replace it per test.
_locked_roots: set[str] = set()


def _is_under_profile(root: Path) -> bool:
    home = os.path.normcase(os.path.realpath(str(Path.home())))
    target = os.path.normcase(os.path.realpath(str(root)))
    try:
        return os.path.commonpath([home, target]) == home
    except ValueError:  # different drives
        return False


def lock_relocated_workspace_root(root: Path) -> None:
    """Make a Windows workspace *root* outside the profile owner-only, or refuse it.

    Raises ``PermissionError`` naming *root* when it is a drive root or a system
    folder, or its owner is not this account or cannot be read, and lets the lock's
    own ``OSError`` through. Runs whether the folder was just created or already
    existed. The root is never returned before it is owner-only.

    The checks read the root's descriptor and the first lock of a populated root
    propagates over every file under it, so none of it runs on an event loop. The
    gateway's boot runs its first resolve in a worker thread
    (:func:`kiro_crew.workspace_boot_wait.resolve_workspace_root_off_loop`). A call
    on an event loop returns only for a root an off-loop pass already locked; any
    other root is checked and locked in a worker thread (:func:`_check_in_background`)
    and refused for this call, so a saved root falls back to the default until the
    lock lands, and stays there when it fails.
    """
    if sys.platform != "win32" or _is_under_profile(root):
        return
    key = os.path.normcase(os.path.realpath(str(root)))
    if _on_event_loop():
        if key in _locked_roots:
            return
        _check_in_background(root, key)
        raise PermissionError(
            errno.EACCES,
            f"the workspace root {root} is not owner-only yet; locking it in the background",
            str(root),
        )
    try:
        _check_and_lock(root)
    except OSError:
        _locked_roots.discard(key)
        raise
    _locked_roots.add(key)


def _check_and_lock(root: Path) -> None:
    from kiro_crew import platform_compat
    from kiro_crew.config.paths import _is_unsafe_home, scratch_root_owner_refusal

    if _is_unsafe_home(Path(os.path.realpath(str(root)))):
        refusal: str | None = "a drive root or system folder cannot be made owner-only"
    else:
        refusal = scratch_root_owner_refusal(root)
    if refusal is not None:
        raise PermissionError(
            errno.EACCES,
            f"refusing the workspace root {root}: {refusal}. Choose a folder your "
            "account owns (re-run `kirocrew setup` or set KIROCREW_WORKSPACE)",
            str(root),
        )
    # ``restrict_dir_to_owner`` skips a DACL that already matches, so a later
    # off-loop resolve pays one descriptor read.
    platform_compat.restrict_dir_to_owner(root)


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _check_in_background(root: Path, key: str) -> None:
    """Check and lock *root* in a worker thread, so the loop never waits on it.

    A runtime resolve (a provider factory after the saved root changed) can reach
    this on the loop. One check runs at a time; a resolve while one runs starts
    none, and a later resolve retries.
    """
    if not _BACKGROUND_LOCK.acquire(blocking=False):
        return

    def run() -> None:
        try:
            _check_and_lock(root)
        except OSError as exc:
            logger.warning("cannot use the workspace root %s: %s", root, exc)
        else:
            _locked_roots.add(key)
        finally:
            _BACKGROUND_LOCK.release()

    threading.Thread(target=run, name="workspace-root-lock", daemon=True).start()
