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
import stat
import threading
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FuturesTimeoutError

from .paths_resolver import (
    PathResolutionStalled,
    StallCause,
    _child_budget,
    _stall_prefix,
)

#: The Windows system drive's user folders as WSL mounts them (DrvFs, at the default
#: automount root ``chat_folders_paths`` assumes too).
_WSL_WINDOWS_USERS = "/mnt/c/Users"

_WSL_LISTING_LOCK = threading.Lock()
#: ``(users folder, future, missed a deadline)`` of the listing in flight, or the last one,
#: whoever runs it.
_wsl_listing: list[tuple[str, Future[tuple[tuple[str, str], ...]], bool] | None] = [None]
#: How long a listing answers the decisions after it returned: the target sets' shortest
#: expiry (``paths_targets._HOME_TARGETS_TTL_SECS``), so a walk that checks thousands of
#: paths reads the mount once per this time and not once per path.
_WSL_LISTING_TTL_SECS = 0.1
#: ``(users folder, when it returned, profiles, timed out)`` of the last listing that
#: returned; one that failed carries the profiles it kept.
_wsl_listed: list[tuple[str, float, tuple[tuple[str, str], ...], bool] | None] = [None]


def _wsl_windows_profiles() -> tuple[tuple[str, str], ...]:
    """Each Windows profile folder this WSL host mounts and the folder it resolves to.

    ``()`` off WSL. A profile that is not a link resolves to itself.

    One listing of the folder runs at a time, whoever asks, and a decision that finds one
    in flight waits for it. Under a resolution deadline the listing runs on a thread of its
    own and the caller waits at most until that deadline, on a listing a caller with no
    deadline started too, so a slow mount refuses each decision that waits for it
    rather than holding the event loop. A listing that misses a deadline raises
    :class:`PathResolutionStalled`, and later decisions under one refuse at once until it
    returns, so a wedged mount holds one thread and costs one deadline. With no deadline
    the folder is listed on the calling thread, and a listing in flight is waited for. A
    listing keeps its result when it returns, even if the decision that started it gave up,
    and answers the decisions in the :data:`_WSL_LISTING_TTL_SECS` after it returned; a
    later decision reads the folder again with the other roots the target set is keyed on,
    so a profile created, or a link repointed, since the last build re-keys the set within
    that time. A users folder that does not exist is an empty listing, kept for the same
    time. One that cannot be read answers with its last listing, kept again for that
    time, or with no profile when there is none. An entry in it that cannot be read keeps
    what the last listing had for it, and the others are listed again. A listing that
    raises ``TimeoutError`` is kept for that time too: in it a decision under a deadline
    refuses at once and one with none answers with the last listing, or with no profile
    when there is none, and neither reads the folder.
    """
    # Call-time: sandbox_probe load-imports the sandbox tier lists, which import this package.
    from kiro_crew.sandbox_probe import is_wsl

    if not is_wsl():
        return ()
    users = _WSL_WINDOWS_USERS
    deadline = getattr(_child_budget, "deadline", None)

    def _kept() -> tuple[tuple[str, str], ...] | None:
        # The fresh stamp's profiles, or None; a fresh timeout under a deadline refuses.
        last = _wsl_listed[0]
        if not last or last[0] != users or time.monotonic() - last[1] >= _WSL_LISTING_TTL_SECS:
            return None
        if last[3] and deadline is not None:
            raise PathResolutionStalled(
                users, _stall_prefix(users), cause=StallCause.INLINE_TIMEOUT
            )
        return last[2]

    if (kept := _kept()) is not None:
        return kept

    def _listed() -> tuple[tuple[str, str], ...]:
        # Published before the future completes, so the next listing starts after it.
        try:
            found = _profiles_under(users)
        except FileNotFoundError:  # only ``os.scandir(users)`` raises it there
            found = ()
        except OSError as exc:
            last = _wsl_listed[0]
            found = last[2] if last is not None and last[0] == users else ()
            if isinstance(exc, TimeoutError):
                _wsl_listed[0] = (users, time.monotonic(), found, True)
                raise
        _wsl_listed[0] = (users, time.monotonic(), found, False)
        return found

    def _complete(future: Future[tuple[tuple[str, str], ...]]) -> None:
        try:
            future.set_result(_listed())
        except BaseException as exc:  # completed on any exit, or its waiters would hang
            future.set_exception(exc)

    inline: Future[tuple[tuple[str, str], ...]] | None = None
    with _WSL_LISTING_LOCK:
        if (kept := _kept()) is not None:
            return kept
        pending = _wsl_listing[0]
        if pending is None or pending[0] != users or pending[1].done():
            # With no deadline the listing runs below on this thread (see
            # ``paths_resolver._resolve_on_calling_thread`` for why not on the pool). Under
            # one it gets a thread of its own: a check with no deadline may wait on it.
            future: Future[tuple[tuple[str, str], ...]] = Future()
            if deadline is None:
                inline = future
            else:  # started before the slot is set, so one that cannot start publishes none
                threading.Thread(
                    target=_complete, args=(future,), name="kirocrew-wsl-profiles", daemon=True
                ).start()
            _wsl_listing[0] = pending = (users, future, False)
    if inline is not None:
        _complete(inline)
    if deadline is None:
        wait = None
    else:
        wait = 0.0 if pending[2] else max(0.0, deadline - time.monotonic())
    try:
        return pending[1].result(timeout=wait)
    except FuturesTimeoutError:
        if deadline is None:  # its own ``TimeoutError``: the profiles that listing kept
            last = _wsl_listed[0]
            return last[2] if last is not None and last[0] == users else ()
        with _WSL_LISTING_LOCK:
            if _wsl_listing[0] is pending:
                _wsl_listing[0] = (users, pending[1], True)
        raise PathResolutionStalled(
            users, _stall_prefix(users), cause=StallCause.INLINE_TIMEOUT
        ) from None


def _profiles_under(users: str) -> tuple[tuple[str, str], ...]:
    """Every folder directly in *users*, a link to one included, and the folder it resolves to.

    A failed listing raises. DrvFs reports an NTFS junction as a link, so a profile moved
    with ``mklink /J`` is a link here. A broken link, or one to a file, is no profile; one
    that reaches a folder but then cannot be resolved also gives its spelling as far as it
    resolves, or as written when even that cannot be read. An entry that cannot be read
    keeps what the last listing of *users* had for it, and the others are listed again;
    with no earlier listing it is no profile. A link is resolved here once, so the floor
    resolves its entries under the folder it reaches and not through the link one entry at
    a time: Windows' own ``All Users`` and ``Default User`` are links, and resolving each
    entry through them would read the mount once per entry and set ``resolution_differed``
    on every build.
    """
    last = _wsl_listed[0]
    kept = last[2] if last is not None and last[0] == users else ()
    found: list[tuple[str, str]] = []
    with os.scandir(users) as entries:
        for e in entries:
            try:  # ``os.stat`` follows a link and, unlike ``os.path.isdir``, raises
                if e.is_dir(follow_symlinks=False):
                    found.append((e.path, e.path))
                elif e.is_symlink() and stat.S_ISDIR(os.stat(e.path).st_mode):
                    try:
                        found.append((e.path, os.path.realpath(e.path, strict=True)))
                    except OSError:  # it reached a folder: also its spelling as far as it resolves
                        try:
                            found.append((e.path, os.path.realpath(e.path)))
                        except OSError:  # or as written
                            found.append((e.path, e.path))
                        raise
            except (FileNotFoundError, NotADirectoryError):  # it reaches no folder
                continue
            except OSError:  # it cannot be read now: what the last listing had for it
                found.extend(pair for pair in kept if pair[0] == e.path)
    return tuple(sorted(set(found)))
