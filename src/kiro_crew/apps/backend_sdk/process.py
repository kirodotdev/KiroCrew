"""Cross-platform process, link and lock helpers (``kiro_crew.platform_compat``).

Use these instead of the POSIX calls they replace: ``fcntl`` does not exist on
Windows, and there ``os.kill(pid, 0)`` terminates the target instead of probing it.
"""

from __future__ import annotations

import math
import os
from asyncio.subprocess import Process
from contextlib import AbstractContextManager

from kiro_crew import platform_compat

IS_WINDOWS: bool = platform_compat.IS_WINDOWS
IS_MACOS: bool = platform_compat.IS_MACOS
IS_LINUX: bool = platform_compat.IS_LINUX
IS_POSIX: bool = platform_compat.IS_POSIX


async def kill_and_reap(
    proc: Process, *, timeout: float | None = None, tree: bool = False, grace: float | None = None
) -> None:
    """Kill *proc* and its descendants, then wait for it under a bound.

    The cleanup for a child whose ``communicate()`` was abandoned on a timeout or a
    cancellation. On POSIX the descendants are reached through the child's own
    process group, so spawn it with ``start_new_session=True``; once the child has
    exited and been reaped its group is not signalled (its pid may have been
    reused), so a descendant that outlived it keeps running. Windows ends the
    child's whole tree.

    ``tree=True`` (seam level 75) also reaches a descendant that left the child's
    group. On POSIX, while the child is unreaped, its descendants are read first, each
    bound to its start, and only while the child's pid still names the process that
    started, then each is killed only while its pid still names it, then the child and
    its group. On Windows the tree is drained through exact process handles.
    It takes only a ``Process`` that ``spawn_limited`` or ``spawn_python`` (level 87)
    returned and raises ``TypeError``, signalling nothing, for any other value, a pid
    included. A *tree* that is not a ``bool`` raises ``TypeError``.

    ``grace`` (level 101, seconds, with ``tree=True`` only) sends SIGTERM before the
    SIGKILL. On POSIX, for a child that leads its own group (``start_new_session=True``)
    and is still unreaped once its descendants are walked, the group gets SIGTERM; the
    stop waits up to *grace* for the group to empty and the child's pipes to close, then
    sends SIGKILL to what is left of the group and to each descendant outside it, and
    reaps the child under *timeout*. It waits on the group, not the child, so a leader
    that ends on SIGTERM does not leave a member that ignored it running; a group that
    has read empty is not signalled again. A child that does not lead its own group is
    killed as without *grace*, one already reaped is only reaped again, and on Windows
    the tree ends as without *grace*. The stop is shielded, so a cancellation of the
    caller waits for it. A *grace* that is not an ``int`` or ``float`` (a ``bool``
    included), or one given without ``tree=True``, raises ``TypeError``; a negative or
    non-finite one raises ``ValueError``. Both refusals come before anything is signalled.
    """
    if type(tree) is not bool:
        raise TypeError("tree must be a bool")
    if grace is not None:
        if type(grace) not in (int, float):
            raise TypeError("grace must be an int or a float")
        if not tree:
            raise TypeError("grace needs tree=True")
        if not math.isfinite(grace) or grace < 0:
            raise ValueError("grace must be a finite number of seconds, 0 or more")
    if not tree:
        await platform_compat.kill_and_reap(proc, timeout=timeout)
        return
    from kiro_crew.apps.backend_sdk import limited_spawn

    await limited_spawn.kill_tree_and_reap(proc, timeout=timeout, grace=grace)


def address_covers_loopback(address: str) -> bool:
    """Whether a listener bound to *address* answers a connect to ``127.0.0.1`` (level 18).

    ``kiro_crew.platform_compat.address_covers_loopback``, looked up at call time: a
    predicate over the bind address string the caller holds (``127.0.0.1``, its
    IPv4-mapped spelling and the wildcards ``0.0.0.0``, ``*`` and ``::`` answer
    ``True``; ``::1`` does not, since a v6-only loopback listener never answers a v4
    connect). It enumerates nothing and opens nothing.
    """
    return bool(platform_compat.address_covers_loopback(address))


def awake_now() -> float:
    """Now, in seconds, on a clock that stands still while the host is suspended (level 22).

    ``kiro_crew.platform_compat.awake_now``, looked up at call time. ``time.monotonic``
    is that clock on Linux and macOS; on Windows it counts a sleep, so there this reads
    the unbiased interrupt time instead. Measure a silence or a heartbeat gap on it, so
    a laptop that slept for an hour does not read as an hour without a heartbeat. Only
    differences between two readings mean anything.
    """
    return float(platform_compat.awake_now())


def is_link_or_junction(path: str | os.PathLike[str]) -> bool:
    """Whether *path* itself is a symlink, or a junction on Windows."""
    return bool(platform_compat.is_link_or_junction(path))


def first_linked_ancestor(path: str | os.PathLike[str]) -> str | None:
    """The first ANCESTOR of *path*, tested from the root down, that is a link, or ``None``.

    The leaf itself is not tested: pair this with :func:`is_link_or_junction`.
    """
    return platform_compat.first_linked_ancestor(path)


def rmtree_force(path: str | os.PathLike[str]) -> bool:
    """Remove the tree at *path*, read-only entries included. Never raises.

    ``True`` when *path* is gone afterwards, judged from the filesystem.
    """
    return bool(platform_compat.rmtree_force(path))


def file_lock(
    fd: int,
    *,
    exclusive: bool = True,
    required: bool = False,
    wait: bool = True,
    timeout: float | None = None,
    win_offset: int = 0,
) -> AbstractContextManager[None]:
    """A lock on the open descriptor *fd* for the duration of a ``with`` block.

    ``flock`` on POSIX, advisory and on the whole file, and ``msvcrt.locking`` on
    Windows (a shared request takes an exclusive lock there). It fails closed: when
    the lock cannot be taken within *timeout* (the gateway's ceiling when ``None``),
    it raises instead of entering the block unlocked, and on the event-loop thread a
    contended lock is refused at once, so call it from a worker thread when it must
    wait.

    On Windows the lock is MANDATORY on one byte, *win_offset* (byte 0 by default):
    while it is held no other handle, in this process or another, can read or write
    that byte. Windows checks a read against the range it asks for, not the bytes
    that exist, so a reader's buffer past the end of the file meets the lock too. So
    lock a dedicated lock file (:func:`open_lock_file`), or, to lock a data file
    itself, pass a *win_offset* far past any byte the file will ever hold and any
    range a reader will ask for, as the gateway's own log appends do with
    ``1 << 30``. Every holder of one file must pass the same offset. The Windows
    lock moves *fd*'s file position to that byte when it is taken and released, so
    seek before you read or write through *fd*, inside the block or after it. POSIX
    ignores *win_offset*. It is level 126.
    """
    lock: AbstractContextManager[None] = platform_compat.file_lock(
        fd,
        exclusive=exclusive,
        required=required,
        wait=wait,
        timeout=timeout,
        win_offset=win_offset,
    )
    return lock


def open_lock_file(
    path: str | os.PathLike[str], *, create: bool = True
) -> AbstractContextManager[int]:
    """Open a lock file for :func:`file_lock` without truncating it (level 22).

    ``kiro_crew.platform_compat.open_lock_file``, looked up at call time: a ``with``
    block yields the raw descriptor, opened read-write and closed on exit. A missing
    file is created ``0600`` through :func:`open_create_or_existing`; with
    ``create=False`` an absent one raises ``FileNotFoundError`` and nothing is
    created. A truncating ``open(path, "w")`` lets a contender see the file empty and,
    on Windows, can fail with a sharing violation instead of waiting for the lock.
    The parent directory is never created.
    """
    opened: AbstractContextManager[int] = platform_compat.open_lock_file(path, create=create)
    return opened


def open_create_or_existing(
    path: str | os.PathLike[str],
    flags: int,
    mode: int = 0o600,
    *,
    dir_fd: int | None = None,
) -> int:
    """Open *path*, creating it when absent, race-safe against a sibling creator (level 22).

    ``kiro_crew.platform_compat.open_create_or_existing``, looked up at call time. The
    name is created exclusively first and, when a sibling already made it, opened again
    without ``O_CREAT``, so both callers hold the same file: a plain ``O_CREAT`` open of
    a name two processes race to create can fail with ``ENOENT`` on macOS. *flags*
    carries everything but the create bits (``os.O_RDWR``, ``O_NOFOLLOW``, ...), and
    *dir_fd* opens relative to a directory the caller pinned. Returns the raw
    descriptor, which the caller closes.
    """
    return int(platform_compat.open_create_or_existing(path, flags, mode, dir_fd=dir_fd))


def stat_owned_by_current_user(st: os.stat_result) -> bool:
    """Whether the object *st* describes is owned by the account this process runs as (level 22).

    ``kiro_crew.platform_compat.stat_owned_by_current_user``, looked up at call time.
    Asked of a result the caller already has (an ``fstat`` of a held descriptor), so
    the answer is about the file that is open, not whatever the name resolves to next.
    The real and the effective user both count. Windows reports no owner here, so the
    answer there is always ``True``: get a refusal on Windows from something else.
    """
    return bool(platform_compat.stat_owned_by_current_user(st))


__all__ = [
    "IS_LINUX",
    "IS_MACOS",
    "IS_POSIX",
    "IS_WINDOWS",
    "address_covers_loopback",
    "awake_now",
    "file_lock",
    "first_linked_ancestor",
    "is_link_or_junction",
    "kill_and_reap",
    "open_create_or_existing",
    "open_lock_file",
    "rmtree_force",
    "stat_owned_by_current_user",
]
