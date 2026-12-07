"""File helpers with the gateway's own refusals: the path gate, no-follow reads, atomic writes.

The gateway's Windows sharing-violation retries for a read, a replace and a rename
are here too (seam level 21), its owner-only creation helpers (an opener, a
directory chain, a SQLite database) and its tolerant JSON read (seam level 22),
the atomic write through a pinned parent (seam level 27), the no-follow read of a
file's first bytes (seam level 46), and the no-follow copy of a file into a private one
(seam level 63).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kiro_crew import atomic_write as _atomic_write
from kiro_crew import hooks, owner_only_files, platform_compat

#: Raised by :func:`read_bytes_nofollow` when the file is over its byte cap. The
#: gateway's own class, so ``except FileTooLargeError`` catches what it raises.
FileTooLargeError = hooks.FileTooLargeError


def canonical_file_path(path: str) -> str | None:
    """The canonical path of *path*, or ``None`` when the gateway's file path gate refuses it.

    ``kiro_crew.hooks.validate_file_path``, the gate the gateway's own file surfaces
    ask: ``None`` for an empty or unrepresentable path, a Windows UNC path outside
    the trusted roots (refused BEFORE any resolution, because resolving one is
    itself the outbound SMB probe), a Windows link the link screen refuses, and a
    path whose resolved target is on the sensitive-path list. Otherwise the
    ``realpath``, every link followed. Seam level 14 (``_EXPORT_LEVELS``).

    The answer judges a NAME, and what the name points at can change before it is
    opened. Read the bytes through :func:`read_bytes_nofollow` or a
    descriptor-pinned open, never a plain ``open`` of the result. Blocking (it
    resolves the path and asks the sensitive-path list): call it off the event loop.
    """
    # One positional argument: the gate's own default, so no other check is chosen.
    return hooks.validate_file_path(path)


def read_bytes_nofollow(
    path: str,
    *,
    within_root: str | None = None,
    max_bytes: int | None = None,
    within_root_is_canonical: bool = False,
) -> bytes | None:
    """The bytes of *path*, or ``None`` when the gateway's read gate refuses it.

    ``kiro_crew.hooks.safe_read_file_bytes_nolink``: the open refuses a link at
    the final component, then the opened descriptor is checked, so the inode that
    is validated is the inode that is read. ``None`` for a sensitive path, a
    hardlinked or non-regular file, a descriptor whose real path escapes
    *within_root* (or cannot be determined), or an unreadable file. Over
    *max_bytes* (the gateway's general cap when ``None``) it raises
    :data:`FileTooLargeError`. ``within_root_is_canonical`` keeps an
    already-resolved root literal, so replacing that directory with a link cannot
    redefine it.
    """
    return hooks.safe_read_file_bytes_nolink(
        path,
        within_root,
        max_bytes=max_bytes,
        within_root_is_canonical=within_root_is_canonical,
    )


def read_prefix_nofollow(
    path: str,
    n: int,
    *,
    within_root: str | None = None,
    within_root_is_canonical: bool = False,
) -> bytes | None:
    """The first *n* bytes of *path*, or ``None`` when the read gate refuses it (level 46).

    ``kiro_crew.hooks.safe_read_file_bytes_nolink`` with ``max_bytes=n`` and
    ``allow_truncate=True``, so it refuses everything :func:`read_bytes_nofollow`
    refuses. The path gate resolves *path* once, every link followed, and judges the
    real target, which is what is opened: a sensitive target is refused, and so are a
    link swapped in at the final name after that check, a hardlinked or non-regular
    file, a descriptor whose real path escapes *within_root* or cannot be determined,
    and an unreadable file. A longer file is cut at *n* instead of raising
    :data:`FileTooLargeError`. At most ``n + 1`` bytes are read. A hardlinked
    file is refused whatever its length, never handed back as a prefix, which is what
    sets it apart from the private ``safe_read_prefix``. Pass ``cap + 1`` to learn
    whether a file was cut. *n* must be an ``int`` of at least 0; anything else
    raises ``TypeError`` or ``ValueError`` before anything is opened. A spawned backend
    starts with the home overrides the gateway's sensitive-path list anchors on
    (``apps.backend_settings_env``), so a relocated credential home is refused there too.
    """
    if isinstance(n, bool) or not isinstance(n, int):
        raise TypeError("n must be an int")
    if n < 0:
        raise ValueError("n must be non-negative")
    return hooks.safe_read_file_bytes_nolink(
        path,
        within_root,
        max_bytes=n,
        allow_truncate=True,
        within_root_is_canonical=within_root_is_canonical,
    )


def copy_file_nofollow(path: str, dest_dir: str) -> str | None:
    """Copy *path* into a new private file in *dest_dir*; its path, or ``None`` when refused.

    ``kiro_crew.hooks.safe_copy_file_nolink``, looked up at call time (seam level 63). It
    refuses what :func:`read_bytes_nofollow` refuses: the path is resolved once, every link
    followed, and its real target is what is judged and copied; the open then refuses a
    link swapped in at the last component after that check, the opened descriptor must be
    a regular file with one link, and the descriptor's own real path must pass the
    sensitive-path gate, so a folder swapped for a link after the check cannot carry the
    copy to a sensitive file. The bytes stream from that descriptor into a new owner-only
    file created in *dest_dir*, with the extension of the file opened, so a library or a
    child process can read the copy by name and the original is never opened again.
    Nothing caps the size: it is for media too large to hold in memory. It runs on Windows
    too, where the open refuses a reparse point and the real path comes from the handle,
    unlike :func:`pin_parent`. ``None`` for a refusal, which writes nothing, or for an
    ``OSError`` while copying; the caller deletes a copy it is handed. Blocking: call it
    off the event loop.
    """
    copied = hooks.safe_copy_file_nolink(path, dest_dir)
    return copied if isinstance(copied, str) else None


def atomic_write(
    path: Path | str,
    content: str | bytes,
    *,
    fsync: bool = False,
    mode: int | None = None,
    newline: str | None = None,
    restrict_to_owner: bool = False,
    parent_dir_fd: int | None = None,
) -> None:
    """Write *content* to *path* through a unique temp file and one rename.

    ``kiro_crew.atomic_write.atomic_write``: a reader sees the old file or the new
    one, never a torn write, and a failed write leaves no temp behind. *mode*
    sets the new file's permission bits; ``restrict_to_owner`` makes it owner-only
    on every platform and raises when that cannot be applied.

    *parent_dir_fd* (seam level 27) is an open descriptor for *path*'s directory,
    pinned by the caller (:func:`pin_parent`). With it the temp file is created
    ``O_EXCL | O_NOFOLLOW`` relative to that descriptor and published by a rename
    relative to it, so neither step resolves the parent by name again and a folder
    swapped after the caller's check cannot redirect the write. It needs the
    descriptor-relative calls :func:`pinned_parent_replace_supported` answers for,
    and raises ``ValueError`` where they are missing, or alongside
    ``restrict_to_owner`` (whose lockdown names the temp file by path), rather than
    write unpinned. ``None`` keeps the by-name write.
    """
    _atomic_write.atomic_write(
        path,
        content,
        fsync=fsync,
        mode=mode,
        newline=newline,
        restrict_to_owner=restrict_to_owner,
        parent_dir_fd=parent_dir_fd,
    )


def pinned_parent_replace_supported() -> bool:
    """Whether :func:`atomic_write` can stage and publish through a pinned parent (level 27).

    ``kiro_crew.atomic_write.pinned_parent_replace_supported``: ``O_NOFOLLOW`` and a
    descriptor-relative ``open`` and ``rename`` on this platform. ``False`` on
    Windows, where a caller holds the folder chain open by name instead. Ask it
    before pinning a parent for ``parent_dir_fd``.
    """
    return _atomic_write.pinned_parent_replace_supported()


def ensure_owner_only_dir(path: str | os.PathLike[str]) -> None:
    """``mkdir -p`` that is owner-only (``0700``) inside the data home.

    ``kiro_crew.owner_only_files.ensure_directory``: outside the data home it is a
    plain ``mkdir -p``, so a user's own directory never gets a mode it did not ask
    for.
    """
    owner_only_files.ensure_directory(path)


def restrict_to_owner(path: str | os.PathLike[str]) -> None:
    """Make the existing FILE at *path* owner-only, or raise ``OSError`` (level 21).

    ``kiro_crew.platform_compat.restrict_to_owner``, looked up at call time: ``chmod
    0o600`` on POSIX; on Windows an owner-only DACL with inheritance removed, granting
    the file's owner and the calling user, refused with ``OSError`` before anything is
    applied when the caller's SID cannot be read. It is for a file that already exists
    (a secret re-locked when it is read); a new file is written owner-only with
    :func:`atomic_write`'s ``restrict_to_owner``. It only narrows who can open a file
    the caller already owns. On the event loop, a Windows network path can block on the
    DACL write: call it from a worker thread.
    """
    platform_compat.restrict_to_owner(path)


def read_bytes_with_retry(path: Path | str, *, max_bytes: int | None = None) -> bytes:
    """``Path.read_bytes()``, retrying the Windows sharing-violation window (level 21).

    ``kiro_crew.atomic_write.read_bytes_with_retry``: on Windows a read loses with
    ``PermissionError`` while another handle holds the file open for write, so only
    that error is retried, only on Windows and only off the event loop, under the
    gateway's own budget. ``FileNotFoundError`` and every other error propagate at
    once. *max_bytes* bounds what is read and returned, so a caller enforcing a cap
    passes ``cap + 1``. It is a plain read of the app's own file: it follows links
    and asks no gate, so a path a person named is read through
    :func:`read_bytes_nofollow` instead.
    """
    data: bytes = _atomic_write.read_bytes_with_retry(path, max_bytes=max_bytes)
    return data


def replace_with_retry(src: Path | str, dst: Path | str) -> None:
    """``os.replace(src, dst)``, retrying the Windows sharing-violation window (level 21).

    ``kiro_crew.atomic_write.replace_with_retry``, the last step of the gateway's own
    temp-file-plus-rename writers: on Windows an indexer or a scanner holding either
    path fails the rename with ``PermissionError``, so it is retried under the
    gateway's own budget, off the event loop only. On POSIX it is a plain
    ``os.replace``. A whole-file write goes through :func:`atomic_write`; this is for
    a rename the app stages itself.
    """
    _atomic_write.replace_with_retry(src, dst)


def rename_with_retry(src: Path | str, dst: Path | str) -> None:
    """``os.rename(src, dst)``, retrying the same window as :func:`replace_with_retry` (level 21).

    ``kiro_crew.atomic_write.rename_with_retry``, for a move that must not overwrite
    on Windows, where ``os.rename`` refuses an existing *dst* with
    ``FileExistsError``, which is never retried. POSIX ``os.rename`` replaces an
    existing file, so a move that must never replace on every platform uses
    :func:`rename_noreplace`.
    """
    _atomic_write.rename_with_retry(src, dst)


def mkdirs_owner_only(path: str | os.PathLike[str]) -> None:
    """``mkdir -p`` where every directory it creates is ``0700``, wherever it is (level 22).

    ``kiro_crew.owner_only_files.mkdirs_owner_only``, looked up at call time.
    ``os.makedirs`` applies its mode to the last component only, so a fresh
    ``a/b/c`` gets an owner-only leaf under readable parents; this creates each
    missing component owner-only. An existing directory is left as it is. Raises
    like ``Path.mkdir(parents=True, exist_ok=True)``. On Windows it is a plain
    ``mkdir -p``, since a ``0o700`` mode there cuts the folder off from the data
    home's inherited owner grant.
    """
    owner_only_files.mkdirs_owner_only(path)


def owner_only_opener_for(path: str | os.PathLike[str]) -> Callable[[str, int], int] | None:
    """An ``opener`` that creates *path* ``0600``, or ``None`` outside the data home (level 22).

    ``kiro_crew.owner_only_files.owner_only_opener_for``, looked up at call time, for
    ``open(path, "a", opener=owner_only_opener_for(path))``: inside the data home a
    new file is born owner-only and a link at the final name raises ``OSError``;
    anywhere else the answer is ``None``, which is ``open``'s own default, so a
    file outside the home is created exactly as a plain ``open`` creates it.
    """
    return owner_only_files.owner_only_opener_for(path)


def prepare_owner_only_sqlite(db_path: str | os.PathLike[str]) -> None:
    """Make SQLite open *db_path* owner-only; call it right before ``connect`` (level 22).

    ``kiro_crew.owner_only_files.prepare_owner_only_sqlite``, looked up at call time.
    A missing database is created empty and ``0600``, so SQLite gives the database and
    every sidecar it creates (``-wal``, ``-shm``, ``-journal``) the owner-only mode;
    an existing one and its sidecars lose their group and other bits. A link at the
    name, a ``..`` component and an in-memory or URI name are left alone. It creates
    the file, so do not call it for a read-only open. Never raises; a no-op on
    Windows.
    """
    owner_only_files.prepare_owner_only_sqlite(db_path)


def read_json_or(
    path: Path | str,
    default: Any,
    *,
    logger: logging.Logger,
    what: str | None = None,
) -> Any:
    """``json.loads`` a small file, or *default*, with one warning on a read fault (level 22).

    ``kiro_crew.atomic_write.read_json_or``, looked up at call time. An absent file and
    a malformed one answer *default* silently. Any other ``OSError`` answers *default*
    and logs one warning on *logger*, naming the exception class and *what* (a short,
    non-sensitive noun for the document), never the path or the bytes. The read
    retries the Windows sharing-violation window first, off the event loop only.
    """
    return _atomic_write.read_json_or(path, default, logger=logger, what=what)
