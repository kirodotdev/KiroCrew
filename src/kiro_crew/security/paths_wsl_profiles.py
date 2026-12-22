"""The Windows profiles a WSL host mounts, each one more home for the path floor.

WSL mounts the Windows system drive through DrvFs with the Windows user's access, so a
Windows profile's credential stores and a native install's data home are files a Linux
process can open. ``paths_targets`` anchors the read+write floor's entries under each
profile listed here, as it does under ``$HOME``. A change to which folders count as such
a home goes here.

``kiro_crew.security.paths`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads the resolver in
``paths_resolver``, below it.
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FuturesTimeoutError

from .paths_resolver import (
    PathResolutionStalled,
    StallCause,
    _child_budget,
    _stall_prefix,
    path_resolve_executor,
)

#: The Windows system drive's user folders as WSL mounts them (DrvFs, at the default
#: automount root ``chat_folders_paths`` assumes too).
_WSL_WINDOWS_USERS = "/mnt/c/Users"

_WSL_LISTING_LOCK = threading.Lock()
#: ``(users folder, future, missed a deadline)`` of the last pooled listing, in one slot.
_wsl_listing: list[tuple[str, Future[tuple[tuple[str, str], ...]], bool] | None] = [None]


def _wsl_windows_profiles() -> tuple[tuple[str, str], ...]:
    """Each Windows profile folder this WSL host mounts and the folder it resolves to.

    ``()`` off WSL. A profile that is not a link resolves to itself.

    Under a resolution deadline the listing runs on the resolver pool's threads and the
    caller waits at most until that deadline, so a slow mount refuses each decision that
    waits for it rather than holding the event loop. A listing that misses its deadline
    raises :class:`PathResolutionStalled` and stays the one listing in flight for its
    folder: later decisions refuse at once until it returns, so a wedged mount holds one
    thread and costs one deadline. With no deadline the folder is listed on the calling
    thread. Each build of the target set reads the folder again, so a profile created
    since the last build joins the next one; a folder that cannot be read gives no
    profile to that build.
    """
    # Call-time: sandbox_probe load-imports the sandbox tier lists, which import this package.
    from kiro_crew.sandbox_probe import is_wsl

    if not is_wsl():
        return ()
    users = _WSL_WINDOWS_USERS
    deadline = getattr(_child_budget, "deadline", None)
    if deadline is None:
        try:
            return _profiles_under(users)
        except OSError:
            return ()
    with _WSL_LISTING_LOCK:
        pending = _wsl_listing[0]
        if pending is None or pending[0] != users or pending[1].done():
            pending = (users, path_resolve_executor().submit(_profiles_under, users), False)
            _wsl_listing[0] = pending
    wait = 0.0 if pending[2] else max(0.0, deadline - time.monotonic())
    try:
        return pending[1].result(timeout=wait)
    except FuturesTimeoutError:
        with _WSL_LISTING_LOCK:
            if _wsl_listing[0] is pending:
                _wsl_listing[0] = (users, pending[1], True)
        raise PathResolutionStalled(
            users, _stall_prefix(users), cause=StallCause.INLINE_TIMEOUT
        ) from None
    except OSError:
        return ()


def _profiles_under(users: str) -> tuple[tuple[str, str], ...]:
    """Every folder directly in *users*, a link to one included, and the folder it resolves to.

    A failed listing raises. DrvFs reports an NTFS junction as a link, so a profile moved
    with ``mklink /J`` is a link here. A link that does not reach a folder, or one that
    cannot be read, is no profile. A link is resolved here once, so the floor resolves its
    entries under the folder it reaches and not through the link one entry at a time:
    Windows' own ``All Users`` and ``Default User`` are links, and resolving each entry
    through them would read the mount once per entry and set ``resolution_differed`` on
    every build. So a link repointed after a build is seen at the next build, within the
    adaptive expiry; changing an entry of ``C:\\Users`` takes Windows administrator rights.
    """
    found: list[tuple[str, str]] = []
    with os.scandir(users) as entries:
        for e in entries:
            if e.is_dir(follow_symlinks=False):
                found.append((e.path, e.path))
            elif e.is_symlink():
                try:
                    # ``os.path.isdir`` follows the link and answers False instead of raising.
                    if os.path.isdir(e.path):
                        found.append((e.path, os.path.realpath(e.path)))
                except (OSError, RecursionError):
                    continue
    return tuple(sorted(found))
